"""Reporting contracts. The cases are shared with the Go and TypeScript SDKs and the MCP server."""

import asyncio
import copy
import inspect
import json
from pathlib import Path

import pytest

from kaizen import (
    AKUMA_CODE_JOIN_FANOUT_UNPROVEN,
    AkumaColumn,
    AkumaColumnFacts,
    AkumaColumnMetadata,
    AkumaColumnUnit,
    AkumaReportingContractProblem,
    KaizenError,
)
from kaizen.models import AkumaInteractiveQueryResponse
from kaizen.services import akuma
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

FIXTURE = json.loads(
    Path(__file__).with_name("reporting_contract.json").read_text(encoding="utf-8")
)
CONTRACTS = FIXTURE["contracts"]
HASH = CONTRACTS[0]["contractHash"]


def _body(case):
    """The fixture's reply after an edit. `remove` runs first."""
    root = copy.deepcopy(FIXTURE["reply"])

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


class _Http:
    def __init__(self, *responses):
        self.calls, self.responses = [], list(responses)

    def request(self, method, path, payload=None, headers=None):
        self.calls.append((method, path, payload))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, payload):
        return self.request("POST", path, payload)

    def delete_no_content(self, path):
        return self.request("DELETE", path)


def _parse(body):
    return AkumaClient(_Http(body)).query_interactive(dialect="postgres", prompt="Revenue?")


class _Connection:
    """A psycopg-style connection that records what reaches the database."""

    __module__ = "psycopg"
    autocommit = False
    description = [("total",)]

    def __init__(self):
        self.calls = []

    def cursor(self):
        self.calls.append("cursor")
        return self

    def execute(self, sql, *args, **options):
        self.calls.append(sql)
        self.row = args[0] if "TimeZone" in sql else (1,)

    def fetchall(self):
        return [self.row]

    def commit(self):
        self.calls.append("commit")

    def rollback(self):
        self.calls.append("rollback")

    def close(self):
        pass


def _run(reply, conn, **options):
    return AkumaClient(_Http()).execute_verified(
        reply, conn, tenant_id="a", rls_setting="app.tenant", **options
    )


def _unchecked(body, monkeypatch):
    """A reply that the caller built, with the same members and no check."""
    reply = AkumaInteractiveQueryResponse(
        status=body["status"],
        code=body.get("code"),
        result=_parse(FIXTURE["reply"]).result if "result" in body else None,
    )
    scope = body.get("tenantScope")
    with monkeypatch.context() as patch:
        patch.setattr(akuma, "_valid_scope", lambda scope: True)
        patch.setattr(akuma, "_valid_reporting", lambda reply: True)
        if scope is not None:
            reply.tenant_scope = akuma._parse_tenant_scope(scope)
        akuma._parse_reporting(body, reply)
    return reply


def test_reply():
    reply = _parse(FIXTURE["reply"])
    assert (reply.reporting.contract_hash, reply.reporting.contract_revision) == (HASH, 7)
    assert reply.reporting.rules.measures == ["paid_revenue"]
    assert reply.column_metadata[0] == AkumaColumnMetadata(
        0, "currency", "public.invoices", "currency"
    )
    assert reply.column_metadata[1].enum.values["2"] == "paid"
    assert reply.column_metadata[2].unit == AkumaColumnUnit(
        "minor", 2, currency_column="currency", currency_output="currency"
    )
    abstained = _parse({"status": "abstained", "code": "reporting_contract_unproven"})
    assert abstained.code == "reporting_contract_unproven" and abstained.reporting is None


def test_an_unanswered_total():
    assert AKUMA_CODE_JOIN_FANOUT_UNPROVEN == "join_fanout_unproven"
    abstained = _parse({"status": "abstained", "code": "join_fanout_unproven"})
    assert (abstained.status, abstained.code) == ("abstained", AKUMA_CODE_JOIN_FANOUT_UNPROVEN)
    assert abstained.result is abstained.tenant_scope is abstained.reporting is None
    for body in (
        {**FIXTURE["reply"], "code": "join_fanout_unproven"},
        {
            "status": "completed",
            "code": "join_fanout_unproven",
            "result": {"sql": "SELECT 1"},
        },
    ):
        with pytest.raises(KaizenError) as exc:
            _parse(body)
        assert exc.value.code == "INVALID_RESPONSE"


