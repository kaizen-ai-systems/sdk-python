from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .._types import QueryMode, SQLDialect
from ..errors import KaizenError
from ..http import HttpClient
from ..models import (
    AkumaActiveConfirmedDecode,
    AkumaCheckConfirmedDecodeRequest,
    AkumaCheckConfirmedDecodeResponse,
    AkumaClarification,
    AkumaClarificationOption,
    AkumaConfirmConfirmedDecodeRequest,
    AkumaConfirmedDecodeCheck,
    AkumaConfirmedDecodeColumn,
    AkumaConfirmedDecodeDigests,
    AkumaConfirmedDecodeDrift,
    AkumaConfirmedDecodeMutationResponse,
    AkumaConfirmedDecodeSelection,
    AkumaConfirmedDecodeSummary,
    AkumaConfirmedDecodeTarget,
    AkumaConfirmedDecodeWarning,
    AkumaConfirmedSemantic,
    AkumaCreateMetricDefinitionResponse,
    AkumaExplainResponse,
    AkumaForgetMetricDefinitionResponse,
    AkumaInteractiveQueryResponse,
    AkumaListConfirmedDecodesResponse,
    AkumaListMetricDefinitionsResponse,
    AkumaMetric,
    AkumaMetricActive,
    AkumaMetricCandidate,
    AkumaMetricDefinition,
    AkumaMetricDefinitionRestoreRequest,
    AkumaMetricDefinitionTokenRequest,
    AkumaMetricFieldStatus,
    AkumaMetricFilter,
    AkumaMetricMonth,
    AkumaMetricReadBack,
    AkumaMetricReadBackField,
    AkumaMetricRecipe,
    AkumaProvenance,
    AkumaProvenanceAggregations,
    AkumaProvenanceFilter,
    AkumaProvenanceJoin,
    AkumaProvenanceProjection,
    AkumaProvenanceWarning,
    AkumaQueryResponse,
    AkumaRevokeConfirmedDecodeRequest,
    AkumaSchemaResponse,
    AkumaSource,
    AkumaSourceMutationResponse,
    AkumaTable,
    Guardrails,
)


