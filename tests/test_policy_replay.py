"""Policy replays. The cases are written by the server and shared with the other SDKs."""

import asyncio
import copy
import json
from pathlib import Path

import httpx
import pytest

from kaizen import (
    AkumaColumn,
    AkumaColumnFacts,
    AkumaForeignKey,
    AkumaPolicyReplayBundle,
    AkumaPolicyReplayCandidate,
    AkumaPolicyReplayDraft,
    AkumaPolicyReplayPin,
    AkumaPolicyReplayRequest,
    AkumaPolicyReplayRestorePreview,
    AkumaPolicyReplayRevision,
    AkumaPolicyTestCaseInput,
    AkumaSavedPolicyTestCaseInput,
    AkumaSourceTenantPolicy,
    AkumaTable,
    AkumaTableFacts,
    AkumaTableScope,
    AkumaTenantPolicyInput,
    KaizenError,
    KaizenRateLimitError,
)
from kaizen.http import HttpClient
from kaizen.models import AkumaInteractiveQueryResponse
from kaizen.services import follow_up_from
from kaizen.services._akuma_replay import bundle_body, request_body
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

FIXTURE = json.loads(
    Path(__file__).with_name("policy_replay_contract.json").read_text(encoding="utf-8")
)
REPORTS = {entry["name"]: entry for entry in FIXTURE["reports"]}
HASH = "a" * 64
CONTRACT = {
    "version": 1,
    "tables": {
        "public": {
            "invoices": {
                "requiredFilters": ["deleted_at IS NULL"],
                "columns": {
                    "status": {"enum": {"type": "integer", "values": {"1": "open", "2": "paid"}}},
                    "amount_cents": {
                        "unit": {"unit": "minor", "scale": 2, "currencyColumn": "currency"}
                    },
                },
            }
        }
    },
    "measures": {
        "total": {
            "table": "public.invoices", "expression": "SUM(amount_cents)", "unit": "amount_cents"
        }
    },
}
POLICY = AkumaTenantPolicyInput(
    "column_scope", tenant_column="tenant_id", tenant_value_type="text"
)
OWN = AkumaPolicyTestCaseInput(
    id="own-invoices",
    sql="SELECT i.id FROM public.invoices i WHERE i.tenant_id = 'org_test' LIMIT 5",
    tenant_value="org_test",
    expect={"outcome": "verified"},
)

# Every member of a request, as a caller writes it.
EVERY_REQUEST = AkumaPolicyReplayRequest(
    target=AkumaPolicyReplayCandidate(
        AkumaTenantPolicyInput(
            "column_scope",
            tenant_column="tenant_id",
            tenant_value_type="text",
            allowed_tables=["public.invoices", "public.notes", "public.rates"],
            shared_reference_tables=["public.rates"],
            table_scopes={"public.notes": AkumaTableScope(tenant_column="owner_id")},
        ),
        reporting_contract=CONTRACT,
    ),
    cases=[
        AkumaPolicyTestCaseInput(
            id="paid-by-currency",
            title="Paid invoices by currency",
            sql="SELECT i.currency, SUM(i.amount_cents) AS total FROM public.invoices i "
            "WHERE i.tenant_id = 'org_test' AND i.deleted_at IS NULL AND i.status = 2 "
            "GROUP BY i.currency LIMIT 100",
            tenant_value="org_test",
            expect={
                "outcome": "verified",
                "tenantScope": {
                    "mode": "column_ast", "scopedTables": 1, "sharedReferenceTables": 0,
                    "rlsArmed": False, "checker": "sql_parser_pg",
                },
                "reporting": {
                    "checker": "reporting_ast_pg",
                    "rules": {
                        "requiredFilters": 1, "enumColumns": 1, "unitColumns": 1, "measures": []
                    },
                },
                "columnMetadata": [
                    {
                        "name": "total", "table": "public.invoices", "column": "amount_cents",
                        "aggregate": "sum",
                        "unit": {"unit": "minor", "scale": 2, "currencyOutput": "currency"},
                    }
                ],
                "rowBound": {
                    "cap": 1000, "sqlLimit": 100, "source": "saved", "probe": False,
                    "probeRequested": False,
                },
                "scopeSummary": {
                    "detail": "full",
                    "complete": True,
                    "tenant": {"state": "all_scoped", "rls": False},
                    "reads": [
                        {"table": "public.invoices", "role": "tenant_column", "instances": 1}
                    ],
                    "filters": [
                        {
                            "kind": "enum", "polarity": "include", "appliesTo": "all_rows",
                            "table": "public.invoices", "column": "status",
                            "values": [{"code": "2", "label": "paid"}],
                        }
                    ],
                    "grouping": [{"table": "public.invoices", "column": "currency"}],
                    "units": [
                        {"position": 2, "unit": "minor", "aggregate": "sum", "currencyPosition": 1}
                    ],
                    "limit": {
                        "rows": 100, "sqlLimit": 100, "source": "saved", "probe": False,
                        "offset": 0,
                    },
                },
            },
        ),
        AkumaPolicyTestCaseInput(
            id="every-other-member",
            sql="SELECT i.id FROM public.invoices i WHERE i.tenant_id = 'org_test' "
            "AND i.deleted_at IS NULL LIMIT 5001",
            tenant_value="org_test",
            max_rows=5000,
            row_probe=True,
            export_max_rows=10000,
            timezone="America/Chicago",
            expect={
                "outcome": "verified",
                "reporting": {
                    "timezone": "America/Chicago", "contractHash": HASH,
                    "rules": {"measures": ["total"]},
                },
                "columnMetadata": [
                    {
                        "index": 0, "measure": "total",
                        "enum": {"type": "integer", "values": {"2": "paid"}},
                        "unit": {"currencyColumn": "currency", "currency": "USD"},
                    }
                ],
                "rowBound": {"offset": 10},
                "scopeSummary": {
                    "timezone": "America/Chicago",
                    "reads": [],
                    "grouping": [{"tenantSchema": True, "bucket": "month", "calculated": True}],
                    "units": [{"position": 1, "currency": "USD"}],
                    "filters": [
                        {
                            "tenantSchema": True, "operator": "=",
                            "values": [{"type": "text", "literal": "x", "suppressed": False}],
                        },
                        {
                            "kind": "period",
                            "period": {
                                "name": "last", "count": 3, "unit": "month", "andLater": False
                            },
                        },
                        {
                            "kind": "required", "test": "is_null", "expression": "status <> 3",
                            "excludesEmpty": False,
                        },
                    ],
                },
            },
        ),
        AkumaPolicyTestCaseInput(
            id="no-tenant-filter",
            sql="SELECT i.id FROM public.invoices i LIMIT 5",
            tenant_value="org_test",
            expect={
                "outcome": "abstained", "code": "tenant_scope_unproven",
                "reason": "missing_tenant_filter",
            },
        ),
        AkumaPolicyTestCaseInput(
            id="another-tenant",
            sql="SELECT i.id FROM public.invoices i WHERE i.tenant_id = 'org_other' LIMIT 5",
            tenant_value="org_test",
            expect={"outcome": "not_verified"},
        ),
    ],
    baseline="live",
    detail="full",
)


