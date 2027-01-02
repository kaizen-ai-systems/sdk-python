"""The limits of the tenant handles: the open mints, the admission of a request, its
deadline, and what a fork and the end of a client leave. Every request crosses a real
connection, and every wait is for an event."""

import asyncio
import gc
import os
import queue
import subprocess
import sys
import threading
import weakref
from contextlib import suppress
from pathlib import Path

import httpx
import pytest
from tenant_fixtures import (
    CONTRACT,
    KEY,
    KINDS,
    METHODS,
    NEVER,
    PATIENCE,
    TENANT,
    Answer,
    Clock,
    FakeApi,
    Gate,
    Pool,
    ask,
    call,
    client_for,
    closes_its_clients,  # noqa: F401
    eventually,
    expect_clean,
    forget,
    good_mint,
    handle_of,
    leaves_no_thread,  # noqa: F401
    route_of,
    session_of,
    started,
    stopped,
    unresolved,
)

from kaizen import KaiCompleted, KaizenError, _tenant_http, _tenant_session

NEW_KEY = "kz_live_" + "new" * 8
BOUND = 256
GROUP = 64  # callers that start together, below the accept backlog of macOS and Linux (128)
DEAD_AT = next(life["deadAtMs"] / 1000 for life in CONTRACT["lifetimes"]
               if life["ttlSeconds"] == 300)
REFUSED = "Minting a tenant token failed with HTTP status 403."
kinds = pytest.mark.parametrize("kind", KINDS)


@pytest.fixture
def api():
    server = FakeApi()
    yield server
    server.close()


def route(name, answer):
    return lambda sent, count: answer(sent, count) if sent.route == name else Answer()


def expect_code(outcome, code):
    assert isinstance(outcome, KaizenError), outcome
    assert (outcome.code, outcome.__context__) == (code, None), outcome
    expect_clean(outcome)


def in_groups(begin, count, arrived):
    """Starts callers, and goes on when the requests of each group have arrived."""
    outcomes, before = [], arrived()
    while len(outcomes) < count:
        group = range(len(outcomes), min(len(outcomes) + GROUP, count))
        outcomes += [begin(n) for n in group]
        eventually("a group of requests", lambda: arrived() == before + len(outcomes))
    return outcomes


def fill(client, arrived):
    """Opens as many mints as the client can have, half of them from each kind of handle."""
    outcomes = in_groups(
        lambda n: call(handle_of(client, KINDS[n % 2], f"org_{n}"), "ask"), BOUND, arrived
    )
    assert unresolved(client) == BOUND
    return outcomes


# The bound of the open mints.


def test_every_mint_up_to_the_bound_is_dispatched(api):
    mints, public = Gate(), Gate()
    api.answer = lambda sent, count: {
        "mint": Answer(after=mints), "/health": Answer(body={"status": "ok"}, after=public),
    }.get(sent.route, Answer())
    pool = Pool()
    client = client_for(api, pool)
    # They hold every connection that the public methods can have.
    held = in_groups(lambda n: started(client.health), 100, lambda: len(api.of("/health")))
    outcomes = fill(client, lambda: len(api.of("mint")))
    for kind in KINDS:
        expect_code(ask(client, kind, "org_new"), "TOKEN_MINT_BUSY")
    assert len(api.of("mint")) == BOUND
    mints.release(BOUND)
    assert all(isinstance(outcome.result(PATIENCE), KaiCompleted) for outcome in outcomes)
    assert not any(outcome.done() for outcome in held)
    public.release(100)
    assert [outcome.result(PATIENCE) for outcome in held] == [{"status": "ok"}] * 100
    assert (len(pool.taken), pool.released, unresolved(client)) == (BOUND, BOUND, 0)
    client.close()


def test_a_usable_token_at_the_bound(api):
    gate = Gate()
    client = client_for(api)
    clock = Clock(client)
    assert ask(client).status == "completed"
    api.answer = route("mint", lambda sent, count: Answer(after=gate))
    clock.set(245)  # past the refresh, and before the dead zone
    fill(client, lambda: len(api.of("mint")))
    for kind in KINDS:
        assert ask(client, kind).status == "completed"
    assert set(api.bearers("ask")) == {"kzt_v1.token-1"}
    clock.set(289)  # in the dead zone
    for kind in KINDS:
        expect_code(ask(client, kind), "TOKEN_MINT_BUSY")
    assert len(api.of("mint")) == BOUND + 1
    client.close()