class AkumaClient:
    """Client for Akuma (NL→SQL) API."""

    def __init__(self, http: HttpClient):
        self._http = http

    def query(
        self,
        dialect: SQLDialect,
        prompt: str,
        mode: QueryMode = "sql-only",
        max_rows: int | None = None,
        guardrails: Guardrails | None = None,
        source_id: str | None = None,
    ) -> AkumaQueryResponse:
        payload: dict[str, Any] = {
            "dialect": dialect,
            "prompt": prompt,
            "mode": mode,
        }
        if max_rows:
            payload["maxRows"] = max_rows
        if guardrails:
            payload["guardrails"] = guardrails.to_dict()
        if source_id:
            payload["sourceId"] = source_id

        result = self._http.post("/v1/akuma/query", payload)

        return self._parse_query_response(result)

    def query_interactive(
        self,
        dialect: SQLDialect,
        prompt: str,
        mode: QueryMode = "sql-only",
        max_rows: int | None = None,
        guardrails: Guardrails | None = None,
        source_id: str | None = None,
        metric_action: str | None = None,
    ) -> AkumaInteractiveQueryResponse:
        """Run a fresh query through the interactive Akuma protocol.

        To consume a needs_clarification response, use `consume_clarification`.
        """
        payload: dict[str, Any] = {
            "dialect": dialect,
            "prompt": prompt,
            "mode": mode,
        }
        if max_rows is not None:
            payload["maxRows"] = max_rows
        if guardrails:
            payload["guardrails"] = guardrails.to_dict()
        if source_id:
            payload["sourceId"] = source_id

        if metric_action is not None:
            payload["metricAction"] = metric_action

        result = self._http.post("/v1/akuma/queries/interactive", payload)
        return self._parse_interactive_response(result)

    def consume_clarification(
        self,
        clarification_token: str,
        option_id: str,
        idempotency_key: str,
    ) -> AkumaInteractiveQueryResponse:
        """Consume a previously-issued clarification by selecting an option.

        `idempotency_key` is required and is sent as the Idempotency-Key
        header. First successful consume wins; same-key retries replay the
        persisted result; different-key retries are rejected with a 409
        KaizenError.
        """
        if not isinstance(clarification_token, str) or clarification_token.strip() == "":
            raise KaizenError(
                "clarification_token is required", code="INVALID_REQUEST"
            )
        if not isinstance(option_id, str) or option_id.strip() == "":
            raise KaizenError("option_id is required", code="INVALID_REQUEST")
        if not isinstance(idempotency_key, str) or idempotency_key.strip() == "":
            raise KaizenError(
                "idempotency_key is required for consume", code="INVALID_REQUEST"
            )
        body = {
            "clarificationToken": clarification_token,
            "optionId": option_id,
        }
        result = self._http.request(
            "POST",
            "/v1/akuma/queries/interactive",
            body,
            extra_headers={"Idempotency-Key": idempotency_key},
        )
        return self._parse_interactive_response(result)

    def _parse_interactive_response(self, result: Any) -> AkumaInteractiveQueryResponse:
        if not isinstance(result, dict):
            raise KaizenError(
                "interactive query response must be an object",
                code="INVALID_RESPONSE",
                data={"response": result},
            )
        status = result.get("status")
        if not isinstance(status, str) or status.strip() == "":
            raise KaizenError(
                "interactive query response missing status",
                code="INVALID_RESPONSE",
                data=result,
            )
        has_query_result = "result" in result
        query_result = result.get("result")
        # A present-but-null result is malformed, except on abstained, which
        # withholds the answer.
        if (
            has_query_result
            and not isinstance(query_result, dict)
            and not (status == "abstained" and query_result is None)
        ):
            raise KaizenError(
                "interactive query response result must be an object",
                code="INVALID_RESPONSE",
                data=result,
            )
        if status in {"completed", "rejected"} and not has_query_result:
            raise KaizenError(
                "interactive query response missing result",
                code="INVALID_RESPONSE",
                data=result,
            )
        if isinstance(query_result, dict):
            query_error = query_result.get("error")
            if status == "rejected" and (
                not isinstance(query_error, str) or query_error.strip() == ""
            ):
                raise KaizenError(
                    "interactive query rejected response missing error",
                    code="INVALID_RESPONSE",
                    data=result,
                )
            if status == "completed" and isinstance(query_error, str) and query_error.strip() != "":
                raise KaizenError(
                    "interactive query completed response must not include error",
                    code="INVALID_RESPONSE",
                    data=result,
                )
        parsed_result = None
        if isinstance(query_result, dict):
            parsed_result = self._parse_query_response(query_result)
        has_clarification = "clarification" in result
        clarification_payload = result.get("clarification")
        if has_clarification and not isinstance(clarification_payload, dict):
            raise KaizenError(
                "interactive query response clarification must be an object",
                code="INVALID_RESPONSE",
                data=result,
            )
        parsed_clarification: AkumaClarification | None = None
        if status == "needs_clarification":
            if not has_clarification or not isinstance(clarification_payload, dict):
                raise KaizenError(
                    "interactive query needs_clarification response missing clarification",
                    code="INVALID_RESPONSE",
                    data=result,
                )
            parsed_clarification = self._parse_clarification(clarification_payload, raw=result)
        # For non-needs_clarification statuses, intentionally skip strict
        # parsing of any clarification payload. The raw dict is already on
        # `raw_response` for callers that want to inspect it; running
        # _parse_clarification on a forward-compat status that ships a
        # permissively-shaped clarification would raise INVALID_RESPONSE
        # spuriously (Gemini round-3 F2; Go and TS SDKs already
        # short-circuit the same way).

        # PR 1c: provenance is defined only for completed results; the same
        # forward-compat scoping applies — strictly require an object shape only
        # on `completed`, and leave the raw payload on `raw_response` for any
        # other status.
        parsed_provenance: AkumaProvenance | None = None
        if status == "completed":
            provenance_payload = result.get("provenance")
            if provenance_payload is not None:
                if not isinstance(provenance_payload, dict):
                    raise KaizenError(
                        "interactive query response provenance must be an object",
                        code="INVALID_RESPONSE",
                        data=result,
                    )
                # provenanceFidelity is the load-bearing field — without it a
                # client cannot tell full from limited provenance.
                fidelity = provenance_payload.get("provenanceFidelity")
                if not isinstance(fidelity, str) or fidelity.strip() == "":
                    raise KaizenError(
                        "interactive query response provenance missing provenanceFidelity",
                        code="INVALID_RESPONSE",
                        data=result,
                    )
                parsed_provenance = self._parse_provenance(provenance_payload)

        # Kai v1 confirmed-decode arrays are defined only for completed,
        # rejected and abstained; like provenance, any other status keeps
        # them on `raw_response` alone. A present array is typed strictly.
        parsed_confirmed: list[AkumaConfirmedSemantic] | None = None
        parsed_drifted: list[AkumaConfirmedDecodeDrift] | None = None
        if status in {"completed", "rejected", "abstained"}:
            try:
                if result.get("confirmedSemantics") is not None:
                    parsed_confirmed = [
                        _parse_confirmed_semantic(item)
                        for item in _confirmed_entries(result, "confirmedSemantics")
                    ]
                if result.get("driftedSemantics") is not None:
                    parsed_drifted = [
                        _parse_confirmed_decode_drift(item)
                        for item in _confirmed_entries(result, "driftedSemantics")
                    ]
            except (TypeError, ValueError) as error:
                raise KaizenError(
                    f"interactive query response {error}",
                    code="INVALID_RESPONSE",
                    data=result,
                ) from error
        # The server attaches confirmed claims only to completed executions.
        if status == "rejected" and parsed_confirmed:
            raise KaizenError(
                "interactive query rejected response must not include confirmedSemantics",
                code="INVALID_RESPONSE",
                data=result,
            )
        if status == "abstained":
            abstained_problem = _abstained_envelope_problem(result, parsed_confirmed)
            if abstained_problem is not None:
                raise KaizenError(
                    f"interactive query abstained response {abstained_problem}",
                    code="INVALID_RESPONSE",
                    data=result,
                )

        parsed_metric = None
        if (
            status in {"completed", "rejected", "needs_clarification", "abstained"}
            and result.get("metric") is not None
        ):
            try:
                parsed_metric = _parse_metric(result["metric"])
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise _metric_response_error(result) from error

        return AkumaInteractiveQueryResponse(
            status=status,
            result=parsed_result,
            clarification=parsed_clarification,
            provenance=parsed_provenance,
            raw_response=result,
            metric=parsed_metric,
            confirmed_semantics=parsed_confirmed,
            drifted_semantics=parsed_drifted,
        )

    @staticmethod
    def _parse_provenance(payload: dict[str, Any]) -> AkumaProvenance:
        """Map the camelCase wire provenance onto snake_case dataclasses.

        Absent arrays normalize to empty; PRESENT contents must be well-typed
        and fail closed otherwise — parity with the Go SDK, whose typed
        unmarshal rejects off-type fields (Claude round-3 F2). Missing scalar
        fields map to Go's zero values ("" / None); present-but-mistyped
        scalars fail closed.
        """

        def malformed(detail: str) -> KaizenError:
            return KaizenError(
                f"interactive query response provenance malformed: {detail}",
                code="INVALID_RESPONSE",
                data=payload,
            )

        def str_list(field: str, value: Any) -> list[str]:
            if value is None:
                return []
            if not isinstance(value, list):
                raise malformed(f"{field} must be an array")
            for item in value:
                if not isinstance(item, str):
                    raise malformed(f"{field} entries must be strings")
            return list(value)

        def obj_list(field: str, value: Any) -> list[dict[str, Any]]:
            if value is None:
                return []
            if not isinstance(value, list):
                raise malformed(f"{field} must be an array")
            for item in value:
                if not isinstance(item, dict):
                    raise malformed(f"{field} entries must be objects")
            return list(value)

        def str_field(field: str, entry: dict[str, Any], key: str) -> str:
            value = entry.get(key)
            if value is None:
                return ""
            if not isinstance(value, str):
                raise malformed(f"{field}.{key} must be a string")
            return value

        def opt_str_field(field: str, entry: dict[str, Any], key: str) -> str | None:
            value = entry.get(key)
            if value is None:
                return None
            if not isinstance(value, str):
                raise malformed(f"{field}.{key} must be a string")
            return value

        # The caller has already validated provenanceFidelity is a non-empty
        # string (fail-closed); no silent default here (Claude round-2 L6).
        fidelity = str_field("provenance", payload, "provenanceFidelity")
        dialect = str_field("provenance", payload, "dialect")

        joins = [
            AkumaProvenanceJoin(
                type=str_field("joins", entry, "type"),
                left=opt_str_field("joins", entry, "left"),
                right=opt_str_field("joins", entry, "right"),
                condition=opt_str_field("joins", entry, "condition"),
            )
            for entry in obj_list("joins", payload.get("joins"))
        ]
        filters = [
            AkumaProvenanceFilter(
                clause=str_field("filters", entry, "clause"),
                expression=str_field("filters", entry, "expression"),
            )
            for entry in obj_list("filters", payload.get("filters"))
        ]
        projections = [
            AkumaProvenanceProjection(
                expression=str_field("projections", entry, "expression"),
                alias=opt_str_field("projections", entry, "alias"),
            )
            for entry in obj_list("projections", payload.get("projections"))
        ]
        warnings = [
            AkumaProvenanceWarning(
                category=str_field("warnings", entry, "category"),
                detail=opt_str_field("warnings", entry, "detail"),
            )
            for entry in obj_list("warnings", payload.get("warnings"))
        ]
        agg_raw = payload.get("aggregations")
        if agg_raw is not None and not isinstance(agg_raw, dict):
            raise malformed("aggregations must be an object")
        agg = agg_raw or {}
        aggregations = AkumaProvenanceAggregations(
            group_by=str_list("aggregations.groupBy", agg.get("groupBy")),
            functions=str_list("aggregations.functions", agg.get("functions")),
        )
        return AkumaProvenance(
            provenance_fidelity=fidelity,
            dialect=dialect,
            tables=str_list("tables", payload.get("tables")),
            joins=joins,
            filters=filters,
            projections=projections,
            aggregations=aggregations,
            warnings=warnings,
        )

    @staticmethod
    def _parse_clarification(payload: dict[str, Any], raw: dict[str, Any]) -> AkumaClarification:
        token = payload.get("clarificationToken")
        if not isinstance(token, str) or token.strip() == "":
            raise KaizenError(
                "interactive query needs_clarification response missing clarificationToken",
                code="INVALID_RESPONSE",
                data=raw,
            )
        question = payload.get("question")
        if not isinstance(question, str) or question.strip() == "":
            raise KaizenError(
                "interactive query needs_clarification response missing question",
                code="INVALID_RESPONSE",
                data=raw,
            )
        options_raw = payload.get("options")
        if not isinstance(options_raw, list) or len(options_raw) < 2 or len(options_raw) > 4:
            raise KaizenError(
                "interactive query needs_clarification response requires 2-4 options",
                code="INVALID_RESPONSE",
                data=raw,
            )
        options: list[AkumaClarificationOption] = []
        for entry in options_raw:
            if not isinstance(entry, dict):
                raise KaizenError(
                    "interactive query needs_clarification option must be an object",
                    code="INVALID_RESPONSE",
                    data=raw,
                )
            opt_id = entry.get("id")
            opt_label = entry.get("label")
            if not isinstance(opt_id, str) or opt_id.strip() == "":
                raise KaizenError(
                    "interactive query needs_clarification option missing id",
                    code="INVALID_RESPONSE",
                    data=raw,
                )
            if not isinstance(opt_label, str) or opt_label.strip() == "":
                raise KaizenError(
                    "interactive query needs_clarification option missing label",
                    code="INVALID_RESPONSE",
                    data=raw,
                )
            opt_description_raw = entry.get("description")
            opt_description: str | None = None
            if isinstance(opt_description_raw, str) and opt_description_raw != "":
                opt_description = opt_description_raw
            options.append(
                AkumaClarificationOption(
                    id=opt_id,
                    label=opt_label,
                    description=opt_description,
                )
            )
        expires_at = payload.get("expiresAt")
        if not isinstance(expires_at, str) or expires_at.strip() == "":
            raise KaizenError(
                "interactive query needs_clarification response missing expiresAt",
                code="INVALID_RESPONSE",
                data=raw,
            )
        candidates = None
        if payload.get("kind") == "metric_proposal":
            try:
                entries = payload["metricCandidates"]
                if not isinstance(entries, list):
                    raise ValueError("metricCandidates must be an array")
                candidates = [_parse_metric_candidate(entry) for entry in entries]
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise _metric_response_error(raw) from error
        return AkumaClarification(
            clarification_token=token,
            question=question,
            options=options,
            expires_at=expires_at,
            kind=payload.get("kind"),
            metric_candidates=candidates,
        )

    @staticmethod
    def _parse_query_response(result: dict[str, Any]) -> AkumaQueryResponse:
        return AkumaQueryResponse(
            sql=result.get("sql", ""),
            rows=result.get("rows"),
            explanation=result.get("explanation"),
            tables=result.get("tables"),
            warnings=result.get("warnings"),
            error=result.get("error"),
        )

    def create_metric_definition(
        self,
        request: AkumaMetricDefinitionTokenRequest | AkumaMetricDefinitionRestoreRequest,
        idempotency_key: str,
    ) -> AkumaCreateMetricDefinitionResponse:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise KaizenError("idempotency_key is required", code="INVALID_REQUEST")
        result = self._http.request(
            "POST", "/v1/akuma/metric-definitions", request.to_dict(),
            extra_headers={"Idempotency-Key": idempotency_key},
        )
        try:
            superseded = result["supersededVersion"]
            if superseded is not None:
                superseded = _metric_version(superseded)
            return AkumaCreateMetricDefinitionResponse(
                definition=_parse_metric_definition(result["definition"]),
                superseded_version=superseded,
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise _metric_response_error(result) from error

    def list_metric_definitions(self, source_id: str) -> AkumaListMetricDefinitionsResponse:
        result = self._http.get(
            "/v1/akuma/metric-definitions?sourceId=" + quote(source_id, safe="")
        )
        try:
            entries = result["definitions"]
            if not isinstance(entries, list):
                raise ValueError("definitions must be an array")
            return AkumaListMetricDefinitionsResponse(
                definitions=[_parse_metric_definition(item) for item in entries]
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise _metric_response_error(result) from error

    def forget_metric_definition(self, definition_id: str) -> AkumaForgetMetricDefinitionResponse:
        result = self._http.request(
            "DELETE", "/v1/akuma/metric-definitions/" + quote(definition_id, safe="")
        )
        try:
            return AkumaForgetMetricDefinitionResponse(
                definition=_parse_metric_definition(result["definition"])
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise _metric_response_error(result) from error

    def check_confirmed_decode(
        self, source_id: str, request: AkumaCheckConfirmedDecodeRequest
    ) -> AkumaCheckConfirmedDecodeResponse:
        """Verify a lookup-table decode of a source column (default-off).

        Branch on `verdict`: only `DataCompatible` returns a `verification_id`.
        """
        path = _confirmed_decodes_path(source_id, "/check")
        if request is None:
            raise KaizenError("check request is required", code="INVALID_REQUEST")
        result = self._http.post(path, request.to_dict())
        try:
            return _parse_check_confirmed_decode(result)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise _confirmed_decode_response_error(result) from error

    def confirm_confirmed_decode(
        self,
        source_id: str,
        request: AkumaConfirmConfirmedDecodeRequest,
        idempotency_key: str,
    ) -> AkumaConfirmedDecodeMutationResponse:
        """Confirm a DataCompatible Check.

        `idempotency_key` is required and sent as the Idempotency-Key header. A
        new confirmation is HTTP 201; a same-key, same-body retry replays it
        (HTTP 200, `replayed` true).
        """
        path = _confirmed_decodes_path(source_id, "/confirm")
        if request is None:
            raise KaizenError("confirm request is required", code="INVALID_REQUEST")
        if not isinstance(request.verification_id, str) or not request.verification_id.strip():
            raise KaizenError("verification_id is required", code="INVALID_REQUEST")
        _require_request_version(request.expected_active_version)
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise KaizenError("idempotency_key is required", code="INVALID_REQUEST")
        result = self._http.request(
            "POST", path, request.to_dict(),
            extra_headers={"Idempotency-Key": idempotency_key},
        )
        return _parse_confirmed_decode_mutation(result)

    def revoke_confirmed_decode(
        self,
        source_id: str,
        decode_id: str,
        request: AkumaRevokeConfirmedDecodeRequest,
    ) -> AkumaConfirmedDecodeMutationResponse:
        """Revoke the active decode `decode_id` while it is still the expected version."""
        if not isinstance(decode_id, str) or not decode_id.strip():
            raise KaizenError("decode_id is required", code="INVALID_REQUEST")
        path = _confirmed_decodes_path(source_id, "/" + quote(decode_id, safe="") + "/revoke")
        if request is None:
            raise KaizenError("revoke request is required", code="INVALID_REQUEST")
        _require_request_version(request.expected_active_version)
        result = self._http.post(path, request.to_dict())
        return _parse_confirmed_decode_mutation(result)

    def list_confirmed_decodes(self, source_id: str) -> AkumaListConfirmedDecodesResponse:
        """List a source's active decodes (with the owner's meanings) and drifted ones."""
        result = self._http.get(_confirmed_decodes_path(source_id, ""))
        try:
            return AkumaListConfirmedDecodesResponse(
                active=[_parse_active_confirmed_decode(item)
                        for item in _confirmed_entries(result, "active")],
                drifted=[_parse_confirmed_decode_drift(item)
                         for item in _confirmed_entries(result, "drifted")],
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise _confirmed_decode_response_error(result) from error

    def explain(self, sql: str) -> AkumaExplainResponse:
        result = self._http.post("/v1/akuma/explain", {"sql": sql})
        return AkumaExplainResponse(
            sql=result.get("sql", sql),
            explanation=result.get("explanation", ""),
        )

    def set_schema(
        self,
        tables: list[AkumaTable],
        dialect: SQLDialect,
        version: str | None = None,
        name: str | None = None,
        source_id: str | None = None,
    ) -> AkumaSchemaResponse:
        payload: dict[str, Any] = {
            "dialect": dialect,
            "tables": [table.to_dict() for table in tables],
        }
        if version:
            payload["version"] = version
        if name:
            payload["name"] = name
        if source_id:
            payload["sourceId"] = source_id

        result = self._http.post("/v1/akuma/schema", payload)
        return _parse_source_mutation(result)

    def list_sources(self) -> list[AkumaSource]:
        result = self._http.get("/v1/akuma/sources")
        return [_parse_source(item) for item in result.get("sources", [])]

    def create_source(
        self,
        name: str,
        dialect: str,
        connection_string: str,
        target_schemas: list[str] | None = None,
    ) -> AkumaSourceMutationResponse:
        payload: dict[str, Any] = {
            "name": name,
            "dialect": dialect,
            "connectionString": connection_string,
        }
        if target_schemas:
            payload["targetSchemas"] = target_schemas
        result = self._http.post("/v1/akuma/sources", payload)
        return _parse_source_mutation(result)

    def delete_source(self, source_id: str) -> AkumaSourceMutationResponse:
        result = self._http.request("DELETE", f"/v1/akuma/sources/{source_id}")
        return _parse_source_mutation(result)

    def sync_source(self, source_id: str) -> AkumaSourceMutationResponse:
        result = self._http.post(f"/v1/akuma/sources/{source_id}/sync", {})
        return _parse_source_mutation(result)


def _parse_source(result: dict[str, Any]) -> AkumaSource:
    return AkumaSource(
        id=result.get("id", ""),
        name=result.get("name", ""),
        dialect=result.get("dialect", ""),
        is_manual=bool(result.get("isManual", False)),
        target_schemas=list(result.get("targetSchemas", []) or []),
        status=result.get("status", ""),
        created_at=result.get("createdAt", ""),
        updated_at=result.get("updatedAt", ""),
        last_error=result.get("lastError"),
        last_synced_at=result.get("lastSyncedAt"),
        admission_mode=result.get("admissionMode"),
        above_cap=result.get("aboveCap"),
        table_count_visible=result.get("tableCountVisible"),
    )


def _parse_source_mutation(result: dict[str, Any]) -> AkumaSourceMutationResponse:
    source_payload = result.get("source")
    source = _parse_source(source_payload) if isinstance(source_payload, dict) else None
    return AkumaSourceMutationResponse(
        status=result.get("status", ""),
        source_id=result.get("sourceId"),
        tables=result.get("tables"),
        source=source,
    )



def _metric_response_error(raw: Any) -> KaizenError:
    return KaizenError(
        "metric response malformed", code="INVALID_RESPONSE",
        data=raw if isinstance(raw, dict) else {"response": raw},
    )


def _metric_string(payload: dict[str, Any], key: str, *, identifier: bool = False) -> str:
    value = payload[key]
    if not isinstance(value, str) or not value or (not identifier and not value.strip()):
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _metric_version(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError("version must be a positive integer")
    return value


def _parse_metric_field_status(payload: dict[str, Any]) -> AkumaMetricFieldStatus:
    return AkumaMetricFieldStatus(
        table=_metric_string(payload, "table"), measure=_metric_string(payload, "measure"),
        date=_metric_string(payload, "date"), filter=_metric_string(payload, "filter"),
    )


def _parse_metric_recipe(payload: dict[str, Any]) -> AkumaMetricRecipe:
    metric_filter = payload["filter"]
    parsed_filter = None
    if metric_filter is not None:
        if not isinstance(metric_filter, dict) or not isinstance(metric_filter.get("keep"), bool):
            raise ValueError("filter must be null or a column and boolean keep")
        parsed_filter = AkumaMetricFilter(
            column=_metric_string(metric_filter, "column", identifier=True),
            keep=metric_filter["keep"],
        )
    return AkumaMetricRecipe(
        table=_metric_string(payload, "table", identifier=True),
        measure=_metric_string(payload, "measure", identifier=True),
        date_column=_metric_string(payload, "dateColumn", identifier=True), filter=parsed_filter,
    )


def _parse_metric_candidate(payload: dict[str, Any]) -> AkumaMetricCandidate:
    saved = payload.get("savedVersion")
    return AkumaMetricCandidate(
        option_id=_metric_string(payload, "optionId"),
        recipe=_parse_metric_recipe(payload["recipe"]),
        field_status=_parse_metric_field_status(payload["fieldStatus"]),
        saved_version=_metric_version(saved) if saved is not None else None,
    )


def _parse_metric_definition(payload: dict[str, Any]) -> AkumaMetricDefinition:
    return AkumaMetricDefinition(
        id=_metric_string(payload, "id"), term=_metric_string(payload, "term"),
        version=_metric_version(payload["version"]),
        created_at=_metric_string(payload, "createdAt"),
        recipe=_parse_metric_recipe(payload["recipe"]),
        field_status=_parse_metric_field_status(payload["fieldStatus"]),
    )


def _parse_metric(payload: dict[str, Any]) -> AkumaMetric:
    if not isinstance(payload, dict) or not isinstance(payload.get("applied"), bool):
        raise ValueError("metric requires boolean applied")
    if payload["applied"]:
        for field in [
            "term", "origin", "recipeDigest", "sqlDigest", "computedAt", "status",
            "checkedAt", "canonicalPrompt",
        ]:
            _metric_string(payload, field)
        for field in ["recipe", "month", "readBack", "activeAtCompletion"]:
            if field not in payload or (
                field != "activeAtCompletion" and not isinstance(payload[field], dict)
            ):
                raise ValueError(f"metric requires {field}")
    else:
        _metric_string(payload, "reason")
    for field in [
        "reason", "detail", "term", "definitionId", "origin", "recipeDigest", "sqlDigest",
        "computedAt", "status", "checkedAt", "canonicalPrompt",
    ]:
        if payload.get(field) is not None:
            _metric_string(payload, field)
    month = payload.get("month")
    parsed_month = None
    if month is not None:
        parsed_month = AkumaMetricMonth(
            _metric_string(month, "label"), _metric_string(month, "start"),
            _metric_string(month, "endExclusive"),
        )
    active = payload.get("activeAtCompletion")
    parsed_active = None
    if active is not None:
        parsed_active = AkumaMetricActive(
            id=_metric_string(active, "id"), version=_metric_version(active["version"]),
            recipe_digest=_metric_string(active, "recipeDigest"),
        )
    read_back = payload.get("readBack")
    parsed_read_back = None
    if read_back is not None:
        for field in ["fields", "checked", "notVerified"]:
            if not isinstance(read_back[field], list):
                raise ValueError(f"readBack.{field} must be an array")
        for field in ["checked", "notVerified"]:
            if not all(isinstance(item, str) for item in read_back[field]):
                raise ValueError(f"readBack.{field} entries must be strings")
        parsed_read_back = AkumaMetricReadBack(
            fields=[AkumaMetricReadBackField(
                field=_metric_string(item, "field"),
                value=_metric_string(
                    item, "value", identifier=item["field"] in ("table", "measure", "date"),
                ),
                status=_metric_string(item, "status"),
            ) for item in read_back["fields"]],
            checked=read_back["checked"], not_verified=read_back["notVerified"],
        )
    recipe = payload.get("recipe")
    version = payload.get("version")
    return AkumaMetric(
        applied=payload["applied"], reason=payload.get("reason"), detail=payload.get("detail"),
        term=payload.get("term"), definition_id=payload.get("definitionId"),
        version=_metric_version(version) if version is not None else None,
        origin=payload.get("origin"),
        recipe=_parse_metric_recipe(recipe) if recipe is not None else None,
        recipe_digest=payload.get("recipeDigest"), sql_digest=payload.get("sqlDigest"),
        month=parsed_month, read_back=parsed_read_back,
        computed_at=payload.get("computedAt"), status=payload.get("status"),
        active_at_completion=parsed_active,
        checked_at=payload.get("checkedAt"), canonical_prompt=payload.get("canonicalPrompt"),
    )


def _confirmed_decodes_path(source_id: str, suffix: str) -> str:
    if not isinstance(source_id, str) or not source_id.strip():
        raise KaizenError("source_id is required", code="INVALID_REQUEST")
    return "/v1/akuma/sources/" + quote(source_id, safe="") + "/confirmed-decodes" + suffix


def _confirmed_decode_response_error(raw: Any) -> KaizenError:
    return KaizenError(
        "confirmed decode response malformed", code="INVALID_RESPONSE",
        data=raw if isinstance(raw, dict) else {"response": raw},
    )


def _confirmed_entries(
    payload: Any, key: str, *, optional: bool = False
) -> list[dict[str, Any]]:
    """A present array of objects; absent or null is empty only when optional."""
    if not isinstance(payload, dict):
        raise TypeError("response must be an object")
    value = payload.get(key)
    if value is None and optional:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{key} must be an array")
    if not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{key} entries must be objects")
    return value


def _cd_text(payload: dict[str, Any], key: str, *, required: bool = False) -> str:
    """A string field; absent or null is "" unless required (non-empty)."""
    value = payload.get(key)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    if required and not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _cd_optional_text(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _cd_optional_int(
    payload: dict[str, Any], key: str, *, minimum: int = 1
) -> int | None:
    """An integer field (never a bool) of at least `minimum`; absent or null is None."""
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return value


def _cd_int(payload: dict[str, Any], key: str, *, minimum: int = 1) -> int:
    """A required integer field (never a bool) of at least `minimum`."""
    value = _cd_optional_int(payload, key, minimum=minimum)
    if value is None:
        raise ValueError(f"{key} is required")
    return value


def _cd_object(payload: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    if value is not None and not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return value


def _cd_required_object(payload: dict[str, Any], key: str) -> dict[str, Any]:
    value = _cd_object(payload, key)
    if value is None:
        raise ValueError(f"{key} is required")
    return value


def _require_request_version(value: Any) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise KaizenError("expected_active_version must be an integer", code="INVALID_REQUEST")


def _abstained_envelope_problem(
    envelope: dict[str, Any], confirmed: list[AkumaConfirmedSemantic] | None
) -> str | None:
    """Why an abstained envelope is malformed, or None.

    abstained withholds the answer: no confirmed claim, no clarification or
    provenance member (not even null), and no result beyond an absent or null
    one or exactly the oversized-replay placeholder: the keys `sql` (the empty
    string) and `warnings` (a non-empty list of non-blank strings), nothing
    else.
    """
    if confirmed:
        return "must not include confirmedSemantics"
    for key in ("clarification", "provenance"):
        if key in envelope:
            return f"must not include {key}"
    query_result = envelope.get("result")
    if query_result is None:
        return None
    if not isinstance(query_result, dict):
        return "result must be an object"
    if set(query_result) != {"sql", "warnings"} or query_result["sql"] != "":
        return "must not include an answer"
    warnings = query_result["warnings"]
    if (
        not isinstance(warnings, list)
        or not warnings
        or not all(isinstance(item, str) and item.strip() for item in warnings)
    ):
        return "result must be the warning-only oversized-replay placeholder"
    return None


def _parse_confirmed_semantic(payload: dict[str, Any]) -> AkumaConfirmedSemantic:
    return AkumaConfirmedSemantic(
        id=_cd_text(payload, "id", required=True), version=_cd_int(payload, "version"),
        source_schema=_cd_text(payload, "sourceSchema", required=True),
        source_table=_cd_text(payload, "sourceTable", required=True),
        source_column=_cd_text(payload, "sourceColumn", required=True),
        proof_kind=_cd_text(payload, "proofKind", required=True),
        confirmed_by=_cd_text(payload, "confirmedBy", required=True),
        confirmed_at=_cd_text(payload, "confirmedAt", required=True),
        promotion_record_digest=_cd_text(payload, "promotionRecordDigest", required=True),
    )


def _parse_confirmed_decode_column(payload: dict[str, Any]) -> AkumaConfirmedDecodeColumn:
    return AkumaConfirmedDecodeColumn(
        source_schema=_cd_text(payload, "sourceSchema", required=True),
        source_table=_cd_text(payload, "sourceTable", required=True),
        source_column=_cd_text(payload, "sourceColumn", required=True),
    )


def _parse_confirmed_decode_drift(payload: dict[str, Any]) -> AkumaConfirmedDecodeDrift:
    decode_id = _cd_optional_text(payload, "id")
    if decode_id is not None and not decode_id.strip():
        raise ValueError("id must be a non-empty string")
    target = _cd_object(payload, "target")
    return AkumaConfirmedDecodeDrift(
        reason=_cd_text(payload, "reason", required=True),
        id=decode_id,
        version=_cd_optional_int(payload, "version"),
        target=_parse_confirmed_decode_column(target) if target is not None else None,
    )


def _parse_confirmed_decode_target(payload: dict[str, Any]) -> AkumaConfirmedDecodeTarget:
    return AkumaConfirmedDecodeTarget(
        source_schema=_cd_text(payload, "sourceSchema", required=True),
        source_table=_cd_text(payload, "sourceTable", required=True),
        source_column=_cd_text(payload, "sourceColumn", required=True),
        lookup_schema=_cd_text(payload, "lookupSchema", required=True),
        lookup_table=_cd_text(payload, "lookupTable", required=True),
        code_column=_cd_text(payload, "codeColumn", required=True),
        label_column=_cd_text(payload, "labelColumn", required=True),
        scope_column=_cd_optional_text(payload, "scopeColumn"),
    )


def _parse_confirmed_decode_selection(payload: dict[str, Any]) -> AkumaConfirmedDecodeSelection:
    # categoryOrScope is required on the wire: a string, or null when scopeless.
    if "categoryOrScope" not in payload:
        raise ValueError("categoryOrScope is required")
    meanings = payload["codeToMeaning"]
    if not isinstance(meanings, dict) or not all(
        isinstance(code, str) and isinstance(label, str) for code, label in meanings.items()
    ):
        raise ValueError("codeToMeaning must map strings to strings")
    return AkumaConfirmedDecodeSelection(
        category_or_scope=_cd_optional_text(payload, "categoryOrScope"),
        code_to_meaning=dict(meanings),
    )


def _parse_confirmed_decode_digests(payload: dict[str, Any]) -> AkumaConfirmedDecodeDigests:
    return AkumaConfirmedDecodeDigests(
        evidence_digest=_cd_text(payload, "evidenceDigest", required=True),
        proposal_digest=_cd_text(payload, "proposalDigest", required=True),
        verification_digest=_cd_text(payload, "verificationDigest", required=True),
        object_schema_fingerprint=_cd_text(payload, "objectSchemaFingerprint", required=True),
        target_binding_digest=_cd_text(payload, "targetBindingDigest", required=True),
        promotion_record_digest=_cd_optional_text(payload, "promotionRecordDigest"),
        lookup_data_sha256=_cd_optional_text(payload, "lookupDataSha256"),
    )


def _parse_confirmed_decode_check(payload: dict[str, Any]) -> AkumaConfirmedDecodeCheck:
    truncated = payload.get("truncated")
    if not isinstance(truncated, bool):
        raise ValueError("truncated must be a boolean")
    return AkumaConfirmedDecodeCheck(
        name=_cd_text(payload, "name", required=True),
        outcome=_cd_text(payload, "outcome", required=True),
        reason=_cd_text(payload, "reason", required=True), truncated=truncated,
    )


def _parse_confirmed_decode_warning(payload: dict[str, Any]) -> AkumaConfirmedDecodeWarning:
    # Optional members, when present, are never null: a list of strings and a
    # count of at least 1.
    columns = payload.get("alternateLabelColumns")
    if "alternateLabelColumns" in payload and (
        not isinstance(columns, list) or not all(isinstance(item, str) for item in columns)
    ):
        raise ValueError("alternateLabelColumns must be an array of strings")
    return AkumaConfirmedDecodeWarning(
        code=_cd_text(payload, "code", required=True),
        alternate_label_columns=columns,
        competing_scope_count=(
            _cd_int(payload, "competingScopeCount") if "competingScopeCount" in payload else None
        ),
    )


_REFUSED_VERDICTS = frozenset({"Contradicted", "Inconclusive"})


def _parse_check_confirmed_decode(result: Any) -> AkumaCheckConfirmedDecodeResponse:
    verdict = _cd_text(result, "verdict", required=True)
    compatible = verdict == "DataCompatible"
    refused = verdict in _REFUSED_VERDICTS
    # Every present check and warning entry is complete, for any verdict;
    # DataCompatible requires warnings and every known verdict checks.
    checks = [
        _parse_confirmed_decode_check(item)
        for item in _confirmed_entries(result, "checks", optional=not (compatible or refused))
    ]
    warnings = None
    if compatible or result.get("warnings") is not None:
        warnings = [
            _parse_confirmed_decode_warning(item)
            for item in _confirmed_entries(result, "warnings")
        ]
    if refused:
        # failedCheck is always present; "" when no named check failed. target
        # is omitted when unresolved, but a present one (never null) is complete.
        if not isinstance(result.get("failedCheck"), str):
            raise ValueError("failedCheck must be a string")
        return AkumaCheckConfirmedDecodeResponse(
            verdict=verdict, checks=checks, warnings=warnings,
            target=(
                _parse_confirmed_decode_target(_cd_required_object(result, "target"))
                if "target" in result else None
            ),
            reason=_cd_text(result, "reason", required=True),
            failed_check=result["failedCheck"],
        )
    if not compatible:
        # A verdict this SDK version does not know is never confirmable and
        # carries only its checks and warnings; handle it generically.
        return AkumaCheckConfirmedDecodeResponse(verdict=verdict, checks=checks, warnings=warnings)
    return AkumaCheckConfirmedDecodeResponse(
        verdict=verdict, checks=checks, warnings=warnings,
        target=_parse_confirmed_decode_target(_cd_required_object(result, "target")),
        verification_id=_cd_text(result, "verificationId", required=True),
        expires_at=_cd_text(result, "expiresAt", required=True),
        expected_active_version=_cd_int(result, "expectedActiveVersion", minimum=0),
        preview=_parse_confirmed_decode_selection(_cd_required_object(result, "preview")),
        digests=_parse_confirmed_decode_digests(_cd_required_object(result, "digests")),
    )


def _parse_confirmed_decode_mutation(result: Any) -> AkumaConfirmedDecodeMutationResponse:
    try:
        payload = _cd_required_object(result, "confirmedDecode")
        # replayed and supersededVersion are required wire keys: an omitted one
        # must not read as a fresh, non-superseding confirmation.
        replayed = payload.get("replayed")
        if not isinstance(replayed, bool):
            raise ValueError("replayed must be a boolean")
        if "supersededVersion" not in payload:
            raise ValueError("supersededVersion is required")
        return AkumaConfirmedDecodeMutationResponse(confirmed_decode=AkumaConfirmedDecodeSummary(
            id=_cd_text(payload, "id", required=True),
            source_id=_cd_text(payload, "sourceId", required=True),
            version=_cd_int(payload, "version"),
            superseded_version=_cd_optional_int(payload, "supersededVersion"),
            state=_cd_text(payload, "state", required=True), replayed=replayed,
            target=_parse_confirmed_decode_column(_cd_required_object(payload, "target")),
            confirmed_at=_cd_text(payload, "confirmedAt", required=True),
            digests=_parse_confirmed_decode_digests(_cd_required_object(payload, "digests")),
            ended_at=_cd_optional_text(payload, "endedAt"),
            end_reason=_cd_optional_text(payload, "endReason"),
        ))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise _confirmed_decode_response_error(result) from error


def _parse_active_confirmed_decode(payload: dict[str, Any]) -> AkumaActiveConfirmedDecode:
    return AkumaActiveConfirmedDecode(
        id=_cd_text(payload, "id", required=True), version=_cd_int(payload, "version"),
        confirmed_at=_cd_text(payload, "confirmedAt", required=True),
        target=_parse_confirmed_decode_target(_cd_required_object(payload, "target")),
        selection=_parse_confirmed_decode_selection(_cd_required_object(payload, "selection")),
        digests=_parse_confirmed_decode_digests(_cd_required_object(payload, "digests")),
    )