def _tables(text=""):
    """The fixture's schema. `text` is a description of everything, which must stay here."""
    examples = [text] if text else None
    return [
        AkumaTable(
            "public.invoices",
            [
                AkumaColumn("id", "bigint", False, text, examples, AkumaColumnFacts(True, "base")),
                AkumaColumn(
                    "tenant_id", "text", facts=AkumaColumnFacts(True, "base", "C", True)
                ),
                AkumaColumn("deleted_at", "timestamptz", nullable=True),
            ],
            description=text,
            primary_key=["id"],
            unique_keys=[["tenant_id", "id"]],
            foreign_keys=[AkumaForeignKey(["tenant_id"], "public.tenants", ["id"])],
            facts=AkumaTableFacts([], False, [], True, key_gaps=[]),
        ),
        AkumaTable(
            "public.tenants",
            [AkumaColumn("id", "text")],
            facts=AkumaTableFacts(
                ["public.accounts"], True, ["public.tenants_eu"], False, key_gaps=["column_grants"]
            ),
        ),
    ]


def _bundle(**fields):
    base = {"dialect": "postgres", "tables": _tables(), "policy": POLICY, "cases": [OWN]}
    return AkumaPolicyReplayBundle(**{**base, **fields})


def _asking(entry):
    """A request that a report of the fixture answers. Only saved checks can be none."""
    return AkumaPolicyReplayRequest(
        [OWN] * entry["cases"] or "saved",
        baseline="live" if entry["baseline"] else None,
        detail=entry["report"]["detail"],
    )


class _Http:
    """Answers every request with one reply."""

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def get(self, path):
        self.calls.append(("GET", path))
        return copy.deepcopy(self.reply)

    def post(self, path, payload):
        return self.request("POST", path, payload)

    def request(self, method, path, payload):
        self.calls.append((method, path, json.loads(json.dumps(payload))))
        return copy.deepcopy(self.reply)

    def delete_no_content(self, path):
        self.calls.append(("DELETE", path))


def _without_nullable(body):
    """This SDK always states `nullable`, and false is the default."""
    for table in body["schema"]["tables"]:
        for column in table["columns"]:
            if column.get("nullable") is False:
                del column["nullable"]
    return body


def _edited(case):
    """The first report after an edit. `remove` runs first."""
    root = copy.deepcopy(FIXTURE["reports"][0]["report"])

    def parent(path):
        *keys, last = path[1:].split("/")
        node = root
        for key in keys:
            node = node[int(key)] if isinstance(node, list) else node[key]
        return node, int(last) if isinstance(node, list) else last

    for path in case.get("remove", []):
        node, key = parent(path)
        del node[key]
    for path, value in case.get("set", {}).items():
        node, key = parent(path)
        node[key] = value
    return root


def _refused(code, call, *args):
    with pytest.raises(KaizenError) as caught:
        call(*args)
    assert caught.value.code == code


