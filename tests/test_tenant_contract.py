"""Runs tenant_handle_contract.json, which the TypeScript and Go SDKs run too. The member
`about` of the file says how to read it."""

import threading
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from tenant_fixtures import (
    CONTRACT,
    KINDS,
    METHODS,
    PATIENCE,
    QUESTION,
    SQL,
    TENANT,
    Answer,
    Clock,
    FakeApi,
    Gate,
    Pool,
    call,
    changed,
    client_for,
    closes_its_clients,  # noqa: F401
    eventually,
    expect_clean,
    good_mint,
    handle_of,
    leaves_no_thread,  # noqa: F401
    started,
    waiting,
)

from kaizen import (
    KaiCompleted,
    KaizenAuthError,
    KaizenError,
    KaizenRateLimitError,
    _tenant_projection,
    _tenant_session,
    tenant,
)
from kaizen._tenant_projection import Secrets
from kaizen.services.akuma import AkumaClient


@pytest.fixture
def api():
    server = FakeApi()
    yield server
    server.close()


def completed(outcome):
    return isinstance(outcome, KaiCompleted)


def test_constants():
    assert CONTRACT["constants"] == {
        "rowCap": tenant.HANDLE_ROW_CAP, "maxOffset": tenant.HANDLE_MAX_OFFSET,
        "maxMessage": _tenant_projection.MAX_MESSAGE,
        "maxClarificationText": _tenant_projection.MAX_CLARIFICATION_TEXT,
        "minSearchedSecret": _tenant_projection.MIN_SEARCHED_SECRET,
        "maxPendingMints": _tenant_session.MAX_PENDING_MINTS,
        "deadZoneMs": _tenant_session.DEAD_ZONE_S * 1000,
        "issueMarginMs": _tenant_session.ISSUE_MARGIN_S * 1000,
        "leastRefreshMarginMs": _tenant_session.LEAST_REFRESH_MARGIN_S * 1000,
        "refreshMarginMsPerTtlSecond": 200,
    }
    assert {
        "CLIENT_RECONFIGURED": str(_tenant_session.reconfigured()),
        "TOKEN_LIFETIME": str(_tenant_session._token_lifetime()),
    }.items() <= CONTRACT["local"].items()


@pytest.mark.parametrize(("option", "bounds"), [
    (name, CONTRACT["options"][wire]) for name, wire in (
        ("timeout_ms", "timeoutMs"), ("token_ttl_seconds", "tokenTtlSeconds"),
        ("token_cache_size", "tokenCacheSize"),
    )
])
def test_options(option, bounds):
    def open_with(**options):
        client = client_for(SimpleNamespace(url="http://127.0.0.1:9"), **options)
        for kind in KINDS:
            handle_of(client, kind)
        return client

    assert getattr(open_with()._handles.config, option) == bounds["default"]
    for value in (bounds["min"], bounds["max"]):
        open_with(**{option: value})
    for value in (bounds["min"] - 1, bounds["max"] + 1, float(bounds["min"]), True, None, "60"):
        with pytest.raises(KaizenError, match=option) as refused:
            open_with(**{option: value})
        assert refused.value.code == "INVALID_REQUEST"


@pytest.mark.parametrize("lifetime", CONTRACT["lifetimes"], ids=lambda x: str(x["ttlSeconds"]))
def test_lifetimes(lifetime, api):
    api.answer = lambda sent, count: (
        Answer(503, body={}) if sent.route == "mint" and count > 1 else Answer()
    )
    client = client_for(api, token_ttl_seconds=lifetime["ttlSeconds"])
    clock, handle = Clock(client), handle_of(client, "sync")
    refresh, dead = lifetime["refreshAtMs"], lifetime["deadAtMs"]
    for at, mints in ((0, 1), (refresh - 1, 1), (refresh, 2), (dead - 1, 3)):
        clock.set(at / 1000)
        assert completed(call(handle, "ask").result(PATIENCE))
        assert len(api.of("mint")) == mints
    clock.set(dead / 1000)
    assert call(handle, "ask").result(PATIENCE).status == 503
    client.close()


def test_guard_texts_and_blank_tenants(api):
    client = client_for(api)
    api.answer = lambda sent, count: Answer() if sent.route == "mint" else Answer(400, body={})
    for case in CONTRACT["guardTexts"]:
        before = len(api.of("guard"))
        if case["sent"] is None:
            with pytest.raises(KaizenError) as refused:
                handle_of(client, "sync").guard(case["given"])
            assert refused.value.code == "INVALID_REQUEST"
        else:
            assert call(handle_of(client, "sync"), "guard", case["given"]).result(PATIENCE).status
        sent = [request.body["sql"] for request in api.of("guard")[before:]]
        assert sent == ([] if case["sent"] is None else [case["sent"]])
    api.answer = lambda sent, count: Answer(400, body={})  # as the API does
    for blank in CONTRACT["blankTenants"]:
        assert call(handle_of(client, "sync", blank), "ask").result(PATIENCE).status == 400
        assert api.of("mint")[-1].body["tenantValue"] == blank
    client.close()


