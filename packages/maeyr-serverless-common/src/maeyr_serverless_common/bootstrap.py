"""Shared verified Temporal connection setup; no API or guest runtime imports."""

import os
import re
import secrets
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ReadOnlyError, ResponseError

from .errors import ServiceError
from .temporal.client import ServerlessTemporalSettings


class TemporalConnectionConfig(Protocol):
    @property
    def temporal_endpoint(self) -> str: ...

    @property
    def temporal_namespace(self) -> str: ...

    @property
    def temporal_queue_prefix(self) -> str: ...

    @property
    def shard_count(self) -> int: ...


def temporal_settings(
    config: TemporalConnectionConfig, *, build: bool = False
) -> ServerlessTemporalSettings:
    tls = os.environ.get("TEMPORAL_TLS_ENABLED", "true").lower()
    if tls not in {"true", "false"}:
        raise ValueError("TEMPORAL_TLS_ENABLED must be true or false")
    material: dict[str, Any] = {}
    for env, field in (
        ("TEMPORAL_TLS_CA_FILE", "server_root_ca_cert"),
        ("TEMPORAL_TLS_CERT_FILE", "client_cert"),
        ("TEMPORAL_TLS_KEY_FILE", "client_private_key"),
    ):
        if os.environ.get(env):
            path = Path(os.environ[env])
            if path.stat().st_size > 131_072:
                raise ValueError("Temporal TLS material exceeds its size bound")
            material[field] = path.read_bytes()
    if os.environ.get("TEMPORAL_TLS_SERVER_NAME"):
        material["server_name"] = os.environ["TEMPORAL_TLS_SERVER_NAME"]
    return ServerlessTemporalSettings(
        endpoint=config.temporal_endpoint,
        namespace=config.temporal_namespace,
        queue_prefix="maeyr-serverless-build-v1" if build else config.temporal_queue_prefix,
        shard_count=1 if build else config.shard_count,
        max_concurrent_activities=int(os.environ.get("SERVERLESS_ACTIVITY_SLOTS", "32")),
        tls_enabled=tls == "true",
        **material,
    )


# System observations do not acknowledge authority state. Every data command
# gets a fsync fence, including a retry that reads an existing idempotency record.
_SYSTEM_COMMANDS = frozenset(
    {"PING", "HELLO", "SELECT", "CLIENT", "INFO", "CONFIG", "TIME", "SCRIPT", "WAITAOF"}
)


class DurableRedis(Redis):
    """Acknowledge Serverless changes only after fsync on every Redis member."""

    required_replicas = 0
    fsync_fence_key = "{maeyr-serverless:local}:fsync-fence"

    async def execute_command(self, *args: Any, **options: Any) -> Any:
        raw = args[0]
        command = (raw.decode("ascii") if isinstance(raw, bytes) else str(raw)).upper()
        if command.split()[0] in _SYSTEM_COMMANDS:
            return await super().execute_command(*args, **options)  # type: ignore[no-untyped-call]
        async with super().pipeline(transaction=False) as pipeline:
            pipeline.execute_command(*args, **options)
            # WAITAOF covers the last write on this socket. A bounded marker
            # advances it even when EVAL or SET NX only returns existing state.
            pipeline.execute_command("SET", self.fsync_fence_key, secrets.token_hex(16), "EX", 120)
            # A replica can answer the first ACK request just before its fsync.
            # Prompt it again on the same socket instead of waiting for the
            # periodic replication heartbeat. The final full quorum is mandatory.
            timeout_ms = 3000
            if self.required_replicas:
                pipeline.execute_command("WAITAOF", 1, self.required_replicas, 1)
                timeout_ms -= 1
            pipeline.execute_command("WAITAOF", 1, self.required_replicas, timeout_ms)
            try:
                replies = await pipeline.execute()
                result, acknowledgements = replies[0], replies[-1]
            except ReadOnlyError:
                # The operator moves the master Service after a Sentinel
                # promotion. Discard idle sockets to the previous primary.
                await self.connection_pool.disconnect(inuse_connections=False)
                raise ServiceError(
                    "durable_authority_unavailable", "The Redis primary changed during the operation"
                ) from None
            except ResponseError:
                # Pipeline exceptions otherwise embed command arguments,
                # including private execution records, in their message.
                raise ServiceError(
                    "durable_authority_unavailable", "Redis could not confirm the authority operation"
                ) from None
        if (
            not isinstance(acknowledgements, (list, tuple))
            or len(acknowledgements) != 2
            or type(acknowledgements[0]) is not int
            or type(acknowledgements[1]) is not int
            or acknowledgements[0] != 1
            or acknowledgements[1] < self.required_replicas
        ):
            raise ServiceError(
                "durable_authority_unavailable",
                "Serverless Redis change was not fsynced by every member",
            )
        return result


def redis_client(url: str) -> Redis:
    replicas = int(os.environ.get("SERVERLESS_REDIS_ACK_REPLICAS", "0"))
    if not 0 <= replicas <= 8:
        raise ValueError("SERVERLESS_REDIS_ACK_REPLICAS is invalid")
    client = cast(
        DurableRedis,
        DurableRedis.from_url(
            url,
            decode_responses=False,
            socket_connect_timeout=3,
            socket_timeout=5,
            max_connections=256,
            # Do not replay an ambiguous mutation automatically. Existing
            # authority scripts own idempotency and recovery.
            retry=Retry(NoBackoff(), 0),
        ),
    )
    client.required_replicas = replicas
    deployment_id = os.environ.get("SERVERLESS_DEPLOYMENT_ID", "local")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,95}", deployment_id):
        raise ValueError("SERVERLESS_DEPLOYMENT_ID is invalid")
    prefix = "{maeyr-serverless:" + deployment_id + "}"
    role = urlsplit(url).username
    suffix = {
        "serverless-registry": ":executing-fleet-v2:fsync-fence",
        "serverless-artifact": ":artifact-nonce:fsync-fence",
    }.get(role or "", ":fsync-fence")
    client.fsync_fence_key = prefix + suffix
    return client