def test_sends_every_member():
    http = _Http(REPORTS["regressed, in full"]["report"])
    AkumaClient(http).replay_policy("source-1", EVERY_REQUEST)
    path = "/v1/akuma/sources/source-1/policy-replay"
    assert http.calls == [("POST", path, FIXTURE["sourceRequests"][0]["body"])]

    http = _Http(REPORTS["failed, in full"]["report"])
    bundle = _bundle(
        tables=_tables("PRIVATE"), key_evidence=1, reporting_contract=CONTRACT, detail="full",
        pin=AkumaPolicyReplayPin(HASH, HASH, HASH),
    )
    AkumaClient(http).evaluate_policy_replay(bundle)
    [(method, path, body)] = http.calls
    assert (method, path) == ("POST", "/v1/akuma/policy-replay/evaluate")
    assert _without_nullable(body) == FIXTURE["bundles"][0]["body"]
    assert bundle.tables[0].description == "PRIVATE"
    assert bundle.tables[0].columns[0].examples == ["PRIVATE"]


@pytest.mark.parametrize("given, want", [
    ({}, {}),
    ({"without_reporting_contract": True}, {"reportingContract": None}),
    ({"reporting_contract": CONTRACT}, {"reportingContract": CONTRACT}),
])
def test_tells_an_omitted_contract_from_none(given, want):
    http = _Http(FIXTURE["reports"][0]["report"])
    stored = AkumaSourceTenantPolicy(
        source_id="s", policy_revision=3, created_at="t", updated_at="t", mode="column_scope",
        tenant_column="tenant_id", tenant_value_type="text", rls_session_setting=None,
        allowed_tables=[], shared_reference_tables=[], tenant_schema_prefix=None,
        shared_reference_schemas=[],
    )
    candidate = AkumaPolicyReplayCandidate(stored, **given)
    AkumaClient(http).replay_policy("s", AkumaPolicyReplayRequest([OWN] * 3, target=candidate))
    target = http.calls[0][2]["target"]
    policy = target.pop("policy")
    assert target == {"kind": "candidate", **want}
    assert policy == stored.to_input().to_dict()
    assert "policyRevision" not in policy


@pytest.mark.parametrize("target, want", [
    (AkumaPolicyReplayDraft("d1"), {"kind": "draft", "draftId": "d1"}),
    (AkumaPolicyReplayDraft("d1", 4), {"kind": "draft", "draftId": "d1", "draftVersion": 4}),
    (AkumaPolicyReplayRevision(3), {"kind": "revision", "policyRevision": 3}),
    (AkumaPolicyReplayRestorePreview(3), {"kind": "restore_preview", "policyRevision": 3}),
    (AkumaPolicyReplayRestorePreview(3, False),
     {"kind": "restore_preview", "policyRevision": 3, "clearTableScopes": False}),
    (AkumaPolicyReplayRestorePreview(3, True),
     {"kind": "restore_preview", "policyRevision": 3, "clearTableScopes": True}),
])
def test_sends_what_names_a_stored_policy_and_the_saved_checks(target, want):
    http = _Http(FIXTURE["reports"][0]["report"])
    AkumaClient(http).replay_policy("s", AkumaPolicyReplayRequest("saved", target=target))
    body = {"target": want, "cases": {"kind": "saved"}, "detail": "redacted"}
    assert http.calls == [("POST", "/v1/akuma/sources/s/policy-replay", body)]
    known = [case["body"] for case in FIXTURE["sourceRequests"] if case["valid"]]
    assert want["kind"] in {body["target"]["kind"] for body in known}


def test_takes_as_many_saved_checks_as_there_are():
    saved, empty = AkumaPolicyReplayRequest("saved"), REPORTS["empty"]["report"]
    report = AkumaClient(_Http(REPORTS["passed"]["report"])).replay_policy("s", saved)
    assert report.summary.total == len(report.cases) == 3
    assert AkumaClient(_Http(empty)).replay_policy("s", saved).summary.state == "empty"
    # None that ran is none that passed.
    passed = copy.deepcopy(empty)
    passed["summary"]["state"] = "passed"
    _refused("INVALID_RESPONSE", AkumaClient(_Http(passed)).replay_policy, "s", saved)
    # The summary counts the ones that are there.
    more = copy.deepcopy(REPORTS["passed"]["report"])
    more["summary"]["total"] = more["summary"]["passed"] = 4
    _refused("INVALID_RESPONSE", AkumaClient(_Http(more)).replay_policy, "s", saved)
    # Inline checks are counted.
    inline = AkumaPolicyReplayRequest([OWN])
    _refused("INVALID_RESPONSE", AkumaClient(_Http(empty)).replay_policy, "s", inline)


@pytest.mark.parametrize("flag", ["no", "", 1, 0, None, [], CONTRACT])
@pytest.mark.parametrize("contract", [None, CONTRACT])
def test_refuses_a_flag_that_is_no_bool(flag, contract):
    http = _Http(FIXTURE["reports"][0]["report"])
    candidate = AkumaPolicyReplayCandidate(POLICY, contract, flag)
    with pytest.raises(ValueError) as caught:
        AkumaClient(http).replay_policy("s", AkumaPolicyReplayRequest([OWN], target=candidate))
    assert isinstance(caught.value, KaizenError) and caught.value.code == "INVALID_REQUEST"
    assert http.calls == []


