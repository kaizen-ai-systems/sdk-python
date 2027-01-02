from __future__ import annotations

import asyncio
import copy
import inspect
from typing import Any

import pytest

from kaizen import (
    AkumaInventoryTable,
    AkumaReasonTotal,
    AkumaSchemaInventory,
    AkumaSuggestion,
    AkumaSuggestionsResponse,
    AkumaTenantPolicyInput,
    KaizenError,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

SUGGESTIONS: dict[str, Any] = {
    "sourceId": "s", "days": 7, "since": "2026-12-25", "subjectsSuppressed": False,
    "signals": [
        {"reason": "code_filter_undeclared", "schema": "public", "table": "orders",
         "column": "status", "events": 14, "lastSeenDay": "2026-12-30",
         "action": "declare_meaning", "detail": ""},
        {"reason": "table_not_allowed", "schema": "public", "table": "support_notes",
         "column": "", "events": 6, "lastSeenDay": "2026-12-29", "action": "review_policy",
         "detail": "no_tenant_column"},
    ],
    "reasonTotals": [{"reason": "model_abstained", "events": 3}], "truncated": False,
}
INVENTORY: dict[str, Any] = {
    "sourceId": "s", "dialect": "postgres", "schemaRevision": 7,
    "tables": [
        {"name": "invoices", "servedAs": "public.invoices", "columns": ["id", "org_id"]},
        {"name": "empty", "columns": []},
    ],
}
PATH = "/v1/akuma/sources/s%25"
GONE = object()


class _Http:
    def __init__(self, *responses: Any):
        self.responses, self.calls = list(responses), []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, body: Any) -> Any:
        return self.request("POST", path, body)


