import copy
import dataclasses
import json
from pathlib import Path

import pytest

from kaizen import (
    AkumaClarificationRef,
    AkumaClarificationReply,
    AkumaFollowUp,
    AkumaQueryExecution,
    KaizenError,
    answer_clarification,
    follow_up_from,
)
from kaizen.models import AkumaInteractiveQueryResponse, AkumaQueryResponse
from kaizen.services.akuma import AkumaClient

# The fixture is shared byte for byte with the server and the other SDKs.
CONTRACT = json.loads((Path(__file__).parent / "clarification_contract.json").read_text("utf-8"))
PLAIN = json.dumps(CONTRACT["reply"], separators=(",", ":"))
STORED = "77777777-7777-4777-8777-000000000001"
ASK = {"dialect": "postgres", "prompt": "Rows?"}


def named(cases):
    return pytest.mark.parametrize("case", cases, ids=[c["name"] for c in cases])


class Http:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def post(self, path, data):
        self.calls.append((path, data))
        return self.reply

    def request(self, method, path, data, extra_headers=None):
        self.calls.append((path, data))
        return self.reply


def client(reply=None):
    http = Http({"status": "abstained"} if reply is None else reply)
    return AkumaClient(http), http


def parse(reply):
    return client(reply)[0].query_interactive(**ASK)


def edited(before, after):
    assert PLAIN.count(before) == 1
    return json.loads(PLAIN.replace(before, after))


def refused(code, contains, call, *args, **kwargs):
    with pytest.raises(KaizenError) as error:
        call(*args, **kwargs)
    assert error.value.code == code and contains in str(error.value)


@named(CONTRACT["replies"])
def test_reply_contract(case):
    reply = edited(*case["replace"]) if "replace" in case else CONTRACT["reply"]
    if case["valid"]:
        assert parse(reply).clarification.options[0].ref.kind == "time_column"
    else:
        refused("INVALID_RESPONSE", "", parse, reply)


@named(CONTRACT["refs"])
def test_reference_contract(case):
    reply = copy.deepcopy(CONTRACT["reply"])
    reply["clarification"]["options"][0]["ref"] = case["ref"]
    if not case["valid"]:
        refused("INVALID_RESPONSE", "invalid stateless clarification", parse, reply)
        return
    members = dataclasses.asdict(parse(reply).clarification.options[0].ref)
    members["tenantSchema"] = members.pop("tenant_schema")
    assert {name: value for name, value in members.items() if value} == case["ref"]


@pytest.mark.parametrize(
    "ref",
    [
        {"kind": ["table"], "table": "public.invoices"},
        {"kind": "table", "table": "invoices", "tenantSchema": 1},
        {"kind": "table", "table": {"a": 1}},
        {"kind": None, "table": "public.invoices"},
    ],
)
def test_reference_member_types(ref):
    reply = copy.deepcopy(CONTRACT["reply"])
    reply["clarification"]["options"][0]["ref"] = ref
    refused("INVALID_RESPONSE", "invalid stateless clarification", parse, reply)


def test_null_empty_and_false_members_are_absent():
    reply = edited(
        '"column":"issued_at"',
        '"column":"issued_at","code":null,"name":"","tenantSchema":false',
    )
    assert parse(reply).clarification.options[0].ref == AkumaClarificationRef(
        kind="time_column", table="public.invoices", column="issued_at"
    )


def test_other_clarifications_are_as_they_were():
    reply = copy.deepcopy(CONTRACT["reply"])
    reply["clarification"].update(
        kind="llm", clarificationToken=STORED, options=[{"id": i, "label": i} for i in "abcd"]
    )
    options = parse(reply).clarification.options
    assert [option.ref for option in options] == [None] * 4


def arguments(request):
    """The keyword arguments that send a request of the fixture."""
    request = dict(request)
    if "maxRows" in request:
        request["max_rows"] = request.pop("maxRows")
    if "execution" in request:
        request["execution"] = AkumaQueryExecution(row_probe=request["execution"]["rowProbe"])
    if "followUp" in request:
        prior = request.pop("followUp")
        request["follow_up"] = AkumaFollowUp(
            prior["priorQuestion"], prior["priorSql"], prior["receipt"]
        )
    return request


