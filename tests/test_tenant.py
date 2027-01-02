"""The tenant handles: what tenant_handle_contract.json has no form for. The limits, the
fork and the end of a client are in test_tenant_limits.py."""

import asyncio
import dataclasses
import gc
import socket
import sys
import threading
import warnings
from contextlib import contextmanager, suppress
from pathlib import Path

import httpx
import pytest
from tenant_fixtures import (
    CALLERS,
    CONTRACT,
    KEY,
    KINDS,
    METHODS,
    NEVER,
    PATIENCE,
    QUESTION,
    SOURCE,
    SQL,
    TENANT,
    Answer,
    Clock,
    FakeApi,
    Gate,
    Loop,
    Pool,
    ask,
    call,
    client_for,
    closes_its_clients,  # noqa: F401
    eventually,
    expect_clean,
    good_mint,
    handle_of,
    leaves_no_thread,  # noqa: F401
    session_of,
    started,
    unresolved,
    waiting,
)

from kaizen import KaiCompleted, KaiTenant, KaizenClient, KaizenError, _tenant_session, tenant

NEW_KEY = "kz_live_" + "new" * 8
CANARY = "canaryOfTheLocation"
kinds = pytest.mark.parametrize("kind", KINDS)
methods = pytest.mark.parametrize("method", METHODS)


@pytest.fixture
def api():
    server = FakeApi()
    yield server
    server.close()


def route(name, answer):
    """Answers one route in another way, and every other one well."""
    return lambda sent, count: answer(sent, count) if sent.route == name else Answer()


def expect_code(outcome, code):
    assert isinstance(outcome, KaizenError), outcome
    assert outcome.code == code, outcome


# The configuration.


@kinds
@pytest.mark.parametrize(("options", "names"), [
    ({"source_id": None}, "source_id"),
    ({"source_id": ""}, "source_id"),
    ({"dialect": None}, "dialect"),
    ({"dialect": "sqlite"}, "dialect"),
    ({"db": None, "async_db": None}, "db"),
    ({"db": object(), "async_db": object()}, "db must be a function"),
    ({"rls_setting": "app.tenant", "dialect": "mysql"}, "rls_setting"),
    ({"rls_setting": "app.tenant", "dialect": "mariadb"}, "rls_setting"),
    *[({"timeout": value}, "timeout") for value in (0, -1.0, float("nan"), True, "30",
                                                     httpx.Timeout(5))],
])
def test_a_wrong_configuration_sends_nothing(api, kind, options, names):
    client = client_for(api, **options)
    with pytest.raises(KaizenError, match=names) as refused:
        handle_of(client, kind)
    expect_code(refused.value, "INVALID_REQUEST")
    assert api.sent == []


@kinds
def test_a_wrong_argument_sends_nothing(api, kind):
    client = client_for(api)
    for tenant_id in ("", None, 5, b"org", "a\0b", "a\ud800"):
        with pytest.raises(KaizenError, match="tenant id") as refused:
            handle_of(client, kind, tenant_id)
        expect_code(refused.value, "INVALID_REQUEST")
    for method in METHODS:
        for text in (None, 5, b"SELECT 1"):
            handle = handle_of(client, kind)
            expect_code(
                started(lambda run=getattr(handle, method), text=text: run(text)).result(PATIENCE),
                "INVALID_REQUEST",
            )
    assert api.sent == []


def test_a_client_without_a_configuration_works_as_before(api):
    api.answer = lambda sent, count: Answer(body={"status": "ok"})
    with KaizenClient(KEY, api.url, httpx.Timeout(20.0)) as client:
        assert client.health() == {"status": "ok"}
        threads = [thread.name for thread in threading.enumerate()]
        assert "kaizen-handles" not in threads


# A completed result.


@kinds
@methods
@pytest.mark.parametrize("dialect", ["postgres", "mysql", "mariadb"])
def test_a_completed_result(api, kind, method, dialect, monkeypatch):
    pool, runs = Pool(dialect), []
    rls = {"rls_setting": "app.tenant"} if dialect == "postgres" else {}
    client = client_for(api, pool, dialect, timeout_ms=700, **rls)
    name = "execute_verified_result" + ("_async" if kind == "async" else "")
    run = getattr(client.akuma, name)
    monkeypatch.setattr(client.akuma, name, lambda *args, **options: (
        runs.append(options), run(*args, **options)
    )[1])
    got = call(handle_of(client, kind), method).result(PATIENCE)
    assert isinstance(got, KaiCompleted), got
    wire = "postgres" if dialect == "postgres" else "mysql"
    reply = CONTRACT["replies"][method][wire]
    assert got.sql == SQL
    assert (got.rows, got.row_count, got.row_cap) == ([{"id": 1}], 1, 1000)
    assert (got.truncation, got.truncated) == ("none", False)
    assert got.scope_summary.text == reply["scopeSummary"]["text"]
    assert runs == [{"tenant_id": TENANT, "timeout_ms": 700,
                     "rls_setting": "app.tenant" if rls else None}]
    statements = pool.taken[0]
    assert any("READ ONLY" in text for text in statements[:statements.index(SQL)])
    assert (len(pool.taken), pool.released, pool.leaves) == (1, 1, [None])
    with pytest.raises(dataclasses.FrozenInstanceError):
        got.sql = "SELECT 2"
    assert "rows" not in repr(got)

    mint, sent = api.sent
    assert (mint.route, sent.route) == ("mint", method)
    assert mint.body == {"tenantValue": TENANT, "ttlSeconds": 300,
                         **({"allowSqlVerify": True} if method == "guard" else {})}
    assert (mint.bearer, sent.bearer) == (KEY, "kzt_v1.token-1")
    assert sent.body == (
        {"dialect": wire, "mode": "sql-only", "prompt": QUESTION} if method == "ask"
        else {"dialect": wire, "sql": SQL}
    )
    client.close()