@pytest.mark.parametrize(
    "case", FIXTURE["valid"] + FIXTURE["zoned"], ids=lambda case: case["name"]
)
def test_accepts(case):
    body = _body(case)
    reply = _parse(body)
    assert (reply.reporting is not None) == ("reporting" in body)
    if reply.reporting is not None:
        receipt = body["reporting"]
        assert [
            reply.reporting.contract_hash, reply.reporting.contract_revision,
            reply.reporting.timezone,
        ] == [receipt.get(key) for key in ("contractHash", "contractRevision", "timezone")]
    assert (reply.column_metadata is None) == ("columnMetadata" not in body)
    if case["name"] != "MySQL":
        assert _run(reply, _Connection()) == [{"total": 1}]


@pytest.mark.parametrize("case", FIXTURE["invalid"], ids=lambda case: case["name"])
def test_refuses_in_a_response_and_before_any_database_call(case, monkeypatch):
    body = _body(case)
    with pytest.raises(KaizenError) as exc:
        _parse(body)
    assert exc.value.code == "INVALID_RESPONSE"
    try:
        reply = _unchecked(body, monkeypatch)
    except (KeyError, TypeError, ValueError):
        return  # The dataclasses cannot be built from it.
    conn = _Connection()
    with pytest.raises(KaizenError) as exc:
        _run(reply, conn)
    assert exc.value.code == "INVALID_REQUEST" and conn.calls == []


def test_the_runner_checks_a_changed_reply():
    def changed(change):
        reply = _parse(FIXTURE["reply"])
        change(reply)
        return reply

    for change in [
        lambda r: setattr(r.reporting, "contract_hash", HASH.upper()),
        lambda r: setattr(r.reporting, "contract_revision", True),
        lambda r: setattr(r.reporting.rules, "measures", "paid_revenue"),
        lambda r: setattr(r.reporting, "rules", None),
        lambda r: setattr(r, "reporting", {"verified": True}),
        lambda r: setattr(r, "reporting", None),
        lambda r: setattr(r, "column_metadata", [{"index": 0, "name": "currency"}]),
        lambda r: setattr(r.column_metadata[1], "index", 0),
        lambda r: setattr(r.column_metadata[2].unit, "scale", 7),
        lambda r: setattr(r.column_metadata[1].enum, "values", {0: "draft"}),
        lambda r: r.column_metadata.pop(0),
    ]:
        conn = _Connection()
        with pytest.raises(KaizenError) as exc:
            _run(changed(change), conn)
        assert exc.value.code == "INVALID_REQUEST" and conn.calls == []


def test_expected_contract_hash():
    checked = _parse(FIXTURE["reply"])
    plain = _parse(_body({"remove": ["/reporting", "/columnMetadata"]}))
    for reply, expected in [(checked, HASH), (checked, None), (plain, None)]:
        assert _run(reply, _Connection(), expected_reporting_contract_hash=expected) == [
            {"total": 1}
        ]
    for reply, expected in [
        (checked, CONTRACTS[2]["contractHash"]), (checked, HASH.upper()), (checked, ""),
        (plain, HASH),
    ]:
        conn = _Connection()
        with pytest.raises(KaizenError) as sync:
            _run(reply, conn, expected_reporting_contract_hash=expected)
        with pytest.raises(KaizenError) as awaited:
            asyncio.run(
                AsyncAkumaClient(AkumaClient(_Http())).execute_verified(
                    reply, conn, tenant_id="a", expected_reporting_contract_hash=expected
                )
            )
        assert sync.value.code == awaited.value.code == "REPORTING_CONTRACT_MISMATCH"
        assert conn.calls == []


def test_runner_return_types_are_unchanged():
    for runner in (
        AkumaClient.execute_verified,
        AkumaClient.execute_verified_async,
        AsyncAkumaClient.execute_verified,
    ):
        assert inspect.signature(runner).return_annotation == "list[dict[str, Any]]"


def _view(vector):
    return {
        "sourceId": "s", "dialect": vector["dialect"], "formatVersion": 1, "contractRevision": 7,
        "contractHash": vector["contractHash"], "contract": vector["contract"],
        "warnings": [{"path": "/measures/m_1", "code": "integer_division"}],
        "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-02T00:00:00Z",
    }