def test_a_reset_under_saturation_gives_the_room_back(api):
    api.answer = route(
        "mint", lambda sent, count: Answer(after=NEVER) if count <= BOUND else Answer()
    )
    client = client_for(api)
    outcomes = fill(client, lambda: len(api.of("mint")))
    client.set_api_key(NEW_KEY)
    for outcome in outcomes:
        expect_code(outcome.result(PATIENCE), "CLIENT_RECONFIGURED")
    eventually("the ends of the connections", lambda: api.gone == BOUND)
    eventually("the room", lambda: unresolved(client) == 0)
    assert ask(client).status == "completed"
    assert api.bearers("mint") == [KEY] * BOUND + [NEW_KEY]
    client.close()


def test_a_reset_with_a_transport_that_ignores_it(api):
    client = client_for(api)
    transport = stopped(client, "mint", ignores_cancel=True)
    outcomes = fill(client, transport.arrived.qsize)
    client.set_api_key(NEW_KEY)
    for _ in range(BOUND):
        transport.cancelled.get(timeout=PATIENCE)
    newcomers = []
    for settled in range(1, 4):
        expect_code(ask(client, tenant_id="org_new"), "TOKEN_MINT_BUSY")
        transport.release()
        eventually("one place", lambda: unresolved(client) == BOUND - 1)
        eventually("one request", lambda settled=settled: len(api.of("mint")) == settled)
        newcomers.append(call(client.tenant(f"org_new_{settled}"), "ask"))  # takes the place
        eventually("the newcomer", lambda settled=settled: transport.arrived.qsize()
                   == BOUND + settled)
        assert unresolved(client) == BOUND
    assert api.bearers("mint") == [KEY] * 3  # each on its own snapshot
    assert session_of(client)._entries == {}  # and nobody stored a reply
    left = BOUND
    while left:
        transport.release(min(GROUP, left))
        left -= min(GROUP, left)
        eventually("a group of ends", lambda left=left: unresolved(client) <= left)
    for outcome in outcomes:
        expect_code(outcome.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert all(outcome.result(PATIENCE).status == "completed" for outcome in newcomers)
    assert sorted(key.tenant_id for key in session_of(client)._entries) == [
        "org_new_1", "org_new_2", "org_new_3"
    ]
    client.close()


# The admission.


@pytest.fixture
def before_admission(monkeypatch):
    """Stops the requests of one route right before the admission, also when their task is
    cancelled, so that the admission alone decides."""
    arrived, released, admit = queue.Queue(), threading.Event(), (
        _tenant_http._Admission.handle_async_request
    )

    def stop(name):
        async def handle(self, request):
            if route_of(request.url.path) == name:
                arrived.put(request)
                while not released.is_set():
                    with suppress(asyncio.CancelledError):
                        await asyncio.sleep(0.001)
            return await admit(self, request)

        monkeypatch.setattr(_tenant_http._Admission, "handle_async_request", handle)
        return arrived, released

    return stop


@kinds
@pytest.mark.parametrize("name", ["mint", *METHODS])
def test_a_reset_before_the_admission(api, before_admission, kind, name):
    arrived, released = before_admission(name)
    pool = Pool()
    client = client_for(api, pool)
    transport = stopped(client)
    running = call(handle_of(client, kind), "guard" if name == "guard" else "ask")
    arrived.get(timeout=PATIENCE)
    connected = api.connected
    assert connected == (0 if name == "mint" else 1)
    client.set_api_key(NEW_KEY)
    released.set()
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    eventually("the settlement", lambda: unresolved(client) == 0)
    assert name not in transport.called
    assert (api.of(name), api.connected, pool.taken) == ([], connected, [])


@kinds
@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("cached", [False, True])
def test_a_token_that_dies_before_the_admission(api, before_admission, kind, method, cached):
    pool = Pool()
    client = client_for(api, pool)
    transport, clock = stopped(client), Clock(client)
    if cached:
        assert isinstance(call(handle_of(client, kind), method).result(PATIENCE), KaiCompleted)
    arrived, released = before_admission(method)
    running = call(handle_of(client, kind), method)
    arrived.get(timeout=PATIENCE)
    clock.set(DEAD_AT)  # the token was fresh when the call got it
    released.set()
    expect_code(running.result(PATIENCE), "TOKEN_LIFETIME")
    assert transport.called == ["mint", *[method] * cached]
    assert (len(api.of(method)), len(pool.taken)) == (cached, cached)


@kinds
@pytest.mark.parametrize("method", METHODS)
def test_a_reset_after_the_admission_of_a_question(api, kind, method):
    pool, other = Pool(), FakeApi()
    client = client_for(api, pool)
    transport = stopped(client, method)
    running = call(handle_of(client, kind), method)
    transport.arrived.get(timeout=PATIENCE)
    assert api.of(method) == []
    client.set_base_url(other.url)
    client.set_api_key(NEW_KEY)
    transport.release()
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert api.bearers(method) == ["kzt_v1.token-1"]
    assert (other.connected, pool.taken) == (0, [])
    other.close()


@kinds
def test_a_reset_after_the_admission_of_a_mint(api, kind):
    client = client_for(api)
    transport = stopped(client, "mint")
    running = call(handle_of(client, kind), "ask")
    transport.arrived.get(timeout=PATIENCE)
    client.set_api_key(NEW_KEY)
    transport.cancelled.get(timeout=PATIENCE)
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert (api.connected, unresolved(client)) == (0, 0)


@kinds
def test_a_mint_that_ignores_its_reset_is_not_used(api, kind):
    client = client_for(api)
    transport = stopped(client, "mint", ignores_cancel=True)
    running = call(handle_of(client, kind), "ask")
    transport.arrived.get(timeout=PATIENCE)
    client.set_api_key(NEW_KEY)
    transport.cancelled.get(timeout=PATIENCE)
    assert (running.done(), unresolved(client)) == (False, 1)
    transport.release()
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert [(sent.route, sent.bearer) for sent in api.sent] == [("mint", KEY)]
    assert session_of(client)._entries == {}
    transport.release()
    assert ask(client, kind).status == "completed"
    assert api.bearers("mint") == [KEY, NEW_KEY]


# The deadline. The client has one second for a request.

HEADERS = "Content-Type: application/json\r\nX-Request-ID: 0123456789abcdef01234567\r\n"


@pytest.mark.parametrize(("first", "name", "code", "status"), [
    pytest.param(f"HTTP/1.1 403 X\r\n{HEADERS}Content-Length: 99999\r\n\r\n", "mint",
                 None, 403, id="a 403 whose body trickles"),
    pytest.param("HTTP/1.1 403 X\r\nX-Slow: ", "mint",
                 "TIMEOUT", None, id="a 403 whose headers trickle"),
    pytest.param(f"HTTP/1.1 200 X\r\n{HEADERS}Content-Length: 99999\r\n\r\n", "mint",
                 "TIMEOUT", None, id="a 200 whose body trickles"),
    pytest.param(f"HTTP/1.1 200 X\r\n{HEADERS}Content-Length: 99999\r\n\r\n", "ask",
                 "TIMEOUT", None, id="a question whose reply trickles"),
])
def test_a_reply_that_trickles(first, name, code, status):
    """For both kinds, and with an old token in the cache and without, all at once."""
    runs = []
    for kind in KINDS:
        for cached in (False, True):
            api, pool = FakeApi(), Pool()
            client = client_for(api, pool, timeout=1.0)
            clock = Clock(client)
            if cached:
                assert ask(client, kind).status == "completed"
                clock.set(245)
            api.answer = route(name, lambda sent, count: Answer(trickle=(first, "x")))
            runs.append((api, pool, client, cached, [call(handle_of(client, kind), "ask")
                                                     for _ in range(3)]))
    for api, pool, client, cached, outcomes in runs:
        fallback = cached and name == "mint" and status is None
        for outcome in outcomes:
            got = outcome.result(PATIENCE)
            if fallback:
                assert isinstance(got, KaiCompleted), got
                continue
            expect_code(got, code)
            assert got.status == status
            assert status is None or str(got) == REFUSED
        requests = 1 if name == "mint" else 3  # the callers share a mint
        eventually("the ends", lambda api=api, requests=requests: api.gone == requests)
        assert unresolved(client) == 0
        assert len(pool.taken) == cached + (3 if fallback else 0)
        api.answer = lambda sent, count: Answer()
        assert ask(client).status == "completed"
        client.close()
        api.close()


@kinds
@pytest.mark.parametrize("reset", [False, True])
@pytest.mark.parametrize("late", [None, 200, 403])
def test_a_mint_settles_after_its_deadline(api, kind, reset, late, monkeypatch):
    """The transport hears of the cancellation and holds the request until it is released.
    Then it sends the request, or returns a reply as if nothing had been."""
    monkeypatch.setattr(_tenant_session, "MAX_PENDING_MINTS", 1)
    client = client_for(api, timeout=0.2)
    transport = stopped(client, "mint", ignores_cancel=True, reply=(
        lambda request: httpx.Response(late, json=good_mint("kzt_v1.late"))
    ) if late else None)
    running = call(handle_of(client, kind), "ask")
    transport.cancelled.get(timeout=PATIENCE)  # at the deadline
    if reset:
        client.set_api_key(NEW_KEY)  # a second cancellation must not free the place
    loop = session_of(client)._runtime.loop
    for _ in range(5):
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop).result(PATIENCE)
    assert (running.done(), unresolved(client)) == (False, 1)
    expect_code(ask(client, kind, "org_new"), "TOKEN_MINT_BUSY")
    assert transport.cancelled.empty()
    transport.release()
    got = running.result(PATIENCE)
    expect_code(got, "CLIENT_RECONFIGURED" if reset else "TIMEOUT")
    assert got.status is None
    assert (unresolved(client), dict(session_of(client)._entries)) == (0, {})
    session_of(client).timeout = 30.0
    transport.routes = ()
    assert ask(client, kind).status == "completed"
    assert "kzt_v1.late" not in api.bearers("ask")