class DriverError(Exception):
    pass


@kinds
@methods
def test_errors_of_the_pool_and_the_driver_come_back_unchanged(api, kind, method):
    error, fails = DriverError("connection limit"), {"connect": True}

    def on_connect():
        if fails["connect"]:
            raise error

    def on_statement(statement):
        if statement == SQL:
            raise error

    pool = Pool(on_connect=on_connect, on_statement=on_statement)
    handle = handle_of(client_for(api, pool), kind)
    assert call(handle, method).result(PATIENCE) is error
    assert pool.taken == []
    fails["connect"] = False
    assert call(handle, method).result(PATIENCE) is error
    assert (len(pool.taken), pool.released) == (1, 1)
    assert pool.leaves[0] is error


# The two factories.


def test_one_client_serves_both_kinds(api):
    pools = {"sync": Pool(), "async": Pool()}
    client = client_for(api, db=pools["sync"].connection, async_db=pools["async"].acquire)
    for at, kind in enumerate(KINDS):
        for method in METHODS:
            got = call(handle_of(client, kind), method).result(PATIENCE)
            assert isinstance(got, KaiCompleted)
        assert [len(pool.taken) for pool in pools.values()] == [2, 2 * at]
    assert len(api.of("mint")) == 2  # one for each capability, and shared


@kinds
def test_a_missing_factory_sends_nothing(api, kind):
    missing, given = ("db", "async_db") if kind == "sync" else ("async_db", "db")
    client = client_for(api, **{missing: None})
    method = "tenant" if kind == "sync" else "async_tenant"
    with pytest.raises(KaizenError, match=rf"{method}\(\) needs {missing}") as refused:
        handle_of(client, kind)
    expect_code(refused.value, "INVALID_REQUEST")
    assert api.sent == []
    other = KINDS[1 - KINDS.index(kind)]
    assert ask(client, other).status == "completed"


@kinds
def test_a_factory_of_the_wrong_kind_runs_nothing(api, kind):
    pool, name = Pool(), "db" if kind == "sync" else "async_db"

    async def connect():
        raise AssertionError("this ran")

    for factory in (pool.acquire if kind == "sync" else pool.connection, connect, object):
        client = client_for(api, **{name: factory})
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            got = ask(client, kind)
            gc.collect()
        expect_code(got, "INVALID_REQUEST")
        assert str(got).startswith(f"{name} must return a")
        assert [str(warning.message) for warning in seen if "awaited" in str(warning.message)] == []
    assert (pool.taken, pool.released) == ([], 0)


def test_a_manager_that_hides_the_error_of_the_run(api):
    def on_statement(statement):
        if statement == SQL:
            raise DriverError("gone")

    pool = Pool(on_statement=on_statement)

    @contextmanager
    def hiding():
        with suppress(DriverError), pool.connection() as connection:
            yield connection

    got = ask(client_for(api, db=hiding))
    expect_code(got, "INVALID_REQUEST")
    assert "hid an error" in str(got)


# The shared cache.


def test_a_hundred_callers_make_one_mint(api):
    gate = Gate()
    api.answer = route("mint", lambda sent, count: Answer(after=gate))
    client = client_for(api)
    outcomes = [call(handle_of(client, KINDS[n % 2]), "ask") for n in range(100)]
    eventually("the callers", lambda: waiting(client) == 100)
    gate.release()
    assert all(isinstance(outcome.result(PATIENCE), KaiCompleted) for outcome in outcomes)
    assert len(api.of("mint")) == 1


