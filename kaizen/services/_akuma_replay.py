"""The bodies and reports of policy replays."""

from __future__ import annotations

import re
from typing import Any, Callable, NamedTuple

from ..errors import KaizenError
from ..http import as_sent
from ..models.akuma import AkumaTable
from ..models.akuma_replay import (
    AkumaPolicyReplayBundle,
    AkumaPolicyReplayCandidate,
    AkumaPolicyReplayCase,
    AkumaPolicyReplayDraft,
    AkumaPolicyReplayEngine,
    AkumaPolicyReplayInputChanges,
    AkumaPolicyReplayMismatch,
    AkumaPolicyReplayNote,
    AkumaPolicyReplayOutcome,
    AkumaPolicyReplayPin,
    AkumaPolicyReplayReport,
    AkumaPolicyReplayRequest,
    AkumaPolicyReplayRestorePreview,
    AkumaPolicyReplayRevision,
    AkumaPolicyReplaySummary,
    AkumaPolicyReplayTarget,
    AkumaPolicyTestCaseInput,
    AkumaSavedPolicyTestCase,
    AkumaSavedPolicyTestCaseInput,
)

_SCHEMA = "kaizen.policy_replay_report/v1"
_MAX_CASES = 200
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CLASSES = {"exposed", "lost", "changed", "stale", "fixed", "mismatch", "none"}


class ReplayBody(NamedTuple):
    """A request, and what its report must agree with.

    `cases` is None for the saved ones. Only the server knows how many there are.
    """

    payload: dict[str, Any]
    cases: int | None
    baseline: bool
    detail: str


class _InvalidRequestError(KaizenError, ValueError):
    """Refused before anything is sent. It is also what Python code expects of a bad value."""


def _invalid_request() -> KaizenError:
    return _InvalidRequestError("invalid policy replay request", code="INVALID_REQUEST")


def _cases(cases: object, detail: object) -> list[dict[str, Any]]:
    """The server says what is wrong with a check, and where."""
    if (
        not isinstance(cases, list)
        or not 0 < len(cases) <= _MAX_CASES
        or not all(isinstance(case, AkumaPolicyTestCaseInput) for case in cases)
        or detail not in ("redacted", "full")
    ):
        raise _invalid_request()
    return [case.to_dict() for case in cases]


def _table(table: AkumaTable) -> dict[str, Any]:
    """Only what a check can read. Descriptions and examples stay here."""
    payload = table.to_dict()
    del payload["description"]
    for column in payload["columns"]:
        del column["description"]
        column.pop("examples", None)
    return payload


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _named(target: object) -> dict[str, Any]:
    """A target that the server has stored."""
    if isinstance(target, AkumaPolicyReplayDraft):
        draft_id, version = target.draft_id, target.draft_version
        if (
            isinstance(draft_id, str)
            and draft_id.strip()
            and (version is None or _positive(version))
        ):
            draft: dict[str, Any] = {"kind": "draft", "draftId": draft_id}
            return draft if version is None else {**draft, "draftVersion": version}
    elif isinstance(target, AkumaPolicyReplayRevision):
        revision = target.policy_revision
        if _positive(revision):
            return {"kind": "revision", "policyRevision": revision}
    elif isinstance(target, AkumaPolicyReplayRestorePreview):
        revision, clear = target.policy_revision, target.clear_table_scopes
        if _positive(revision) and (clear is None or isinstance(clear, bool)):
            preview = {"kind": "restore_preview", "policyRevision": revision}
            return preview if clear is None else {**preview, "clearTableScopes": clear}
    elif target == "live":
        return {"kind": "live"}
    raise _invalid_request()


def _body(payload: dict[str, Any]) -> ReplayBody:
    """Every term comes from what is sent, so no object of the caller can change one."""
    sent = as_sent(payload)
    cases = sent["cases"]
    items = cases if isinstance(cases, list) else cases.get("items")  # a bundle has the list
    return ReplayBody(
        sent, None if items is None else len(items), "baseline" in sent, sent["detail"]
    )


def request_body(
    request: AkumaPolicyReplayRequest, policy_payload: Callable[[Any], dict[str, Any]]
) -> ReplayBody:
    if not isinstance(request, AkumaPolicyReplayRequest):
        raise _invalid_request()
    # Each member is read once. The caller can change it between a check and a second read,
    # which could then send a null that the API refuses.
    checks, candidate = request.cases, request.target
    baseline, detail = request.baseline, request.detail
    if baseline not in (None, "live"):
        raise _invalid_request()
    saved = isinstance(checks, str) and checks == "saved"
    if saved and detail not in ("redacted", "full"):
        raise _invalid_request()
    cases = [] if saved else _cases(checks, detail)
    if isinstance(candidate, AkumaPolicyReplayCandidate):
        contract, none = candidate.reporting_contract, candidate.without_reporting_contract
        # Any other value that is true, such as "no", would drop the stored contract.
        if not isinstance(none, bool):
            raise _invalid_request()
        if contract is not None and (none or not isinstance(contract, dict)):
            raise _invalid_request()
        target: dict[str, Any] = {
            "kind": "candidate", "policy": policy_payload(candidate.policy)
        }
        if contract is not None or none:
            target["reportingContract"] = contract
    else:
        target = _named(candidate)
    payload: dict[str, Any] = {
        "target": target,
        "cases": {"kind": "saved"} if saved else {"kind": "inline", "items": cases},
        "detail": detail,
    }
    if baseline is not None:
        payload["baseline"] = baseline
    return _body(payload)


