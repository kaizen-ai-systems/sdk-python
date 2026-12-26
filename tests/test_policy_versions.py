from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

import httpx
import pytest

from kaizen import (
    AkumaActivatedTenantPolicy,
    AkumaContractIdentity,
    AkumaDraftReportingContract,
    AkumaPolicyChange,
    AkumaPolicyDiff,
    AkumaPolicyProblem,
    AkumaPolicyReview,
    AkumaReportingContractProblem,
    AkumaRestoredTenantPolicy,
    AkumaTableScope,
    AkumaTenantPolicyInput,
    AkumaTenantPolicyWarning,
    AkumaVersionReportingContract,
    KaizenClient,
    KaizenError,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

DIGEST_A, DIGEST_B = "a" * 64, "b" * 64
BASE = "/v1/akuma/sources/s%25/tenant-policy"
SCOPES = {"app.ledger": {"tenantColumn": "owner_id"}}
FIELDS: dict[str, Any] = {
    "mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text",
    "rlsSessionSetting": None, "allowedTables": ["app.ledger"], "sharedReferenceTables": [],
    "tenantSchemaPrefix": None, "sharedReferenceSchemas": [],
}
SAVED: dict[str, Any] = {
    **FIELDS, "sourceId": "s", "policyRevision": 14, "createdAt": "2026-01-01",
    "updatedAt": "2026-01-02",
}
LISTED: dict[str, Any] = {
    "policyRevision": 12, "event": "restored", "provenance": "trigger", "recordedAt": "2026-01-01",
    "restoredFromRevision": 3, "policyDigest": DIGEST_A, "live": True,
    "reportingContract": {"state": "recorded", "revision": 7, "hash": DIGEST_B},
}
VERSION: dict[str, Any] = {**LISTED, "policy": {**FIELDS, "tableScopes": SCOPES}}
DELETED: dict[str, Any] = {
    "policyRevision": 11, "event": "deleted", "provenance": "migration", "recordedAt": "2026-01-01",
    "restoredFromRevision": None, "policyDigest": None, "live": False,
    "reportingContract": {"state": "not_applicable", "revision": None, "hash": None},
}
PAGE: dict[str, Any] = {"versions": [LISTED, DELETED], "nextBefore": 11}
DIFF: dict[str, Any] = {"from": "3", "to": "draft", "changes": [
    {"path": "/tenantColumn", "op": "replace", "from": "org_id", "to": None},
    {"path": "/allowedTables", "op": "add", "to": "app.items"},
    {"path": "/tableScopes/app.ledger", "op": "remove", "from": {"tenantColumn": "owner_id"}},
]}
RESTORED: dict[str, Any] = {
    **SAVED, "restoredFromRevision": 3, "tokensInvalidated": True,
    "contractKept": {"revision": 7, "hash": DIGEST_B},
    "warnings": [{"code": "table_scopes_cleared"}],
}
ACTIVATED: dict[str, Any] = {
    **SAVED, "tokensInvalidated": True, "reportingContract": None, "warnings": []}
CONTRACT: Any = {"version": 1, "tables": {}}
DRAFT: dict[str, Any] = {
    "draftId": "d", "draftVersion": 2, "draftDigest": DIGEST_A, "basePolicyRevision": 13,
    "baseContractRevision": None, "policy": FIELDS, "valid": False, "updatedAt": "2026-01-02",
    "reportingContract": {
        "disposition": "replace", "contract": CONTRACT, "contractHash": DIGEST_B,
        "warnings": [{"path": "/tables/app", "code": "schema_evidence_missing"}]},
    "problems": [{"path": "/policy/tableScopes/app.ledger", "code": "table_scope_type_mismatch",
                  "detail": "text"}],
    "warnings": [{"code": "table_scopes_cleared"}],
}
KEPT_DRAFT: dict[str, Any] = {
    **DRAFT, "basePolicyRevision": None,
    "reportingContract": {"disposition": "keep", "warnings": []},
    "problems": [{"path": "", "code": "tenant_policy_fields_invalid"}],
    "policy": {**FIELDS, "mode": "", "tenantColumn": None, "tableScopes": {}},
}
LIVE = {"expected_policy_revision": 13, "expected_contract_revision": 0}
LIVE_WIRE = {"expectedPolicyRevision": 13, "expectedContractRevision": 0}
REVIEWED = AkumaPolicyReview(DIGEST_A, None, DIGEST_B)
REVIEWED_WIRE = {"policyDigest": DIGEST_A, "contractHash": None, "schemaDigest": DIGEST_B}
ACTIVATION: dict[str, Any] = {"draft_id": "d", "draft_digest": DIGEST_A, **LIVE}


class _Http:
    def __init__(self, *responses: Any):
        self.responses, self.calls = list(responses), []

    def request(self, method: str, path: str, body: Any = None, extra_headers: Any = None) -> Any:
        self.calls.append((method, path, body))
        return self.responses.pop(0)

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, body: Any) -> Any:
        return self.request("POST", path, body)

    def delete_no_content(self, path: str) -> None:
        self.request("DELETE", path)