def test_loops_and_threads_share_one_mint_and_one_bound(api, monkeypatch):
    gate, other = Gate(), Loop("other callers")
    api.answer = route("mint", lambda sent, count: Answer(after=gate))
    client = client_for(api)

    def on_every_side(tenant_id, count):
        handle = client.async_tenant(tenant_id)
        return [
            *[call(client.tenant(tenant_id), "ask") for _ in range(2 * count)],
            *[started(lambda loop=loop: loop.run(handle.ask(QUESTION)).result(PATIENCE))
              for loop in (CALLERS, other) for _ in range(count)],
        ]

    outcomes = on_every_side("org_a", 16)
    eventually("the callers", lambda: waiting(client) == 64)
    monkeypatch.setattr(_tenant_session, "MAX_PENDING_MINTS", 1)
    for refused in on_every_side("org_b", 1):
        expect_code(refused.result(PATIENCE), "TOKEN_MINT_BUSY")
    gate.release()
    assert all(isinstance(outcome.result(PATIENCE), KaiCompleted) for outcome in outcomes)
    assert [sent.body["tenantValue"] for sent in api.of("mint")] == ["org_a"]
    other.stop()


def test_the_cache_keeps_the_most_recently_used(api):
    client = client_for(api, token_cache_size=2)
    for tenant_id, mints in (("a", 1), ("b", 2), ("a", 2), ("c", 3), ("a", 3), ("b", 4)):
        assert ask(client, tenant_id=tenant_id).status == "completed"
        assert len(api.of("mint")) == mints, tenant_id


@kinds
def test_a_token_that_is_refused_during_its_refresh_is_no_fallback(api, kind):
    refused, minted = Gate(), Gate()

    def answer(sent, count):
        if sent.route == "mint":
            return Answer(503, body={}, after=minted) if count == 2 else Answer()
        return Answer(401, body={}, after=refused) if count == 1 else Answer()

    api.answer = answer
    client = client_for(api)
    clock = Clock(client)
    first = call(handle_of(client, kind), "ask")
    eventually("the question", lambda: api.of("ask"))
    clock.set(245)
    second = call(handle_of(client, kind), "ask")  # refreshes the token that `first` has sent
    eventually("the refresh", lambda: len(api.of("mint")) == 2)
    refused.release()
    eventually("the join of the first call", lambda: waiting(client) == 2)
    minted.release()
    assert [outcome.result(PATIENCE).status for outcome in (first, second)] == [503, 503]
    assert len(api.of("ask")) == 1


def test_tenants_are_never_mixed(api, monkeypatch):
    api.answer = route(
        "mint", lambda sent, count: Answer(body=good_mint(f"kzt_v1.{sent.body['tenantValue']}"))
    )
    client, runs = client_for(api, token_cache_size=5), []
    run = client.akuma.execute_verified_result
    monkeypatch.setattr(client.akuma, "execute_verified_result", lambda reply, conn, **options: (
        runs.append(options["tenant_id"]), run(reply, conn, **options)
    )[1])
    names = [f"org_{n}" for n in range(20)] * 3
    outcomes = [call(client.tenant(name), "ask", name) for name in names]
    assert all(isinstance(outcome.result(PATIENCE), KaiCompleted) for outcome in outcomes)
    assert all(sent.bearer == f"kzt_v1.{sent.body['prompt']}" for sent in api.of("ask"))
    assert sorted(runs) == sorted(names)


class Folded(str):
    """A text of a caller that compares without regard to case."""

    def __eq__(self, other):
        return self.lower() == other.lower()

    def __hash__(self):
        return hash(self.lower())

    def __str__(self):
        return "another text"


@kinds
@methods
@pytest.mark.parametrize("together", [False, True])
def test_tenants_whose_ids_compare_equal_share_no_token(api, kind, method, together):
    gate = Gate()
    api.answer = route("mint", lambda sent, count: Answer(
        body=good_mint(f"kzt_v1.of-{sent.body['tenantValue']}"), after=gate if together else None
    ))
    client = client_for(api, source_id=Folded(SOURCE), dialect=Folded("postgres"))
    outcomes = []
    for tenant_id in (Folded("A"), Folded("a")):
        handle = handle_of(client, kind, tenant_id)
        assert type(handle.tenant_id) is str
        outcomes.append(call(handle, method))
        if not together:
            outcomes[-1].result(PATIENCE)
    if together:
        eventually("the callers", lambda: waiting(client) == 2)
        gate.release(2)
    assert all(isinstance(outcome.result(PATIENCE), KaiCompleted) for outcome in outcomes)
    assert sorted(sent.body["tenantValue"] for sent in api.of("mint")) == ["A", "a"]
    assert sorted(api.bearers(method)) == ["kzt_v1.of-A", "kzt_v1.of-a"]
    for key in session_of(client)._entries:
        assert [type(member) for member in key] == [str] * 3