# The scenarios.


@dataclass(frozen=True)
class Run:
    scenario: dict
    method: str
    cut: str
    kind: str

    @property
    def stalls(self):
        replies = self.scenario.get("mint", []) + self.scenario.get("operation", [])
        return any(
            reply.get("cut") == "stalled" or (reply.get("cut") == "each" and self.cut == "stalled")
            for reply in replies
        )

    def __str__(self):
        return f"{self.scenario['name']} ({self.method}, {self.cut}, {self.kind})"


RUNS = [
    Run(scenario, method, cut, kind)
    for scenario in CONTRACT["scenarios"]
    for method in scenario["methods"]
    for cut in scenario.get("cuts", ["whole"])
    for kind in KINDS
]


def answer_from(reply, good, cut):
    given = reply.get("cut", "whole")
    body = reply["body"] if "body" in reply else changed(good, reply.get("set"),
                                                         reply.get("remove", ()))
    return Answer(
        reply.get("status", 200), reply.get("headers", {}), reply.get("raw", body),
        cut if given == "each" else given,
    )


def expect_outcome(got, want):
    if "completed" in want:
        assert completed(got), got
        assert (got.status, got.sql, got.rows) == ("completed", want["completed"], [{"id": 1}])
        return
    if "result" in want:
        assert not isinstance(got, BaseException), got
        names = {"http_status": "httpStatus", "request_id": "requestId", "expires_at": "expiresAt"}
        members = {"status": got.status, **{
            names.get(name, name): value for name, value in vars(got).items() if name != "_send"
        }}
        if "options" in members:
            members["options"] = [vars(option) for option in members["options"]]
        wanted = {**want["result"]}
        if "options" in wanted:  # a handle returns no other member of an option
            wanted["options"] = [{"id": option["id"], "label": option["label"]}
                                 for option in wanted["options"]]
        assert {name: value for name, value in members.items() if value is not None} == wanted
        return
    error = want["error"]
    assert type(got) is {"AUTH_ERROR": KaizenAuthError, "RATE_LIMIT": KaizenRateLimitError}.get(
        error.get("code"), KaizenError
    ), got
    assert str(got) == error["message"] if "message" in error else str(got)
    members = {
        "code": got.code, "status": got.status, "requestId": got.request_id,
        "retryAfter": getattr(got, "retry_after", None), "data": got.data or None,
    }
    assert {name: value for name, value in members.items() if value is not None} == {
        name: value for name, value in error.items() if name != "message" and value != {}
    }


@pytest.mark.parametrize("run", [run for run in RUNS if not run.stalls], ids=str)
def test_scenario(run):
    play(run, 30.0)


@pytest.mark.parametrize("kind", KINDS)
def test_scenarios_with_a_reply_that_stalls(kind):
    """All at once, because each waits for its deadline. That is long enough for every other
    request of the scenario, also on a slow computer."""
    runs = [run for run in RUNS if run.stalls and run.kind == kind]
    outcomes = {str(run): started(lambda run=run: play(run, 3.0)) for run in runs}
    failed = {name: outcome.result(PATIENCE) for name, outcome in outcomes.items()}
    assert len(failed) == len(runs) > 30
    assert {name: error for name, error in failed.items() if error is not None} == {}