def _input(**fields: Any) -> AkumaTenantPolicyInput:
    return AkumaTenantPolicyInput(
        "column_scope", tenant_column="org_id", tenant_value_type="text", **fields
    )


def _both(call: Callable[[Any], Any], *responses: Any) -> tuple[Any, list[Any]]:
    """Make a call with both clients, which send and return the same."""
    http = _Http(*responses, *responses)
    client = AkumaClient(http)  # type: ignore[arg-type]
    result = call(client)
    count = len(http.calls)
    assert asyncio.run(call(AsyncAkumaClient(client))) == result
    assert http.calls[count:] == http.calls[:count]
    return result, http.calls[:count]


def _refused(call: Callable[[Any], Any], code: str, *responses: Any) -> list[Any]:
    http = _Http(*responses, *responses)
    client = AkumaClient(http)  # type: ignore[arg-type]
    with pytest.raises(KaizenError) as error:
        call(client)
    assert error.value.code == code
    with pytest.raises(KaizenError) as error:
        asyncio.run(call(AsyncAkumaClient(client)))
    assert error.value.code == code
    return http.calls


def test_expected_revision_is_sent_exactly_when_supplied():
    start = {"mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text"}
    for scopes, scopes_wire in [
        (None, {}),
        ({}, {"tableScopes": {}}),
        ({"app.ledger": AkumaTableScope("owner_id")}, {"tableScopes": SCOPES}),
    ]:
        policy = _input(table_scopes=scopes)
        for options, wire in [
            ({}, {}),
            ({"expected_revision": None}, {}),
            ({"expected_revision": 0}, {"expectedRevision": 0}),
            ({"expected_revision": 2**53 + 1}, {"expectedRevision": 2**53 + 1}),
        ]:
            stored, calls = _both(
                lambda c, p=policy, o=options: c.upsert_tenant_policy("s%", p, **o), SAVED)
            assert stored.policy_revision == 14
            assert calls == [("PUT", BASE, {**start, **scopes_wire, **wire})]
    for revision in (-1, 1.0, 1.5, "1", True):
        assert _refused(
            lambda c, r=revision: c.upsert_tenant_policy("s", _input(), expected_revision=r),
            "INVALID_REQUEST") == []
    with pytest.raises(TypeError):
        AkumaClient(_Http()).upsert_tenant_policy("s", _input(), 3)  # type: ignore