@kinds
@methods
def test_the_identity_of_a_handle_is_read_only(api, kind, method, monkeypatch):
    api.answer = route("mint", lambda sent, count: Answer(
        body=good_mint(f"kzt_v1.of-{sent.body['tenantValue']}")
    ))
    client, runs = client_for(api, source_id=Folded(SOURCE), dialect=Folded("postgres")), []
    name = "execute_verified_result" + ("_async" if kind == "async" else "")
    run = getattr(client.akuma, name)
    monkeypatch.setattr(client.akuma, name, lambda *args, **options: (
        runs.append(options["tenant_id"]), run(*args, **options)
    )[1])
    first, second = (handle_of(client, kind, Folded(tenant_id)) for tenant_id in ("A", "a"))
    assert isinstance(call(first, method).result(PATIENCE), KaiCompleted)
    for name, value in (("tenant_id", Folded("A")), ("tenant_id", "A"),
                        ("source_id", Folded(SOURCE.upper())), ("dialect", Folded("mysql"))):
        with pytest.raises(AttributeError):
            setattr(second, name, value)
        with pytest.raises(AttributeError):
            delattr(second, name)
    identity = (second.tenant_id, second.source_id, second.dialect)
    assert [(type(value), str(value)) for value in identity] == [
        (str, "a"), (str, SOURCE), (str, "postgres")
    ]
    assert isinstance(call(second, method).result(PATIENCE), KaiCompleted)
    assert [sent.body["tenantValue"] for sent in api.of("mint")] == ["A", "a"]
    assert api.bearers(method) == ["kzt_v1.of-A", "kzt_v1.of-a"]
    assert [(type(tenant_id), tenant_id) for tenant_id in runs] == [(str, "A"), (str, "a")]


@kinds
@pytest.mark.parametrize("other", [
    lambda entry: {"generation": entry.generation + 1},
    lambda entry: {"key": entry.key._replace(tenant_id="org_b")},
    lambda entry: {"key": entry.key._replace(source_id="another")},
    lambda entry: {"key": entry.key._replace(capability="guard")},
], ids=["generation", "tenant", "source", "capability"])
@pytest.mark.parametrize("busy", [False, True])
def test_an_entry_of_another_generation_or_identity_is_not_used(
    api, kind, other, busy, monkeypatch
):
    pool = Pool()
    client = client_for(api, pool)
    assert ask(client, kind).status == "completed"
    session = session_of(client)
    (key, entry), = session._entries.items()
    session._entries[key] = dataclasses.replace(entry, value="kzt_v1.planted", **other(entry))
    if busy:  # where an old token that is usable stands in for a mint
        Clock(client).at = entry.refresh_at
        monkeypatch.setattr(_tenant_session, "MAX_PENDING_MINTS", 0)
        expect_code(ask(client, kind), "TOKEN_MINT_BUSY")
        assert (api.bearers("ask"), len(pool.taken)) == (["kzt_v1.token-1"], 1)
        return
    assert ask(client, kind).status == "completed"
    assert api.bearers("ask") == ["kzt_v1.token-1", "kzt_v1.token-2"]
    assert session._entries[key].value == "kzt_v1.token-2"


def test_a_cancelled_waiter_leaves_the_mint_to_the_others(api):
    gate = Gate()
    api.answer = route("mint", lambda sent, count: Answer(after=gate))
    client = client_for(api)
    handle = client.async_tenant(TENANT)

    async def leave():
        task = asyncio.ensure_future(handle.ask(QUESTION))  # the one that starts the mint
        while waiting(client) < 1:
            await asyncio.sleep(0.001)
        others.append(call(handle, "ask"))
        others.append(call(client.tenant(TENANT), "ask"))
        while waiting(client) < 3:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    others = []
    CALLERS.run(leave()).result(PATIENCE)
    gate.release()
    assert all(isinstance(other.result(PATIENCE), KaiCompleted) for other in others)
    assert (len(api.of("mint")), api.gone) == (1, 0)


def test_a_cancelled_question_closes_its_request(api):
    api.answer = route("ask", lambda sent, count: Answer(after=NEVER))
    pool = Pool()
    client = client_for(api, pool)

    async def leave():
        task = asyncio.ensure_future(client.async_tenant(TENANT).ask(QUESTION))
        while not api.of("ask"):
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    CALLERS.run(leave()).result(PATIENCE)
    eventually("the end of the connection", lambda: api.gone == 1)
    assert pool.taken == []


def test_the_loop_of_a_waiter_can_end_before_the_mint(api, caplog):
    gate = Gate()
    api.answer = route("mint", lambda sent, count: Answer(after=gate))
    client = client_for(api)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(asyncio.wait_for(client.async_tenant(TENANT).ask(QUESTION), 0.05))
    gate.release()
    eventually("the mint", lambda: unresolved(client) == 0)
    assert ask(client).status == "completed"
    assert len(api.of("mint")) == 1
    assert caplog.records == []


# K9: a reset.


@kinds
@methods
@pytest.mark.parametrize("status", [200, 400, 401, 500])
def test_a_reset_during_the_request(api, kind, method, status):
    gate, pool = Gate(), Pool()
    api.answer = route(method, lambda sent, count: Answer(
        0 if status == 200 else status, body=None if status == 200 else {}, after=gate
    ))
    client = client_for(api, pool)
    running = call(handle_of(client, kind), method)
    eventually("the request", lambda: api.of(method))
    client.set_api_key(NEW_KEY)
    gate.release()
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert [sent.route for sent in api.sent] == ["mint", method]
    assert pool.taken == []


