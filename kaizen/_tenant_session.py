"""The settings of one client, and the tenant tokens that its handles share.

Every handle of a KaizenClient, synchronous or not, shares one session, from any thread
and any event loop.

Invariants:
 1. One lock guards every member below it, and nobody does I/O or awaits under it.
 2. A token is returned only for the source, the capability, the tenant and the generation
    that it was minted for. A reset drops every token, and each look at the cache compares
    what the entry itself says.
 3. One mint at most is open per generation, capability and tenant. A flight removes its
    own pending entry and no other.
 4. A flight of an older generation stores nothing.
 5. A failed mint is never stored. An old token is used after one only when the failure is
    transient and the token is still cached and usable.
 6. _unresolved counts the mint requests that have not settled, and a flight that was
    cancelled counts until its request has settled. A reset leaves the count alone, so a
    reset is no way around MAX_PENDING_MINTS.
 7. Time is the monotonic clock. A wall clock that jumps changes nothing.
 8. Every caller that waited for a flight learns the credentials of its reply before the
    caller goes on, whether the flight failed or not.
 9. After a fork the child has no token, no open mint, a lock of its own and no event
    loop. It starts its own at its first request, and never touches its parent's.
"""

from __future__ import annotations

import asyncio
import math
import os
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Coroutine, Generator
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, Literal, NamedTuple, TypeVar

from ._tenant_http import (
    HandleError,
    HandleRequest,
    Proxies,
    Reply,
    Runtime,
    connections,
    local,
)

# A token with this much life left, or less, is never sent.
DEAD_ZONE_S = 10.0
# The server's clock drops the fraction of the second in which it mints.
ISSUE_MARGIN_S = 1.0
# A token is replaced this long before its end, or a fifth of its lifetime if that is longer.
LEAST_REFRESH_MARGIN_S = 30.0
# The most mint requests of one client that can be open at once.
MAX_PENDING_MINTS = 256
# How long close() waits for requests that do not end when they are cancelled.
_CLOSE_WAIT_S = 5.0

T = TypeVar("T")
# What a call does before it touches a database. It yields each future that it waits for,
# so that a thread and an event loop can wait in their own way.
Steps = Generator["Future[Any]", None, T]
# What a token may do. Only a guard token can submit SQL.
Capability = Literal["ask", "guard"]


def reconfigured() -> HandleError:
    return local(
        "The client was reconfigured while this call was running. Call again.",
        "CLIENT_RECONFIGURED",
    )


def _token_lifetime() -> HandleError:
    return local(
        "The tenant token has too little of its lifetime left to be sent. Try again.",
        "TOKEN_LIFETIME",
    )


@dataclass(frozen=True, repr=False, eq=False)
class Operation:
    """The settings of the moment a call began. All of its requests use them."""

    session: HandleSession
    api_key: str
    base_url: str
    generation: int

    def refusal(self, token: TenantToken | None = None) -> HandleError | None:
        """Why this operation may not go on, or None."""
        with self.session.lock:
            return self.session.refusal(self, token)

    def check(self, token: TenantToken | None = None) -> None:
        """Right before a request, this is the admission of that request, and token is the
        one that it carries."""
        refused = self.refusal(token)
        if refused is not None:
            raise refused


class TokenKey(NamedTuple):
    source_id: str
    capability: Capability
    tenant_id: str


@dataclass(frozen=True, repr=False, eq=False)
class TenantToken:
    """One token and its life on the session's clock, never longer than on the server's."""

    key: TokenKey
    generation: int
    value: str
    refresh_at: float
    expires_at: float

    def usable(self, now: float) -> bool:
        return self.expires_at - now > DEAD_ZONE_S


# Mints a token. It tells its second argument every credential that the reply held, whether
# or not the reply was accepted.
Mint = Callable[[Operation, Callable[[str], None]], Coroutine[Any, Any, str]]


class _Flight:
    """One mint request, and everybody who waits for it. The members are complete when
    `done` is."""

    def __init__(self) -> None:
        self.done: Future[None] = Future()
        self.done.set_running_or_notify_cancel()  # so that no waiter can cancel it
        self.learned: list[str] = []
        self.token: TenantToken | None = None
        self.failure: HandleError | None = None
        self._task: asyncio.Task[str] | None = None
        self._limit = math.inf

    def begin(self, loop: asyncio.AbstractEventLoop, mint: Coroutine[Any, Any, str],
              timeout: float | None, settled: Callable[[asyncio.Task[str]], None]) -> None:
        if timeout is not None:
            self._limit = loop.time() + timeout
        self._task = loop.create_task(mint)
        # A callback, because a task that is cancelled before its first step runs no line
        # of its coroutine.
        self._task.add_done_callback(settled)

    def cancel(self, loop: asyncio.AbstractEventLoop) -> None:
        # The limit has started the cancellation by itself. A second one would end wait_for
        # of Python 3.9 to 3.11 before the request has settled.
        if self._task is not None and loop.time() < self._limit:
            self._task.cancel()