@named(CONTRACT["answers"])
def test_answer_contract(case):
    request = arguments(case["request"])
    before = copy.deepcopy(request)
    reply = parse(CONTRACT["reply"])
    akuma, http = client()
    answer = answer_clarification(request, reply, case["optionId"])
    akuma.query_interactive(**answer)
    # query_interactive always sends a mode.
    body = {"mode": "sql-only", **case["body"]}
    assert http.calls == [("/v1/akuma/queries/interactive", body)]
    assert request == before
    again = answer_clarification(answer, reply, "o2")
    assert again["clarification_reply"].option_id == "o2"
    assert answer["clarification_reply"].option_id == case["optionId"]


def test_answer_refuses_what_it_cannot_answer():
    reply = parse(CONTRACT["reply"])
    stored = copy.deepcopy(reply)
    stored.clarification.clarification_token = STORED
    refused("INVALID_REQUEST", "consume_clarification", answer_clarification, ASK, stored, "o1")
    for option in ("o3", "", None):
        refused("INVALID_REQUEST", "option_id", answer_clarification, ASK, reply, option)
    for other in (
        dataclasses.replace(reply, status="completed"),
        AkumaInteractiveQueryResponse(status="needs_clarification"),
    ):
        refused("INVALID_REQUEST", "needs a clar", answer_clarification, ASK, other, "o1")
    for request in ({}, {**ASK, "prompt": " "}):
        refused("INVALID_REQUEST", "request that led", answer_clarification, request, reply, "o1")


@pytest.mark.parametrize("token", ["kzc_v1.test.test", " kzc_v1.test.test", "kzc_v1."])
def test_consume_refuses_a_stateless_token(token):
    akuma, http = client()
    consume = akuma.consume_clarification
    refused("INVALID_REQUEST", "answer_clarification", consume, token, "o1", "k")
    assert http.calls == []


def completed(**changes):
    members = {
        "status": "completed",
        "result": AkumaQueryResponse(sql=" SELECT 1\n"),
        "receipt": "kzr_v1.test.test",
        **changes,
    }
    return AkumaInteractiveQueryResponse(**members)


def test_follow_up_copies_the_earlier_turn_unchanged():
    assert follow_up_from(completed(), " Revenue? ") == AkumaFollowUp(
        prior_question=" Revenue? ", prior_sql=" SELECT 1\n", receipt="kzr_v1.test.test"
    )


@pytest.mark.parametrize(
    ("changes", "question", "contains"),
    [
        ({"status": "rejected"}, "Q", "completed"),
        ({"result": None}, "Q", "completed"),
        ({"result": AkumaQueryResponse(sql=" ")}, "Q", "completed"),
        ({"receipt": None}, "Q", 'receipts="signed"'),
        ({}, " ", "question"),
    ],
)
def test_follow_up_refusals(changes, question, contains):
    refused("INVALID_REQUEST", contains, follow_up_from, completed(**changes), question)


def test_members_are_sent_only_when_they_are_set():
    akuma, http = client()
    akuma.query_interactive(**ASK)
    akuma.query_interactive(
        **ASK,
        clarifications="stateless",
        clarification_reply=AkumaClarificationReply("kzc_v1.test.test", "o1"),
        follow_up=AkumaFollowUp("Q", "SELECT 1", "kzr_v1.test.test"),
    )
    plain = {**ASK, "mode": "sql-only"}
    assert [body for _, body in http.calls] == [
        plain,
        {
            **plain,
            "clarifications": "stateless",
            "clarificationReply": {"token": "kzc_v1.test.test", "optionId": "o1"},
            "followUp": {
                "priorQuestion": "Q", "priorSql": "SELECT 1", "receipt": "kzr_v1.test.test",
            },
        },
    ]