@kinds
def test_a_question_that_swallows_its_deadline(api, kind):
    pool = Pool()
    client = client_for(api, pool, timeout=0.2)
    transport = stopped(client, "ask", ignores_cancel=True)
    running = call(handle_of(client, kind), "ask")
    transport.cancelled.get(timeout=PATIENCE)
    assert not running.done()
    transport.release()
    expect_code(running.result(PATIENCE), "TIMEOUT")
    assert pool.taken == []
    # A 401 that comes this late was not observed, and refuses no token.
    transport.reply = lambda request: httpx.Response(401, json={})
    running = call(handle_of(client, kind), "ask")
    transport.cancelled.get(timeout=PATIENCE)
    transport.release()
    expect_code(running.result(PATIENCE), "TIMEOUT")
    transport.routes = ()
    session_of(client).timeout = 30.0
    assert ask(client, kind).status == "completed"
    assert len(api.of("mint")) == 1


@kinds
def test_a_client_without_a_timeout(api, kind):
    gate = Gate()
    api.answer = route("ask", lambda sent, count: Answer(after=gate))
    client = client_for(api, timeout=None)
    running = call(handle_of(client, kind), "ask")
    eventually("the question", lambda: api.of("ask"))
    gate.release()
    assert running.result(PATIENCE).status == "completed"


