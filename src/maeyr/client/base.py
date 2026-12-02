"""HTTP client base and ``MaeyrClient`` factory."""

from __future__ import annotations

import os
from typing import Any, AsyncIterator, Dict, Iterator, Literal, Optional, cast

import httpx

from maeyr import __version__ as __version__
from maeyr._constants import (
    DEFAULT_BASE_URL,
    ENV_ACCESS_TOKEN,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_EMAIL,
    ENV_ORG_ID,
    ENV_PASSWORD,
    ENV_PROJECT_ID,
    ENV_REFRESH_TOKEN,
)
from maeyr.client.auth import AuthClient
from maeyr.client.builder import BuilderClient
from maeyr.client.chat import ChatClient
from maeyr.client.config import ClientConfig, RetryConfig
from maeyr.client.errors import (
    MaeyrApiError,
    raise_for_response,
    wrap_transport_error,
)
from maeyr.client.marketplace import MarketplaceClient
from maeyr.client.pulse import PulseClient
from maeyr.client.scheduler import SchedulerClient
from maeyr.client.sse import JsonSseDecoder
from maeyr.client.transport import HttpTransport
from maeyr.client.webhook import WebhookClient
from maeyr.client.workflow import WorkflowClient

AuthKind = Literal["access_token", "api_key"]


