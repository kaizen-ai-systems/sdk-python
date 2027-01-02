"""What a caller may see of a value that the API sent.

The tenant handles return and raise such a value only through these functions. They do
what the functions of the same names in the TypeScript and Go SDKs do, and the shared
contract file tests/tenant_handle_contract.json holds the cases.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

MAX_MESSAGE = 500
MAX_CLARIFICATION_TEXT = 2000
# A shorter secret is compared as a whole. Searched for, it would match everywhere.
MIN_SEARCHED_SECRET = 8
REDACTED = "[redacted]"

_CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f]")
# \s of JavaScript, in which Python's differs.
_SPACE = "\t\n\v\f\r \xa0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff" + "".join(
    map(chr, range(0x2000, 0x200B))
)
_CREDENTIAL_SHAPES = (
    re.compile(r"kz[tc]_v1\.[\w.~+/=-]+", re.ASCII),
    re.compile(r"kz_[A-Za-z0-9]+_[\w-]{8,}", re.ASCII),
    re.compile(f"Bearer [^{_SPACE}]+"),
)
_REQUEST_ID = re.compile("[A-Za-z0-9-]{1,64}")
_CODE = re.compile("[a-z][a-z0-9_]{0,63}")
_DATA_NAME = re.compile("[A-Za-z][A-Za-z0-9_]{0,63}")


def strip_space(text: str) -> str:
    """What trim() of JavaScript does, which knows other white space than str.strip()."""
    return text.strip(_SPACE)


def strip_controls(text: str) -> str:
    return _CONTROLS.sub("", text)


def utf16_length(text: str) -> int:
    """The bounds of a text count UTF-16 units, as the other SDKs do."""
    return len(text) + sum(char > "\uffff" for char in text)


def _cut(text: str, limit: int) -> str:
    units = 0
    for at, char in enumerate(text):
        units += 2 if char > "\uffff" else 1
        if units > limit:
            return text[:at]
    return text


def _forms(secret: str) -> set[str]:
    """A credential as it was sent, and as safe_text leaves it."""
    return {secret, strip_controls(secret)} - {""}


class Secrets:
    """The credentials that one call has seen."""

    def __init__(self, api_key: str) -> None:
        self._whole: set[str] = set()
        self._searched = _forms(api_key)

    def __repr__(self) -> str:
        return "Secrets()"

    def add(self, secret: str) -> None:
        for form in _forms(secret):
            self._whole.add(form)
            if utf16_length(form) >= MIN_SEARCHED_SECRET:
                self._searched.add(form)

    def snapshot(self) -> Secrets:
        """A registry of its own that knows what this one knows now."""
        own = Secrets("")
        own._whole, own._searched = set(self._whole), set(self._searched)
        return own

    def found_in(self, text: str) -> bool:
        return (
            text in self._whole
            or any(secret in text for secret in self._searched)
            or any(shape.search(text) for shape in _CREDENTIAL_SHAPES)
        )

    def held_by(self, value: Any) -> bool:
        """Whether a name or a text inside a JSON value shows a secret."""
        if isinstance(value, str):
            return self.found_in(value)
        if isinstance(value, dict):
            return any(self.found_in(name) or self.held_by(item) for name, item in value.items())
        return isinstance(value, list) and any(self.held_by(item) for item in value)

    def redact(self, text: str) -> str:
        """The text with one marker for each stretch that credentials cover."""
        found: list[tuple[int, int]] = []
        for secret in self._searched:
            at = text.find(secret)
            while at >= 0:
                found.append((at, at + len(secret)))
                at = text.find(secret, at + 1)
        for shape in _CREDENTIAL_SHAPES:
            found.extend(match.span() for match in shape.finditer(text))
        out, end = [], 0
        for start, stop in sorted(found):
            if start >= end:
                out += [text[end:start], REDACTED]
            end = max(end, stop)
        return "".join([*out, text[end:]])


def safe_text(value: Any, limit: int, secrets: Secrets, fallback: str) -> str:
    """A text of the API for the caller to read. The order matters: a control character
    can split a credential, and a cut can leave a part that no search finds."""
    if not isinstance(value, str):
        return fallback
    text = _cut(secrets.redact(strip_controls(value)), limit)
    if "\ud800" <= text[-1:] <= "\udbff":
        text = text[:-1]  # JSON can escape half of a pair, and no driver prints it
    return fallback if secrets.found_in(text) else text


def _safe_form(value: Any, form: re.Pattern[str], secrets: Secrets) -> str | None:
    if isinstance(value, str) and form.fullmatch(value) and not secrets.found_in(value):
        return value
    return None


def safe_request_id(value: Any, secrets: Secrets) -> str | None:
    return _safe_form(value, _REQUEST_ID, secrets)


def safe_code(value: Any, secrets: Secrets) -> str | None:
    return _safe_form(value, _CODE, secrets)


def safe_option_id(value: Any, secrets: Secrets) -> str | None:
    """An option's id unchanged, or None. The API finds the option by these bytes."""
    if not isinstance(value, str) or value == "" or _CONTROLS.search(value):
        return None
    if secrets.found_in(value) or len(value.encode("utf-8", "surrogatepass")) > 64:
        return None
    return value


