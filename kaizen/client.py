from __future__ import annotations

import os
from types import TracebackType
from typing import Any

from .errors import KaizenError
from .http import HttpClient
from .services import AkumaClient, AsyncAkumaClient, EnzanClient, SozoClient
from .tenant import (
    AsyncConnectionFactory,
    AsyncKaiTenant,
    ConnectionFactory,
    HandleConfig,
    Handles,
    KaiDialect,
    KaiTenant,
)


class KaizenClient:
    """Main client for Kaizen AI Systems API.

    The keyword-only arguments are for `tenant` and `async_tenant`, which check them.
    `source_id` and `dialect` name the connected source and its database: "postgres",
    "mysql" or "mariadb". `db` is a function without arguments that returns a context
    manager with one exclusive connection, as `psycopg_pool.ConnectionPool.connection`
    does, and `async_db` is the same for an async context manager, as `asyncpg.Pool.acquire`.
    `timeout_ms` limits one run on the database, and `rls_setting` names the PostgreSQL
    setting that your row-level security reads. `token_ttl_seconds` is the lifetime of a
    tenant token, and `token_cache_size` how many of them the client keeps.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = "https://api.kaizenaisystems.com",
        timeout: float = 30.0,
        *,
        source_id: str | None = None,
        dialect: KaiDialect | None = None,
        db: ConnectionFactory | None = None,
        async_db: AsyncConnectionFactory | None = None,
        timeout_ms: int = 5000,
        rls_setting: str | None = None,
        token_ttl_seconds: int = 300,
        token_cache_size: int = 1000,
    ):
        resolved_key = api_key or os.environ.get("KAIZEN_API_KEY", "")
        config = HandleConfig(
            source_id, dialect, db, async_db, timeout_ms, rls_setting, token_ttl_seconds,
            token_cache_size, timeout,
        )
        # Before the client of the public methods, which refuses a bad proxy of the
        # environment too, but with an error of httpx.
        proxies = config.proxies()
        self._http = HttpClient(base_url=base_url, api_key=resolved_key, timeout=timeout)
        self.akuma = AkumaClient(self._http)
        self.async_akuma = AsyncAkumaClient(self.akuma)
        self.enzan = EnzanClient(self._http)
        self.sozo = SozoClient(self._http)
        self._handles = Handles(config, proxies, self._http.session, self.akuma)

    def tenant(self, tenant_id: str) -> KaiTenant:
        """A handle that asks and guards for one tenant on the connections of `db`.

        It sends nothing. Take the id from your own session, never from the request of the
        browser.
        """
        self._handles.config.check("tenant", "db")
        return KaiTenant(self._handles, tenant_id)

    def async_tenant(self, tenant_id: str) -> AsyncKaiTenant:
        """`tenant` for asyncio, on the connections of `async_db`."""
        self._handles.config.check("async_tenant", "async_db")
        return AsyncKaiTenant(self._handles, tenant_id)

    def set_api_key(self, key: str) -> None:
        """Calls of the tenant handles that are running raise CLIENT_RECONFIGURED, unless
        their SQL has begun to run."""
        self._http.set_api_key(key)

    def set_base_url(self, url: str) -> None:
        """Ends the running calls of the tenant handles as `set_api_key` does."""
        self._http.set_base_url(url)

    def health(self) -> dict[str, Any]:
        result = self._http.get("/health")
        if not isinstance(result, dict):
            raise KaizenError(
                "health response must be an object",
                code="INVALID_RESPONSE",
                data={"response": result},
            )
        return result

    def close(self) -> None:
        """Closes the connections to the API. The tenant handles of this client end too."""
        self._http.close()

    def __enter__(self) -> KaizenClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
