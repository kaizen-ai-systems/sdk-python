"""The requests of the tenant handles.

They do not go through the httpx.Client of the public methods. Its pool has 100
connections, so a mint could wait there behind other requests, and its timeouts are
for each read, so a reply that comes one byte at a time has no end. The handles have an
httpx.AsyncClient on an event loop that the SDK owns, in one daemon thread.

Invariants:
 1. The transport checks the generation of every request and the life of its token, and only
    then passes it on. A request of an older generation, or with a token in the dead zone,
    opens no connection and writes nothing.
 2. No request waits for a connection of the pool.
 3. One limit covers a request from before that check to the last byte of the body, and
    send() returns only when the request has settled: its task has ended, and its
    connection is free or closed.
 4. A status counts from the moment the transport hands the response over, which is when
    the header block is complete. Nothing that comes at the limit or later counts.
 5. No redirect is followed, and nothing reads where it leads.
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any, Callable

import httpx

from . import __version__
from ._tenant_projection import (
    MAX_MESSAGE,
    MIN_SEARCHED_SECRET,
    Secrets,
    safe_code,
    safe_data,
    safe_request_id,
    safe_retry_after,
    safe_text,
    strip_controls,
    utf16_length,
)
from .errors import KaizenAuthError, KaizenError, KaizenRateLimitError

if TYPE_CHECKING:
    from ._tenant_session import Operation, TenantToken

# Makes the connection pool for a proxy, or for none.
Connect = Callable[["str | None"], httpx.AsyncBaseTransport]
# The proxy of each pattern of addresses, by the keys of httpx, or None for no proxy.
Proxies = Mapping[str, "str | None"]

_REQUEST = "kaizen.request"  # the member of the extensions that carries the HandleRequest


class HandleError(Exception):
    """Why a call of a handle failed.

    Its text can quote the API, so it stays inside the package. `public` makes what the
    caller gets.
    """

    def __init__(
        self,
        message: str,
        code: str | None = None,
        *,
        local: bool = False,
        mint: bool = False,
        status: int | None = None,
        request_id: str | None = None,
        retry_after: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code  # one of the SDK's own
        self.local = local  # the text is the SDK's own too
        self.mint = mint
        self.status = status  # the observed HTTP status, whatever its number
        self.request_id = request_id
        self.retry_after = retry_after
        self.body = body  # of a status from 400 on, when it was read whole

    @property
    def transient(self) -> bool:
        """Whether a failed mint says nothing about the key, the policy or the request."""
        if self.status is None:
            return self.code in ("NETWORK", "TIMEOUT")
        return self.status == 429 or 500 <= self.status <= 599

    @property
    def body_code(self) -> Any:
        return self.body.get("code") if isinstance(self.body, dict) else None

    def public(self, secrets: Secrets) -> KaizenError:
        """A new error for one caller, because the callers that waited for one mint share
        its failure. A refusal of the mint route keeps nothing of the body but its code:
        the text can name what belongs to another tenant, which no search for credentials
        finds."""
        if self.local:
            return KaizenError(str(self), code=self.code)
        message = safe_text(str(self), MAX_MESSAGE, secrets, "Request failed")
        request_id = safe_request_id(self.request_id, secrets)
        data = None
        if self.status is not None and self.status >= 400:
            if self.mint:
                message = f"Minting a tenant token failed with HTTP status {self.status}."
                code = safe_code(self.body_code, secrets)
                data = None if code is None else {"code": code}
            else:
                data = safe_data(self.body, secrets)
        if self.status == 401:
            return KaizenAuthError(message, request_id, data)
        if self.status == 429:
            retry_after = safe_retry_after(self.retry_after)
            return KaizenRateLimitError(message, retry_after, request_id, data)
        shown = self.status is not None and 100 <= self.status <= 599
        return KaizenError(message, self.status if shown else None, self.code, request_id, data)


def local(message: str, code: str) -> HandleError:
    """A failure with a fixed text of the SDK, which holds nothing that the API sent."""
    return HandleError(message, code, local=True)


def mismatch(reply: str, term: str) -> HandleError:
    return local(f"The {reply} reply does not match this request: {term}", "INVALID_RESPONSE")


def unknown_reply() -> HandleError:
    return local(
        "The API sent a reply that this version of the SDK does not know", "INVALID_RESPONSE"
    )


def _timeout() -> HandleError:
    return HandleError("The request to the API timed out", "TIMEOUT")


def _unsent(error: Exception) -> HandleError:
    """What a request that brought no whole reply failed with. Most errors of httpx can
    quote what the server sent or the header with the token, so only their class shows."""
    if isinstance(error, HandleError):
        return error
    if isinstance(error, (asyncio.TimeoutError, httpx.TimeoutException)):
        return _timeout()
    if isinstance(error, (httpx.InvalidURL, httpx.UnsupportedProtocol, UnicodeError)):
        return local(
            "No request can be made from the base URL and the API key of the client",
            "INVALID_REQUEST",
        )
    detail = f": {error}" if isinstance(error, httpx.ConnectError) else ""
    return HandleError(
        f"The request to the API failed ({type(error).__name__}){detail}",
        "NETWORK" if isinstance(error, (httpx.RequestError, OSError)) else None,
    )


@dataclass(frozen=True, repr=False)
class HandleRequest:
    """One request of a call, with the settings of the call."""

    op: Operation
    bearer: str
    path: str
    payload: dict[str, Any]
    mint: bool = False
    token: TenantToken | None = None  # the one of the bearer, and None for a mint
    # Hears of a 401 before its body is read, because the body can fail to arrive, and
    # what it holds can end the call.
    refused: Callable[[], None] | None = None


@dataclass(repr=False)
class Reply:
    """What was observed of a response."""

    status: int = 0
    headers: httpx.Headers = field(default_factory=httpx.Headers)
    body: bytes | None = None  # None when it was not read whole


async def send(http: httpx.AsyncClient, request: HandleRequest, timeout: float | None) -> Reply:
    """Sends one request and returns its reply, which has the status 200 or one from 400
    on. Every other reply, and a request that brought none, is a HandleError.

    The status of a mint decides alone from 400 on, so such a reply comes back also
    without its body.
    """
    loop = asyncio.get_running_loop()
    limit = math.inf if timeout is None else loop.time() + timeout
    reply, failure = Reply(), None
    try:
        await asyncio.wait_for(_post(http, request, reply, limit), timeout)
    except Exception as error:
        failure = _unsent(error)
    # A transport can ignore the end of its task. wait_for of Python 3.12 and later then
    # returns what came after the limit, and that of 3.9 does not.
    if loop.time() >= limit:
        reply.body, failure = None, _timeout()
    if failure is None or (request.mint and reply.status >= 400):
        return reply
    raise failure


async def _post(
    http: httpx.AsyncClient, request: HandleRequest, reply: Reply, limit: float
) -> None:
    headers = {
        "Content-Type": "application/json", "User-Agent": f"kaizen-python/{__version__}",
    }
    if request.bearer:
        headers["Authorization"] = f"Bearer {request.bearer}"
    async with http.stream(
        "POST", f"{request.op.base_url}{request.path}", headers=headers,
        content=json.dumps(request.payload).encode("ascii"), extensions={_REQUEST: request},
    ) as response:
        if asyncio.get_running_loop().time() >= limit:
            return
        reply.status, reply.headers = response.status_code, response.headers
        if reply.status == 401 and request.refused is not None:
            request.refused()
        if reply.status < 400 and reply.status != 200:
            # A 202, for one, says that nothing is decided yet, whatever its body claims.
            raise unknown_reply()
        reply.body = await response.aread()


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is no JSON")


def read_body(reply: Reply, mint: bool, learn: Callable[[str], None]) -> Any:
    """The JSON of a 200. Every other reply is a HandleError.

    learn hears of every credential of a body before anybody reads the body, whatever
    the status is.
    """
    body: Any = {}
    whole = True
    if reply.body:
        text = reply.body.decode("utf-8", "replace").removeprefix("\ufeff")
        try:
            body = json.loads(text, parse_constant=_refuse_constant) if text else {}
        except (ValueError, RecursionError):
            whole, body = False, {"error": text}
    _register_credentials(body, mint, learn)
    request_id = reply.headers.get("X-Request-ID")
    if reply.status >= 400:
        message = body.get("error") if isinstance(body, dict) else None
        raise HandleError(
            message if isinstance(message, str) else "Request failed", mint=mint,
            status=reply.status, request_id=request_id,
            retry_after=reply.headers.get("Retry-After"), body=body,
        )
    if not whole:
        raise HandleError(
            "Invalid JSON response", "INVALID_JSON", status=reply.status, request_id=request_id
        )
    return body


def _register_credentials(body: Any, mint: bool, learn: Callable[[str], None]) -> None:
    """Registers the clarification token that any reply can have, and the token of a mint.
    One that is too short to search for ends the call, with nothing of the reply shown. An
    empty one is an ordinary malformed reply."""
    if not isinstance(body, dict):
        return
    clarification = body.get("clarification")
    found = {
        "mint": body.get("token") if mint else None,
        "clarification": clarification.get("clarificationToken")
        if isinstance(clarification, dict) else None,
    }
    tokens = {name: token for name, token in found.items() if isinstance(token, str) and token}
    for token in tokens.values():
        learn(token)
    for name, token in tokens.items():
        if utf16_length(strip_controls(token)) < MIN_SEARCHED_SECRET:
            raise mismatch(name, "token")


# The connections.


async def _refuse_redirect(response: httpx.Response) -> None:
    """httpx runs this before it reads the Location header."""
    if 300 <= response.status_code <= 399:
        raise unknown_reply()


def _mountable(proxies: Any) -> bool:
    """Whether the client of a handle can have these proxies. It is built at the first
    request, and httpx checks them only then, so this builds one now and closes it. That one
    is synchronous: it takes the same proxies, and needs no event loop to be closed."""
    if not isinstance(proxies, Mapping) or not all(
        # Of the keys without "://", httpx refuses some, and others match no address, so
        # that a request would go around the proxy.
        isinstance(key, str) and "://" in key and (proxy is None or isinstance(proxy, str))
        for key, proxy in proxies.items()
    ):
        return False
    with ExitStack() as probes:
        mounts: dict[str, httpx.BaseTransport | None] = {}
        for key, proxy in proxies.items():
            mounts[key] = None
            if proxy is not None:
                mounts[key] = probe = httpx.HTTPTransport(proxy=httpx.Proxy(proxy))
                probes.callback(probe.close)
        probes.callback(httpx.Client(transport=httpx.BaseTransport(), mounts=mounts).close)
    return True


def environment_proxies() -> Proxies:
    """What httpx.Client reads for the public methods. It looks for no proxy when it gets a
    transport, and its rules for NO_PROXY differ from version to version, so this asks httpx.
    The function is not public there, and nothing public returns the same. Without its answer
    a handle could go around a proxy that it has to use, so then there is no handle."""
    found: Proxies = {}
    usable = False
    try:
        from httpx import _utils

        found = _utils.get_environment_proxies()
        usable = _mountable(found)
    except Exception:  # refused below, where no exception is being handled
        pass
    if not usable:
        raise KaizenError(
            "The tenant handles cannot read the proxies of the environment from httpx"
            f" {httpx.__version__}. They can with httpx 0.25 to 0.29, if HTTP_PROXY, HTTPS_PROXY,"
            " ALL_PROXY and NO_PROXY are valid.",
            code="INVALID_REQUEST",
        ) from None
    return found


def connections(proxy: str | None) -> httpx.AsyncBaseTransport:
    """A pool without a limit of open connections, so that no request waits in it."""
    return httpx.AsyncHTTPTransport(
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
        proxy=None if proxy is None else httpx.Proxy(proxy),
    )


class _Admission(httpx.AsyncBaseTransport):
    """The only way of a handle's request to the network, through one proxy or none. httpx
    calls it once for each request, when the request is built. It compares the generations
    under the lock that a reset takes, so a reset is wholly before an admission or wholly
    after it. An admitted request is in flight: a reset can still cancel it, but nobody can
    say how much of it has been sent."""

    def __init__(self, connect: Connect, proxy: str | None) -> None:
        self._connect = connect
        self._proxy = proxy
        self._pool: httpx.AsyncBaseTransport | None = None  # since the first request

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        admitted: HandleRequest = request.extensions[_REQUEST]
        admitted.op.check(admitted.token)
        if self._pool is None:
            self._pool = self._connect(self._proxy)
        return await self._pool.handle_async_request(request)

    async def aclose(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()


class Runtime:
    """The event loop of one client's handles, its thread and its HTTP client.

    It holds no reference to the session, so that the session can be collected while the
    thread runs. The session then closes it.
    """

    def __init__(self, connect: Connect, proxies: Proxies) -> None:
        self.loop = asyncio.new_event_loop()
        self._connect = connect
        self._proxies = proxies
        self._http: httpx.AsyncClient | None = None
        # A daemon, so that a client which nobody closed does not keep the process alive.
        self.thread = threading.Thread(target=self._serve, name="kaizen-handles", daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            self.loop.run_forever()
        finally:
            self.loop.close()

    async def send(self, request: HandleRequest, timeout: float | None) -> Reply:
        """Runs on the loop, and so does every other use of the HTTP client."""
        if self._http is None:
            self._http = httpx.AsyncClient(
                transport=_Admission(self._connect, None),
                # httpx matches an address with the keys as it does for the public methods.
                mounts={
                    key: None if proxy is None else _Admission(self._connect, proxy)
                    for key, proxy in self._proxies.items()
                },
                follow_redirects=False,
                event_hooks={"response": [_refuse_redirect]},
                timeout=None,  # send() has one limit for all of a request
                # No cookie of one tenant's reply reaches the request of another.
                cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            )
        return await send(self._http, request, timeout)

    def close(self) -> None:
        """Cancels every request, waits for their ends and stops the loop. It returns at
        once, and the caller sees to it that nothing is scheduled after it."""
        self.loop.call_soon_threadsafe(self._begin_stop)

    def _begin_stop(self) -> None:
        self._stopping = self.loop.create_task(self._stop())  # a loop keeps no task alive

    async def _stop(self) -> None:
        running = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in running:
            task.cancel()
        if running:
            await asyncio.wait(running)
        if self._http is not None:
            await self._http.aclose()
        self.loop.stop()