def safe_retry_after(value: str | None) -> int | None:
    if value is None or not re.fullmatch("[0-9]{1,5}", value) or int(value) > 86400:
        return None
    return int(value)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_ISO_DATE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]+))?)?(?:Z|([+-])([01][0-9]|2[0-3]):([0-5][0-9])))?"
)
_UTC_DATE = re.compile(
    r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), )?([0-9]{1,2}) ([A-Z][a-z]{2}) ([0-9]{4})"
    r" ([0-9]{2}):([0-9]{2})(?::([0-9]{2}))? (?:UTC|GMT)"
)


def parse_expiry(value: Any) -> datetime | None:
    """A date with a time zone: RFC 3339, an ISO date, which is in UTC, or a date of
    RFC 1123 in UTC or GMT."""
    if not isinstance(value, str):
        return None
    try:
        iso = _ISO_DATE.fullmatch(value)
        if iso:
            year, month, day, hour, minute, second = (int(part or 0) for part in iso.groups()[:6])
            milliseconds = int((iso[7] or "")[:3].ljust(3, "0"))
            offset = timedelta(hours=int(iso[9] or 0), minutes=int(iso[10] or 0))
            zone = timezone(-offset if iso[8] == "-" else offset)
            return datetime(
                year, month, day, hour, minute, second, milliseconds * 1000, zone
            ).astimezone(timezone.utc)
        utc = _UTC_DATE.fullmatch(value)
        if utc:
            return datetime(
                int(utc[3]), _MONTHS.index(utc[2]) + 1, int(utc[1]),
                int(utc[4]), int(utc[5]), int(utc[6] or 0), tzinfo=timezone.utc,
            )
    except (ValueError, OverflowError):  # no such day, or no such year in UTC
        pass
    return None


def safe_expiry(value: Any, secrets: Secrets) -> str | None:
    """A date in ISO form, or None."""
    date = parse_expiry(value)
    if date is None or secrets.found_in(value):
        return None
    expiry = date.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"
    return None if secrets.found_in(expiry) else expiry


_DATA_LEVELS = 4
_DATA_MEMBERS = 32
_LEFT_OUT = object()


def safe_data(value: Any, secrets: Secrets) -> dict[str, Any] | None:
    """A copy of an error body with safe names, safe texts and safe codes. Whatever is
    nested below the fourth level, or comes after the 32nd member, is left out."""

    def copy(node: Any, level: int) -> Any:
        if isinstance(node, str):
            return safe_text(node, MAX_MESSAGE, secrets, REDACTED)
        if node is None or isinstance(node, (bool, int, float)):
            return node
        if level > _DATA_LEVELS:
            return _LEFT_OUT
        if isinstance(node, list):
            items = [copy(item, level + 1) for item in node[:_DATA_MEMBERS]]
            return [item for item in items if item is not _LEFT_OUT]
        names = [name for name in node if _DATA_NAME.fullmatch(name) and not secrets.found_in(name)]
        members = {}
        for name in names[:_DATA_MEMBERS]:
            if name == "code":
                code = safe_code(node[name], secrets)
                members[name] = _LEFT_OUT if code is None else code
            else:
                members[name] = copy(node[name], level + 1)
        return {name: item for name, item in members.items() if item is not _LEFT_OUT}

    return copy(value, 1) if isinstance(value, dict) else None