# The end of a client.


@kinds
@pytest.mark.parametrize("name", ["mint", "ask"])
def test_close_ends_the_calls_that_wait(api, kind, name):
    api.answer = route(name, lambda sent, count: Answer(after=NEVER))
    client = client_for(api)
    handle = handle_of(client, kind)
    running = call(handle, "ask")
    eventually("the request", lambda: api.of(name))
    thread = session_of(client)._runtime.thread
    client.close()
    got = running.result(PATIENCE)
    expect_code(got, "INVALID_REQUEST")
    assert str(got) == "The client is closed"
    eventually("the end of the connection", lambda: api.gone == 1)
    assert not thread.is_alive()
    expect_code(call(handle, "ask").result(PATIENCE), "INVALID_REQUEST")
    client.close()  # a second time changes nothing


def test_close_before_the_first_call(api):
    client = client_for(api)
    client.close()
    expect_code(ask(client), "INVALID_REQUEST")
    assert (api.sent, session_of(client)._runtime) == ([], None)


def test_a_client_that_nobody_closes_is_collected(api):
    client = client_for(api)
    forget(client)
    handle = client.tenant(TENANT)
    seen, thread = [], None
    for _ in range(2):  # a handle keeps what it needs alive
        seen.append(handle.ask("How many?").status)
        thread = session_of(client)._runtime.thread if client else thread
        client = None
        gc.collect()
    assert (seen, thread.is_alive()) == (["completed"] * 2, True)
    session = weakref.ref(handle._handles.session)
    handle = None
    gc.collect()
    assert session() is None
    thread.join(PATIENCE)
    assert not thread.is_alive()