@pytest.mark.parametrize("status, body", [
    (409, {"error": "x", "code": "tenant_policy_conflict", "currentRevision": 13}),
    (400, {"error": "invalid JSON body"}),
    (500, {"error": "x"}),
])
def test_a_refused_precondition_is_not_dropped(status: int, body: dict[str, Any]):
    sent: list[Any] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, json.loads(request.content)))
        return httpx.Response(status, json=body)

    client = KaizenClient(api_key="k", base_url="https://example.test")
    client._http._client = httpx.Client(transport=httpx.MockTransport(respond))
    policy = AkumaTenantPolicyInput("schema_per_tenant")
    with pytest.raises(KaizenError) as error:
        client.akuma.upsert_tenant_policy("s", policy, expected_revision=12)
    assert (error.value.status, error.value.data) == (status, body)
    assert sent == [("PUT", {"mode": "schema_per_tenant", "expectedRevision": 12})]


def test_versions():
    page, calls = _both(lambda c: c.list_tenant_policy_versions("s%"), PAGE)
    assert calls == [("GET", BASE + "/versions", None)]
    assert page.next_before == 11
    first, last = page.versions
    assert first.reporting_contract == AkumaVersionReportingContract("recorded", 7, DIGEST_B)
    assert (first.policy_revision, first.event, first.provenance, first.recorded_at, first.live,
            first.restored_from_revision, first.policy_digest, first.policy) == (
        12, "restored", "trigger", "2026-01-01", True, 3, DIGEST_A, None)
    assert last.reporting_contract == AkumaVersionReportingContract("not_applicable", None, None)
    assert (last.event, last.live, last.restored_from_revision, last.policy_digest) == (
        "deleted", False, None, None)
    page, calls = _both(
        lambda c: c.list_tenant_policy_versions("s%", limit=2, before=12), {"versions": []})
    assert calls == [("GET", BASE + "/versions?limit=2&before=12", None)]
    assert (page.versions, page.next_before) == ([], None)

    version, calls = _both(lambda c: c.get_tenant_policy_version("s%", 12), VERSION)
    assert calls == [("GET", BASE + "/versions/12", None)]
    assert version.policy.table_scopes == {"app.ledger": AkumaTableScope("owner_id")}
    assert _both(lambda c: c.get_tenant_policy_version("s", 11), DELETED)[0].policy is None
    # An event, a state and members of a later server.
    later = {**VERSION, "event": "imported", "more": 1,
             "reportingContract": {**LISTED["reportingContract"], "state": "later"}}
    assert _both(lambda c: c.get_tenant_policy_version("s", 12), later)[0].event == "imported"

    diff, calls = _both(lambda c: c.diff_tenant_policy_versions("s%", 3, "draft"), DIFF)
    assert calls == [("GET", BASE + "/versions/diff?from=3&to=draft", None)]
    assert diff == AkumaPolicyDiff("3", "draft", [
        AkumaPolicyChange("/tenantColumn", "replace", "org_id", None),
        AkumaPolicyChange("/allowedTables", "add", None, "app.items"),
        AkumaPolicyChange("/tableScopes/app.ledger", "remove", {"tenantColumn": "owner_id"}, None),
    ])


