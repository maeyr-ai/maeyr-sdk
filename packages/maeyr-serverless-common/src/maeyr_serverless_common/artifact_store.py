"""Service-owned content-addressed artifact storage; no caller filesystem paths."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import hashlib
import io
import json
import os
import shutil
import stat
import tarfile
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, Mapping, cast

from maeyr_serverless_common.artifacts import (
    DIGEST,
    IDENTITY_FIELDS,
    ArtifactLimits,
    ArtifactValidationError,
    canonical_json,
    validate_manifest,
    validate_path,
)


@dataclass(frozen=True)
class VerifiedArtifact:
    directory: Path
    manifest: Mapping[str, Any]


class ArtifactCapacityError(ArtifactValidationError):
    """Finite infrastructure denial; never includes a path or raw OS message."""

    code = "artifact_storage_capacity_unavailable"

    def __init__(self) -> None:
        super().__init__(
            "Prepared artifact storage needs more free space before this build can be published"
        )


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactValidationError("Artifact manifest contains duplicate fields")
        result[key] = value
    return result


class ArtifactStore:
    def __init__(
        self,
        root: Path,
        *,
        limits: ArtifactLimits = ArtifactLimits(),
        read_only: bool = False,
        minimum_free_bytes: int = 1024**3,
    ) -> None:
        self.root = Path(root).absolute()
        self.limits = limits
        self.read_only = read_only
        if type(minimum_free_bytes) is not int or not 64 * 1024**2 <= minimum_free_bytes <= 1024**4:
            raise ArtifactValidationError("Artifact storage free-space watermark is invalid")
        self.minimum_free_bytes = minimum_free_bytes
        if not read_only:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir() or self.root.resolve() != self.root:
            raise ArtifactValidationError("Artifact storage is unavailable")
        if self.root.stat().st_mode & stat.S_IWOTH:
            raise ArtifactValidationError("Artifact storage is not service owned")

    def _directory(self, key: Any) -> Path:
        if not isinstance(key, str) or not DIGEST.fullmatch(key):
            raise ArtifactValidationError("Artifact digest is invalid")
        return self.root / key

    @contextmanager
    def _publication_lock(self) -> Iterator[None]:
        # Serialize trusted publications on the store's persistent volume.
        # No caller may create or unlink this lock file.
        path = self.root / ".maeyr-artifact-publication.lock"
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise ArtifactValidationError("Artifact publication lock is unavailable") from exc
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_mode & 0o022
                or info.st_uid != os.getuid()
            ):
                raise ArtifactValidationError("Artifact publication lock is unsafe")
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ArtifactValidationError(
                            "Artifact publication is busy; retry the build"
                        ) from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def _assert_capacity(self, allocation_bytes: int) -> None:
        try:
            free = shutil.disk_usage(self.root).free
        except OSError as exc:
            raise ArtifactCapacityError() from exc
        if free < self.minimum_free_bytes + allocation_bytes:
            raise ArtifactCapacityError()

    async def check_build_capacity(self, source_bytes: int) -> None:
        """Cheap read-only admission; wheel size remains unknown until prepared."""
        if type(source_bytes) is not int or not 0 <= source_bytes <= self.limits.max_total_bytes:
            raise ArtifactValidationError("Build source storage estimate is invalid")
        await asyncio.to_thread(self._assert_capacity, max(64 * 1024**2, 2 * source_bytes))

    @staticmethod
    def _allocation_budget(manifest: Mapping[str, Any]) -> int:
        # Conservative copy/metadata estimate, not a promise of exact physical
        # filesystem accounting. The after-copy check protects the watermark.
        return max(
            64 * 1024**2,
            2
            * (
                sum(cast(int, item["size"]) for item in manifest["files"])
                + len(canonical_json(manifest))
            )
            + 4096 * len(manifest["files"]),
        )

    def _read_manifest(self, directory: Path) -> dict[str, Any]:
        path = directory / "manifest.json"
        try:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > self.limits.max_manifest_bytes
            ):
                raise ArtifactValidationError("Artifact manifest is invalid")
            with path.open("rb") as handle:
                raw = handle.read(self.limits.max_manifest_bytes + 1)
            value = json.loads(raw, object_pairs_hook=_unique_json)
        except (OSError, ValueError, UnicodeError, RecursionError) as exc:
            raise ArtifactValidationError("Artifact manifest is unavailable") from exc
        return validate_manifest(value, self.limits)

    def _files(self, directory: Path, *, immutable: bool) -> dict[str, Path]:
        files: dict[str, Path] = {}
        directories = [directory]
        count = 0
        while directories:
            current = directories.pop()
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode) or (immutable and info.st_mode & 0o222):
                raise ArtifactValidationError("Artifact directory is unsafe")
            if len(current.relative_to(directory).parts) > 64:
                raise ArtifactValidationError("Artifact path nesting exceeds limits")
            for path in current.iterdir():
                count += 1
                if count > self.limits.max_files * 3:
                    raise ArtifactValidationError("Artifact entry count exceeds limits")
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    directories.append(path)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    relative = path.relative_to(directory).as_posix()
                    if relative != "manifest.json":
                        validate_path(relative)
                        files[relative] = path
                    if immutable and info.st_mode & 0o222:
                        raise ArtifactValidationError("Artifact file is writable")
                else:
                    raise ArtifactValidationError("Artifact contains links or special files")
        if len(files) > self.limits.max_files:
            raise ArtifactValidationError("Artifact file count exceeds limits")
        return files

    def _validate_files(
        self, directory: Path, manifest: Mapping[str, Any], *, immutable: bool
    ) -> None:
        files = self._files(directory, immutable=immutable)
        expected = {item["path"]: item for item in manifest["files"]}
        if set(files) != set(expected):
            raise ArtifactValidationError("Artifact file set differs from its manifest")
        for name, path in files.items():
            item = expected[name]
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                info = os.fstat(handle.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_size != item["size"]
                ):
                    raise ArtifactValidationError("Artifact file size differs from its manifest")
                digest = hashlib.sha256()
                remaining = item["size"] + 1
                while remaining:
                    data = handle.read(min(1024 * 1024, remaining))
                    if not data:
                        break
                    digest.update(data)
                    remaining -= len(data)
                if digest.hexdigest() != item["sha256"]:
                    raise ArtifactValidationError("Artifact file digest differs from its manifest")

    def _verify(self, request: Mapping[str, Any]) -> VerifiedArtifact:
        directory = self._directory(request.get("artifact_key"))
        try:
            if directory.is_symlink() or directory.resolve() != directory:
                raise ArtifactValidationError("Artifact directory is unsafe")
            manifest = self._read_manifest(directory)
            if manifest["artifact_key"] != request["artifact_key"] or any(
                field not in request or request[field] != manifest[field]
                for field in IDENTITY_FIELDS
            ):
                raise ArtifactValidationError("Artifact identity differs from its publication")
            self._validate_files(directory, manifest, immutable=True)
            return VerifiedArtifact(directory, manifest)
        except (OSError, KeyError) as exc:
            raise ArtifactValidationError("Artifact is unavailable") from exc

    async def verify(self, request: Mapping[str, Any]) -> VerifiedArtifact:
        # Called when warming a bounded runtime artifact slot, not on every call.
        return await asyncio.to_thread(self._verify, request)

    @asynccontextmanager
    async def lease(self, request: Mapping[str, Any]) -> AsyncIterator[VerifiedArtifact]:
        """Persistent artifacts remain immutable for the complete physical run."""
        yield await self.verify(request)

    async def evict(self, key: str) -> None:
        """A persistent store has no runtime cache entries to evict."""
        self._directory(key)

    async def quarantine(self, key: str, owner: str) -> None:
        """Persistent artifacts already retain files after unknown termination."""
        self._directory(key)
        if not isinstance(owner, str) or not owner or len(owner) > 128:
            raise ArtifactValidationError("Artifact quarantine owner is invalid")

    async def release_quarantine(self, key: str, owner: str) -> None:
        """Persistent storage has no transient physical cache ownership to release."""
        await self.quarantine(key, owner)

    @staticmethod
    def _remove(directory: Path) -> None:
        if directory.exists():
            for current, dirs, _ in os.walk(directory, followlinks=False):
                os.chmod(current, 0o700)
                for name in dirs:
                    path = Path(current) / name
                    if not path.is_symlink():
                        os.chmod(path, 0o700)
            shutil.rmtree(directory)

    def _publish(self, staging: Path, manifest: dict[str, Any]) -> VerifiedArtifact:
        if self.read_only:
            raise ArtifactValidationError("Artifact storage is read only")
        validate_manifest(manifest, self.limits)
        self._validate_files(staging, manifest, immutable=False)
        with self._publication_lock():
            return self._publish_locked(staging, manifest)

    def _publish_locked(self, staging: Path, manifest: dict[str, Any]) -> VerifiedArtifact:
        destination = self._directory(manifest["artifact_key"])
        if destination.exists():
            return self._verify(manifest)
        self._assert_capacity(self._allocation_budget(manifest))
        temporary = Path(tempfile.mkdtemp(prefix=".publish-", dir=self.root))
        try:
            for item in manifest["files"]:
                source = staging / item["path"]
                target = temporary / item["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with (
                    os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle,
                    target.open("xb") as output,
                ):
                    shutil.copyfileobj(handle, output, 1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
            with (temporary / "manifest.json").open("xb") as handle:
                handle.write(canonical_json(manifest))
                handle.flush()
                os.fsync(handle.fileno())
            self._validate_files(temporary, manifest, immutable=False)
            self._assert_capacity(0)
            for current, _, files in os.walk(temporary):
                for name in files:
                    os.chmod(Path(current) / name, 0o555)
            for current, _, _ in os.walk(temporary, topdown=False):
                os.chmod(current, 0o555)
            try:
                os.rename(temporary, destination)
            except OSError as exc:
                if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                    raise
                self._remove(temporary)
            return self._verify(manifest)
        finally:
            self._remove(temporary)

    async def publish(self, staging: Path, manifest: dict[str, Any]) -> VerifiedArtifact:
        return await asyncio.to_thread(self._publish, staging, manifest)

    def _import_archive(self, archive: bytes, expected: Mapping[str, Any]) -> VerifiedArtifact:
        if self.read_only or len(archive) > self.limits.max_archive_bytes:
            raise ArtifactValidationError("Artifact archive exceeds limits or storage is read only")
        with self._publication_lock():
            # Bound decompressed staging before creating any extraction files.
            self._assert_capacity(
                2 * self.limits.max_total_bytes
                + self.limits.max_manifest_bytes
                + 4096 * self.limits.max_files
            )
            return self._import_archive_locked(archive, expected)

    def _import_archive_locked(
        self, archive: bytes, expected: Mapping[str, Any]
    ) -> VerifiedArtifact:
        temporary = Path(tempfile.mkdtemp(prefix=".import-", dir=self.root))
        try:
            seen: set[str] = set()
            total = 0
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as source:
                for member in source:
                    if not member.isfile() or member.name in seen:
                        raise ArtifactValidationError("Artifact archive contains unsafe entries")
                    if member.name != "manifest.json":
                        validate_path(member.name)
                    if (
                        len(seen) >= self.limits.max_files + 1
                        or member.size > self.limits.max_file_bytes
                    ):
                        raise ArtifactValidationError("Artifact archive exceeds limits")
                    total += member.size
                    if total > self.limits.max_total_bytes + self.limits.max_manifest_bytes:
                        raise ArtifactValidationError("Artifact archive exceeds limits")
                    if (
                        member.name == "manifest.json"
                        and member.size > self.limits.max_manifest_bytes
                    ):
                        raise ArtifactValidationError("Artifact manifest exceeds limits")
                    seen.add(member.name)
                    target = temporary / member.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    handle = source.extractfile(member)
                    if handle is None:
                        raise ArtifactValidationError("Artifact archive is invalid")
                    with handle, target.open("xb") as output:
                        remaining = member.size
                        while remaining:
                            data = handle.read(min(1024 * 1024, remaining))
                            if not data:
                                raise ArtifactValidationError("Artifact archive is truncated")
                            output.write(data)
                            remaining -= len(data)
            manifest = self._read_manifest(temporary)
            if any(
                expected.get(field) != manifest[field]
                for field in ("artifact_key", *IDENTITY_FIELDS)
            ):
                raise ArtifactValidationError(
                    "Artifact archive identity differs from its publication"
                )
            self._validate_files(temporary, manifest, immutable=False)
            return self._publish_locked(temporary, manifest)
        except ArtifactCapacityError:
            raise
        except OSError as exc:
            if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                raise ArtifactCapacityError() from exc
            raise ArtifactValidationError("Artifact archive is invalid") from exc
        except (tarfile.TarError, ValueError) as exc:
            raise ArtifactValidationError("Artifact archive is invalid") from exc
        finally:
            self._remove(temporary)

    async def import_archive(self, archive: bytes, expected: Mapping[str, Any]) -> VerifiedArtifact:
        return await asyncio.to_thread(self._import_archive, archive, expected)

    async def export_archive(self, request: Mapping[str, Any]) -> bytes:
        artifact = await self.verify(request)

        def pack() -> bytes:
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name in (
                    "manifest.json",
                    *(item["path"] for item in artifact.manifest["files"]),
                ):
                    path = artifact.directory / name
                    archive.add(path, arcname=name, recursive=False)
                    if output.tell() > self.limits.max_archive_bytes:
                        raise ArtifactValidationError("Artifact archive exceeds limits")
            if output.tell() > self.limits.max_archive_bytes:
                raise ArtifactValidationError("Artifact archive exceeds limits")
            return output.getvalue()

        return await asyncio.to_thread(pack)
