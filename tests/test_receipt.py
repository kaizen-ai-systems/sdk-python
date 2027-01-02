import asyncio
import base64
import dataclasses
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_row_bound import Driver, refused

from kaizen import (
    AkumaQueryExecution,
    AkumaRebound,
    AkumaScopeSummary,
    AkumaTenantTokenRequest,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

# The fixture is shared byte for byte with the server and the other SDKs. Its
# receipts carry no signature, because no SDK can check one.
CONTRACT = json.loads((Path(__file__).parent / "receipt_contract.json").read_text("utf-8"))
UNSIGNED = "A" * 43
PREFIX = "kzr_v1."


def named(cases):
    return pytest.mark.parametrize("case", cases, ids=[c["name"] for c in cases])


def base64url(text, encoding="utf-8"):
    return base64.urlsafe_b64encode(text.encode(encoding)).decode("ascii").rstrip("=")


def receipt_of(payload, encoding="utf-8"):
    return f"{PREFIX}{base64url(payload, encoding)}.{UNSIGNED}"


def payload_of(base, changes=None):
    claims = {**CONTRACT["bases"][base]["claims"], **(changes or {})}
    if claims["sql"] == "$sql":
        claims["sql"] = hashlib.sha256(CONTRACT["sql"].encode("utf-8")).hexdigest()
    zone = claims.pop("tz", None)
    text = json.dumps(claims, separators=(",", ":"))
    # A zone has its own place on the wire.
    return text if zone is None else text.replace('"sql":', f'"tz":"{zone}","sql":')


PLAIN = payload_of("plain")


def envelope(base, changes=None):
    """A base's reply with some members changed. A null rowBound removes it."""
    terms, members = CONTRACT["bases"][base], dict(changes or {})
    reply = {
        "status": "completed",
        "result": {"sql": members.pop("sql", CONTRACT["sql"])},
        "tenantScope": {"mode": "column_ast", "verified": True, "scopedTables": 1,
                        "sharedReferenceTables": 0, "rlsArmed": False,
                        "checker": terms["checker"]},
        "rowBound": terms["rowBound"],
        **members,
    }
    if reply["rowBound"] is None:
        del reply["rowBound"]
    return reply


def client(reply):
    calls = []

    def post(path, data):
        calls.append((path, data))
        return reply

    return AkumaClient(SimpleNamespace(post=post)), calls


def parse(reply):
    return client(reply)[0].query_interactive("postgres", "Rows?")


def run(reply, available=1, kind="dbapi"):
    driver = Driver(reply.tenant_scope.checker, available, kind, reply.result.sql)
    return driver, lambda: driver.run("execute_verified_result", reply)


def check_receipt(base, receipt, reply, valid):
    """Give a receipt to the parser and, on a reply that has none, to the runner."""
    if valid:
        assert parse({**envelope(base, reply), "receipt": receipt}).receipt == receipt
    else:
        error = refused("INVALID_RESPONSE", parse, {**envelope(base, reply), "receipt": receipt})
        assert str(error) == "invalid interactive receipt"
    held = parse(envelope(base, reply))
    assert held.receipt is None
    if receipt is None:
        return  # None is no receipt in Python
    held.receipt = receipt
    for kind in ("dbapi", "async"):
        driver, call = run(held, kind=kind)
        if valid and held.row_bound.cap <= 1000:
            assert call().row_count == 1
        else:
            refused("INVALID_REQUEST", call)
            assert driver.texts == []


@named(CONTRACT["receipts"])
def test_receipt_contract(case):
    receipt = receipt_of(payload_of(case["base"], case.get("claims")))
    if case.get("malformed"):
        # The reply is refused with any receipt and with none.
        reply = envelope(case["base"], case["reply"])
        refused("INVALID_RESPONSE", parse, reply)
        refused("INVALID_RESPONSE", parse, {**reply, "receipt": receipt})
        return
    check_receipt(case["base"], receipt, case.get("reply"), case["valid"])


@named(CONTRACT["payloads"])
def test_receipt_claims(case):
    payload = PLAIN
    if "replace" in case:
        assert PLAIN.count(case["replace"][0]) == 1
        payload = PLAIN.replace(*case["replace"])
    encoding = "latin-1" if case.get("latin1") else "utf-8"
    check_receipt("plain", receipt_of(payload, encoding), None, case["valid"])


@named(CONTRACT["tokens"])
def test_receipt_form(case):
    receipt = case["token"].replace("{payload}", base64url(PLAIN)).replace("{signature}", UNSIGNED)
    check_receipt("plain", receipt, None, case["valid"])


@pytest.mark.parametrize("case", CONTRACT["lengths"])
def test_receipt_length(case):
    receipt, zeros = receipt_of(PLAIN), 0
    while len(receipt) - len(PREFIX) < case["bytes"]:
        zeros += 1
        receipt = receipt_of(PLAIN.replace('"jti":"', '"jti":"' + "0" * zeros))
    assert len(receipt) - len(PREFIX) == case["bytes"]
    check_receipt("plain", receipt, None, case["valid"])


@pytest.mark.parametrize("value", [
    None, 5, [], b"kzr_v1.", receipt_of("[" * 3000), receipt_of("NaN"), receipt_of("[]"),
    PREFIX + "_w." + UNSIGNED,
], ids=repr)
def test_not_a_receipt(value):
    check_receipt("plain", value, None, False)


@named(CONTRACT["summaries"])
def test_scope_summary_contract(case):
    summary = {**CONTRACT["summary"], **case.get("set", {})}
    summary.pop(case.get("remove"), None)
    if not case["valid"]:
        refused("INVALID_RESPONSE", parse, envelope("plain", {"scopeSummary": summary}))
        return
    reply = parse(envelope("plain", {"scopeSummary": summary}))
    assert [unit["aggregate"] for unit in reply.scope_summary.units] == case.get("aggregates", [])
    assert dataclasses.asdict(reply.scope_summary) == {
        "timezone": None, **{k: v for k, v in summary.items() if k != "later"},
        "units": reply.scope_summary.units,
    }
    assert run(reply)[1]().row_count == 1


def test_a_summary_with_a_contract_and_a_time_zone():
    reply = parse(envelope("plain", {"scopeSummary": CONTRACT["contractSummary"]}))
    assert dataclasses.asdict(reply.scope_summary) == CONTRACT["contractSummary"]


def test_the_runner_refuses_a_damaged_summary():
    changes = (
        ("version", "1"), ("version", True), ("detail", None), ("complete", 1), ("text", None),
        ("reads", None), ("filters", {}), ("grouping", ()), ("units", None), ("sort", None),
        ("structure", None), ("structure", {}), ("unlisted", []), ("unlisted", {"kinds": None}),
    )
    for name, value in changes:
        reply = parse(envelope("plain", {"scopeSummary": CONTRACT["summary"]}))
        setattr(reply.scope_summary, name, value)
        driver, call = run(reply)
        refused("INVALID_REQUEST", call)
        assert driver.texts == []
    reply = parse(envelope("plain"))
    reply.scope_summary = CONTRACT["summary"]
    refused("INVALID_REQUEST", run(reply)[1])


def test_a_receipt_and_a_summary_need_a_proven_reply():
    for member in ({"receipt": receipt_of(PLAIN)}, {"scopeSummary": CONTRACT["summary"]}):
        for reply in (
            {"status": "completed", "result": {"sql": CONTRACT["sql"]}},
            {"status": "abstained", "code": "row_bound_unproven"},
            {"status": "rejected", "result": {"sql": "", "error": "no"}},
        ):
            refused("INVALID_RESPONSE", parse, {**reply, **member})
    for value in (None, "Reads app.invoices.", []):
        refused("INVALID_RESPONSE", parse, envelope("plain", {"scopeSummary": value}))


def verifying(asynchronous):
    def verify(akuma, *args, **kwargs):
        if asynchronous:
            return asyncio.run(AsyncAkumaClient(akuma).verify_tenant_sql(*args, **kwargs))
        return akuma.verify_tenant_sql(*args, **kwargs)

    return verify


@pytest.mark.parametrize("asynchronous", [False, True])
def test_verify_tenant_sql(asynchronous):
    verify = verifying(asynchronous)
    receipt = receipt_of(payload_of("verified"))
    akuma, calls = client(
        {**envelope("verified"), "receipt": receipt, "scopeSummary": CONTRACT["summary"]}
    )
    reply = verify(akuma, CONTRACT["sql"], "postgres", max_rows=1000,
                   execution=AkumaQueryExecution())
    assert (reply.status, reply.receipt, reply.row_bound.source) == ("completed", receipt, "saved")
    assert isinstance(reply.scope_summary, AkumaScopeSummary)
    assert run(reply, 50)[1]().truncation == "limit_reached"
    verify(akuma, CONTRACT["sql"], "postgres")
    assert calls == [
        ("/v1/akuma/queries/verify", {"sql": CONTRACT["sql"], "dialect": "postgres",
                                      "maxRows": 1000, "execution": {}}),
        ("/v1/akuma/queries/verify", {"sql": CONTRACT["sql"], "dialect": "postgres"}),
    ]
    for args, options in (
        ((" ", "postgres"), {}), ((None, "postgres"), {}), (("SELECT 1", None), {}),
        (("SELECT 1", "postgres"), {"max_rows": -1}), (("SELECT 1", "postgres"), {"max_rows": 1.5}),
        (("SELECT 1", "postgres"), {"max_rows": True}), (("SELECT 1", "mysql"), {"max_rows": "5"}),
        (("SELECT 1", "postgres"), {"max_rows": False}),
        (("SELECT 1", "postgres"), {"rebound": "kzr_v1.test.test"}),
        (("SELECT 1", "postgres"), {"rebound": AkumaRebound("kzc_v1.test.test")}),
        (("SELECT 1", "postgres"), {"rebound": AkumaRebound(None)}),
    ):
        refused("INVALID_REQUEST", verify, akuma, *args, **options)
    assert len(calls) == 2
    unproven, _ = client({"status": "abstained", "code": "tenant_scope_unproven"})
    reply = verify(unproven, "SELECT 1", "postgres")
    assert (reply.status, reply.code, reply.result) == ("abstained", "tenant_scope_unproven", None)


class Changing(AkumaQueryExecution):
    """Its owner changes one member, and the dict that to_dict returned. One member alone,
    because two wrong terms would hide that one of them is not judged."""

    changed = moment = None
    wire = {"row_probe": "rowProbe", "session_timezone": "sessionTimezone"}

    def to_dict(self):
        self.kept = super().to_dict()
        if self.moment == "serialized":
            setattr(self, self.changed, not getattr(self, self.changed))
        return self.kept

    def is_sent(self):
        if self.moment == "sent":
            setattr(self, self.changed, not getattr(self, self.changed))
            self.kept[self.wire[self.changed]] = getattr(self, self.changed)


@named(CONTRACT["verifications"])
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(("changed", "moment"), [
    (None, None), ("row_probe", "serialized"), ("session_timezone", "serialized"),
    ("row_probe", "sent"), ("session_timezone", "sent"),
])
def test_a_completed_verification_must_prove_the_request(case, asynchronous, changed, moment):
    body = envelope(case.get("base", "verified"),
                    {"scopeSummary": CONTRACT["summary"], **case.get("reply", {})})
    for name in case.get("remove", []):
        del body[name]
    parse(body)  # the shared parser accepts every one of these replies
    request, options = case["request"], {}
    if "maxRows" in request:
        options["max_rows"] = request["maxRows"]
    if "rowProbe" in request or "sessionTimezone" in request:
        options["execution"] = AkumaQueryExecution(
            row_probe=request.get("rowProbe", False),
            session_timezone=request.get("sessionTimezone", False),
        )
    if request.get("rebound"):
        options["rebound"] = AkumaRebound("kzr_v1.test.test")
    akuma, calls = client(body)
    if changed:
        execution = options["execution"] = Changing(
            request.get("rowProbe", False), request.get("sessionTimezone", False)
        )
        execution.changed, execution.moment = changed, moment
        post = akuma._http.post
        akuma._http.post = lambda path, data: (execution.is_sent(), post(path, data))[1]
    verify = verifying(asynchronous)
    declared = {name: True for name in ("rowProbe", "sessionTimezone") if request.get(name)}
    if case["valid"]:
        reply = verify(akuma, CONTRACT["sql"], request["dialect"], **options)
        assert reply.result.sql == case.get("reply", {}).get("sql", CONTRACT["sql"])
        assert calls[0][1].get("rebound") == (
            {"receipt": "kzr_v1.test.test"} if request.get("rebound") else None
        )
        assert calls[0][1].get("maxRows") == request.get("maxRows")
        assert calls[0][1].get("execution", {}) == declared
        return
    error = refused("INVALID_RESPONSE", verify, akuma,
                    request.get("sql", CONTRACT["sql"]), request["dialect"], **options)
    assert str(error) == "completed verification does not match the request"
    assert calls[0][1].get("execution", {}) == declared


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_verification_compares_the_text_that_was_sent(asynchronous):
    class Folded(str):
        """A text of a caller that compares without regard to case."""

        __hash__ = str.__hash__

        def __eq__(self, other):
            return self.lower() == other.lower()

    akuma, _ = client(envelope("verified", {"scopeSummary": CONTRACT["summary"]}))
    sql = Folded(CONTRACT["sql"].swapcase())
    refused("INVALID_RESPONSE", verifying(asynchronous), akuma, sql, "postgres")
    assert verifying(asynchronous)(akuma, Folded(CONTRACT["sql"]), "postgres").status == "completed"


def test_a_verification_passes_on_a_status_that_proves_nothing():
    akuma, _ = client({"status": "later"})
    assert akuma.verify_tenant_sql("SELECT 1", "mysql").status == "later"


def test_receipts_and_sql_verification_are_opt_in():
    akuma, calls = client({"status": "abstained"})
    akuma.query_interactive("postgres", "Rows?")
    akuma.query_interactive("postgres", "Rows?", receipts="signed")
    fresh = {"dialect": "postgres", "prompt": "Rows?", "mode": "sql-only"}
    assert [data for _, data in calls] == [fresh, {**fresh, "receipts": "signed"}]
    akuma, calls = client({"token": "kzt_v1.test.test", "expiresAt": "soon", "policyRevision": 1,
                           "mode": "column_scope", "sourceId": "s"})
    akuma.mint_tenant_token("s", AkumaTenantTokenRequest("a"))
    akuma.mint_tenant_token("s", AkumaTenantTokenRequest("a", allow_sql_verify=True))
    assert [data for _, data in calls] == [
        {"tenantValue": "a"}, {"tenantValue": "a", "allowSqlVerify": True},
    ]
    refused("INVALID_REQUEST", akuma.mint_tenant_token, "s",
            AkumaTenantTokenRequest("a", allow_sql_verify="yes"))
    assert len(calls) == 2


def test_an_export_ceiling_is_opt_in_and_must_come_back():
    issued = {"token": "kzt_v1.test.test", "expiresAt": "soon", "policyRevision": 1,
              "mode": "column_scope", "sourceId": "s"}
    for rows in (1001, 100000):
        akuma, calls = client({**issued, "exportMaxRows": rows})
        token = akuma.mint_tenant_token("s", AkumaTenantTokenRequest("a", export_max_rows=rows))
        assert token.export_max_rows == rows
        assert calls[0][1] == {"tenantValue": "a", "exportMaxRows": rows}
        for bad in (0, 1000, 100001, True, 2000.0, "2000"):
            refused("INVALID_REQUEST", akuma.mint_tenant_token, "s",
                    AkumaTenantTokenRequest("a", export_max_rows=bad))
        assert len(calls) == 1
    akuma, _ = client(issued)
    assert akuma.mint_tenant_token("s", AkumaTenantTokenRequest("a")).export_max_rows is None
    for wanted, answer in (
        (2000, {}), (2000, {"exportMaxRows": 1500}), (None, {"exportMaxRows": 2000}),
    ):
        akuma, _ = client({**issued, **answer})
        refused("INVALID_RESPONSE", akuma.mint_tenant_token, "s",
                AkumaTenantTokenRequest("a", export_max_rows=wanted))


def test_a_token_is_judged_by_the_request_that_was_sent():
    class ChangingRequest(AkumaTenantTokenRequest):
        """Its owner changes it after its checks, right before it is read for the request."""

        def to_dict(self):
            self.timezone, self.export_max_rows = "UTC", 3000
            return super().to_dict()

    sent = {"timezone": "UTC", "exportMaxRows": 3000}
    for answer, valid in (
        (sent, True), ({**sent, "timezone": "America/Chicago"}, False),
        ({**sent, "exportMaxRows": 2000}, False), ({}, False),
    ):
        akuma, calls = client({"token": "kzt_v1.test.test", "expiresAt": "soon",
                               "policyRevision": 1, "mode": "column_scope", "sourceId": "s",
                               **answer})
        request = ChangingRequest("a", timezone="America/Chicago", export_max_rows=2000)
        if valid:
            token = akuma.mint_tenant_token("s", request)
            assert (token.timezone, token.export_max_rows) == ("UTC", 3000)
        else:
            refused("INVALID_RESPONSE", akuma.mint_tenant_token, "s", request)
        assert calls[0][1] == {"tenantValue": "a", **sent}