@kinds
@pytest.mark.parametrize("setting", ["key", "url"])
def test_a_reset_during_the_mint(api, kind, setting):
    api.answer = route("mint", lambda sent, count: Answer(after=NEVER) if count == 1 else Answer())
    client = client_for(api)
    running = call(handle_of(client, kind), "ask")
    eventually("the mint", lambda: api.of("mint"))
    if setting == "key":
        client.set_api_key(NEW_KEY)
    else:
        client.set_base_url(f"{api.url}/behind")
    expect_code(running.result(PATIENCE), "CLIENT_RECONFIGURED")
    eventually("the end of the connection", lambda: api.gone == 1)
    assert api.of("ask") == []
    if setting == "key":
        assert ask(client, kind).status == "completed"
        assert api.bearers("mint") == [KEY, NEW_KEY]


@kinds
@methods
def test_a_reset_between_a_401_and_its_retry(api, kind, method, monkeypatch):
    api.answer = route(method, lambda sent, count: Answer(401, body={}))
    client = client_for(api)
    session = session_of(client)
    evict = session.evict
    monkeypatch.setattr(
        session, "evict", lambda *args: (evict(*args), client.set_api_key(NEW_KEY))
    )
    expect_code(call(handle_of(client, kind), method).result(PATIENCE), "CLIENT_RECONFIGURED")
    assert [sent.route for sent in api.sent] == ["mint", method]


@kinds
@pytest.mark.parametrize("moment", ["proof", "run"])
def test_a_reset_before_the_checkout(api, kind, moment, monkeypatch):
    pool = Pool()
    client = client_for(api, pool)
    if moment == "proof":
        monkeypatch.setattr(tenant, "require_proof", lambda *_: client.set_api_key(NEW_KEY))
    else:
        owner = KaiTenant if kind == "sync" else tenant.AsyncKaiTenant
        run = owner._run
        monkeypatch.setattr(
            owner, "_run", lambda *args: (client.set_api_key(NEW_KEY), run(*args))[1]
        )
    expect_code(ask(client, kind), "CLIENT_RECONFIGURED")
    assert pool.taken == []


@kinds
@methods
def test_a_reset_while_the_checkout_is_pending(api, kind, method):
    pool = Pool(on_connect=lambda: client.set_api_key(NEW_KEY))
    client = client_for(api, pool)
    got = call(handle_of(client, kind), method).result(PATIENCE)
    expect_code(got, "CLIENT_RECONFIGURED")
    # One checkout without a statement, and the pool sees no error.
    assert (pool.taken, pool.released, pool.leaves) == ([[]], 1, [None])
    assert (got.__cause__, got.__context__) == (None, None)


@kinds
def test_a_reset_while_the_checkout_fails(api, kind):
    def on_connect():
        client.set_api_key(NEW_KEY)
        raise DriverError("connection limit")

    client = client_for(api, Pool(on_connect=on_connect))
    got = ask(client, kind)
    expect_code(got, "CLIENT_RECONFIGURED")
    assert (got.__cause__, got.__context__) == (None, None)


@kinds
@methods
def test_a_reset_after_the_first_statement_changes_nothing(api, kind, method):
    pool = Pool(on_statement=lambda statement: client.set_api_key(NEW_KEY))
    client = client_for(api, pool)
    got = call(handle_of(client, kind), method).result(PATIENCE)
    assert isinstance(got, KaiCompleted), got
    assert got.rows == [{"id": 1}]
    assert "commit" in " ".join(pool.taken[0]).lower()


@kinds
def test_a_driver_error_after_the_first_statement_outlives_a_reset(api, kind):
    error = DriverError("gone")

    def on_statement(statement):
        client.set_api_key(NEW_KEY)
        if statement == SQL:
            raise error

    client = client_for(api, Pool(on_statement=on_statement))
    assert ask(client, kind) is error


@kinds
def test_an_answer_after_a_reset_sends_nothing(api, kind):
    body = next(s for s in CONTRACT["scenarios"]
                if s["name"].startswith("clarification: is returned"))["operation"][0]["body"]
    api.answer = route("ask", lambda sent, count: Answer(body=body))
    client = client_for(api)
    asked = ask(client, kind, clarifications="stateless")
    assert asked.status == "needs_clarification"
    before = len(api.sent)
    client.set_api_key(NEW_KEY)
    expect_code(
        started(lambda: asked.answer(asked.options[0].id)).result(PATIENCE), "CLIENT_RECONFIGURED"
    )
    assert len(api.sent) == before


