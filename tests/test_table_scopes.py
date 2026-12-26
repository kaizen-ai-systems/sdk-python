from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kaizen import (
    AkumaColumn,
    AkumaColumnFacts,
    AkumaTable,
    AkumaTableFacts,
    AkumaTableResolution,
    AkumaTableScope,
    AkumaTenantPolicyInput,
    AkumaTenantPolicyWarning,
    AkumaViaScope,
    KaizenError,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

SCOPES = {"app.ledger": {"tenantColumn": "owner_id"}}
FIELDS: dict[str, Any] = {
    "mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text",
    "rlsSessionSetting": None, "allowedTables": ["app.ledger", "app.orders"],
    "sharedReferenceTables": [], "tenantSchemaPrefix": None, "sharedReferenceSchemas": [],
}
POLICY: dict[str, Any] = {
    **FIELDS, "sourceId": "s", "policyRevision": 2,
    "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-02T00:00:00Z",
}
VALIDATION: dict[str, Any] = {
    "valid": True,
    "policy": {**FIELDS, "tableScopes": SCOPES},
    "resolution": [
        {"table": "app.ledger", "kind": "tenant_column", "column": "owner_id", "depth": 0,
         "evidence": ["inheritance_isolated", "ownership_column"]},
        {"table": "app.orders", "kind": "tenant_column", "column": "org_id", "depth": 0,
         "evidence": []},
    ],
    "warnings": [{"code": "contract_rebind"}],
}
PATH = "/v1/akuma/sources/s%25/tenant-policy"


class _Http:
    def __init__(self, *responses: Any):
        self.responses, self.calls = list(responses), []

    def request(self, method: str, path: str, body: Any = None, extra_headers: Any = None) -> Any:
        self.calls.append((method, path, body))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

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


def test_table_scopes_are_sent_exactly_when_supplied():
    start = {"mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text"}
    via = AkumaTableScope(via=AkumaViaScope("order_id", "app.orders", "id"))
    for policy, wire in [
        (_input(), start),
        (_input(table_scopes={}), {**start, "tableScopes": {}}),
        (_input(table_scopes={"app.ledger": AkumaTableScope("owner_id")}),
         {**start, "tableScopes": SCOPES}),
        (_input(table_scopes={"app.items": via}), {**start, "tableScopes": {"app.items": {
            "via": {"column": "order_id", "parent": "app.orders", "parentKey": "id"}}}}),
        (AkumaTenantPolicyInput("schema_per_tenant", table_scopes={}),
         {"mode": "schema_per_tenant", "tableScopes": {}}),
    ]:
        http = _Http(POLICY, VALIDATION, POLICY, VALIDATION)
        client = AkumaClient(http)
        stored = client.upsert_tenant_policy("s%", policy)
        checked = client.validate_tenant_policy("s%", policy)
        calls = [("PUT", PATH, wire), ("POST", PATH + "/validate", wire)]
        assert http.calls == calls
        aio = AsyncAkumaClient(client)
        assert asyncio.run(aio.upsert_tenant_policy("s%", policy)) == stored
        assert asyncio.run(aio.validate_tenant_policy("s%", policy)) == checked
        assert http.calls == calls * 2

    # What was read can be sent back, with and without scopes.
    for body in [POLICY, {**POLICY, "tableScopes": SCOPES, "warnings": [{"code": "a"}]}]:
        http = _Http(body, body, body, None)
        client = AkumaClient(http)
        current = client.get_tenant_policy("s%")
        assert asyncio.run(AsyncAkumaClient(client).get_tenant_policy("s%")) == current
        client.upsert_tenant_policy("s%", current)
        sent = http.calls[-1][2]
        assert sent.get("tableScopes", "absent") == body.get("tableScopes", "absent")
        assert "warnings" not in sent
        assert asyncio.run(AsyncAkumaClient(client).delete_tenant_policy("s%")) is None
        assert http.calls[-1] == ("DELETE", PATH, None)


def test_a_policy_with_unknown_members_can_be_sent_back():
    via = {"column": "order_id", "parent": "app.orders", "parentKey": "id"}
    later = {**POLICY, "later": {"a": 1}, "tableScopes": {
        "app.ledger": {"tenantColumn": "owner_id", "later": 1},
        "app.items": {"via": {**via, "later": [1]}, "later": None},
    }}
    http = _Http(later, later, VALIDATION, later, later, VALIDATION)
    client = AkumaClient(http)
    aio = AsyncAkumaClient(client)
    current = client.get_tenant_policy("s")
    client.upsert_tenant_policy("s", current)
    client.validate_tenant_policy("s", current)
    assert asyncio.run(aio.get_tenant_policy("s")) == current
    asyncio.run(aio.upsert_tenant_policy("s", current))
    asyncio.run(aio.validate_tenant_policy("s", current))
    # The writable members that have a value, and none that this version cannot name.
    want = {key: value for key, value in FIELDS.items() if value is not None}
    want["tableScopes"] = {"app.ledger": {"tenantColumn": "owner_id"}, "app.items": {"via": via}}
    assert [call[2] for call in http.calls if call[0] != "GET"] == [want] * 4


def test_table_scopes_in_responses():
    stale = {"table": "app.ledger", "code": "table_scope_stale", "problem": "table_scope_domain"}
    http = _Http(
        {**POLICY, "tableScopes": {"app.ledger": {"tenantColumn": "owner_id", "later": 1}},
         "warnings": [stale, {"code": "contract_rebind"}]},
        POLICY, VALIDATION,
        {**VALIDATION, "policy": {**FIELDS, "tableScopes": {}}},
    )
    client = AkumaClient(http)
    policy = client.get_tenant_policy("s")
    assert policy.table_scopes == {"app.ledger": AkumaTableScope("owner_id")}
    assert policy.warnings == [
        AkumaTenantPolicyWarning("table_scope_stale", "app.ledger", "table_scope_domain"),
        AkumaTenantPolicyWarning("contract_rebind"),
    ]
    plain = client.get_tenant_policy("s")
    assert (plain.table_scopes, plain.warnings) == (None, [])
    checked = client.validate_tenant_policy("s", _input())
    assert checked.valid and checked.policy.to_dict()["tableScopes"] == SCOPES
    assert checked.resolution[0] == AkumaTableResolution(
        "app.ledger", "tenant_column", 0, ["inheritance_isolated", "ownership_column"], "owner_id"
    )
    assert checked.warnings == [AkumaTenantPolicyWarning("contract_rebind")]
    assert client.validate_tenant_policy("s", _input()).policy.table_scopes == {}

    via = {"column": "a", "parent": "b", "parentKey": "c"}
    first = VALIDATION["resolution"][0]
    for method, body, changes in [
        ("get_tenant_policy", POLICY, [
            *({"tableScopes": scopes} for scopes in [
                None, [], "x", {"": {"tenantColumn": "a"}},
                *({"app.ledger": scope} for scope in [
                    None, {}, {"TenantColumn": "a"}, {"tenantColumn": " "}, {"tenantColumn": 1},
                    {"via": {"column": "a", "parent": "b"}}, {"tenantColumn": "a", "via": via},
                    {"tenantColumn": "a", "via": None}, {"tenantColumn": None, "via": via},
                    {"via": None},
                ]),
            ]),
            *({"warnings": warnings} for warnings in [
                None, {}, [None], ["a"], [{"code": ""}], [{"table": "app.t"}],
                [{"code": "a", "problem": 1}],
            ]),
        ]),
        ("validate_tenant_policy", VALIDATION, [
            {"valid": False}, {"valid": 1}, {"policy": None}, {"warnings": None},
            {"policy": {**FIELDS, "allowedTables": None}}, {"resolution": None},
            {"policy": {"mode": "schema_per_tenant"}}, {"resolution": [None]},
            *({"resolution": [{**first, **change}]} for change in [
                {"kind": ""}, {"table": 1}, {"depth": -1}, {"depth": None}, {"depth": True},
                {"evidence": None}, {"evidence": [1]}, {"column": 1},
            ]),
        ]),
    ]:
        args = ("s",) if method == "get_tenant_policy" else ("s", _input())
        for change in changes:
            with pytest.raises(KaizenError) as exc:
                getattr(AkumaClient(_Http({**body, **change})), method)(*args)
            assert exc.value.code == "INVALID_RESPONSE", change
    refused = KaizenError("invalid", status=400, data={"code": "tenant_policy_invalid"})
    with pytest.raises(KaizenError) as exc:
        AkumaClient(_Http(refused)).validate_tenant_policy("s", _input())
    assert exc.value is refused


def test_badly_formed_scopes_are_refused_before_http():
    http = _Http()
    client = AkumaClient(http)
    via = AkumaViaScope("a", "app.orders", "id")
    bad_scopes: list[Any] = [
        [], {f"app.t{i}": AkumaTableScope("a") for i in range(101)}, {" ": AkumaTableScope("a")},
        *({"app.t": scope} for scope in [
            None, "owner_id", {"tenantColumn": "a"}, AkumaTableScope(), AkumaTableScope(" "),
            AkumaTableScope("a", via), AkumaTableScope(via=AkumaViaScope("a", "app.orders", "")),
        ]),
    ]
    policies: list[Any] = [None, {"mode": "column_scope"}]
    policies += [_input(table_scopes=scopes) for scopes in bad_scopes]
    policies.append(
        AkumaTenantPolicyInput("schema_per_tenant", table_scopes={"app.t": AkumaTableScope("a")})
    )
    for method in (client.upsert_tenant_policy, client.validate_tenant_policy):
        for policy in policies:
            with pytest.raises(KaizenError) as exc:
                method("s", policy)
            assert exc.value.code == "INVALID_REQUEST", policy
        with pytest.raises(KaizenError) as exc:
            method("s/1", _input())
        assert exc.value.code == "INVALID_REQUEST"
    assert http.calls == []


def test_schema_evidence():
    facts = AkumaTableFacts([], False, ["app.p"], True, key_gaps=["column_grants"])
    table = AkumaTable(
        "app.t", [AkumaColumn("id", "int", facts=AkumaColumnFacts(True, "base", unsigned=False))],
        unique_keys=[["b", "a"]], facts=facts,
    )
    http = _Http({"status": "updated", "policyWarnings": [{"code": "a"}]}, {"status": "updated"},
                 {"status": "updated", "policyWarnings": [{}]})
    client = AkumaClient(http)
    reply = client.set_schema([table], "mysql", source_id="s", key_evidence=1)
    assert reply.policy_warnings == [AkumaTenantPolicyWarning("a")]
    sent = http.calls[0][2]
    assert sent["keyEvidence"] == 1
    assert sent["tables"][0]["uniqueKeys"] == [["b", "a"]]
    assert sent["tables"][0]["columns"][0]["facts"] == {
        "notNull": True, "typeKind": "base", "unsigned": False,
    }
    assert sent["tables"][0]["facts"] == {
        "ancestors": [], "ordinaryChildren": False, "partitionDescendants": ["app.p"],
        "partitionDescendantsComplete": True, "keyGaps": ["column_grants"],
    }
    assert client.set_schema([AkumaTable("app.t", [])], "mysql").policy_warnings is None
    assert "keyEvidence" not in http.calls[1][2]
    assert not {"uniqueKeys", "facts"} & set(http.calls[1][2]["tables"][0])
    with pytest.raises(KaizenError) as exc:
        client.set_schema([], "mysql")
    assert exc.value.code == "INVALID_RESPONSE"
