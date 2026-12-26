"""Checks of a reply's receipt and scope summary.

Invariants:
 1. A receipt is decoded without its key, so these checks find a damaged or
    mixed-up reply. They never prove that Kaizen wrote it.
 2. Parsing and the runner use the same functions, and the runner calls them
    before any I/O.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import fields
from typing import Any, Protocol

from ..models import AkumaReportingReceipt, AkumaScopeSummary

_PREFIX = "kzr_v1."
_MAX_BYTES = 4096  # after the prefix
_MAX_INTEGER = 999_999_999_999_999
# The last character of a 32-byte signature has two unused bits, which are 0.
_RECEIPT = re.compile(r"kzr_v1\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")

# The claims of a version 1 receipt and their types, in wire order. Only the
# receipt of a reply with a time zone has tz.
_CLAIMS: dict[str, type] = {
    "v": int, "typ": str, "kid": int, "uid": str, "sid": str, "tsh": str, "rev": int, "rc": str,
    "dia": str, "chk": str, "tz": str, "sql": str, "q": str, "org": str, "cap": int, "lim": int,
    "ls": str, "pb": int, "pr": int, "iat": int, "exp": int, "jti": str,
}
_AGGREGATES = ("none", "sum", "avg", "min", "max", "other")


class _Bound(Protocol):
    @property
    def cap(self) -> int: ...
    @property
    def sql_limit(self) -> int: ...
    @property
    def source(self) -> str: ...
    @property
    def probe(self) -> bool: ...
    @property
    def probe_requested(self) -> bool: ...


def _decode_receipt(receipt: Any) -> dict[str, Any] | None:
    """The claims of a receipt, read under the server's strict rules."""
    if not isinstance(receipt, str) or len(receipt) > len(_PREFIX) + _MAX_BYTES:
        return None
    match = _RECEIPT.fullmatch(receipt)
    if match is None:
        return None
    payload = match.group(1)
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        text = raw.decode("utf-8")
        claims = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if (
        base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != payload
        or not isinstance(claims, dict)
        or claims.keys() | {"tz"} != _CLAIMS.keys()
        # bool is an int, so compare types exactly.
        or any(type(value) is not _CLAIMS[name] for name, value in claims.items())
        or any(type(n) is int and not 0 <= n <= _MAX_INTEGER for n in claims.values())
    ):
        return None
    # A repeated or renamed claim does not encode back to the same text.
    exact = {name: claims[name] for name in _CLAIMS if name in claims}
    if json.dumps(exact, separators=(",", ":"), ensure_ascii=False) != text:
        return None
    return claims if claims["v"] == 1 and claims["typ"] == "qr" else None


def valid_receipt(
    receipt: Any, sql: Any, checker: str, mysql: bool, bound: _Bound | None,
    reporting: AkumaReportingReceipt | None,
) -> bool:
    """Whether a receipt describes this reply. The checker, the bound and the
    reporting receipt are valid and match each other."""
    claims = _decode_receipt(receipt)
    if claims is None or bound is None or not isinstance(sql, str):
        return False
    verified, injected = claims["org"] == "verified", claims["ls"] == "injected"
    return bool(
        claims["sql"] == hashlib.sha256(sql.encode("utf-8", "surrogatepass")).hexdigest()
        and claims["rc"] == ((reporting and reporting.contract_hash) or "")
        and claims.get("tz") == (reporting and reporting.timezone)
        and claims["chk"] == checker
        and claims["dia"] == ("mysql" if mysql else "postgres")
        and claims["cap"] == bound.cap
        and claims["lim"] == bound.sql_limit
        and claims["ls"] == bound.source
        and claims["pb"] == int(bound.probe)
        and claims["pr"] == int(bound.probe_requested)
        # _valid_row_bound has checked how these values depend on each other,
        # apart from an injected limit and the origin.
        and (not injected or claims["lim"] == claims["cap"] + claims["pb"])
        and claims["org"] in ("generated", "clarified", "followup", "verified")
        and verified == (claims["q"] == "")
        and (injected or verified == (claims["ls"] == "saved"))
    )


def valid_scope_summary(summary: Any) -> bool:
    """Whether a summary has the members that every version has."""
    return (
        isinstance(summary, AkumaScopeSummary)
        and type(summary.version) is int
        and isinstance(summary.detail, str)
        and type(summary.complete) is bool
        and isinstance(summary.text, str)
        and all(
            isinstance(items, list)
            for items in (
                summary.reads, summary.filters, summary.grouping, summary.units, summary.sort
            )
        )
        and isinstance(summary.structure, dict)
        and isinstance(summary.structure.get("repeatedTables"), list)
        and isinstance(summary.unlisted, dict)
        and isinstance(summary.unlisted.get("kinds"), list)
    )


def parse_scope_summary(value: Any) -> AkumaScopeSummary:
    if not isinstance(value, dict):
        raise ValueError("invalid scope summary")
    members: dict[str, Any] = {
        field.name: value.get(field.name) for field in fields(AkumaScopeSummary)
    }
    summary = AkumaScopeSummary(**members)
    if not valid_scope_summary(summary):
        raise ValueError("invalid scope summary")
    # An aggregate that this version does not know is "other".
    summary.units = [
        {**unit, "aggregate": "other"}
        if isinstance(unit, dict) and unit.get("aggregate") not in _AGGREGATES
        else unit
        for unit in summary.units
    ]
    return summary