def bundle_body(
    bundle: AkumaPolicyReplayBundle, policy_payload: Callable[[Any], dict[str, Any]]
) -> ReplayBody:
    if not isinstance(bundle, AkumaPolicyReplayBundle):
        raise _invalid_request()
    # Each member is read once, as in request_body.
    dialect, tables, key_evidence = bundle.dialect, bundle.tables, bundle.key_evidence
    contract, pin, detail = bundle.reporting_contract, bundle.pin, bundle.detail
    if (
        not isinstance(dialect, str)
        or not isinstance(tables, list)
        or not all(isinstance(table, AkumaTable) for table in tables)
        or not isinstance(contract, (dict, type(None)))
        or not isinstance(pin, (AkumaPolicyReplayPin, type(None)))
    ):
        raise _invalid_request()
    cases = _cases(bundle.cases, detail)
    schema: dict[str, Any] = {"tables": [_table(table) for table in tables]}
    if key_evidence is not None:
        schema["keyEvidence"] = key_evidence
    payload: dict[str, Any] = {
        "dialect": dialect,
        "schema": schema,
        "policy": policy_payload(bundle.policy),
        "cases": cases,
        "detail": detail,
    }
    if contract is not None:
        payload["reportingContract"] = contract
    if pin is not None:
        payload["pin"] = pin.to_dict()
    return _body(payload)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("not a list")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("no text")
    return value


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("not a flag")
    return value


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("not a count")
    return value


def _notes(value: Any) -> list[AkumaPolicyReplayNote]:
    return [
        AkumaPolicyReplayNote(
            _text(note["code"]), note.get("count"), note.get("path"), note.get("detail")
        )
        for note in map(_object, _list(value))
    ]


def _engine(value: Any) -> AkumaPolicyReplayEngine:
    engine = _object(value)
    return AkumaPolicyReplayEngine(_text(engine["version"]), _text(engine["conformanceDigest"]))


def _target(value: Any) -> AkumaPolicyReplayTarget:
    target = _object(value)
    return AkumaPolicyReplayTarget(
        kind=_text(target["kind"]),
        state=_text(target["state"]),
        dialect=_text(target["dialect"]),
        contract_source=_text(target["contractSource"]),
        policy_revision=target.get("policyRevision"),
        policy_digest=target.get("policyDigest"),
        contract_hash=target.get("contractHash"),
        schema_digest=target.get("schemaDigest"),
        config_digest=target.get("configDigest"),
        problems=_notes(target.get("problems", [])),
        warnings=_notes(target.get("warnings", [])),
    )


def _outcome(value: Any) -> AkumaPolicyReplayOutcome:
    outcome = _object(value)
    return AkumaPolicyReplayOutcome(
        _text(outcome["outcome"]),
        outcome.get("code"),
        outcome.get("reason"),
        outcome.get("blockReason"),
    )


def _case(value: Any, ordinal: int) -> AkumaPolicyReplayCase:
    case = _object(value)
    if _count(case["ordinal"]) != ordinal:
        raise ValueError("cases out of order")
    baseline = case.get("baselineActual")
    tenant = _object(case.get("tenant", {}))
    return AkumaPolicyReplayCase(
        ordinal=ordinal,
        verdict=_text(case["verdict"]),
        classification=_text(case["classification"]),
        expected=_outcome(case["expected"]),
        actual=_outcome(case["actual"]),
        mismatches=[
            AkumaPolicyReplayMismatch(
                _text(mismatch["path"]), mismatch.get("expected"), mismatch.get("actual")
            )
            for mismatch in map(_object, _list(case["mismatches"]))
        ],
        baseline_actual=None if baseline is None else _outcome(baseline),
        baseline_unavailable=_flag(case.get("baselineUnavailable", False)),
        baseline_also_verified=_flag(case.get("baselineAlsoVerified", False)),
        id=case.get("id"),
        title=case.get("title"),
        sql=case.get("sql"),
        sql_sha256=case.get("sqlSha256"),
        tenant_value=tenant.get("tenantValue"),
        tenant_schema=tenant.get("tenantSchema"),
        asserted=case.get("asserted"),
    )


def _summary(value: Any) -> AkumaPolicyReplaySummary:
    summary = _object(value)
    classes = {name: _count(count) for name, count in _object(summary["classes"]).items()}
    if not classes.keys() >= _CLASSES:
        raise ValueError("no classes")
    return AkumaPolicyReplaySummary(
        state=_text(summary["state"]),
        total=_count(summary["total"]),
        passed=_count(summary["passed"]),
        failed=_count(summary["failed"]),
        unevaluated=_count(summary["unevaluated"]),
        classes=classes,
    )


