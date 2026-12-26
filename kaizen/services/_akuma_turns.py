"""Stateless clarifications and follow-ups of tenant queries.

Invariants:
 1. The API keeps nothing between two tenant turns. The helpers only copy what
    the caller kept into the next request, and send nothing themselves.
 2. A kzc_v1. token never reaches the stateful consume call, and no other token
    reaches a stateless answer.
 3. A clarification that does not have the full form is refused at parse, so a
    caller never shows a choice that it cannot name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..errors import KaizenError
from ..models import (
    AkumaClarification,
    AkumaClarificationRef,
    AkumaClarificationReply,
    AkumaFollowUp,
    AkumaInteractiveQueryResponse,
)

_STATELESS = "tenant_stateless"
_IDENTIFIER = "[A-Za-z_][A-Za-z0-9_]{0,62}"
_TOKEN = re.compile(r"kzc_v1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_NAME = re.compile(_IDENTIFIER)
_QUALIFIED = re.compile(rf"{_IDENTIFIER}\.{_IDENTIFIER}")
_MEASURE = re.compile("[a-z][a-z0-9_]{0,47}")
_CODE = re.compile("[A-Za-z0-9_.:+-](?:[A-Za-z0-9_.:+ -]{0,62}[A-Za-z0-9_.:+-])?")


def _invalid(message: str) -> KaizenError:
    return KaizenError(message, code="INVALID_REQUEST")


def _text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def is_stateless_token(token: str) -> bool:
    """Whether a token belongs to a stateless clarification."""
    return token.strip().startswith("kzc_v1.")


def parse_clarification_ref(value: Any) -> AkumaClarificationRef | None:
    """The reference of an option, or None when it does not have exactly the
    members of its kind. A member that this version does not know is ignored."""
    if not isinstance(value, dict):
        return None
    members = {name: value.get(name) for name in ("table", "column", "code", "name")}
    own_schema = value.get("tenantSchema")
    if any(member is not None and not isinstance(member, str) for member in members.values()):
        return None
    if own_schema is not None and not isinstance(own_schema, bool):
        return None
    table, column, code, name = (member or "" for member in members.values())
    ref = AkumaClarificationRef(
        kind=value.get("kind", ""),
        table=table or None,
        tenant_schema=bool(own_schema),
        column=column or None,
        code=code or None,
        name=name or None,
    )
    if ref.kind == "measure":
        alone = not (own_schema or table or column or code)
        return ref if alone and _MEASURE.fullmatch(name) else None
    if name or not (_NAME if own_schema else _QUALIFIED).fullmatch(table):
        return None
    if ref.kind == "table":
        valid = not column and not code
    elif ref.kind in ("column", "time_column"):
        valid = bool(_NAME.fullmatch(column)) and not code
    elif ref.kind == "enum_value":
        valid = bool(_NAME.fullmatch(column) and _CODE.fullmatch(code)) and "--" not in code
    else:
        valid = False
    return ref if valid else None


def valid_stateless_form(clarification: AkumaClarification) -> bool:
    """Whether a clarification that the interactive parser accepted is an ordinary
    one, or a stateless one in its full form."""
    token, stateless = clarification.clarification_token, clarification.kind == _STATELESS
    if not stateless and not is_stateless_token(token):
        return True
    return (
        stateless
        and _TOKEN.fullmatch(token) is not None
        and len(clarification.options) <= 3
        and all(option.ref is not None for option in clarification.options)
    )


def follow_up_from(reply: AkumaInteractiveQueryResponse, question: str) -> AkumaFollowUp:
    """The `follow_up` of a query that refers to an earlier answer.

    Pass a completed reply that has a receipt, unchanged, and the question that it
    answered.
    """
    if reply.status != "completed" or reply.result is None or not _text(reply.result.sql):
        raise _invalid("expected a completed reply with SQL")
    if reply.receipt is None or not _text(reply.receipt):
        raise _invalid('the reply has no receipt: ask the first question with receipts="signed"')
    if not _text(question):
        raise _invalid("expected the question that the reply answered")
    return AkumaFollowUp(prior_question=question, prior_sql=reply.result.sql, receipt=reply.receipt)


def answer_clarification(
    request: Mapping[str, Any], reply: AkumaInteractiveQueryResponse, option_id: str
) -> dict[str, Any]:
    """The keyword arguments that answer a stateless clarification.

    `request` holds the keyword arguments of the `query_interactive` call that led
    to the clarification. The result is a copy with the choice in place of
    `clarifications`: `client.akuma.query_interactive(**answer)`. It is a second
    billed question.
    """
    if not _text(request.get("prompt")):
        raise _invalid("expected the request that led to the clarification")
    clarification = reply.clarification if reply.status == "needs_clarification" else None
    if clarification is None or not _text(clarification.clarification_token):
        raise _invalid("expected a reply that needs a clarification")
    token = clarification.clarification_token
    if not is_stateless_token(token):
        raise _invalid(
            "this clarification is stored by Kaizen: answer it with consume_clarification"
        )
    if all(option.id != option_id for option in clarification.options):
        raise _invalid("option_id is not an option of this clarification")
    answer = {name: value for name, value in request.items() if name != "clarifications"}
    answer["clarification_reply"] = AkumaClarificationReply(token=token, option_id=option_id)
    return answer