class HandleSession:
    def __init__(self, base_url: str, api_key: str, timeout: float | None) -> None:
        self.timeout = timeout
        self.now: Callable[[], float] = time.monotonic  # replaced by tests, as is this:
        self.connect = connections
        self.proxies: Proxies = {}
        self.lock = threading.Lock()
        self.base_url = base_url
        self.api_key = api_key
        self._generation = 0
        self._closed = False
        self._entries: OrderedDict[TokenKey, TenantToken] = OrderedDict()  # least used first
        self._pending: dict[TokenKey, _Flight] = {}
        self._unresolved = 0
        self._runtime: Runtime | None = None
        self._finalizer: weakref.finalize[Any, HandleSession] | None = None
        _sessions.add(self)

    def __repr__(self) -> str:
        return "HandleSession()"

    def begin(self) -> Operation:
        with self.lock:
            return Operation(self, self.api_key, self.base_url, self._generation)

    def refusal(self, op: Operation, token: TenantToken | None = None) -> HandleError | None:
        """The caller holds the lock. Time passes after token() returned a token, so the
        admission of a request asks for it again."""
        if self._closed:
            return local("The client is closed", "INVALID_REQUEST")
        if op.generation != self._generation:
            return reconfigured()
        if token is not None and not token.usable(self.now()):
            return _token_lifetime()
        return None

    def reset(self, *, api_key: str | None = None, base_url: str | None = None) -> None:
        """Starts a new generation with another setting."""
        with self.lock:
            self.api_key = self.api_key if api_key is None else api_key
            self.base_url = self.base_url if base_url is None else base_url
            self._generation += 1
            flights = list(self._pending.values())
            self._entries.clear()
            self._pending.clear()
            if self._runtime is not None and not self._closed:
                loop = self._runtime.loop
                for flight in flights:
                    loop.call_soon_threadsafe(flight.cancel, loop)

    def close(self) -> None:
        """Ends every call that has not reached its database, and the event loop."""
        with self.lock:
            runtime, self._runtime = self._runtime, None
            self._closed = True
            self._entries.clear()
            self._pending.clear()
            if runtime is not None and self._finalizer is not None:
                self._finalizer()  # once, and not again when the session is collected
        if runtime is not None:
            runtime.thread.join(_CLOSE_WAIT_S)

    def _running(self) -> Runtime:
        """The caller holds the lock."""
        if self._runtime is None:
            self._runtime = Runtime(self.connect, self.proxies)
            self._finalizer = weakref.finalize(self, self._runtime.close)
            self._finalizer.atexit = False  # the thread is a daemon
        return self._runtime

    # The requests.

    def request(self, request: HandleRequest) -> Steps[Reply]:
        """Sends one request, and cancels it when the caller stops waiting."""
        with self.lock:
            refused = self.refusal(request.op)
            if refused is not None:
                raise refused
            runtime = self._running()
            future = asyncio.run_coroutine_threadsafe(
                runtime.send(request, self.timeout), runtime.loop
            )
        try:
            yield future
        finally:
            future.cancel()  # changes nothing when it is done
        if future.cancelled():  # by close()
            raise reconfigured()
        return future.result()

    async def send(self, request: HandleRequest) -> Reply:
        """Sends the request of a flight, on the loop that the flight runs on."""
        with self.lock:
            runtime = self._runtime
        if runtime is None:  # closed
            raise reconfigured()
        return await runtime.send(request, self.timeout)

    # The tokens.

    def token(
        self, op: Operation, key: TokenKey, ttl_seconds: int, size: int, mint: Mint,
        learn: Callable[[str], None],
    ) -> Steps[TenantToken]:
        """A token from the cache or from a mint. Nobody waits for room."""
        with self.lock:
            refused = self.refusal(op)
            if refused is not None:
                raise refused
            now, entry = self.now(), self._cached(key)
            if entry is not None and now < entry.refresh_at:
                return self._use(entry)
            flight = self._pending.get(key)
            if flight is None:
                if self._unresolved >= MAX_PENDING_MINTS:
                    if entry is not None and entry.usable(now):
                        return self._use(entry)
                    raise local(
                        "Too many tenant tokens are being minted. Try again shortly.",
                        "TOKEN_MINT_BUSY",
                    )
                flight = self._start(op, key, ttl_seconds, size, mint)

        yield flight.done  # the mint goes on for the others when this caller leaves
        for credential in flight.learned:
            learn(credential)

        with self.lock:
            refused = self.refusal(op)
            if refused is not None:
                raise refused
            now = self.now()
            if flight.token is not None:
                if not flight.token.usable(now):
                    raise _token_lifetime()
                return flight.token
            failure = flight.failure or reconfigured()
            if (
                entry is not None and failure.transient
                and self._cached(key) is entry and entry.usable(now)
            ):
                return self._use(entry)
        raise failure.with_traceback(None)  # the callers that waited share it

    def _cached(self, key: TokenKey) -> TenantToken | None:
        """The entry of a key. One that says it is for another key or generation is
        forgotten, and is none. The caller holds the lock."""
        entry = self._entries.get(key)
        if entry is not None and (entry.key != key or entry.generation != self._generation):
            del self._entries[key]
            return None
        return entry

    def _use(self, entry: TenantToken) -> TenantToken:
        self._entries.move_to_end(entry.key)
        return entry

    def _start(self, op: Operation, key: TokenKey, ttl_seconds: int, size: int,
               mint: Mint) -> _Flight:
        """Starts a flight. The caller holds the lock."""
        loop, flight, started_at = self._running().loop, _Flight(), self.now()

        def settled(task: asyncio.Task[str]) -> None:
            error = None if task.cancelled() else task.exception()
            with self.lock:
                self._unresolved -= 1
                if self._pending.get(key) is flight:
                    del self._pending[key]
                if task.cancelled() or self.refusal(op) is not None:
                    flight.failure = reconfigured()
                elif error is not None:
                    flight.failure = error if isinstance(error, HandleError) else HandleError(
                        f"Minting a tenant token failed ({type(error).__name__})"
                    )
                else:
                    expires_at = started_at + ttl_seconds - ISSUE_MARGIN_S
                    margin = max(LEAST_REFRESH_MARGIN_S, ttl_seconds / 5)
                    flight.token = TenantToken(
                        key, op.generation, task.result(), expires_at - margin, expires_at
                    )
                    self._entries.pop(key, None)
                    while len(self._entries) >= size:
                        self._entries.popitem(last=False)
                    self._entries[key] = flight.token
            flight.done.set_result(None)

        self._pending[key] = flight
        self._unresolved += 1
        loop.call_soon_threadsafe(
            lambda: flight.begin(loop, mint(op, flight.learned.append), self.timeout, settled)
        )
        return flight

    def evict(self, op: Operation, refused: TenantToken) -> None:
        """Forgets a token that the API refused, unless a newer one took its place."""
        with self.lock:
            entry = self._cached(refused.key)
            if (
                entry is not None and entry.value == refused.value
                and op.generation == self._generation
            ):
                del self._entries[refused.key]

    # The fork.

    def _forget_parent(self) -> None:
        self.lock = threading.Lock()  # another thread of the parent could have held it
        if self._runtime is not None:
            # The child has copies of the parent's sockets, and its selector can be the same
            # object of the kernel. Collected, they would be closed and unregistered.
            _parents.append((self._runtime, self._pending))
            if self._finalizer is not None:
                self._finalizer.detach()
        self._entries, self._pending, self._unresolved = OrderedDict(), {}, 0
        self._runtime, self._finalizer = None, None