def _changed(reply: dict[str, Any], path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    reply = copy.deepcopy(reply)
    target: Any = reply
    for key in path[:-1]:
        target = target[key]
    if value is GONE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return reply


def _refused(code: str, call: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(KaizenError) as error:
        result = call(*args, **kwargs)
        if inspect.isawaitable(result):
            asyncio.run(_wait(result))
    assert error.value.code == code


async def _wait(result: Any) -> Any:
    return await result


@pytest.mark.parametrize("asynchronous", [False, True])
def test_both_reads_return_the_reply(asynchronous: bool) -> None:
    suppressed = {**SUGGESTIONS, "subjectsSuppressed": True, "signals": [], "later": 1}
    no_schema = {"sourceId": "s", "dialect": "mysql", "schemaRevision": 0, "tables": []}
    http = _Http(SUGGESTIONS, suppressed, INVENTORY, no_schema)
    client: Any = AkumaClient(http)  # type: ignore[arg-type]
    if asynchronous:
        client = AsyncAkumaClient(client)

    def call(result: Any) -> Any:
        return asyncio.run(_wait(result)) if asynchronous else result

    assert call(client.list_suggestions("s%", days=7)) == AkumaSuggestionsResponse(
        source_id="s", days=7, since="2026-12-25", subjects_suppressed=False,
        signals=[
            AkumaSuggestion("code_filter_undeclared", "public", "orders", "status", 14,
                            "2026-12-30", "declare_meaning", ""),
            AkumaSuggestion("table_not_allowed", "public", "support_notes", "", 6,
                            "2026-12-29", "review_policy", "no_tenant_column"),
        ],
        reason_totals=[AkumaReasonTotal("model_abstained", 3)], truncated=False,
    )
    empty = call(client.list_suggestions("s%"))
    assert empty.subjects_suppressed is True and empty.signals == []
    assert call(client.get_schema_inventory("s%")) == AkumaSchemaInventory(
        source_id="s", dialect="postgres", schema_revision=7,
        tables=[
            AkumaInventoryTable("invoices", ["id", "org_id"], "public.invoices"),
            AkumaInventoryTable("empty", []),
        ],
    )
    assert call(client.get_schema_inventory("s%")).tables == []
    assert http.calls == [
        ("GET", PATH + "/suggestions?days=7", None), ("GET", PATH + "/suggestions", None),
        ("GET", PATH + "/schema-inventory", None), ("GET", PATH + "/schema-inventory", None),
    ]


def test_an_invalid_request_is_not_sent() -> None:
    http = _Http()
    client = AkumaClient(http)  # type: ignore[arg-type]
    for days in (0, -1, 31, 1.5, True, "7"):
        _refused("INVALID_REQUEST", client.list_suggestions, "s", days=days)
        _refused("INVALID_REQUEST", AsyncAkumaClient(client).list_suggestions, "s", days=days)
    for source_id in ("", ".", "..", "s/1", "s?", "s 1"):
        _refused("INVALID_REQUEST", client.list_suggestions, source_id)
        _refused("INVALID_REQUEST", client.get_schema_inventory, source_id)
    assert http.calls == []


@pytest.mark.parametrize(("path", "value"), [
    (("sourceId",), ""), (("since",), None), (("days",), 31), (("days",), "7"), (("days",), True),
    (("subjectsSuppressed",), True), (("subjectsSuppressed",), GONE), (("truncated",), 0),
    (("signals",), GONE), (("signals", 0), None), (("reasonTotals",), None),
    (("reasonTotals", 0, "events"), 0), (("reasonTotals", 0, "reason"), GONE),
    (("signals", 0, "events"), 0), (("signals", 0, "events"), 1.5),
    (("signals", 0, "reason"), " "), (("signals", 0, "schema"), ""),
    (("signals", 0, "table"), GONE), (("signals", 1, "column"), None),
    (("signals", 0, "detail"), GONE), (("signals", 0, "detail"), 1),
    (("signals", 0, "action"), ""), (("signals", 0, "lastSeenDay"), 1),
])
def test_malformed_suggestions_are_refused(path: tuple[Any, ...], value: Any) -> None:
    client = AkumaClient(_Http(_changed(SUGGESTIONS, path, value)))  # type: ignore[arg-type]
    _refused("INVALID_RESPONSE", client.list_suggestions, "s")


@pytest.mark.parametrize(("path", "value"), [
    (("sourceId",), 1), (("dialect",), ""), (("schemaRevision",), -1), (("schemaRevision",), GONE),
    (("tables",), None), (("tables", 0), None), (("tables", 0, "name"), GONE),
    (("tables", 0, "servedAs"), None), (("tables", 0, "servedAs"), ""),
    (("tables", 0, "columns"), None), (("tables", 0, "columns"), ["id", 1]),
    (("tables", 0, "columns"), [""]),
])
def test_a_malformed_inventory_is_refused(path: tuple[Any, ...], value: Any) -> None:
    client = AkumaClient(_Http(_changed(INVENTORY, path, value)))  # type: ignore[arg-type]
    _refused("INVALID_RESPONSE", client.get_schema_inventory, "s")


def test_a_reply_for_other_days_or_of_another_type_is_refused() -> None:
    client = AkumaClient(_Http(SUGGESTIONS, [], []))  # type: ignore[arg-type]
    _refused("INVALID_RESPONSE", client.list_suggestions, "s", days=1)
    _refused("INVALID_RESPONSE", client.list_suggestions, "s")
    _refused("INVALID_RESPONSE", client.get_schema_inventory, "s")


def test_set_schema_sends_the_policy_members_exactly_when_they_are_set() -> None:
    policy = AkumaTenantPolicyInput(
        "column_scope", tenant_column="org_id", tenant_value_type="text",
        allowed_tables=["public.invoices"],
    )
    http = _Http(
        {"status": "updated"}, {"status": "updated", "tenantPolicyRevision": 0},
        {"status": "updated", "tenantPolicyRevision": 12},
    )
    client = AkumaClient(http)  # type: ignore[arg-type]
    plain = client.set_schema([], "postgres", source_id="s")
    guarded = client.set_schema(
        [], "postgres", source_id="s", expected_tenant_policy_revision=0
    )
    replaced = client.set_schema(
        [], "postgres", source_id="s", expected_tenant_policy_revision=11, tenant_policy=policy
    )
    assert [r.tenant_policy_revision for r in (plain, guarded, replaced)] == [None, 0, 12]
    start: dict[str, Any] = {"dialect": "postgres", "tables": [], "sourceId": "s"}
    assert [body for _, _, body in http.calls] == [
        start, {**start, "expectedTenantPolicyRevision": 0},
        {**start, "expectedTenantPolicyRevision": 11, "tenantPolicy": {
            "mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text",
            "allowedTables": ["public.invoices"],
        }},
    ]


def test_set_schema_refuses_bad_members_and_keeps_a_conflict() -> None:
    http = _Http()
    client = AkumaClient(http)  # type: ignore[arg-type]
    for members in (
        {"expected_tenant_policy_revision": -1}, {"expected_tenant_policy_revision": True},
        {"expected_tenant_policy_revision": 1, "tenant_policy": {"mode": "column_scope"}},
        {"expected_tenant_policy_revision": 1,
         "tenant_policy": AkumaTenantPolicyInput("column_scope")},
    ):
        _refused("INVALID_REQUEST", client.set_schema, [], "postgres", source_id="s", **members)
    assert http.calls == []
    for revision in (-1, "1", True):
        client = AkumaClient(  # type: ignore[arg-type]
            _Http({"status": "updated", "tenantPolicyRevision": revision})
        )
        _refused("INVALID_RESPONSE", client.set_schema, [], "postgres", source_id="s")
    conflict = KaizenError("changed", status=409, data={
        "code": "tenant_policy_conflict", "currentRevision": 13,
    })
    client = AkumaClient(_Http(conflict))  # type: ignore[arg-type]
    with pytest.raises(KaizenError) as error:
        client.set_schema([], "postgres", source_id="s", expected_tenant_policy_revision=12)
    assert error.value is conflict