@pytest.mark.parametrize("name", REPORTS)
def test_reads_a_report(name):
    entry = REPORTS[name]
    http, wire = _Http(entry["report"]), entry["report"]
    report = AkumaClient(http).replay_policy("s", _asking(entry))
    assert report.raw_response == wire
    assert vars(report.engine) == {
        "origin": "server", "version": wire["engine"]["version"],
        "conformance_digest": wire["engine"]["conformanceDigest"],
    }
    assert vars(report.summary) == wire["summary"]
    assert (report.schema, report.generated_at, report.detail, report.report_truncated) == (
        wire["schema"], wire["generatedAt"], wire["detail"], wire["reportTruncated"])
    assert report.limitations == wire["limitations"]
    assert (report.input_changes and vars(report.input_changes)) == wire.get("inputChanges")

    def notes(value):
        return [
            {key: item for key, item in vars(note).items() if item is not None} for note in value
        ]

    for target, want in [(report.target, wire["target"]), (report.baseline, wire.get("baseline"))]:
        if want is None:
            assert target is None
            continue
        assert {
            "kind": target.kind, "state": target.state, "dialect": target.dialect,
            "policyRevision": target.policy_revision, "policyDigest": target.policy_digest,
            "contractHash": target.contract_hash, "contractSource": target.contract_source,
            "schemaDigest": target.schema_digest, "configDigest": target.config_digest,
        } == {key: item for key, item in want.items() if key not in ("problems", "warnings")}
        assert notes(target.problems) == want.get("problems", [])
        assert notes(target.warnings) == want.get("warnings", [])

    def outcome(value):
        return value and (value.outcome, value.code, value.reason, value.block_reason)

    def wire_outcome(value):
        return value and tuple(
            value.get(key) for key in ("outcome", "code", "reason", "blockReason")
        )

    assert len(report.cases) == len(wire["cases"])
    for case, want in zip(report.cases, wire["cases"]):
        assert (case.ordinal, case.verdict, case.classification) == (
            want["ordinal"], want["verdict"], want["classification"])
        assert outcome(case.expected) == wire_outcome(want["expected"])
        assert outcome(case.actual) == wire_outcome(want["actual"])
        assert outcome(case.baseline_actual) == wire_outcome(want.get("baselineActual"))
        assert case.baseline_unavailable is want.get("baselineUnavailable", False)
        assert case.baseline_also_verified is want.get("baselineAlsoVerified", False)
        assert [vars(mismatch) for mismatch in case.mismatches] == [
            {"expected": None, "actual": None, **mismatch} for mismatch in want["mismatches"]
        ]
        tenant = want.get("tenant", {})
        assert (case.id, case.title, case.sql, case.sql_sha256, case.asserted) == tuple(
            want.get(key) for key in ("id", "title", "sql", "sqlSha256", "asserted"))
        assert (case.tenant_value, case.tenant_schema) == (
            tenant.get("tenantValue"), tenant.get("tenantSchema"))


def test_reads_what_a_later_server_adds():
    report = _edited({"set": {
        "/summary/state": "paused", "/summary/classes/new": 1, "/cases/0/verdict": "skipped",
        "/cases/0/classification": "new", "/later": {"a": 1},
    }})
    parsed = AkumaClient(_Http(report)).replay_policy("s", _asking(FIXTURE["reports"][0]))
    assert parsed.summary.state == "paused" and parsed.raw_response["later"] == {"a": 1}


@pytest.mark.parametrize("case", FIXTURE["invalidReports"], ids=lambda case: case["name"])
def test_refuses_a_report(case):
    client = AkumaClient(_Http(_edited(case)))
    _refused("INVALID_RESPONSE", client.replay_policy, "s", _asking(FIXTURE["reports"][0]))


def test_refuses_a_report_of_another_request():
    first = FIXTURE["reports"][0]
    client = AkumaClient(_Http(first["report"]))
    for change in ({"baseline": True}, {"cases": 1}, {"report": {"detail": "full"}}):
        _refused("INVALID_RESPONSE", client.replay_policy, "s", _asking({**first, **change}))
    client = AkumaClient(_Http(REPORTS["passed with a baseline"]["report"]))
    _refused("INVALID_RESPONSE", client.evaluate_policy_replay, _bundle(cases=[OWN, OWN]))
    for reply in (None, [], "passed", {}):
        client = AkumaClient(_Http(reply))
        _refused("INVALID_RESPONSE", client.replay_policy, "s", _asking(first))


# What a member that is None becomes when another thread sets it.
SET = {
    "baseline": "live", "reporting_contract": CONTRACT, "key_evidence": 1,
    "pin": AkumaPolicyReplayPin(HASH), "draft_id": "d1", "draft_version": 4,
    "policy_revision": 3, "clear_table_scopes": True,
}


class _Restless:
    """Another thread changes the request all the time: each read finds another value."""

    def __getattribute__(self, name):
        value = super().__getattribute__(name)
        if name == "detail":
            self.detail = "full" if value == "redacted" else "redacted"
        elif name in SET:
            setattr(self, name, SET[name] if value is None else None)
        return value


def _restless(still):
    """The same request, which does not stand still."""
    return type("Restless", (_Restless, type(still)), {})(**vars(still))


@pytest.mark.parametrize("detail", ["redacted", "full"])
@pytest.mark.parametrize("baseline", [None, "live"])
@pytest.mark.parametrize(("cases", "count"), [("saved", None), ([OWN], 1)], ids=["saved", "inline"])
def test_a_report_is_judged_by_the_request_that_was_sent(cases, count, baseline, detail):
    still = AkumaPolicyReplayRequest(cases, baseline=baseline, detail=detail)
    body = request_body(_restless(still), lambda policy: {})
    text = json.dumps(body.payload)
    assert ": null" not in text  # the API refuses "baseline": null
    sent = json.loads(text)
    assert ("baseline" in sent, sent.get("baseline")) == (baseline is not None, baseline)
    assert (body.cases, body.baseline, body.detail) == (count, "baseline" in sent, sent["detail"])
    assert body == request_body(still, lambda policy: {})