_sessions: weakref.WeakSet[HandleSession] = weakref.WeakSet()
_parents: list[Any] = []


def _after_fork_in_child() -> None:
    for session in list(_sessions):
        session._forget_parent()


if hasattr(os, "register_at_fork"):  # not on Windows
    os.register_at_fork(after_in_child=_after_fork_in_child)


# The two ways to wait.


def drive(steps: Steps[T]) -> T:
    """Runs the steps of a call in this thread."""
    try:
        future = next(steps)
        while True:
            # Only the end of the future counts here. The steps read its result.
            _wait(future)
            future = next(steps)
    except StopIteration as end:
        value: T = end.value
        return value
    finally:
        steps.close()


def _wait(future: Future[Any]) -> None:
    done = threading.Event()
    future.add_done_callback(lambda _: done.set())
    done.wait()


async def drive_async(steps: Steps[T]) -> T:
    """Runs the steps of a call in this task. A task that is cancelled while it waits
    cancels no future: the steps cancel what belongs to this call alone."""
    try:
        future = next(steps)
        while True:
            await _wait_async(future)
            future = next(steps)
    except StopIteration as end:
        value: T = end.value
        return value
    finally:
        steps.close()


async def _wait_async(future: Future[Any]) -> None:
    """What `await asyncio.shield(asyncio.wrap_future(future))` does, but the end of a caller's
    loop before that of the future logs no error, and a cancelled future is no
    cancellation of the caller."""
    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def wake(_: Future[Any]) -> None:
        try:
            loop.call_soon_threadsafe(done.set)
        except RuntimeError:  # the caller's loop is closed
            pass

    future.add_done_callback(wake)
    await done.wait()
