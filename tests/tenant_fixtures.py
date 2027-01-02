"""What the tests of the tenant handles share: the contract file, an API on a real
listener, pools that count, and a transport that stops requests."""

import asyncio
import json
import queue
import re
import socket
import threading
import time
import traceback
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, is_dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from kaizen import KaizenClient, KaizenError
from kaizen._tenant_http import connections

CONTRACT = json.loads((Path(__file__).parent / "tenant_handle_contract.json").read_text("utf-8"))
VALUES = CONTRACT["values"]
KEY, SOURCE, TENANT, QUESTION, SQL = (
    VALUES[name] for name in ("key", "source", "tenant", "question", "sql")
)
METHODS = ("ask", "guard")
KINDS = ("sync", "async")
SHAPES = re.compile(r"""kz[tc]_v1\.[\w-]|kz_[A-Za-z0-9]+_[\w-]{8}|Bearer [^\s"'\\]""")
PATIENCE = 20  # seconds that a test waits for what must happen


def changed(good, members=None, remove=()):
    return {name: value for name, value in {**good, **(members or {})}.items()
            if name not in remove}


# The API.


class Loop:
    """An event loop in a thread, for the API and for the callers of async handles. Its
    first work starts it."""

    def __init__(self, name):
        self.name, self._loop, self.thread = name, None, None
        self._lock = threading.Lock()

    @property
    def loop(self):
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self.thread = threading.Thread(
                    target=self._loop.run_forever, name=self.name, daemon=True
                )
                self.thread.start()
            return self._loop

    def run(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def stop(self):
        if self._loop is None:
            return

        async def end():
            others = asyncio.all_tasks() - {asyncio.current_task()}
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)
            await asyncio.get_running_loop().shutdown_default_executor()

        self.run(end()).result(PATIENCE)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self.thread.join(PATIENCE)
        self._loop.close()
        self._loop = None


SERVER, CALLERS = Loop("fake-api"), Loop("callers")
_clients = []  # of the test that runs


@pytest.fixture(autouse=True)
def closes_its_clients():
    yield
    while _clients:
        _clients.pop().close()


@pytest.fixture(scope="module", autouse=True)
def leaves_no_thread():
    """The client of the SDK ends its own, and every call ends with its client."""
    before = set(threading.enumerate())
    yield
    SERVER.stop()
    CALLERS.stop()
    eventually("the end of every thread", lambda: set(threading.enumerate()) <= before)


class Gate:
    """Lets one request pass for each release, from any thread."""

    def __init__(self):
        self._passes, self._waiting = 0, []  # only the loop of the API uses them

    def release(self, count=1):
        SERVER.loop.call_soon_threadsafe(self._add, count)

    def _add(self, count):
        self._passes += count
        woken, self._waiting = self._waiting, []
        for future in woken:
            if not future.done():
                future.set_result(None)

    async def passed(self):
        while not self._passes:
            self._waiting.append(asyncio.get_running_loop().create_future())
            await self._waiting[-1]
        self._passes -= 1


NEVER = Gate()  # nobody releases it


@dataclass
class Sent:
    """One request that the API received."""

    route: str  # mint, ask, guard, or the path of another route
    bearer: str
    body: Any


@dataclass
class Answer:
    """What the API does with a request. Without a status and a body it sends the good
    reply of the route."""

    status: int = 0
    headers: dict = field(default_factory=dict)
    body: Any = None  # a str as it is, anything else as JSON
    cut: str = "whole"  # interrupted or stalled: after half of the body
    after: Any = None  # a Gate that comes before the reply
    trickle: Any = None  # (first, rest): first at once, then a byte of rest every 200 ms


def route_of(path):
    path = urlsplit(path).path  # a proxy gets a whole address
    if path.endswith("/tenant-tokens"):
        return "mint"
    return {"/v1/akuma/queries/verify": "guard", "/v1/akuma/queries/interactive": "ask"}.get(
        path, path
    )


def good_mint(token):
    return changed(CONTRACT["replies"]["mint"], {"token": token})


def good_reply(sent, count):
    if sent.route == "mint":
        return good_mint(f"kzt_v1.token-{count}")
    dialect = sent.body["dialect"]
    if sent.route == "guard":
        return changed(CONTRACT["replies"]["guard"][dialect], {"result": {"sql": sent.body["sql"]}})
    return CONTRACT["replies"]["ask"][dialect]