def play(run, timeout):
    """One scenario, with an API and a client of its own."""
    scenario, method = run.scenario, run.method
    mints, operations = scenario.get("mint", []), scenario.get("operation", [])
    good, calls = CONTRACT["replies"], scenario["calls"]
    begun, ended = [Gate() for _ in calls], [Gate() for _ in calls]
    step_now, held = [0], threading.Event()

    def answer(sent, count):
        if sent.route == "mint":
            reply = scenario.get("mintAlways") or (mints[count - 1] if count <= len(mints) else {})
            got = answer_from(reply, good_mint(f"kzt_v1.token-{count}"), run.cut)
            got.after = begun[step_now[0]]
            return got
        reply = operations[count - 1] if count <= len(operations) else {}
        body = good[method]["postgres"]
        if method == "guard":
            body = {**body, "result": {"sql": sent.body["sql"]}}
        got = answer_from(reply, body, run.cut)
        if "afterCall" in reply:
            got.after = ended[reply["afterCall"]]
            held.set()
        return got

    api, pool = FakeApi(answer), Pool()
    client = client_for(api, pool, timeout=timeout)
    clock, handle = Clock(client), handle_of(client, run.kind)
    asked, running = None, []
    for at, step in enumerate(calls):
        step_now[0], before = at, len(api.of(method))
        clock.set(step.get("atMs", 0) / 1000)
        options = {"clarifications": step["clarifications"]} if "clarifications" in step else {}
        if "answers" in step:
            outcomes = [call(asked, "answer", step["answers"])]
        else:
            outcomes = [call(handle, method, **options) for _ in range(step.get("count", 1))]
        running.append(outcomes)
        # The callers of one step share its mint, so it ends when the last one has begun.
        eventually("the callers", lambda outcomes=outcomes, before=before: len(outcomes) <= max(
            waiting(client) + sum(outcome.done() for outcome in outcomes),
            len(api.of(method)) - before, 1,
        ))
        begun[at].release(100)
        if any(reply.get("afterCall", at) > at for reply in operations):
            assert held.wait(PATIENCE)  # the reply to this call comes after a later call
            continue
        got = [outcome.result(PATIENCE) for outcome in outcomes]
        ended[at].release(100)
        if getattr(got[-1], "status", None) == "needs_clarification":
            asked = got[-1]

    for step, outcomes in zip(calls, running):
        for outcome in outcomes:
            got = outcome.result(PATIENCE)
            expect_outcome(got, step["want"])
            expect_clean(got, scenario.get("secrets", ()))
            if isinstance(got, KaizenError):
                assert got.__context__ is None
    wanted = sum(step.get("count", 1) for step in calls if "completed" in step["want"])
    assert (len(pool.taken), pool.released) == (wanted, wanted)
    if "mints" in scenario:
        assert len(api.of("mint")) == scenario["mints"]
    if "bearers" in scenario:
        assert api.bearers(method) == scenario["bearers"]
    if "sent" in scenario:
        assert [request.body for request in api.of(method)] == scenario["sent"]
    client.close()
    api.close()


# The proof. Three layers can refuse a completed reply, and each case names the one that does.


@pytest.mark.parametrize("row", CONTRACT["proof"], ids=lambda row: row["name"])
def test_proof(row, api, monkeypatch):
    method, dialect, layer = row["method"], row["dialect"], row["layer"]
    wire = "postgres" if dialect == "postgres" else "mysql"
    body = changed(CONTRACT["replies"][method][wire], row.get("set"), row.get("remove", ()))
    api.answer = lambda sent, count: Answer() if sent.route == "mint" else Answer(200, body=body)
    reached, check = [], tenant.require_proof
    monkeypatch.setattr(tenant, "require_proof", lambda *args: (reached.append(1), check(*args)))

    def generic():
        akuma = AkumaClient(SimpleNamespace(post=lambda path, data: body))
        if method == "ask":
            return akuma.query_interactive(wire, QUESTION)
        return akuma.verify_tenant_sql(SQL, wire)

    for kind in KINDS:
        reached.clear()
        pool = Pool(dialect)
        client = client_for(api, pool, dialect)
        got = call(handle_of(client, kind), method).result(PATIENCE)
        client.close()
        if layer == "accepted":
            assert completed(got), got
            assert got.sql == SQL
            assert (len(pool.taken), pool.released, len(reached)) == (1, 1, 1)
            continue
        assert isinstance(got, KaizenError)
        assert (got.code, got.status, got.data) == ("INVALID_RESPONSE", None, {})
        assert pool.taken == []
        assert len(reached) == (layer == "proof")
        if layer == "proof":
            assert str(got) == f"The completed reply does not match this request: {row['term']}"
            assert generic().status == "completed"
            continue
        verify = "completed verification does not match the request"
        assert (str(got) == verify) == (layer == "verify")
        with pytest.raises(KaizenError) as refused:
            generic()
        assert (refused.value.code, str(refused.value)) == ("INVALID_RESPONSE", str(got))


# The projection.


def registry(case):
    secrets = Secrets(case.get("key", ""))
    for token in case["known"]:
        secrets.add(token)
    return secrets


def test_projection():
    cases = CONTRACT["projection"]
    for case in cases["safeText"]:
        got = _tenant_projection.safe_text(case["in"], case["max"], registry(case), "fallback")
        assert got == ("fallback" if case["out"] is None else case["out"]), case
    for case in cases["safeExpiry"]:
        assert _tenant_projection.safe_expiry(case["in"], registry(case)) == case["out"], case
    for case in cases["safeData"]:
        assert _tenant_projection.safe_data(case["in"], registry(case)) == case["out"], case
    for name, project in (
        ("safeRequestId", _tenant_projection.safe_request_id),
        ("safeCode", _tenant_projection.safe_code),
        ("safeOptionId", _tenant_projection.safe_option_id),
    ):
        for value in cases[name]["accepted"]:
            assert project(value, registry(cases[name])) == value
        for value in cases[name]["refused"]:
            assert project(value, registry(cases[name])) is None, (name, value)


def test_every_method_runs_in_some_scenario():
    for method in METHODS:
        assert sum(method in s["methods"] for s in CONTRACT["scenarios"]) > 100
    assert TENANT in CONTRACT["values"].values()