def test_restore_and_activate():
    restored, calls = _both(
        lambda c: c.restore_tenant_policy_version("s%", 3, **LIVE), RESTORED)
    assert calls == [("POST", BASE + "/versions/3/restore", LIVE_WIRE)]
    assert isinstance(restored, AkumaRestoredTenantPolicy)
    assert (restored.policy_revision, restored.restored_from_revision, restored.tokens_invalidated,
            restored.contract_kept, restored.warnings) == (
        14, 3, True, AkumaContractIdentity(7, DIGEST_B),
        [AkumaTenantPolicyWarning("table_scopes_cleared")])
    restored, calls = _both(
        lambda c: c.restore_tenant_policy_version(
            "s%", 3, **LIVE, clear_table_scopes=True, reviewed=REVIEWED),
        {**RESTORED, "contractKept": None})
    assert calls[0][2] == {**LIVE_WIRE, "clearTableScopes": True, "reviewed": REVIEWED_WIRE}
    assert restored.contract_kept is None

    activated, calls = _both(
        lambda c: c.activate_tenant_policy_draft("s%", **ACTIVATION), ACTIVATED)
    wire = {"draftId": "d", "draftDigest": DIGEST_A, **LIVE_WIRE}
    assert calls == [("POST", BASE + "/draft/activate", wire)]
    assert isinstance(activated, AkumaActivatedTenantPolicy)
    assert (activated.policy_revision, activated.tokens_invalidated,
            activated.reporting_contract) == (14, True, None)
    review = AkumaPolicyReview(DIGEST_A, DIGEST_B, DIGEST_B)
    activated, calls = _both(
        lambda c: c.activate_tenant_policy_draft("s%", **ACTIVATION, reviewed=review),
        {**ACTIVATED, "reportingContract": {"revision": 7, "hash": DIGEST_B}})
    assert calls[0][2] == {**wire, "reviewed": {**REVIEWED_WIRE, "contractHash": DIGEST_B}}
    assert activated.reporting_contract == AkumaContractIdentity(7, DIGEST_B)
    # What is live now can be sent as a policy.
    _, calls = _both(lambda c: c.upsert_tenant_policy("s%", activated), SAVED)
    assert calls[0][2] == {k: v for k, v in FIELDS.items() if v is not None}


def test_drafts():
    draft, calls = _both(lambda c: c.get_tenant_policy_draft("s%"), DRAFT)
    assert calls == [("GET", BASE + "/draft", None)]
    assert (draft.draft_id, draft.draft_version, draft.draft_digest, draft.base_policy_revision,
            draft.base_contract_revision, draft.valid, draft.updated_at) == (
        "d", 2, DIGEST_A, 13, None, False, "2026-01-02")
    assert draft.reporting_contract == AkumaDraftReportingContract(
        "replace", [AkumaReportingContractProblem("/tables/app", "schema_evidence_missing")],
        CONTRACT, DIGEST_B)
    assert draft.problems == [
        AkumaPolicyProblem("/policy/tableScopes/app.ledger", "table_scope_type_mismatch", "text")]
    # The difference between no table scopes and {} is there to read.
    assert draft.policy.table_scopes is None
    kept, _ = _both(lambda c: c.get_tenant_policy_draft("s"), KEPT_DRAFT)
    assert kept.policy.table_scopes == {}
    assert kept.reporting_contract == AkumaDraftReportingContract("keep", [])

    start = {"mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text"}
    # The API stores a policy that breaks the rules, and says what is wrong with it.
    broken = AkumaTenantPolicyInput(
        "", tenant_schema_prefix="", table_scopes={"app.ledger": AkumaTableScope("owner_id")})
    for policy, options, wire in [
        (_input(), {}, {"policy": start}),
        (_input(table_scopes={}), {"contract_disposition": "remove", "expected_draft_version": 0},
         {"policy": {**start, "tableScopes": {}}, "reportingContract": {"disposition": "remove"},
          "expectedDraftVersion": 0}),
        (broken, {"contract_disposition": "replace", "contract": CONTRACT, "expected_draft_id": "d",
                  "expected_draft_version": 2},
         {"policy": {"mode": "", "tenantSchemaPrefix": "", "tableScopes": SCOPES},
          "reportingContract": {"disposition": "replace", "contract": CONTRACT},
          "expectedDraftId": "d", "expectedDraftVersion": 2}),
        (draft.policy, {}, {"policy": {k: v for k, v in FIELDS.items() if v is not None}}),
    ]:
        _, calls = _both(
            lambda c, p=policy, o=options: c.set_tenant_policy_draft("s%", p, **o), DRAFT)
        assert calls == [("PUT", BASE + "/draft", wire)]
    result, calls = _both(lambda c: c.delete_tenant_policy_draft("s%"), None)
    assert (result, calls) == (None, [("DELETE", BASE + "/draft", None)])