@pytest.mark.parametrize("detail", ["redacted", "full"])
@pytest.mark.parametrize("names", [(), ("reporting_contract", "key_evidence", "pin")])
def test_a_report_is_judged_by_the_bundle_that_was_sent(names, detail):
    still = _bundle(detail=detail, **{name: SET[name] for name in names})
    body = bundle_body(_restless(still), lambda policy: {})
    assert ": null" not in json.dumps(body.payload)
    assert (body.cases, body.baseline, body.detail) == (1, False, body.payload["detail"])
    assert body == bundle_body(still, lambda policy: {})


@pytest.mark.parametrize("target", [
    AkumaPolicyReplayDraft("d1"), AkumaPolicyReplayDraft("d1", 4), AkumaPolicyReplayRevision(3),
    AkumaPolicyReplayRestorePreview(3), AkumaPolicyReplayRestorePreview(3, True),
])
def test_a_target_is_sent_as_it_was_checked(target):
    def body(target):
        return request_body(AkumaPolicyReplayRequest("saved", target=target), lambda policy: {})

    assert ": null" not in json.dumps(body(_restless(target)).payload)
    assert body(_restless(target)) == body(target)


class _Turncoat(str):
    """Compares as its own text until it is sent, and from then on as equal to every text."""

    sent = False

    def __eq__(self, other):
        return self.sent or str.__eq__(self, other)

    def __ne__(self, other):
        return not self == other

    __hash__ = str.__hash__


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("kind", ["saved", "inline", "bundle"])
@pytest.mark.parametrize("answered", ["redacted", "full"])
def test_a_detail_is_compared_as_the_text_that_was_sent(answered, kind, asynchronous):
    reply, sent = copy.deepcopy(REPORTS["passed"]["report"]), []
    reply["detail"], detail = answered, _Turncoat("redacted")

    def answer(request):
        sent.append(json.loads(request.content))
        detail.sent = True
        return httpx.Response(200, json=reply)

    http = HttpClient("https://api.example.test", "test-key")
    http._client = httpx.Client(transport=httpx.MockTransport(answer))
    client = AkumaClient(http)
    if kind == "bundle":
        name, args = "evaluate_policy_replay", (_bundle(cases=[OWN] * 3, detail=detail),)
    else:
        cases = "saved" if kind == "saved" else [OWN] * 3
        name, args = "replay_policy", ("s", AkumaPolicyReplayRequest(cases, detail=detail))

    def call():
        if asynchronous:
            return asyncio.run(getattr(AsyncAkumaClient(client), name)(*args))
        return getattr(client, name)(*args)

    if answered == "redacted":
        assert call().detail == "redacted"
    else:
        _refused("INVALID_RESPONSE", call)
    assert [body["detail"] for body in sent] == ["redacted"]
    assert detail == "full"  # as it says by now


def test_a_change_after_the_check_reaches_no_body():
    expect, detail = {"outcome": "verified"}, _Turncoat("redacted")
    case = AkumaPolicyTestCaseInput("own", "SELECT 1", expect, tenant_value="org_test")
    request = request_body(AkumaPolicyReplayRequest([case], detail=detail), lambda policy: {})
    bundle = bundle_body(_bundle(cases=[case], detail=detail), lambda policy: {})
    expect["outcome"] = "rejected"
    for body, cases in (
        (request, request.payload["cases"]["items"]), (bundle, bundle.payload["cases"]),
    ):
        assert cases[0]["expect"] == {"outcome": "verified"}
        assert type(body.payload["detail"]) is type(body.detail) is str


def test_refuses_two_keys_that_are_one_name_in_json():
    def contract(values):
        column = {"enum": {"type": "integer", "values": values}}
        return {"version": 1, "tables": {"public": {"t": {"columns": {"status": column}}}}}

    http = _Http(REPORTS["invalid"]["report"])
    client = AkumaClient(http)
    # The API refuses a repeated name, and one of the two values would go unnoticed.
    twice = contract({1: "open", "1": "paid"})
    target = AkumaPolicyReplayCandidate(POLICY, twice)
    _refused("INVALID_REQUEST", client.replay_policy, "s", AkumaPolicyReplayRequest([OWN], target))
    _refused("INVALID_REQUEST", client.evaluate_policy_replay, _bundle(reporting_contract=twice))
    assert http.calls == []
    client.evaluate_policy_replay(_bundle(reporting_contract=contract({1: "open", 2: "paid"})))
    assert http.calls[0][2]["reportingContract"] == contract({"1": "open", "2": "paid"})