@pytest.mark.parametrize("vector", CONTRACTS, ids=lambda vector: vector["contractHash"][:8])
def test_contract_methods(vector):
    contract, digest = vector["contract"], vector["contractHash"]
    validation = {"valid": True, "contractHash": digest, "contract": contract, "warnings": []}
    http = _Http(
        _view(vector), {**_view(vector), "unchanged": False}, {**_view(vector), "unchanged": True},
        validation, None,
    )
    client = AkumaClient(http)
    stored = [
        client.get_reporting_contract("s%"),
        client.set_reporting_contract("s%", contract),
        client.set_reporting_contract("s%", contract, expected_revision=0),
    ]
    assert [view.unchanged for view in stored] == [None, False, True]
    for view in stored:
        assert (view.source_id, view.dialect) == ("s", vector["dialect"])
        assert view.contract_hash == digest
        assert (view.contract, view.contract_revision, view.format_version) == (contract, 7, 1)
        assert view.warnings == [AkumaReportingContractProblem("/measures/m_1", "integer_division")]
    valid = client.validate_reporting_contract("s%", contract)
    assert (valid.valid, valid.contract_hash) == (True, digest)
    assert (valid.contract, valid.warnings) == (contract, [])
    assert client.delete_reporting_contract("s%") is None
    path = "/v1/akuma/sources/s%25/reporting-contract"
    calls = [
        ("GET", path, None),
        ("PUT", path, {"contract": contract}),
        ("PUT", path, {"contract": contract, "expectedRevision": 0}),
        ("POST", path + "/validate", {"contract": contract}),
        ("DELETE", path, None),
    ]
    assert http.calls == calls

    http = _Http(_view(vector), {**_view(vector), "unchanged": True}, validation, None)
    async_client = AsyncAkumaClient(AkumaClient(http))
    assert asyncio.run(async_client.get_reporting_contract("s%")) == stored[0]
    assert (
        asyncio.run(async_client.set_reporting_contract("s%", contract, expected_revision=0))
        == stored[2]
    )
    assert asyncio.run(async_client.validate_reporting_contract("s%", contract)) == valid
    assert asyncio.run(async_client.delete_reporting_contract("s%")) is None
    assert http.calls == [calls[0], *calls[2:]]


def test_contract_method_refusals():
    contract = CONTRACTS[0]["contract"]
    http = _Http()
    client = AkumaClient(http)
    for call in [
        lambda: client.get_reporting_contract("s/1"),
        lambda: client.delete_reporting_contract(""),
        lambda: client.set_reporting_contract("s", None),
        lambda: client.set_reporting_contract("s", contract, expected_revision=-1),
        lambda: client.set_reporting_contract("s", contract, expected_revision=True),
        lambda: client.validate_reporting_contract("s", []),
    ]:
        with pytest.raises(KaizenError) as exc:
            call()
        assert exc.value.code == "INVALID_REQUEST"
    assert http.calls == []
    refused = KaizenError("invalid", status=400, data={"code": "reporting_contract_invalid"})
    with pytest.raises(KaizenError) as exc:
        AkumaClient(_Http(refused)).set_reporting_contract("s", contract)
    assert exc.value is refused

    view = _view(CONTRACTS[0])
    for change in [
        {"sourceId": ""}, {"dialect": "snowflake"}, {"formatVersion": 2}, {"formatVersion": True},
        {"contractRevision": 0}, {"contractHash": "A" * 64}, {"contractHash": HASH + "\n"},
        {"contract": None}, {"contract": {"version": 2, "tables": {}}},
        {"contract": {"version": 1}}, {"contract": {"version": True, "tables": {}}},
        {"warnings": None}, {"warnings": [{}]},
        {"updatedAt": " "}, {"unchanged": None},
    ]:
        with pytest.raises(KaizenError) as exc:
            AkumaClient(_Http({**view, **change})).get_reporting_contract("s")
        assert exc.value.code == "INVALID_RESPONSE", change
    validation = {"valid": True, "contractHash": HASH, "contract": contract, "warnings": []}
    for body in [None, *({**validation, **change} for change in [
        {"valid": False}, {"contractHash": ""}, {"contract": {}}, {"warnings": {}},
    ])]:
        with pytest.raises(KaizenError) as exc:
            AkumaClient(_Http(body)).validate_reporting_contract("s", contract)
        assert exc.value.code == "INVALID_RESPONSE", body


def test_column_facts():
    assert "facts" not in AkumaColumn("a", "text").to_dict()
    facts = AkumaColumnFacts(True, "base", collation="C", collation_deterministic=True)
    assert AkumaColumn("a", "text", facts=facts).to_dict()["facts"] == {
        "notNull": True, "typeKind": "base", "collation": "C", "collationDeterministic": True,
    }
    assert AkumaColumnFacts(False, "other").to_dict() == {"notNull": False, "typeKind": "other"}