class MaeyrClient:
    """
    Maeyr platform HTTP client with typed errors, retries, and service sub-clients.

    Authentication modes:

    * **JWT** — pass ``access_token`` (from login or the console).
    * **API key** — use :meth:`from_api_key` or set ``MAEYR_API_KEY`` in :meth:`from_env`.
    * **Email/password** — use :meth:`from_login` / :meth:`from_login_sync` or
      ``MAEYR_EMAIL`` + ``MAEYR_PASSWORD`` in :meth:`from_env`.

    Set ``base_url`` (or ``MAEYR_BASE_URL``) for self-hosted or staging gateways.

    Example::

        async with MaeyrClient(access_token=token, org_id=org, project_id=proj) as client:
            me = await client.auth.me()
            async for agent in client.builder.agents.iter_all():
                print(agent["agent_name"])
    """

    def __init__(
        self,
        access_token: str,
        *,
        org_id: Optional[str] = None,
        project_id: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        refresh_token: Optional[str] = None,
        auth_kind: AuthKind = "access_token",
        timeout: float = 60.0,
        config: Optional[ClientConfig] = None,
        retry: Optional[RetryConfig] = None,
    ) -> None:
        self.access_token = access_token
        self.refresh_token = refresh_token if auth_kind == "access_token" else None
        self.auth_kind: AuthKind = auth_kind
        self.org_id = org_id
        self.project_id = project_id
        self.base_url = base_url.rstrip("/")
        self.config = config or ClientConfig(timeout=timeout)
        if retry is not None:
            self.config.retry = retry
        if auth_kind == "api_key":
            self.config.auto_refresh_on_401 = False

        self._transport = HttpTransport(
            base_url=self.base_url,
            headers=self._build_headers(),
            config=self.config,
        )

        self.auth = AuthClient(self)
        self.builder = BuilderClient(self)
        self.chat = ChatClient(self)
        self.pulse = PulseClient(self)
        self.workflow = WorkflowClient(self)
        self.scheduler = SchedulerClient(self)
        self.marketplace = MarketplaceClient(self)

    @property
    def api_key(self) -> Optional[str]:
        """Project API key when ``auth_kind`` is ``api_key``."""
        return self.access_token if self.auth_kind == "api_key" else None

    @classmethod
    def from_api_key(
        cls,
        api_key: str,
        *,
        org_id: Optional[str] = None,
        project_id: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        validate: bool = False,
        **kwargs: Any,
    ) -> MaeyrClient:
        """
        Create a client authenticated with a project API key (sent as ``Bearer``).

        When ``validate`` is true, calls ``POST /auth/key/validate/api`` and fills
        ``org_id`` / ``project_id`` from the response when not provided.
        """
        client = cls(
            access_token=api_key,
            org_id=org_id,
            project_id=project_id,
            base_url=base_url,
            auth_kind="api_key",
            **kwargs,
        )
        if validate:
            result = client.auth.validate_api_key_sync(api_key)
            if not result.valid:
                raise ValueError(result.error or "Invalid API key")
            if not client.org_id and result.org_id:
                client.org_id = result.org_id
            if not client.project_id and result.project_id:
                client.project_id = result.project_id
            client._sync_headers()
        return client

    @classmethod
    async def from_login(
        cls,
        email: str,
        password: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        **kwargs: Any,
    ) -> MaeyrClient:
        """Log in with email/password and return an authenticated client."""
        client = cls(
            access_token="",
            base_url=base_url,
            auth_kind="access_token",
            **kwargs,
        )
        await client.auth.login(email, password)
        return client

    @classmethod
    def from_login_sync(
        cls,
        email: str,
        password: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        **kwargs: Any,
    ) -> MaeyrClient:
        """Synchronous variant of :meth:`from_login`."""
        client = cls(
            access_token="",
            base_url=base_url,
            auth_kind="access_token",
            **kwargs,
        )
        client.auth.login_sync(email, password)
        return client

    @classmethod
    def from_env(cls, **kwargs: Any) -> MaeyrClient:
        """
        Build a client from environment variables.

        Precedence: ``MAEYR_API_KEY`` → ``MAEYR_ACCESS_TOKEN`` →
        ``MAEYR_EMAIL`` + ``MAEYR_PASSWORD`` (login).
        """
        base_url = os.environ.get(ENV_BASE_URL, DEFAULT_BASE_URL)
        org_id = os.environ.get(ENV_ORG_ID)
        project_id = os.environ.get(ENV_PROJECT_ID)
        api_key = os.environ.get(ENV_API_KEY)
        if api_key:
            return cls.from_api_key(
                api_key,
                org_id=org_id,
                project_id=project_id,
                base_url=base_url,
                **kwargs,
            )
        token = os.environ.get(ENV_ACCESS_TOKEN)
        if token:
            return cls(
                access_token=token,
                org_id=org_id,
                project_id=project_id,
                base_url=base_url,
                refresh_token=os.environ.get(ENV_REFRESH_TOKEN),
                **kwargs,
            )
        email = os.environ.get(ENV_EMAIL)
        password = os.environ.get(ENV_PASSWORD)
        if email and password:
            return cls.from_login_sync(
                email,
                password,
                base_url=base_url,
                org_id=org_id,
                project_id=project_id,
                **kwargs,
            )
        raise ValueError(
            "Set one of: MAEYR_API_KEY, MAEYR_ACCESS_TOKEN, or MAEYR_EMAIL and MAEYR_PASSWORD"
        )

    def _build_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": self.config.user_agent,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        if self.org_id:
            headers["X-Tenant-Org-Id"] = self.org_id
        if self.project_id:
            headers["X-Tenant-Project-Id"] = self.project_id
        return headers

    def _sync_headers(self) -> None:
        self._transport.update_headers(self._build_headers())

    async def request(
        self,
        method: str,
        path_prefix: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retry: Optional[RetryConfig] = None,
    ) -> Any:
        """
        Low-level API call for routes not yet wrapped by a sub-client.

        ``path_prefix`` is the gateway prefix (e.g. ``/builder``,
        ``/marketplace/api/v1/marketplace``).
        """
        return await self._arequest(
            method,
            path_prefix,
            path,
            json=json,
            params=params,
            headers=headers,
            retry=retry,
        )

    def request_sync(self, method: str, path_prefix: str, path: str, **kwargs: Any) -> Any:
        return self._request(method, path_prefix, path, **kwargs)

    async def _arequest(
        self,
        method: str,
        prefix: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retry: Optional[RetryConfig] = None,
        _retry_auth: bool = True,
    ) -> Dict[str, Any]:
        try:
            return cast(
                Dict[str, Any],
                await self._transport.arequest(
                    method,
                    prefix,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                    retry=retry,
                ),
            )
        except MaeyrApiError as exc:
            if (
                _retry_auth
                and self.auth_kind == "access_token"
                and self.config.auto_refresh_on_401
                and exc.status_code == 401
                and self.refresh_token
            ):
                await self.auth.refresh()
                return await self._arequest(
                    method,
                    prefix,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                    retry=retry,
                    _retry_auth=False,
                )
            raise

    def _request(
        self,
        method: str,
        prefix: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retry: Optional[RetryConfig] = None,
        _retry_auth: bool = True,
    ) -> Dict[str, Any]:
        try:
            return cast(
                Dict[str, Any],
                self._transport.request(
                    method,
                    prefix,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                    retry=retry,
                ),
            )
        except MaeyrApiError as exc:
            if (
                _retry_auth
                and self.auth_kind == "access_token"
                and self.config.auto_refresh_on_401
                and exc.status_code == 401
                and self.refresh_token
            ):
                self.auth.refresh_sync()
                return self._request(
                    method,
                    prefix,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                    retry=retry,
                    _retry_auth=False,
                )
            raise

    async def aclose(self) -> None:
        await self._transport.aclose()

    def close(self) -> None:
        self._transport.close()

    async def __aenter__(self) -> MaeyrClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    def __enter__(self) -> MaeyrClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def webhook(
        trigger_id: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        webhook_token: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        timeout: float = 60.0,
    ) -> WebhookClient:
        """Create a client for public webhook trigger endpoints (no platform JWT)."""
        return WebhookClient(
            trigger_id,
            base_url=base_url,
            webhook_token=webhook_token,
            webhook_secret=webhook_secret,
            timeout=timeout,
        )

    @staticmethod
    def iter_sse_lines(response: httpx.Response) -> Iterator[Dict[str, Any]]:
        decoder = JsonSseDecoder()
        for line in response.iter_lines():
            event = decoder.feed(line)
            if event is not None:
                yield event
            if decoder.finished:
                break
        event = decoder.finish()
        if event is not None:
            yield event

    async def _astream(
        self,
        method: str,
        prefix: str,
        path: str,
        *,
        json_body: Any = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        url = f"{self.base_url}{prefix}{path}"
        service = prefix.strip("/").split("/")[0] or prefix
        try:
            client = self._transport.get_async_client()
            async with client.stream(method, url, json=json_body, params=params) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise_for_response(response, service=service, method=method, path=path)
                decoder = JsonSseDecoder()
                async for line in response.aiter_lines():
                    event = decoder.feed(line)
                    if event is not None:
                        yield event
                    if decoder.finished:
                        break
                event = decoder.finish()
                if event is not None:
                    yield event
        except httpx.HTTPError as exc:
            raise wrap_transport_error(exc, method=method, url=url) from exc