def _changed(value: dict[str, Any], *changes: dict[str, Any]) -> list[dict[str, Any]]:
    """Copies of a response with one change each. An Ellipsis removes the member."""
    return [{k: v for k, v in {**value, **change}.items() if v is not ...} for change in changes]


def test_incomplete_responses_are_refused():
    contracts = _changed(
        LISTED["reportingContract"], {"state": ""}, {"state": ...}, {"revision": ...},
        {"revision": 0}, {"hash": ...}, {"hash": "b"})
    versions: list[dict[str, Any]] = [
        {"policyRevision": 0}, {"policyRevision": True}, {"event": ""}, {"provenance": ...},
        {"recordedAt": None}, {"live": ...}, {"live": 1}, {"restoredFromRevision": ...},
        {"restoredFromRevision": "3"}, {"policyDigest": ...}, {"policyDigest": None},
        {"policyDigest": DIGEST_A.upper()}, {"reportingContract": ...}, {"reportingContract": None},
        *({"reportingContract": contract} for contract in contracts),
    ]
    policies = _changed(
        FIELDS, {"mode": ...}, {"mode": None}, {"allowedTables": None}, {"allowedTables": [1]},
        {"tenantColumn": ...}, {"tenantColumn": 1}, {"tableScopes": None},
        {"tableScopes": {"app.t": {}}})
    draft_contracts = [
        {"disposition": "keep"},
        *_changed(DRAFT["reportingContract"], {"disposition": "keep"}, {"disposition": "later"},
                  {"disposition": "remove", "contract": ...}, {"contract": ...},
                  {"contract": {"version": 2, "tables": {}}}, {"contractHash": ...},
                  {"warnings": ...})]
    changes = [
        None, {"path": "/a", "op": "move", "from": 1, "to": 2}, {"op": "add", "to": 1},
        {"path": "/a", "op": "add"}, {"path": "/a", "op": "add", "from": 1, "to": 1},
        {"path": "/a", "op": "remove", "to": 1}, {"path": "/a", "op": "replace", "from": 1}]
    cases: list[tuple[Callable[[Any], Any], list[Any]]] = [
        (lambda c: c.list_tenant_policy_versions("s"),
         [None, [], {}, {"versions": None}, {"versions": [None]}, {**PAGE, "nextBefore": None},
          {**PAGE, "nextBefore": 0}, *({"versions": [v]} for v in _changed(LISTED, *versions))]),
        (lambda c: c.get_tenant_policy_version("s", 12),
         [None, *_changed(VERSION, *versions, {"policyRevision": 13}, {"policy": ...},
                          {"policy": None}, {"event": "deleted", "policyDigest": None},
                          *({"policy": policy} for policy in policies))]),
        (lambda c: c.diff_tenant_policy_versions("s", 3, "draft"),
         [None, *_changed(DIFF, {"from": "4"}, {"from": 3}, {"to": "live"}, {"changes": None},
                          *({"changes": [change]} for change in changes))]),
        (lambda c: c.restore_tenant_policy_version("s", 3, **LIVE),
         [None, [], *_changed(
             RESTORED, {"restoredFromRevision": 4}, {"restoredFromRevision": ...},
             {"tokensInvalidated": False}, {"tokensInvalidated": ...}, {"contractKept": ...},
             {"contractKept": []}, {"contractKept": {"revision": 0, "hash": DIGEST_B}},
             {"contractKept": {"revision": 1}}, {"warnings": ...}, {"warnings": None},
             {"policyRevision": 0}, {"allowedTables": None})]),
        (lambda c: c.activate_tenant_policy_draft("s", **ACTIVATION),
         [None, [], *_changed(
             ACTIVATED, {"tokensInvalidated": ...}, {"reportingContract": ...},
             {"reportingContract": "x"}, {"warnings": ...}, {"sourceId": ""})]),
        (lambda c: c.get_tenant_policy_draft("s"),
         [None, *_changed(
             DRAFT, {"draftId": ""}, {"draftVersion": 0}, {"draftDigest": ""}, {"valid": None},
             {"valid": ...}, {"basePolicyRevision": ...}, {"baseContractRevision": ...},
             {"baseContractRevision": 0}, {"problems": None}, {"problems": [{"code": "b"}]},
             {"problems": [{"path": "/a", "code": ""}]}, {"warnings": None}, {"updatedAt": ...},
             {"problems": [{"path": "/a", "code": "b", "detail": None}]}, {"policy": None},
             {"reportingContract": ...}, *({"policy": policy} for policy in policies),
             *({"reportingContract": contract} for contract in draft_contracts))]),
    ]
    for call, bodies in cases:
        for body in bodies:
            assert len(_refused(call, "INVALID_RESPONSE", body)) == 2, body