def _report(value: Any, asked: ReplayBody) -> AkumaPolicyReplayReport:
    body = _object(value)
    engine = _engine(body["engine"])
    engine.origin = _text(body["engine"]["origin"])
    changes = body.get("inputChanges")
    report = AkumaPolicyReplayReport(
        schema=_text(body["schema"]),
        generated_at=_text(body["generatedAt"]),
        detail=_text(body["detail"]),
        engine=engine,
        target=_target(body["target"]),
        summary=_summary(body["summary"]),
        cases=[_case(case, i) for i, case in enumerate(_list(body["cases"]), 1)],
        report_truncated=_flag(body["reportTruncated"]),
        limitations=[_text(sentence) for sentence in _list(body["limitations"])],
        raw_response=body,
        baseline=_target(body["baseline"]) if "baseline" in body else None,
        input_changes=None
        if changes is None
        else AkumaPolicyReplayInputChanges(
            *(_flag(_object(changes)[name]) for name in ("policy", "contract", "schema"))
        ),
    )
    summary = report.summary
    if (
        report.schema != _SCHEMA
        or report.detail != asked.detail
        or (report.baseline is not None) != asked.baseline
        or summary.total != len(report.cases)
        or asked.cases not in (None, summary.total)
    ):
        raise ValueError("a report of another request")
    # A caller that reads only the state must not be told more than the checks say.
    if summary.state == "passed" and (
        not report.cases
        or summary.passed != summary.total
        or summary.failed
        or summary.unevaluated
        or report.report_truncated
        or any(case.verdict != "pass" for case in report.cases)
    ):
        raise ValueError("not passed")
    return report


def parse_report(value: Any, asked: ReplayBody) -> AkumaPolicyReplayReport:
    """Members and values that a later server adds are fine."""
    try:
        return _report(value, asked)
    except (KeyError, TypeError, ValueError) as error:
        raise KaizenError("invalid policy replay report", code="INVALID_RESPONSE") from error


def parse_engine(value: Any) -> AkumaPolicyReplayEngine:
    try:
        engine = _engine(value)
        if _DIGEST.fullmatch(engine.conformance_digest) is None:
            raise ValueError("not a digest")
        return engine
    except (KeyError, TypeError, ValueError) as error:
        raise KaizenError(
            "invalid policy replay engine response", code="INVALID_RESPONSE"
        ) from error


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def saved_case_body(case: object, *, named: bool) -> dict[str, Any]:
    """A check as it is sent. One that nobody attested stays here."""
    if (
        not isinstance(case, AkumaSavedPolicyTestCaseInput)
        or case.test_data_attested is not True
        or not _is_text(case.origin)
        or not _is_text(case.sql)
        or (case.tenant_value is None) == (case.tenant_schema is None)
        or not _is_text(case.tenant_value if case.tenant_schema is None else case.tenant_schema)
        or not isinstance(case.expect, dict)
        or not _is_text(case.expect.get("outcome"))
        or ((named or case.case_key is not None) and not _is_text(case.case_key))
    ):
        raise _InvalidRequestError("invalid policy test case", code="INVALID_REQUEST")
    return case.to_dict()


def _saved_case(value: Any) -> AkumaSavedPolicyTestCase:
    case = _object(value)
    tenant, expect = _object(case["tenant"]), _object(case["expect"])
    [(kind, binding)] = tenant.items()
    if kind not in ("tenantValue", "tenantSchema") or case["testDataAttested"] is not True:
        raise ValueError("not a saved check")
    if not isinstance(case["title"], str):
        raise ValueError("no title")
    _text(expect["outcome"])
    revision, engine = case["capturedPolicyRevision"], case["capturedEngine"]
    if revision is not None and not _positive(revision):
        raise ValueError("not a revision")
    return AkumaSavedPolicyTestCase(
        id=_text(case["id"]),
        case_key=_text(case["caseKey"]),
        title=case["title"],
        origin=_text(case["origin"]),
        sql=_text(case["sql"]),
        test_data_attested=True,
        row_probe=_flag(case["rowProbe"]),
        expect=case["expect"],
        enabled=_flag(case["enabled"]),
        captured_policy_revision=revision,
        captured_engine=None if engine is None else _text(engine),
        created_at=_text(case["createdAt"]),
        updated_at=_text(case["updatedAt"]),
        tenant_value=_text(binding) if kind == "tenantValue" else None,
        tenant_schema=_text(binding) if kind == "tenantSchema" else None,
        max_rows=case.get("maxRows"),
        export_max_rows=case.get("exportMaxRows"),
        timezone=case.get("timezone"),
    )


def parse_saved_case(value: Any) -> AkumaSavedPolicyTestCase:
    try:
        return _saved_case(value)
    except (KeyError, TypeError, ValueError) as error:
        raise KaizenError("invalid policy test case response", code="INVALID_RESPONSE") from error


def parse_saved_cases(value: Any) -> list[AkumaSavedPolicyTestCase]:
    try:
        return [_saved_case(case) for case in _list(_object(value)["cases"])]
    except (KeyError, TypeError, ValueError) as error:
        raise KaizenError("invalid policy test case list", code="INVALID_RESPONSE") from error