def test_refuses_a_request_that_it_cannot_send():
    http = _Http(FIXTURE["reports"][0]["report"])
    client = AkumaClient(http)
    nothing = AkumaTenantPolicyInput("none")
    for request in [
        None, {}, AkumaPolicyReplayRequest([]), AkumaPolicyReplayRequest([OWN] * 201),
        AkumaPolicyReplayRequest([OWN, None]), AkumaPolicyReplayRequest(None),
        AkumaPolicyReplayRequest([OWN], target="draft"),
        AkumaPolicyReplayRequest([OWN], target=None),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayCandidate(None)),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayCandidate(nothing)),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayCandidate(POLICY, "none")),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayCandidate(POLICY, CONTRACT, True)),
        *(AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayDraft(draft_id))
          for draft_id in (None, "", " ", 3)),
        *(AkumaPolicyReplayRequest([OWN], target=target)
          for number in ("3", 0, -1, 1.5, True)
          for target in (
              AkumaPolicyReplayDraft("d1", number), AkumaPolicyReplayRevision(number),
              AkumaPolicyReplayRestorePreview(number))),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayRevision(None)),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayRestorePreview(None)),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayRestorePreview(3, "yes")),
        AkumaPolicyReplayRequest([OWN], target=AkumaPolicyReplayRestorePreview(3, 0)),
        AkumaPolicyReplayRequest("stored"), AkumaPolicyReplayRequest(""),
        AkumaPolicyReplayRequest(["saved"]), AkumaPolicyReplayRequest("saved", detail="all"),
        AkumaPolicyReplayRequest("saved", target="draft"),
        AkumaPolicyReplayRequest("saved", baseline="none"),
        AkumaPolicyReplayRequest([OWN], baseline="none"),
        AkumaPolicyReplayRequest([OWN], baseline="unknown"),
        AkumaPolicyReplayRequest([OWN], baseline=True),
        AkumaPolicyReplayRequest([OWN], detail="everything"),
        AkumaPolicyReplayRequest([OWN], detail=None),
    ]:
        _refused("INVALID_REQUEST", client.replay_policy, "s", request)
    for bundle in [
        None, {}, _bundle(dialect=None), _bundle(tables=None), _bundle(tables=[None]),
        _bundle(policy=None), _bundle(policy=nothing), _bundle(cases=[]),
        _bundle(cases=[OWN] * 201), _bundle(cases="saved"),
        _bundle(reporting_contract="none"), _bundle(pin=HASH), _bundle(detail="everything"),
    ]:
        _refused("INVALID_REQUEST", client.evaluate_policy_replay, bundle)
    for source_id in ("", " ", ".", "..", "a/b", "a?b"):
        _refused(
            "INVALID_REQUEST", client.replay_policy, source_id, AkumaPolicyReplayRequest([OWN])
        )
    assert http.calls == []


def test_reads_the_engine():
    http = _Http(FIXTURE["engine"])
    engine = AkumaClient(http).get_policy_replay_engine()
    assert (engine.version, engine.conformance_digest, engine.origin) == (
        FIXTURE["engine"]["version"], FIXTURE["engine"]["conformanceDigest"], None)
    assert http.calls == [("GET", "/v1/akuma/policy-replay/engine")]
    for reply in (None, {}, {**FIXTURE["engine"], "version": ""},
                  {**FIXTURE["engine"], "conformanceDigest": "b6b8"}):
        _refused("INVALID_RESPONSE", AkumaClient(_Http(reply)).get_policy_replay_engine)


def test_async_client():
    entry = REPORTS["passed with a baseline"]

    async def run():
        http = _Http(entry["report"])
        report = await AsyncAkumaClient(AkumaClient(http)).replay_policy("s", _asking(entry))
        assert report.summary.state == "passed"
        failed = _Http(REPORTS["failed, in full"]["report"])
        client = AsyncAkumaClient(AkumaClient(failed))
        report = await client.evaluate_policy_replay(_bundle(detail="full"))
        assert report.summary.state == "failed"
        engine = _Http(FIXTURE["engine"])
        version = (await AsyncAkumaClient(AkumaClient(engine)).get_policy_replay_engine()).version
        assert version == FIXTURE["engine"]["version"]
        return [call[:2] for call in http.calls + failed.calls + engine.calls]

    assert asyncio.run(run()) == [
        ("POST", "/v1/akuma/sources/s/policy-replay"),
        ("POST", "/v1/akuma/policy-replay/evaluate"),
        ("GET", "/v1/akuma/policy-replay/engine"),
    ]


def test_gives_the_problems_and_the_retry_time_of_a_refusal():
    def client(status, body):
        http = HttpClient("https://api.example.test", "test-key")
        http._client = httpx.Client(transport=httpx.MockTransport(
            lambda _: httpx.Response(status, json=body, headers={"Retry-After": "5"})))
        return AkumaClient(http)

    problems = [{"path": "/cases/items/0/sql", "code": "invalid_value"}]
    body = {"error": "invalid", "code": "policy_test_case_invalid", "problems": problems}
    with pytest.raises(KaizenError) as invalid:
        client(400, body).replay_policy("s", AkumaPolicyReplayRequest([OWN]))
    assert (invalid.value.status, invalid.value.data) == (400, body)
    body = {"error": "running", "code": "replay_already_running"}
    with pytest.raises(KaizenRateLimitError) as running:
        client(429, body).evaluate_policy_replay(_bundle())
    assert (running.value.retry_after, running.value.data) == (5, body)
    body = {"error": "busy", "code": "replay_overloaded"}
    with pytest.raises(KaizenError) as busy:
        client(503, body).replay_policy("s", AkumaPolicyReplayRequest([OWN]))
    assert (busy.value.status, busy.value.data) == (503, body)