class FakeApi:
    """The API of one test. Each has a listener of its own on the loopback interface, which
    is real, so the SDK sends through its own HTTP client and connection pool."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda sent, count: Answer())
        self.sent, self.connected, self.gone = [], 0, 0
        self._server = SERVER.run(
            asyncio.start_server(self._serve, "127.0.0.1", 0, backlog=1024)
        ).result(PATIENCE)
        self.port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def close(self):
        SERVER.loop.call_soon_threadsafe(self._server.close)

    def of(self, route):
        return [sent for sent in list(self.sent) if sent.route == route]

    def bearers(self, route):
        return [sent.bearer for sent in self.of(route)]

    async def _serve(self, reader, writer):
        self.connected += 1
        with suppress(asyncio.IncompleteReadError, ConnectionError):
            while await self._exchange(reader, writer):
                pass
        with suppress(ConnectionError):
            writer.close()

    async def _exchange(self, reader, writer):
        """Answers one request, and says whether the connection stays open."""
        lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
        headers = {name.lower(): value.strip()
                   for name, _, value in (line.partition(":") for line in lines[1:] if line)}
        body = await reader.readexactly(int(headers.get("content-length", 0)))
        bearer = headers.get("authorization", "").removeprefix("Bearer ")
        sent = Sent(route_of(lines[0].split(" ")[1]), bearer, json.loads(body) if body else None)
        self.sent.append(sent)
        count = len(self.of(sent.route))
        answer = self.answer(sent, count)
        if answer.after is not None and not await self._while_open(reader, answer.after.passed()):
            return False
        if answer.trickle is not None:
            await self._while_open(reader, self._trickle(writer, *answer.trickle))
            return False
        value = answer.body
        if value is None and not answer.status:
            value = good_reply(sent, count)
        text = (value if isinstance(value, str) else json.dumps(value)).encode()
        if value is None:
            text = b""
        whole = answer.cut == "whole"
        members = {"Content-Type": "application/json", **answer.headers,
                   "Content-Length": len(text) + (not whole)}
        block = [f"HTTP/1.1 {answer.status or 200} X",
                 *(f"{name}: {value}" for name, value in members.items())]
        if answer.status == 204:
            del block[-1]
        writer.write("\r\n".join([*block, "", ""]).encode("latin-1"))
        writer.write(text if whole else text[:len(text) // 2])
        await writer.drain()
        if answer.cut == "stalled":
            await self._while_open(reader, asyncio.Event().wait())
        return whole

    async def _while_open(self, reader, work):
        """Whether the work ended before the client closed the connection."""
        work, closed = asyncio.ensure_future(work), asyncio.ensure_future(reader.read(1))
        try:
            await asyncio.wait([work, closed], return_when=asyncio.FIRST_COMPLETED)
            if closed.done() and not work.done():
                self.gone += 1
            return not closed.done()
        finally:
            for task in (work, closed):
                task.cancel()
                with suppress(asyncio.CancelledError, ConnectionError):
                    await task

    async def _trickle(self, writer, first, rest):
        writer.write(first.encode())
        for at in range(10_000):
            await asyncio.sleep(0.2)
            writer.write(rest[at % len(rest)].encode())


# The database.

# The runner limits the cleanup of a synchronous MySQL connection through its socket.
_WIRE = socket.socketpair()


class Pool:
    """Counts the connections that were taken and given back, and keeps the statements."""

    def __init__(self, dialect="postgres", on_connect=None, on_statement=None):
        self.mysql = dialect != "postgres"
        self.on_connect = on_connect or (lambda: None)  # can wait, or raise as a pool does
        self.on_statement = on_statement or (lambda statement: None)
        self.taken = []  # the statements of each connection
        self.released = 0
        self.leaves = []  # the error that each block was left with, or None

    def _connection(self, wrap):
        statements = []
        self.taken.append(statements)
        cursor = SimpleNamespace(description=None, rows=[])

        def run(statement, params=None, **options):
            statements.append(statement)
            self.on_statement(statement)
            rows = {
                "SELECT VERSION()": [{"version": "8.0.46"}],
            }.get(statement, [{"id": 1}] if " LIMIT " in statement else [])
            if "@@session.sql_mode" in statement:
                rows = [{"mode": "", "client": "utf8mb4", "connection": "utf8mb4", "limit": "0"}]
            cursor.description = [(name,) for name in rows[0]] if rows else None
            cursor.rows = [tuple(row.values()) for row in rows]

        cursor.execute, cursor.close = wrap(run), wrap(lambda: None)
        cursor.fetchall = wrap(lambda: cursor.rows)
        cursor.fetchmany = wrap(lambda count: cursor.rows[:count])
        return SimpleNamespace(
            autocommit=False, cursor=lambda: cursor, commit=wrap(lambda: run("commit")),
            rollback=wrap(lambda: run("rollback")), close=wrap(lambda: run("close")),
            _sock=_WIRE[0] if self.mysql else None,
        )

    @contextmanager
    def connection(self):
        self.on_connect()
        left = None
        try:
            yield self._connection(lambda fn: fn)
        except BaseException as error:
            left = error
            raise
        finally:
            self.released += 1
            self.leaves.append(left)

    @asynccontextmanager
    async def acquire(self):
        def wrap(fn):
            async def call(*args, **options):
                return await asyncio.to_thread(fn, *args, **options)
            return call

        await asyncio.to_thread(self.on_connect)
        left = None
        try:
            yield self._connection(wrap)
        except BaseException as error:
            left = error
            raise
        finally:
            self.released += 1
            self.leaves.append(left)


# The client and its calls.


def client_for(api, pool=None, dialect="postgres", **options):
    pool = pool or Pool(dialect)
    client = KaizenClient(**{
        "api_key": KEY, "base_url": api.url, "source_id": SOURCE, "dialect": dialect,
        "db": pool.connection, "async_db": pool.acquire, "timeout": 30.0, **options,
    })
    _clients.append(client)
    return client


def forget(client):
    """Nobody closes this client."""
    _clients.remove(client)


def handle_of(client, kind, tenant_id=TENANT):
    return client.tenant(tenant_id) if kind == "sync" else client.async_tenant(tenant_id)


def started(call):
    """The outcome of a call that began now: its result or its error. A function runs in a
    thread of its own, and a coroutine on the loop of the async callers."""
    outcome = Future()

    def finish(run):
        try:
            outcome.set_result(run())
        except BaseException as error:
            outcome.set_result(error)

    def begin():
        got = call()
        if asyncio.iscoroutine(got):
            future = CALLERS.run(got)
            return future.result()
        return got

    threading.Thread(target=finish, args=(begin,), daemon=True).start()
    return outcome


def call(handle, method, text=None, **options):
    return started(lambda: getattr(handle, method)(
        text or (QUESTION if method == "ask" else SQL), **options
    ))


def ask(client, kind="sync", tenant_id=TENANT, **options):
    """One question, to its end."""
    return call(handle_of(client, kind, tenant_id), "ask", **options).result(PATIENCE)


def eventually(what, holds):
    limit = time.monotonic() + PATIENCE
    while not holds():
        assert time.monotonic() < limit, f"waited in vain for {what}"
        time.sleep(0.002)


def session_of(client):
    return client._http.session


def waiting(client):
    """How many callers wait for an open mint."""
    session = session_of(client)
    with session.lock:
        return sum(len(flight.done._done_callbacks) for flight in session._pending.values())


def unresolved(client):
    session = session_of(client)
    with session.lock:
        return session._unresolved


class Clock:
    """The clock of the token cache. It stands still."""

    def __init__(self, client):
        self.at = 1000.0
        session_of(client).now = lambda: self.at

    def set(self, seconds):
        self.at = 1000.0 + seconds


class StoppedTransport(httpx.AsyncBaseTransport):
    """Stops the requests of some routes behind the admission, before anything is sent."""

    def __init__(self, *routes, ignores_cancel=False, reply=None):
        self.routes, self.ignores_cancel, self.reply = routes, ignores_cancel, reply
        self.arrived, self.cancelled = queue.Queue(), queue.Queue()
        self.called = []  # every request that passed the admission
        self.inner, self._loop, self._passes = None, None, None

    def __call__(self, proxy):  # in place of connections()
        self.inner = connections(proxy)
        self._loop, self._passes = asyncio.get_running_loop(), asyncio.Semaphore(0)
        return self

    def release(self, count=1):
        for _ in range(count):
            self._loop.call_soon_threadsafe(self._passes.release)

    async def handle_async_request(self, request):
        self.called.append(route_of(request.url.path))
        if self.called[-1] in self.routes:
            self.arrived.put(request)
            while True:
                try:
                    await self._passes.acquire()
                    break
                except asyncio.CancelledError:
                    self.cancelled.put(request)
                    if not self.ignores_cancel:
                        raise
            if self.reply is not None:
                return self.reply(request)
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


def stopped(client, *routes, **options):
    session_of(client).connect = transport = StoppedTransport(*routes, **options)
    return transport


# What a caller can see.


def texts_of(value, seen=None):
    """Every text that repr, str and vars show of a value and of its members."""
    seen = set() if seen is None else seen
    if id(value) in seen:
        return
    seen.add(id(value))
    yield repr(value)
    yield str(value)
    if isinstance(value, BaseException):
        yield "".join(traceback.format_exception(type(value), value, value.__traceback__))
        for linked in (value.__cause__, value.__context__, *value.args):
            yield from texts_of(linked, seen)
    members = value if isinstance(value, dict) else getattr(value, "__dict__", {})
    if isinstance(members, dict):
        for name, member in members.items():
            yield str(name)
            if not (name == "rows" and is_dataclass(value)):  # the caller's own
                yield from texts_of(member, seen)
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from texts_of(item, seen)


def expect_clean(value, secrets=()):
    for text in texts_of(value):
        for secret in (KEY, *secrets):
            assert secret not in text
        assert not SHAPES.search(text), text
    if isinstance(value, KaizenError):
        assert value.__cause__ is None