def test_badly_formed_requests_are_refused_before_http():
    calls: list[Callable[[Any], Any]] = [
        *(lambda c, o=o: c.list_tenant_policy_versions("s", **o) for o in (
            {"limit": 0}, {"limit": 101}, {"limit": True}, {"limit": "2"}, {"before": 0},
            {"before": 1.0})),
        *(lambda c, o=o: c.set_tenant_policy_draft("s", _input(), **o) for o in (
            {"contract_disposition": "later"}, {"contract_disposition": "replace"},
            {"contract": CONTRACT}, {"contract_disposition": "keep", "contract": CONTRACT},
            {"contract_disposition": "replace", "contract": "x"}, {"expected_draft_id": " "},
            {"expected_draft_version": -1}, {"expected_draft_version": True})),
        *(lambda c, p=p: c.set_tenant_policy_draft("s", p) for p in (
            None, {}, AkumaTenantPolicyInput(None),  # type: ignore[arg-type]
            _input(table_scopes={"app.t": AkumaTableScope()}), _input(table_scopes=[]))),
        lambda c: c.restore_tenant_policy_version("s", 1, **LIVE, clear_table_scopes=1),
        lambda c: c.activate_tenant_policy_draft("s", **{**ACTIVATION, "draft_id": ""}),
        lambda c: c.activate_tenant_policy_draft("s", **{**ACTIVATION, "draft_digest": "a"}),
        lambda c: c.list_tenant_policy_versions("s/1"),
        lambda c: c.get_tenant_policy_version("s/1", 1),
        lambda c: c.diff_tenant_policy_versions("s/1", 1, "live"),
        lambda c: c.restore_tenant_policy_version("s/1", 1, **LIVE),
        lambda c: c.get_tenant_policy_draft("s/1"),
        lambda c: c.set_tenant_policy_draft("s/1", _input()),
        lambda c: c.delete_tenant_policy_draft("s/1"),
        lambda c: c.activate_tenant_policy_draft("s/1", **ACTIVATION),
    ]
    for revision in (0, -1, 1.0, "1", None, True):
        calls += [
            lambda c, r=revision: c.get_tenant_policy_version("s", r),
            lambda c, r=revision: c.restore_tenant_policy_version("s", r, **LIVE),
            lambda c, r=revision: c.diff_tenant_policy_versions("s", r, "live"),
            lambda c, r=revision: c.diff_tenant_policy_versions("s", "draft", r),
        ]
    for change in (
        {"expected_policy_revision": -1}, {"expected_contract_revision": None},
        {"reviewed": REVIEWED_WIRE}, {"reviewed": AkumaPolicyReview("", None, DIGEST_B)},
        {"reviewed": AkumaPolicyReview(DIGEST_A, "b", DIGEST_B)},
        {"reviewed": AkumaPolicyReview(DIGEST_A, None, None)},  # type: ignore[arg-type]
    ):
        calls += [
            lambda c, o=change: c.restore_tenant_policy_version("s", 1, **{**LIVE, **o}),
            lambda c, o=change: c.activate_tenant_policy_draft("s", **{**ACTIVATION, **o}),
        ]
    for call in calls:
        assert _refused(call, "INVALID_REQUEST") == []