def test_a_401_of_an_older_generation_evicts_nothing(api):
    gate = Gate()

    def answer(sent, count):
        if sent.route == "mint":
            return Answer(body=good_mint("kzt_v1.same"))  # so that the generation decides
        return Answer(401, body={}, after=gate) if count == 1 else Answer()

    api.answer = answer
    client = client_for(api)
    old = call(client.tenant(TENANT), "ask")
    eventually("the question", lambda: api.of("ask"))
    client.set_api_key(NEW_KEY)
    assert ask(client).status == "completed"
    gate.release()
    expect_code(old.result(PATIENCE), "CLIENT_RECONFIGURED")
    assert ask(client).status == "completed"
    assert api.bearers("mint") == [KEY, NEW_KEY]


# Redirects.

CALLS = {
    "POST": lambda client: client.akuma.query_interactive("postgres", QUESTION),
    "GET": lambda client: client.health(),
    "DELETE": lambda client: client.akuma.delete_tenant_policy(SOURCE),
}


@pytest.fixture
def target():
    server = FakeApi()
    yield server
    server.close()


def locations(target):
    return f"{target.url}/{CANARY}", f"http://[{CANARY}", f"http://{CANARY}:port/", "\x01" + CANARY


@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 307, 308, 399])
@pytest.mark.parametrize("name", CALLS)
def test_a_public_method_follows_no_redirect(api, target, status, name):
    client = client_for(api)
    for location in locations(target):
        api.answer = lambda sent, count, location=location: Answer(
            status, {"Location": location, "X-Request-ID": CANARY}, {"error": CANARY}
        )
        got = started(lambda: CALLS[name](client)).result(PATIENCE)
        expect_code(got, None)
        assert str(got) == "The API answered with a redirect, and this SDK follows none."
        assert (got.status, got.request_id, got.data) == (status, None, {})
        assert got.__context__ is None
        expect_clean(got, [CANARY])
    assert target.connected == 0


@kinds
@pytest.mark.parametrize("status", [302, 307, 308])
@pytest.mark.parametrize("at", ["mint", *METHODS])
def test_a_handle_follows_no_redirect(api, target, kind, status, at):
    pool = Pool()
    client = client_for(api, pool)
    for location in locations(target):
        api.answer = route(at, lambda sent, count, location=location: Answer(
            status, {"Location": location, "X-Request-ID": CANARY}, {"error": CANARY}
        ))
        got = call(handle_of(client, kind), "guard" if at == "guard" else "ask").result(PATIENCE)
        expect_code(got, "INVALID_RESPONSE")
        assert got.__context__ is None
        expect_clean(got, [CANARY])
    assert (target.connected, pool.taken) == (0, [])


def test_a_refused_redirect_gives_its_connection_back(api):
    api.answer = lambda sent, count: (
        Answer(302, {"Location": "/"}, {}) if count <= 120 else Answer(body={"status": "ok"})
    )
    client = client_for(api, timeout=5.0)
    for _ in range(120):  # the pool of the public methods has 100
        with pytest.raises(KaizenError):
            client.health()
    assert client.health() == {"status": "ok"}


# K7: what an error and a result show.


@kinds
def test_an_error_keeps_only_the_exception_that_its_caller_handled(api, kind):
    body = next(s for s in CONTRACT["scenarios"]
                if s["name"].startswith("clarification: is returned"))["operation"][0]["body"]
    api.answer = route("ask", lambda sent, count: Answer(body=body))
    client = client_for(api)
    asked = ask(client, kind, clarifications="stateless")
    dead = client_for(api, base_url="http://127.0.0.1:9")
    api.answer = lambda sent, count: Answer(500, body={"error": f"no {KEY}"}) \
        if sent.route != "mint" or sent.body["tenantValue"] == "refused" else Answer()

    runs = [
        lambda: handle_of(client, kind).ask(QUESTION),
        lambda: handle_of(client, kind).guard(SQL),
        lambda: handle_of(client, kind).guard(""),
        lambda: handle_of(client, kind, "refused").ask(QUESTION),
        lambda: handle_of(dead, kind).ask(QUESTION),
        lambda: asked.answer(asked.options[0].id),
        lambda: asked.answer("o999"),
    ]
    for run in runs:
        for own in (None, ValueError("the caller's own")):
            def attempt(run=run, own=own):
                if own is None:
                    return run()
                try:
                    raise own
                except ValueError:
                    return run()

            async def attempt_async(run=run, own=own):
                if own is None:
                    return await run()
                try:
                    raise own
                except ValueError:
                    return await run()

            got = started(attempt if kind == "sync" else attempt_async).result(PATIENCE)
            assert isinstance(got, KaizenError), got
            assert got.__cause__ is None
            assert got.__context__ is own
            expect_clean(got)


@kinds
def test_callers_that_shared_a_mint_share_no_error(api, kind):
    gate = Gate()
    api.answer = route("mint", lambda sent, count: Answer(403, body={}, after=gate))
    client = client_for(api)
    running = [call(handle_of(client, kind), "ask") for _ in range(5)]
    eventually("the callers", lambda: waiting(client) == 5)
    gate.release()
    errors = [outcome.result(PATIENCE) for outcome in running]
    assert [error.status for error in errors] == [403] * 5
    assert len({id(error) for error in errors}) == 5
    assert len(api.of("mint")) == 1