class _Connection:
    """A connection that must not be used."""

    __module__ = "psycopg"
    autocommit = False

    def __init__(self):
        self.calls = 0

    def cursor(self):
        self.calls += 1
        raise AssertionError("a report reached the database")


@pytest.mark.parametrize("name", REPORTS)
def test_a_report_is_no_reply_that_runs(name):
    entry, conn = REPORTS[name], _Connection()
    client = AkumaClient(_Http(entry["report"]))
    _refused("INVALID_RESPONSE", client.verify_tenant_sql, "SELECT 1", "postgres")
    report = client.replay_policy("s", _asking(entry))
    # The closest reply that a caller could build from it.
    reply = AkumaInteractiveQueryResponse(status=report.summary.state, raw_response=entry["report"])
    for run in (client.execute_verified, client.execute_verified_result):
        with pytest.raises(KaizenError):
            run(reply, conn, tenant_id="org_test")
    _refused("INVALID_REQUEST", follow_up_from, reply, "And last month?")
    for value in (report, entry["report"]):
        for run in (client.execute_verified, client.execute_verified_result):
            with pytest.raises(KaizenError):
                run(value, conn, tenant_id="org_test")
    assert conn.calls == 0


def _saved(**fields):
    base = {
        "origin": "manual", "sql": "SELECT 1 LIMIT 1", "expect": {"outcome": "not_verified"},
        "test_data_attested": True, "case_key": "own", "tenant_schema": "org_42",
    }
    return AkumaSavedPolicyTestCaseInput(**{**base, **fields})


SAVED_WIRE = {
    "caseKey": "own", "origin": "manual", "sql": "SELECT 1 LIMIT 1",
    "tenant": {"tenantSchema": "org_42"}, "testDataAttested": True,
    "expect": {"outcome": "not_verified"},
}
EVERY_SAVED = FIXTURE["savedCases"][0]["body"]


def _saved_reply(wire, **change):
    """A check as the server answers a request to save it. "absent" removes a member."""
    reply = {
        "title": "", "rowProbe": False, "enabled": True, "capturedPolicyRevision": None,
        "capturedEngine": None, **wire, "id": "c1", "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-02T00:00:00Z", **change,
    }
    return {key: value for key, value in reply.items() if value != "absent"}


def test_saves_reads_replaces_and_lists_checks():
    every = _saved(
        case_key=EVERY_SAVED["caseKey"], title=EVERY_SAVED["title"], origin="simulator",
        sql=EVERY_SAVED["sql"], tenant_value="org_test", tenant_schema=None,
        max_rows=EVERY_SAVED["maxRows"], row_probe=True,
        export_max_rows=EVERY_SAVED["exportMaxRows"], timezone=EVERY_SAVED["timezone"],
        expect=EVERY_SAVED["expect"], enabled=True,
    )
    reply = _saved_reply(EVERY_SAVED, capturedPolicyRevision=7, capturedEngine="1")
    http = _Http(reply)
    client = AkumaClient(http)
    saved = client.save_policy_test_case("s%", every)
    assert vars(saved) == {
        **vars(every), "id": "c1", "captured_policy_revision": 7, "captured_engine": "1",
        "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z",
    }
    assert client.update_policy_test_case("s%", "c%1", every) == saved
    assert client.get_policy_test_case("s%", "c%1") == saved
    base = "/v1/akuma/sources/s%25/policy-test-cases"
    assert http.calls == [
        ("POST", base, EVERY_SAVED), ("PUT", base + "/c%251", EVERY_SAVED),
        ("GET", base + "/c%251"),
    ]
    http = _Http({"cases": [reply, _saved_reply(SAVED_WIRE, id="c2")]})
    listed = AkumaClient(http).list_policy_test_cases("s%")
    assert listed[0] == saved and [case.id for case in listed] == ["c1", "c2"]
    assert (listed[1].tenant_value, listed[1].tenant_schema) == (None, "org_42")
    assert (listed[1].captured_policy_revision, listed[1].captured_engine) == (None, None)
    assert http.calls == [("GET", base)]
    assert AkumaClient(_Http({"cases": []})).list_policy_test_cases("s") == []


def test_sends_only_what_is_set():
    http = _Http(_saved_reply(SAVED_WIRE))
    client = AkumaClient(http)
    client.save_policy_test_case("s", _saved())
    client.update_policy_test_case("s", "c1", _saved(case_key=None))
    client.save_policy_test_case("s", _saved(title="", row_probe=False, enabled=False))
    unnamed = {key: value for key, value in SAVED_WIRE.items() if key != "caseKey"}
    assert [call[2] for call in http.calls] == [
        SAVED_WIRE, unnamed, {**SAVED_WIRE, "title": "", "rowProbe": False, "enabled": False}
    ]


def test_deletes_one_or_all_checks():
    http = _Http(None)
    client = AkumaClient(http)
    assert client.delete_policy_test_case("s", "c1") is None
    assert client.delete_all_policy_test_cases("s") is None
    base = "/v1/akuma/sources/s/policy-test-cases"
    assert http.calls == [("DELETE", base + "/c1"), ("DELETE", base + "?confirm=all")]