# The fork, and the end of a process.

SCRIPT = """
import asyncio, gc, os, sys, threading, traceback
from types import SimpleNamespace
from tenant_fixtures import Pool, call, client_for, eventually, session_of, unresolved

def child():
    assert (dict(session._entries), dict(session._pending), session._unresolved) == ({}, {}, 0)
    assert handle.ask("child").status == "completed"
    assert asyncio.run(client.async_tenant("org_a").ask("child, async")).status == "completed"
    assert client.tenant("org_open").ask("child").status == "completed"
    client.set_api_key("kz_live_keyOfTheChild0123456789")
    client.close()
    gc.collect()

client = client_for(SimpleNamespace(url=sys.argv[1]), Pool())
session, handle = session_of(client), client.tenant("org_a")
assert handle.ask("parent").status == "completed"
open_call = call(client.tenant("org_open"), "ask", "open")
eventually("the open mint", lambda: unresolved(client) == 1)

held, go = threading.Event(), threading.Event()
def hold():
    with session.lock:
        held.set()
        go.wait()
threading.Thread(target=hold).start()
held.wait()
pid = os.fork()
if pid == 0:
    code = 1
    try:
        child()
        code = 0
    except BaseException:
        traceback.print_exc()
    finally:
        os._exit(code)
go.set()
assert os.waitpid(pid, 0)[1] == 0
assert open_call.result(20).status == "completed"
assert handle.ask("parent, after the child").status == "completed"
print("done")
"""


def run_script(script, *args):
    """In a process of its own. At its end nobody closes the client."""
    package = Path(_tenant_http.__file__).parents[1]
    paths = os.pathsep.join([str(Path(__file__).parent), str(package)])
    return subprocess.run(
        [sys.executable, "-W", "ignore::DeprecationWarning", "-c", script, *args],
        env={**os.environ, "PYTHONPATH": paths, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=3 * PATIENCE, check=False,
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the platform has no fork")
def test_a_fork(api):
    gate = Gate()

    def answer(sent, count):
        if sent.route != "mint" or sent.body["tenantValue"] != "org_open":
            return Answer()
        # The mint that the parent has open at the fork ends after that of the child.
        opened = [mint for mint in api.of("mint") if mint.body["tenantValue"] == "org_open"]
        if len(opened) == 1:
            return Answer(after=gate)
        gate.release()
        return Answer()

    api.answer = answer
    got = run_script(SCRIPT, api.url)
    assert (got.returncode, got.stdout, got.stderr) == (0, "done\n", "")
    mints = [sent.body["tenantValue"] for sent in api.of("mint")]
    assert mints == ["org_a", "org_open", "org_a", "org_open"]
    # The parent went on with its token and its connections, which the child left alone.
    asked = {sent.body["prompt"]: sent.bearer for sent in api.of("ask")}
    assert asked["parent, after the child"] == asked["parent"] != asked["child"]
    assert api.connected == 2  # one of each


def test_a_process_ends_without_closing_its_client(api):
    got = run_script(
        "import sys; from types import SimpleNamespace; from tenant_fixtures import *\n"
        "client = client_for(SimpleNamespace(url=sys.argv[1]))\n"
        "print(client.tenant('org_a').ask('last').status)\n",
        api.url,
    )
    assert (got.returncode, got.stdout, got.stderr) == (0, "completed\n", "")