@kinds
def test_what_a_handle_prints(api, kind):
    client = client_for(api)
    handle = handle_of(client, kind)
    assert ask(client, kind).status == "completed"
    for value in (handle, session_of(client), session_of(client).begin(), client._handles,
                  *session_of(client)._entries.values()):
        for text in (repr(value), str(value)):
            assert KEY not in text
            assert "kzt_v1" not in text
    assert repr(handle).endswith(f"(tenant_id={TENANT!r})")


@kinds
def test_a_request_that_cannot_be_sent(api, kind):
    for options, code in (
        ({"base_url": "http://127.0.0.1:9"}, "NETWORK"),
        ({"base_url": "no address"}, "INVALID_REQUEST"),
        ({"base_url": "ftp://127.0.0.1"}, "INVALID_REQUEST"),
        ({"base_url": "http://127.0.0.1:port"}, "INVALID_REQUEST"),
        ({"api_key": f"{KEY}\u00e9"}, "INVALID_REQUEST"),
        ({"api_key": f"{KEY}\nX"}, "NETWORK"),  # the HTTP library quotes this one
    ):
        got = ask(client_for(api, **options), kind)
        expect_code(got, code)
        assert got.status is None
        expect_clean(got)
    assert str(got) == "The request to the API failed (LocalProtocolError)"
    assert api.sent == []


# The proxies of the environment.


@pytest.mark.parametrize(("excluded", "used"), [
    (None, True), ("", True), ("example.com", True), ("nvalid", True), ("api.invalid", False),
    ("INVALID", False), (".invalid", False), ("example.com, api.invalid", False), ("*", False),
])
def test_a_handle_uses_the_proxies_of_the_environment(api, monkeypatch, excluded, used):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("http_proxy", api.url.replace("http://", ""))
    if excluded is not None:
        monkeypatch.setenv("no_proxy", excluded)
    client = client_for(api, base_url="http://api.invalid", timeout=5.0)
    got = ask(client)
    assert (got.status == "completed") if used else (got.code == "NETWORK")
    assert bool(api.sent) == used


@pytest.mark.parametrize(("host", "excluded"), [
    (host, excluded) for host in ("127.0.0.1", "example.com", "api.example.com")
    for excluded in ("{host}:{port}", "{host}:1", "http://{host}:{port}", "https://{host}:{port}",
                     "http://{host}", "{host}", ".example.com", "example.com", "*.example.com")
])
def test_a_handle_goes_the_way_of_a_public_method(api, target, monkeypatch, host, excluded):
    find = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, *args, **options: find(
        "127.0.0.1" if name in (host, host.encode()) else name, *args, **options
    ))
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("http_proxy", api.url)
    monkeypatch.setenv("no_proxy", excluded.format(host=host, port=target.port))
    for server in (api, target):
        server.answer = route("/health", lambda sent, count: Answer(body={"status": "ok"}))
    client = client_for(api, base_url=f"http://{host}:{target.port}", timeout=5.0)
    assert client.health() == {"status": "ok"}
    for kind in KINDS:
        assert ask(client, kind).status == "completed"
    used, unused = (api, target) if api.sent else (target, api)
    assert [sent.route for sent in used.sent] == ["/health", "mint", "ask", "ask"]
    assert unused.connected == 0


def without_the_function(monkeypatch):
    monkeypatch.delattr(httpx._utils, "get_environment_proxies")


def without_the_module(monkeypatch):
    monkeypatch.delattr(httpx, "_utils")
    monkeypatch.setitem(sys.modules, "httpx._utils", None)


def with_another(function):
    return lambda monkeypatch: monkeypatch.setattr(
        httpx._utils, "get_environment_proxies", function
    )


@pytest.mark.parametrize("change", [
    without_the_function, without_the_module, with_another(lambda trust_env: {}),
    with_another(lambda: None), with_another(lambda: [("http://", None)]),
    with_another(lambda: {"http://": httpx.Proxy("http://proxy.invalid")}),
    with_another(lambda: {httpx.URL("http://api.invalid"): None}),
    with_another(lambda: {"https": "http://proxy.invalid"}),
    with_another(lambda: {"api.invalid:443": "http://proxy.invalid"}),
    with_another(lambda: {"https://api.invalid:port": None}),
    with_another(lambda: {"https://": "proxy.invalid"}),
], ids=["no function", "no module", "another signature", "nothing", "a list", "another proxy",
        "another key", "a key that is a scheme", "a key that matches nothing", "no address",
        "a proxy without a scheme"])