def test_refuses_a_check_that_it_cannot_send():
    http = _Http(_saved_reply(SAVED_WIRE))
    client = AkumaClient(http)
    for case in [
        None, {}, SAVED_WIRE, OWN,
        *(_saved(test_data_attested=value) for value in (False, None, 1, "true")),
        *(_saved(**{name: value})
          for name in ("case_key", "origin", "sql") for value in ("", " ", 3)),
        _saved(origin=None), _saved(sql=None), _saved(tenant_schema=None),
        _saved(tenant_value="a"), _saved(tenant_schema=""), _saved(tenant_schema=3),
        _saved(expect=None), _saved(expect={}), _saved(expect={"outcome": ""}),
        _saved(expect="verified"),
    ]:
        _refused("INVALID_REQUEST", client.save_policy_test_case, "s", case)
        _refused("INVALID_REQUEST", client.update_policy_test_case, "s", "c1", case)
    _refused("INVALID_REQUEST", client.save_policy_test_case, "s", _saved(case_key=None))
    for bad in ("", " ", ".", "..", "a/b", "a?b", "a#b", None):
        for call, *args in [
            # An empty id must not become the route that deletes them all.
            (client.delete_policy_test_case, "s", bad), (client.get_policy_test_case, "s", bad),
            (client.update_policy_test_case, "s", bad, _saved()),
            (client.list_policy_test_cases, bad), (client.save_policy_test_case, bad, _saved()),
            (client.get_policy_test_case, bad, "c1"),
            (client.update_policy_test_case, bad, "c1", _saved()),
            (client.delete_policy_test_case, bad, "c1"),
            (client.delete_all_policy_test_cases, bad),
        ]:
            _refused("INVALID_REQUEST", call, *args)
    assert http.calls == []


def test_a_check_has_no_place_for_a_question_or_an_answer():
    for name in ("prompt", "question", "description", "result", "rows", "answers"):
        with pytest.raises(TypeError):
            _saved(**{name: "x"})


@pytest.mark.parametrize("reply", [
    None, [], {},
    *(_saved_reply(SAVED_WIRE, **{name: "absent"}) for name in (
        "id", "caseKey", "title", "origin", "sql", "tenant", "testDataAttested", "rowProbe",
        "expect", "enabled", "capturedPolicyRevision", "capturedEngine", "createdAt", "updatedAt",
    )),
    *(_saved_reply(SAVED_WIRE, **change) for change in (
        {"testDataAttested": False}, {"tenant": {"tenantValue": "a", "tenantSchema": "b"}},
        {"tenant": {}}, {"tenant": {"other": "a"}}, {"tenant": {"tenantValue": ""}},
        {"title": None}, {"enabled": "true"}, {"capturedPolicyRevision": 0},
        {"capturedEngine": ""}, {"expect": {}},
    )),
])
def test_refuses_a_reply_that_is_no_saved_check(reply):
    _refused("INVALID_RESPONSE", AkumaClient(_Http(reply)).get_policy_test_case, "s", "c1")
    cases = _Http({"cases": [_saved_reply(SAVED_WIRE), reply]})
    _refused("INVALID_RESPONSE", AkumaClient(cases).list_policy_test_cases, "s")


def test_reads_saved_checks_of_a_later_server_and_refuses_no_list():
    later = AkumaClient(_Http(_saved_reply(SAVED_WIRE, later=1))).get_policy_test_case("s", "c1")
    assert later.id == "c1"
    for reply in (None, [], {}, {"cases": None}, {"cases": {}}):
        _refused("INVALID_RESPONSE", AkumaClient(_Http(reply)).list_policy_test_cases, "s")


def test_async_client_keeps_checks():
    async def run():
        http = _Http(_saved_reply(SAVED_WIRE))
        client = AsyncAkumaClient(AkumaClient(http))
        saved = await client.save_policy_test_case("s", _saved())
        assert await client.get_policy_test_case("s", "c1") == saved
        assert await client.update_policy_test_case("s", "c1", _saved()) == saved
        await client.delete_policy_test_case("s", "c1")
        await client.delete_all_policy_test_cases("s")
        listing = _Http({"cases": [_saved_reply(SAVED_WIRE)]})
        client = AsyncAkumaClient(AkumaClient(listing))
        assert await client.list_policy_test_cases("s") == [saved]
        return [call[:2] for call in http.calls + listing.calls]

    base = "/v1/akuma/sources/s/policy-test-cases"
    assert asyncio.run(run()) == [
        ("POST", base), ("GET", base + "/c1"), ("PUT", base + "/c1"), ("DELETE", base + "/c1"),
        ("DELETE", base + "?confirm=all"), ("GET", base),
    ]


@pytest.mark.parametrize("status, data", [
    (409, {"error": "full", "code": "policy_test_suite_full"}),
    (400, {"error": "invalid", "code": "policy_test_case_invalid",
           "problems": [{"path": "/sql", "code": "too_long"}]}),
])
def test_keeps_what_the_server_said_about_a_check(status, data):
    sent = []
    http = HttpClient("https://api.example.test", "test-key")
    http._client = httpx.Client(transport=httpx.MockTransport(
        lambda request: sent.append(request) or httpx.Response(status, json=data)))
    with pytest.raises(KaizenError) as refused:
        AkumaClient(http).save_policy_test_case("s", _saved())
    assert (refused.value.status, refused.value.data, len(sent)) == (status, data, 1)