def test_an_httpx_that_does_not_tell_its_proxies_gives_no_handle(api, monkeypatch, change):
    api.answer = lambda sent, count: Answer(body={"status": "ok"})
    change(monkeypatch)
    with pytest.raises(KaizenError, match=f"httpx {httpx.__version__}") as refused:
        client_for(api)
    expect_code(refused.value, "INVALID_REQUEST")
    assert (refused.value.__cause__, refused.value.__context__) == (None, None)
    client = client_for(api, source_id=None)  # one that has no handles works as before
    assert client.health() == {"status": "ok"}
    for kind in KINDS:
        with pytest.raises(KaizenError, match="needs source_id"):
            handle_of(client, kind)


PROXY = "http://proxy.invalid"


@pytest.mark.parametrize(("found", "opened", "works"), [
    ({"https": PROXY}, 0, False),
    ({"http://": PROXY, "https://": "ftp://proxy.invalid"}, 1, False),
    ({"http://": PROXY, "https://api.invalid:port": None}, 1, False),
    ({"http://": PROXY, "https://": PROXY, "all://*.example.com": None}, 2, True),
], ids=["a key", "a proxy", "the mounts", "good ones"])
def test_what_the_proxies_are_tried_with_is_closed(api, monkeypatch, found, opened, works):
    tried, closed = [], set()

    class Transport(httpx.HTTPTransport):
        def __init__(self, **options):
            super().__init__(**options)
            tried.append(self)

        def close(self):
            super().close()
            closed.add(self)

    async def build():  # where an event loop runs already
        return client_for(api)

    monkeypatch.setattr(httpx, "HTTPTransport", Transport)
    with_another(lambda: found)(monkeypatch)
    threads = set(threading.enumerate())
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if works:
            assert session_of(asyncio.run(build())).proxies == found
        else:
            with pytest.raises(KaizenError, match="cannot read the proxies") as refused:
                asyncio.run(build())
            expect_code(refused.value, "INVALID_REQUEST")
            assert (refused.value.__cause__, refused.value.__context__) == (None, None)
        gc.collect()
    assert [str(warning.message) for warning in caught] == []
    assert set(threading.enumerate()) == threads
    assert len(tried) == opened and closed == set(tried)


@kinds
@pytest.mark.parametrize(("variables", "opened"), [
    ({"HTTPS_PROXY": "ftp://proxy.invalid"}, 0),
    ({"HTTPS_PROXY": "http://proxy.invalid:badport"}, 0),
    ({"NO_PROXY": "api.invalid:badport"}, 0),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "api.invalid:badport"}, 1),
], ids=["a scheme", "a port", "an excluded port", "an excluded port and a good proxy"])
def test_a_bad_proxy_variable_is_an_error_of_the_sdk(api, monkeypatch, kind, variables, opened):
    """With the real variables and the real httpx, whose client of the public methods refuses
    each of them with an error of its own."""
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    tried, closed = [], set()
    begin, end = httpx.HTTPTransport.__init__, httpx.HTTPTransport.close

    def counted(transport, *args, **options):
        begin(transport, *args, **options)
        tried.append(transport)

    def ended(transport):
        end(transport)
        closed.add(transport)

    def build(source_id=SOURCE):
        if kind == "sync":
            return client_for(api, source_id=source_id, async_db=None)

        async def build_async():
            return client_for(api, source_id=source_id, db=None)

        return asyncio.run(build_async())

    with monkeypatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "__init__", counted)
        patch.setattr(httpx.HTTPTransport, "close", ended)
        threads = set(threading.enumerate())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with pytest.raises(KaizenError, match="cannot read the proxies") as refused:
                build()
            gc.collect()
    expect_code(refused.value, "INVALID_REQUEST")
    assert (refused.value.__cause__, refused.value.__context__) == (None, None)
    package = str(Path(httpx.__file__).parent)
    assert not [entry for entry in refused.traceback if str(entry.path).startswith(package)]
    for value in variables.values():  # a proxy can have a password
        assert value not in str(refused.value)
    assert [str(warning.message) for warning in caught] == []
    assert set(threading.enumerate()) == threads
    assert len(tried) == opened and closed == set(tried)
    with pytest.raises((ValueError, httpx.InvalidURL)):  # without a source, as before
        build(source_id=None)


def test_no_cookie_goes_from_one_tenant_to_another(api):
    api.answer = lambda sent, count: Answer(headers={"Set-Cookie": "tenant=org_a; Path=/"})
    client = client_for(api)
    assert ask(client).status == "completed"
    assert ask(client, tenant_id="org_b").status == "completed"
    assert list(session_of(client)._runtime._http.cookies.jar) == []


def test_the_clock_is_monotonic(api, monkeypatch):
    client = client_for(api)
    assert ask(client).status == "completed"
    monkeypatch.setattr("time.time", lambda: 4_000_000_000.0)
    assert ask(client).status == "completed"
    assert len(api.of("mint")) == 1
    Clock(client).set(1_000_000)
    assert ask(client).status == "completed"
    assert len(api.of("mint")) == 2
