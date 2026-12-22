from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Generator, Iterable, Mapping
from contextlib import suppress
from typing import Any
from urllib.parse import quote, urlencode

from .._types import QueryMode, SQLDialect
from ..errors import KaizenError
from ..http import HttpClient
from ..models import (
    AkumaActiveConfirmedDecode,
    AkumaAlertEvent,
    AkumaAlertEventsResponse,
    AkumaAlertRule,
    AkumaAlertsResponse,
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
    AkumaCreateAlertRequest,
    AkumaCreateMetricDefinitionResponse,
    AkumaCreateSavedQueryRequest,
    AkumaCurationInput,
    AkumaCurationResponse,
    AkumaCurationRule,
    AkumaEvaluateAlertRequest,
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
    AkumaRunSavedQueryRequest,
    AkumaSavedQueriesResponse,
    AkumaSavedQuery,
    AkumaSavedQueryRun,
    AkumaSchemaResponse,
    AkumaSource,
    AkumaSourceMutationResponse,
    AkumaSourcesResponse,
    AkumaSourceTenantPolicy,
    AkumaSuggestConfirmedDecodesRequest,
    AkumaSuggestConfirmedDecodesResponse,
    AkumaSuggestedInlineCandidate,
    AkumaSuggestedLookupCandidate,
    AkumaTable,
    AkumaTenantPolicyInput,
    AkumaTenantScopeReceipt,
    AkumaTenantTokenRequest,
    AkumaTenantTokenResponse,
    AkumaUnansweredQuestion,
    AkumaUnansweredQuestionsResponse,
    AkumaUpdateAlertRequest,
    AkumaUpdateSavedQueryRequest,
    AkumaVerifySavedQueryRequest,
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

    def execute_verified(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
    ) -> list[dict[str, Any]]:
        """Run an original tenant-scoped reply on an idle DB-API connection.

        The reply's checker selects PostgreSQL, or MySQL and MariaDB.
        """
        sql = _verified_sql(reply, tenant_id, rls_setting, timeout_ms)
        if _is_mysql(reply):
            return _run_mysql(conn, sql, timeout_ms)
        _require_idle(conn, "execute_verified")
        autocommit = bool(getattr(conn, "autocommit", False))
        cur = conn.cursor()
        try:
            cur.execute("BEGIN READ ONLY" if autocommit else "SET TRANSACTION READ ONLY")
            cur.execute(_DBAPI_TIMEOUT, (f"{timeout_ms}ms",))
            if rls_setting:
                cur.execute(_DBAPI_RLS, (rls_setting, tenant_id))
            cur.execute(sql)
            rows = _dict_rows(cur, cur.fetchall())
            if autocommit:
                cur.execute("COMMIT")
            else:
                conn.commit()
        except BaseException:
            # Cleanup failures must not replace the error that caused them.
            with suppress(BaseException):
                if autocommit:
                    cur.execute("ROLLBACK")
                else:
                    conn.rollback()
            with suppress(BaseException):
                cur.close()
            raise
        cur.close()
        return rows

    async def execute_verified_async(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
    ) -> list[dict[str, Any]]:
        """Run on an idle asyncpg or psycopg async connection, or on aiomysql
        for a MySQL or MariaDB reply."""
        sql = _verified_sql(reply, tenant_id, rls_setting, timeout_ms)
        if _is_mysql(reply):
            return await _run_mysql_async(conn, sql, timeout_ms)
        if callable(getattr(conn, "fetch", None)) and callable(getattr(conn, "transaction", None)):
            in_transaction = getattr(conn, "is_in_transaction", None)
            if callable(in_transaction) and in_transaction():
                raise _not_idle("execute_verified_async")
            original = None
            try:
                async with conn.transaction(readonly=True):
                    try:
                        await conn.execute(
                            "SELECT pg_catalog.set_config('statement_timeout', $1, true)",
                            f"{timeout_ms}ms",
                        )
                        if rls_setting:
                            await conn.execute(
                                "SELECT pg_catalog.set_config($1, $2, true)", rls_setting, tenant_id
                            )
                        records = await conn.fetch(sql)
                        if records:
                            # Record.keys() repeats a duplicate name. dict() drops it.
                            _unique_columns(records[0].keys())
                        return [dict(record) for record in records]
                    except BaseException as exc:
                        original = exc
                        raise
            except BaseException:
                # A failing transaction.__aexit__ must not replace the query error.
                if original is not None:
                    raise original
                raise

        _require_idle(conn, "execute_verified_async")
        autocommit = bool(getattr(conn, "autocommit", False))
        cur = conn.cursor()
        if inspect.isawaitable(cur):
            cur = await cur
        try:
            await cur.execute("BEGIN READ ONLY" if autocommit else "SET TRANSACTION READ ONLY")
            await cur.execute(_DBAPI_TIMEOUT, (f"{timeout_ms}ms",))
            if rls_setting:
                await cur.execute(_DBAPI_RLS, (rls_setting, tenant_id))
            await cur.execute(sql)
            rows = _dict_rows(cur, await cur.fetchall())
            if autocommit:
                await cur.execute("COMMIT")
            else:
                await conn.commit()
        except BaseException:
            with suppress(BaseException):
                if autocommit:
                    await cur.execute("ROLLBACK")
                else:
                    await conn.rollback()
            with suppress(BaseException):
                await cur.close()
            raise
        await cur.close()
        return rows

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

        if "code" in result and not isinstance(result["code"], str):
            raise KaizenError("invalid interactive response code", code="INVALID_RESPONSE")
        if status == "completed" and result.get("code") == "tenant_scope_unproven":
            raise KaizenError(
                "completed query cannot have unproven tenant scope", code="INVALID_RESPONSE"
            )
        tenant_scope = None
        if "tenantScope" in result:
            try:
                if status != "completed" or result.get("code"):
                    raise ValueError("tenantScope requires completed status without an error code")
                tenant_scope = _parse_tenant_scope(result["tenantScope"])
            except ValueError as error:
                raise KaizenError(
                    "invalid interactive tenantScope", code="INVALID_RESPONSE", data=result
                ) from error

        return AkumaInteractiveQueryResponse(
            status=status,
            code=result.get("code"),
            tenant_scope=tenant_scope,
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

    def list_curation(self, source_id: str) -> AkumaCurationResponse:
        """List glossary rules."""
        path = _tenant_path(source_id, "curation")
        data = self._http.request("GET", path)
        return AkumaCurationResponse.from_dict(data)

    def upsert_curation_rule(
        self, source_id: str, request: AkumaCurationInput
    ) -> AkumaCurationRule:
        """Set a display name or exclusion for a table or column."""
        path = _tenant_path(source_id, "curation")
        data = self._http.request("PUT", path, request.to_dict())
        return AkumaCurationRule.from_dict(data)

    def delete_curation_rule(self, source_id: str, rule_id: str) -> None:
        """Remove a glossary rule."""
        path = _tenant_path(source_id, "curation") + "/" + _source_item(rule_id)
        self._http.delete_no_content(path)

    def list_saved_queries(self, source_id: str) -> AkumaSavedQueriesResponse:
        """List saved SQL and current verification status."""
        path = _tenant_path(source_id, "saved-queries")
        data = self._http.request("GET", path)
        return AkumaSavedQueriesResponse.from_dict(data)

    def create_saved_query(
        self, source_id: str, request: AkumaCreateSavedQueryRequest
    ) -> AkumaSavedQuery:
        """Save a read-only SQL draft."""
        path = _tenant_path(source_id, "saved-queries")
        data = self._http.request("POST", path, request.to_dict())
        return AkumaSavedQuery.from_dict(data)

    def update_saved_query(
        self, source_id: str, query_id: str, request: AkumaUpdateSavedQueryRequest
    ) -> AkumaSavedQuery:
        """Edit a saved query. Changing SQL clears verification."""
        path = _tenant_path(source_id, "saved-queries") + "/" + _source_item(query_id)
        data = self._http.request("PATCH", path, request.to_dict())
        return AkumaSavedQuery.from_dict(data)

    def delete_saved_query(self, source_id: str, query_id: str) -> None:
        """Delete a saved query and its alerts."""
        path = _tenant_path(source_id, "saved-queries") + "/" + _source_item(query_id)
        self._http.delete_no_content(path)

    def verify_saved_query(
        self, source_id: str, query_id: str, request: AkumaVerifySavedQueryRequest | None = None
    ) -> AkumaSavedQuery:
        """Verify SQL against the current source and exclusions."""
        path = _tenant_path(source_id, "saved-queries") + "/" + _source_item(query_id) + "/verify"
        data = self._http.request("POST", path, request.to_dict() if request else {})
        return AkumaSavedQuery.from_dict(data)

    def unverify_saved_query(self, source_id: str, query_id: str) -> AkumaSavedQuery:
        """Clear verification and pause active alerts."""
        path = _tenant_path(source_id, "saved-queries") + "/" + _source_item(query_id) + "/unverify"
        data = self._http.request("POST", path)
        return AkumaSavedQuery.from_dict(data)

    def run_saved_query(
        self, source_id: str, query_id: str, request: AkumaRunSavedQueryRequest | None = None
    ) -> AkumaSavedQueryRun:
        """Execute stored SQL without model generation."""
        path = _tenant_path(source_id, "saved-queries") + "/" + _source_item(query_id) + "/run"
        data = self._http.request("POST", path, request.to_dict() if request else {})
        return AkumaSavedQueryRun.from_dict(data)

    def list_alerts(self, source_id: str) -> AkumaAlertsResponse:
        """List scheduled alerts."""
        path = _tenant_path(source_id, "alerts")
        data = self._http.request("GET", path)
        return AkumaAlertsResponse.from_dict(data)

    def create_alert(self, source_id: str, request: AkumaCreateAlertRequest) -> AkumaAlertRule:
        """Schedule a verified query or active metric."""
        path = _tenant_path(source_id, "alerts")
        data = self._http.request("POST", path, request.to_dict())
        return AkumaAlertRule.from_dict(data)

    def update_alert(
        self, source_id: str, alert_id: str, request: AkumaUpdateAlertRequest
    ) -> AkumaAlertRule:
        """Pause or resume a scheduled alert."""
        path = _tenant_path(source_id, "alerts") + "/" + _source_item(alert_id)
        data = self._http.request("PATCH", path, request.to_dict())
        return AkumaAlertRule.from_dict(data)

    def delete_alert(self, source_id: str, alert_id: str) -> None:
        """Delete a scheduled alert and its history."""
        path = _tenant_path(source_id, "alerts") + "/" + _source_item(alert_id)
        self._http.delete_no_content(path)

    def list_alert_events(self, source_id: str, alert_id: str) -> AkumaAlertEventsResponse:
        """List the 50 most recent evaluations and delivery outcomes."""
        path = _tenant_path(source_id, "alerts") + "/" + _source_item(alert_id) + "/events"
        data = self._http.request("GET", path)
        return AkumaAlertEventsResponse.from_dict(data)

    def evaluate_alert(
        self, source_id: str, alert_id: str, request: AkumaEvaluateAlertRequest | None = None
    ) -> AkumaAlertEvent:
        """Evaluate an active rule now."""
        path = _tenant_path(source_id, "alerts") + "/" + _source_item(alert_id) + "/evaluate"
        data = self._http.request("POST", path, request.to_dict() if request else {})
        return AkumaAlertEvent.from_dict(data)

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

    def get_tenant_policy(self, source_id: str) -> AkumaSourceTenantPolicy:
        """Read the owner's current PostgreSQL tenant policy."""
        return _parse_tenant_policy(self._http.get(_tenant_path(source_id, "tenant-policy")))

    def upsert_tenant_policy(
        self, source_id: str, policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy
    ) -> AkumaSourceTenantPolicy:
        """Replace the policy and invalidate earlier tenant tokens."""
        path = _tenant_path(source_id, "tenant-policy")
        if isinstance(policy, AkumaSourceTenantPolicy):
            policy = policy.to_input()
        if not isinstance(policy, AkumaTenantPolicyInput):
            raise KaizenError("tenant policy is required", code="INVALID_REQUEST")
        payload = policy.to_dict()
        if not _valid_tenant_policy(payload):
            raise KaizenError("invalid tenant policy", code="INVALID_REQUEST")
        return _parse_tenant_policy(self._http.request("PUT", path, payload))

    def delete_tenant_policy(self, source_id: str) -> None:
        """Remove the policy. A successful delete has no body."""
        path = _tenant_path(source_id, "tenant-policy")
        self._http.delete_no_content(path)

    def mint_tenant_token(
        self, source_id: str, request: AkumaTenantTokenRequest
    ) -> AkumaTenantTokenResponse:
        """Mint a bearer token for one tenant's interactive queries."""
        path = _tenant_path(source_id, "tenant-tokens")
        if not isinstance(request, AkumaTenantTokenRequest):
            raise KaizenError("tenant token request is required", code="INVALID_REQUEST")
        value, schema, ttl = request.tenant_value, request.tenant_schema, request.ttl_seconds
        if (
            (value is None) == (schema is None)
            or not _tenant_text(value if value is not None else schema)
            or (ttl is not None and (type(ttl) is not int or not 60 <= ttl <= 86400))
        ):
            raise KaizenError("invalid tenant token request", code="INVALID_REQUEST")
        result = self._http.post(path, request.to_dict())
        try:
            if not isinstance(result, dict) or result.get("mode") not in (
                "column_scope", "schema_per_tenant"
            ):
                raise ValueError("invalid policy mode")
            token = _cd_text(result, "token", required=True)
            if not token.startswith("kzt_v1."):
                raise ValueError("invalid tenant token prefix")
            return AkumaTenantTokenResponse(
                token=token,
                expires_at=_cd_text(result, "expiresAt", required=True),
                policy_revision=_cd_int(result, "policyRevision"),
                mode=result["mode"],
                source_id=_cd_text(result, "sourceId", required=True),
            )
        except ValueError as error:
            raise KaizenError("invalid tenant token response", code="INVALID_RESPONSE") from error

    def list_unanswered_questions(
        self,
        source_id: str,
        *,
        window: str | None = None,
        scope: str | None = None,
        limit: int | None = None,
    ) -> AkumaUnansweredQuestionsResponse:
        """List groups of unanswered prompts, most frequent first."""
        path = _tenant_path(source_id, "unanswered-questions")
        if (
            (window is not None and window not in _UNANSWERED_WINDOWS)
            or (scope is not None and scope not in ("all", "scoped", "unscoped"))
            or (limit is not None and (type(limit) is not int or not 1 <= limit <= 100))
        ):
            raise KaizenError("invalid unanswered questions filters", code="INVALID_REQUEST")
        filters = {"window": window, "scope": scope, "limit": limit}
        query = urlencode({k: v for k, v in filters.items() if v is not None})
        result = self._http.get(path + ("?" + query if query else ""))
        try:
            if not isinstance(result, dict) or result.get("window") not in _UNANSWERED_WINDOWS:
                raise ValueError("invalid window")
            return AkumaUnansweredQuestionsResponse(
                source_id=_cd_text(result, "sourceId", required=True),
                window=result["window"],
                total_unanswered=_cd_int(result, "totalUnanswered", minimum=0),
                questions=[
                    _parse_unanswered_question(q) for q in _confirmed_entries(result, "questions")
                ],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise KaizenError(
                "invalid unanswered questions response", code="INVALID_RESPONSE"
            ) from error

    def suggest_confirmed_decodes(
        self, source_id: str, request: AkumaSuggestConfirmedDecodesRequest | None = None
    ) -> AkumaSuggestConfirmedDecodesResponse:
        """Discover catalog candidates or observed codes without staging a verification."""
        path = _confirmed_decodes_path(source_id, "/suggest")
        payload = request.to_dict() if request is not None else {}
        target = None
        if any(key in payload for key in ("sourceSchema", "sourceTable", "sourceColumn")):
            try:
                target = _parse_confirmed_decode_column(payload)
            except (TypeError, ValueError) as error:
                raise KaizenError(
                    "supply all three source identifiers", code="INVALID_REQUEST"
                ) from error
        result = self._http.post(path, payload)
        try:
            return _parse_suggestions(result, target)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise KaizenError(
                "invalid confirmed decode suggestion response", code="INVALID_RESPONSE"
            ) from error

    def check_confirmed_decode(
        self, source_id: str, request: AkumaCheckConfirmedDecodeRequest
    ) -> AkumaCheckConfirmedDecodeResponse:
        """Verify a lookup or inline decode of a source column (default-off).

        Branch on `verdict`: only `DataCompatible` returns a `verification_id`.
        """
        path = _confirmed_decodes_path(source_id, "/check")
        if request is None:
            raise KaizenError("check request is required", code="INVALID_REQUEST")
        payload = request.to_dict()
        try:
            target = _parse_confirmed_decode_target(payload)
            if target.kind == "inline_dictionary":
                if request.category_or_scope is not None or not _valid_inline_dictionary(
                    request.code_to_meaning
                ):
                    raise ValueError("invalid inline dictionary")
            elif request.code_to_meaning is not None:
                raise ValueError("lookup request contains dictionary")
        except (KeyError, TypeError, ValueError) as error:
            raise KaizenError("invalid confirmed decode request", code="INVALID_REQUEST") from error
        result = self._http.post(path, payload)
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
        return self.list_sources_response().sources

    def list_sources_response(self) -> AkumaSourcesResponse:
        """List sources with the count and Orders Sample availability."""
        result = self._http.get("/v1/akuma/sources")
        sources = [_parse_source(item) for item in result.get("sources", [])]
        return AkumaSourcesResponse(
            sources=sources,
            count=result.get("count", len(sources)),
            sample_available=bool(result.get("sampleAvailable", False)),
        )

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

    def create_sample_source(self) -> AkumaSourceMutationResponse:
        """Create or reopen the owner's read-only Orders Sample source."""
        return _parse_source_mutation(self._http.post("/v1/akuma/sources/sample", {}))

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
        is_sample=bool(result.get("isSample", False)),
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
        already_existed=result.get("alreadyExisted"),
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


_UNANSWERED_WINDOWS = ("24h", "7d", "30d")


def _source_item(item: str) -> str:
    if not item.strip() or item in (".", ".."):
        raise KaizenError("invalid resource ID", code="INVALID_REQUEST")
    return quote(item, safe="")


def _tenant_path(source_id: str, resource: str) -> str:
    if (
        not isinstance(source_id, str)
        or source_id in ("", ".", "..")
        or any(c.isspace() or c in "/?#" for c in source_id)
    ):
        raise KaizenError("invalid source_id", code="INVALID_REQUEST")
    return f"/v1/akuma/sources/{quote(source_id, safe='')}/{resource}"


def _tenant_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_tenant_policy(p: dict[str, Any]) -> bool:
    for key in ("allowedTables", "sharedReferenceTables", "sharedReferenceSchemas"):
        names = p.get(key, [])
        if not isinstance(names, list) or len(names) > 100 or not all(map(_tenant_text, names)):
            return False
        if len(set(names)) != len(names):
            return False
    if p.get("mode") == "column_scope":
        return (
            _tenant_text(p.get("tenantColumn"))
            and p.get("tenantValueType") in ("text", "uuid", "int64")
            and (p.get("rlsSessionSetting") is None or _tenant_text(p["rlsSessionSetting"]))
            and p.get("tenantSchemaPrefix") is None
            and not p.get("sharedReferenceSchemas")
        )
    return (
        p.get("mode") == "schema_per_tenant"
        and p.get("tenantColumn") is None
        and p.get("tenantValueType") is None
        and p.get("rlsSessionSetting") is None
        and not p.get("allowedTables")
        and not p.get("sharedReferenceTables")
        and (p.get("tenantSchemaPrefix") is None or _tenant_text(p["tenantSchemaPrefix"]))
    )


def _parse_tenant_policy(value: Any) -> AkumaSourceTenantPolicy:
    try:
        if not isinstance(value, dict) or not _valid_tenant_policy(value):
            raise ValueError("invalid policy")
        return AkumaSourceTenantPolicy(
            source_id=_cd_text(value, "sourceId", required=True),
            policy_revision=_cd_int(value, "policyRevision"),
            created_at=_cd_text(value, "createdAt", required=True),
            updated_at=_cd_text(value, "updatedAt", required=True),
            mode=value["mode"],
            tenant_column=value["tenantColumn"],
            tenant_value_type=value["tenantValueType"],
            rls_session_setting=value["rlsSessionSetting"],
            allowed_tables=value["allowedTables"],
            shared_reference_tables=value["sharedReferenceTables"],
            tenant_schema_prefix=value["tenantSchemaPrefix"],
            shared_reference_schemas=value["sharedReferenceSchemas"],
        )
    except (KeyError, ValueError) as error:
        raise KaizenError("invalid tenant policy response", code="INVALID_RESPONSE") from error


def _parse_unanswered_question(q: dict[str, Any]) -> AkumaUnansweredQuestion:
    sample = q["samplePrompt"]
    if (
        not isinstance(q["scoped"], bool)
        or not isinstance(q["promptSha256"], str)
        or not isinstance(q["reason"], str)
        or (sample is not None and (q["scoped"] or not isinstance(sample, str)))
    ):
        raise ValueError("invalid question")
    return AkumaUnansweredQuestion(
        prompt_sha256=q["promptSha256"],
        count=_cd_int(q, "count"),
        distinct_tenant_count=_cd_int(q, "distinctTenantCount", minimum=0),
        reason=q["reason"],
        scoped=q["scoped"],
        last_seen_at=_cd_text(q, "lastSeenAt", required=True),
        sample_prompt=sample,
    )


_DBAPI_TIMEOUT = "SELECT pg_catalog.set_config('statement_timeout', %s, true)"
_DBAPI_RLS = "SELECT pg_catalog.set_config(%s, %s, true)"


def _not_idle(method: str) -> KaizenError:
    return KaizenError(f"connection must be idle before {method}", code="INVALID_REQUEST")


def _require_idle(conn: Any, method: str) -> None:
    """Refuse an open transaction, which the runner would commit or roll back.

    psycopg2 and psycopg 3 report libpq's status, where 0 is idle. Other
    drivers may expose neither attribute.
    """
    status = getattr(conn, "get_transaction_status", None)
    if callable(status):
        current = status()
    else:
        current = getattr(getattr(conn, "info", None), "transaction_status", None)
    if current is not None and int(current) != 0:
        raise _not_idle(method)


def _unique_columns(names: Iterable[str]) -> list[str]:
    columns = list(names)
    if len(columns) != len(set(columns)):
        raise KaizenError("Query returned duplicate column names", code="INVALID_RESPONSE")
    return columns


def _dict_rows(cur: Any, rows: Any) -> list[dict[str, Any]]:
    # Check the description, because a mapping row has already lost duplicates.
    columns = _unique_columns(col[0] for col in cur.description)
    return [
        dict(row) if isinstance(row, Mapping) else dict(zip(columns, row)) for row in rows
    ]


def _single_statement(text: str) -> str:
    """Strip one terminator and refuse any other semicolon, even in a literal.

    Drivers using the simple query protocol run every statement in the text, so
    a second one could end the read-only transaction.
    """
    sql = text.strip().removesuffix(";").strip()
    if not sql or ";" in sql:
        raise KaizenError("Expected exactly one SQL statement", code="INVALID_REQUEST")
    return sql


def _verified_sql(
    reply: AkumaInteractiveQueryResponse, tenant_id: str, rls_setting: str | None, timeout_ms: int
) -> str:
    if (
        not isinstance(reply, AkumaInteractiveQueryResponse)
        or reply.status != "completed"
        or reply.code not in (None, "")
        or not isinstance(reply.result, AkumaQueryResponse)
        or reply.result.error not in (None, "")
        or not _tenant_text(reply.result.sql)
        or not isinstance(reply.tenant_scope, AkumaTenantScopeReceipt)
        or not _valid_scope(reply.tenant_scope)
        or not (reply.tenant_scope.scoped_tables or reply.tenant_scope.shared_reference_tables)
    ):
        raise KaizenError("Expected completed, tenant-verified SQL", code="INVALID_REQUEST")
    sql = _single_statement(reply.result.sql)
    if not _tenant_text(tenant_id) or "\0" in tenant_id:
        raise KaizenError("Invalid tenant_id", code="INVALID_REQUEST")
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 300000:
        raise KaizenError("Invalid timeout_ms", code="INVALID_REQUEST")
    if rls_setting not in (None, "") and (
        not isinstance(rls_setting, str)
        or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}\.[a-z_][a-z0-9_]{0,62}", rls_setting)
    ):
        raise KaizenError("Invalid rls_setting", code="INVALID_REQUEST")
    if reply.tenant_scope.rls_armed and not rls_setting:
        raise KaizenError(
            "rls_setting is required for a reply verified with RLS", code="INVALID_REQUEST"
        )
    if _is_mysql(reply):
        if rls_setting:
            raise KaizenError("rls_setting is PostgreSQL only", code="INVALID_REQUEST")
        # Outside string literals and quoted names, verified MySQL SQL has no
        # comment, no other quote and no ||, && or ! except in !=.
        bare = re.sub(r"'[^']*'|`[A-Za-z0-9_]+`", "x", sql)
        if "\\" in sql or re.search(r"[\"#'`]|--|/\*|\|\||&&|!(?!=)", bare):
            raise KaizenError(
                "SQL contains a comment, backslash, quote or operator that verified MySQL SQL"
                " never has",
                code="INVALID_REQUEST",
            )
    return sql


def _is_mysql(reply: AkumaInteractiveQueryResponse) -> bool:
    return reply.tenant_scope is not None and reply.tenant_scope.checker == "sql_parser_mysql"


_MySQLResult = tuple[list[str], list[dict[str, Any]]]

# These modes read valid SQL differently from the checker. ANSI_QUOTES and
# NO_BACKSLASH_ESCAPES are harmless: checked SQL has neither character.
_MYSQL_FORBIDDEN_MODE = re.compile(r"ORACLE|PIPES_AS_CONCAT|HIGH_NOT_PRECEDENCE", re.IGNORECASE)
_MYSQL_MULTI_STATEMENTS = 1 << 16


def _mysql_steps(
    sql: str, timeout_ms: int
) -> Generator[str | None, _MySQLResult, list[dict[str, Any]]]:
    """Yield each statement for the caller to run, or None to close the connection.

    The caller sends back the columns and rows, or throws the driver's error.

    Invariants:
     1. SET TRANSACTION fails with 1568 inside a transaction, before anything
        could commit or roll back the caller's work.
     2. The SQL runs unchanged between START TRANSACTION READ ONLY and ROLLBACK.
     3. The connection leaves with its own timeout restored, or closed.
    """
    try:
        return (yield from _mysql_sequence(sql, timeout_ms))
    except (Exception, GeneratorExit):
        raise
    except BaseException:
        # An interrupt or a cancelled task can leave a half-read reply behind.
        yield None
        raise


def _mysql_sequence(
    sql: str, timeout_ms: int
) -> Generator[str | None, _MySQLResult, list[dict[str, Any]]]:
    # Alone, because PostgreSQL also answers it.
    version = _mysql_text((yield "SELECT VERSION()"), 1)[0]
    mariadb = "mariadb" in version.lower()
    match = re.match(r"(?:5\.5\.5-)?(\d+)\.(\d+)", version, re.ASCII)
    release = (int(match[1]), int(match[2])) if match else (0, 0)
    if release < ((10, 6) if mariadb else (8, 0)):
        raise KaizenError(
            "This reply requires MySQL 8.0 or MariaDB 10.6 or later", code="INVALID_REQUEST"
        )
    name = "max_statement_time" if mariadb else "max_execution_time"
    settings = (
        "SELECT @@session.sql_mode, @@character_set_client, @@character_set_connection,"
        f" @@session.{name}"
    )
    sql_mode, client, connection, saved = _mysql_text((yield settings), 4)
    mode = _MYSQL_FORBIDDEN_MODE.search(sql_mode)
    if mode:
        raise KaizenError(
            f"Refusing a MySQL connection in sql_mode {mode[0].upper()}", code="INVALID_REQUEST"
        )
    if not sql.isascii() and not all(
        charset.lower().startswith("utf8") for charset in (client, connection)
    ):
        raise KaizenError(
            "Non-ASCII SQL requires a utf8mb4 MySQL connection", code="INVALID_REQUEST"
        )
    # MariaDB counts seconds to the microsecond, MySQL whole milliseconds.
    if not re.fullmatch(
        r"\d{1,8}(\.\d{1,6})?" if mariadb else r"\d{1,10}", saved, re.ASCII
    ):
        raise KaizenError(
            f"Cannot read {name} from the MySQL connection", code="INVALID_REQUEST"
        )
    limit = f"{timeout_ms / 1000:.3f}" if mariadb else str(timeout_ms)
    if 0 < float(saved) < float(limit):
        limit = saved

    restore = f"SET SESSION {name} = {saved}"
    try:
        yield "SET TRANSACTION READ ONLY"
    except Exception as exc:
        if 1568 in (getattr(exc, "errno", None), *exc.args[:1]):
            raise _not_idle("running a verified reply") from exc
        yield None
        raise
    try:
        yield "START TRANSACTION READ ONLY"
        yield f"SET SESSION {name} = {limit}"
        columns, rows = yield sql
        if not columns:
            raise KaizenError("Query returned no result set", code="INVALID_RESPONSE")
    except Exception:
        try:
            yield "ROLLBACK"
            yield restore
        except Exception:
            yield None
        raise
    try:
        yield "ROLLBACK"
        yield restore
    except Exception:
        yield None
        raise
    return rows


def _mysql_text(result: _MySQLResult, count: int) -> list[str]:
    """Return the first row as text. Drivers differ in the types they return."""
    values = list(result[1][0].values()) if result[1] else []
    if len(values) != count:
        raise KaizenError("Expected a MySQL connection", code="INVALID_REQUEST")
    return [
        v.decode("ascii", "replace") if isinstance(v, (bytes, bytearray))
        else format(v, "f") if isinstance(v, float) else str(v)
        for v in values
    ]


def _require_mysql(conn: Any) -> None:
    # psycopg opens a transaction for any statement, so refuse it before one runs.
    # aiomysql also has get_transaction_status(), so that name proves nothing.
    if not callable(getattr(conn, "cursor", None)) or hasattr(
        getattr(conn, "info", None), "transaction_status"
    ):
        raise KaizenError("Expected a MySQL connection", code="INVALID_REQUEST")


def _mysql_close(conn: Any) -> Any:
    """Close for good. close() alone returns a pooled connection to its pool."""
    for name in ("invalidate", "disconnect", "close"):
        method = getattr(conn, name, None)
        if callable(method):
            return method()
    return None


def _run_mysql(conn: Any, sql: str, timeout_ms: int) -> list[dict[str, Any]]:
    _require_mysql(conn)
    # aiomysql always sets this flag, so the async runner cannot refuse it. Both
    # runners refuse every semicolon, so the SQL is one statement either way.
    client_flag = getattr(conn, "client_flag", 0)
    if isinstance(client_flag, int) and client_flag & _MYSQL_MULTI_STATEMENTS:
        raise KaizenError(
            "Refusing a MySQL connection that allows multiple statements."
            " With mysqlclient, connect with multi_statements=False",
            code="INVALID_REQUEST",
        )
    steps = _mysql_steps(sql, timeout_ms)
    cur = conn.cursor()
    try:
        statement = next(steps)
        while True:
            if statement is None:
                with suppress(BaseException):
                    _mysql_close(conn)
                statement = steps.send(([], []))
                continue
            try:
                # No arguments, so the driver never interprets a % in the SQL.
                cur.execute(statement)
                result = _mysql_result(cur, cur.fetchall() if cur.description else [])
            except BaseException as exc:
                statement = steps.throw(exc)
            else:
                statement = steps.send(result)
    except StopIteration as done:
        rows: list[dict[str, Any]] = done.value
        return rows
    finally:
        with suppress(Exception):
            cur.close()


async def _run_mysql_async(conn: Any, sql: str, timeout_ms: int) -> list[dict[str, Any]]:
    _require_mysql(conn)
    steps = _mysql_steps(sql, timeout_ms)
    cur = await _awaited(conn.cursor())
    try:
        statement = next(steps)
        while True:
            if statement is None:
                with suppress(BaseException):
                    await _awaited(_mysql_close(conn))
                statement = steps.send(([], []))
                continue
            try:
                await _awaited(cur.execute(statement))
                result = _mysql_result(
                    cur, await _awaited(cur.fetchall()) if cur.description else []
                )
            except BaseException as exc:
                statement = steps.throw(exc)
            else:
                statement = steps.send(result)
    except StopIteration as done:
        rows: list[dict[str, Any]] = done.value
        return rows
    finally:
        with suppress(Exception):
            await _awaited(cur.close())


def _mysql_result(cur: Any, rows: Any) -> _MySQLResult:
    if not cur.description:
        return [], []
    return [col[0] for col in cur.description], _dict_rows(cur, rows)


async def _awaited(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _valid_scope(scope: AkumaTenantScopeReceipt) -> bool:
    return (
        scope.verified is True
        and scope.mode in ("column_ast", "column_ast_and_rls", "schema_per_tenant")
        and scope.checker in ("sql_parser_pg", "sql_parser_pg+db_txn", "sql_parser_mysql")
        and scope.rls_armed is (scope.mode == "column_ast_and_rls")
        and (not scope.rls_armed or scope.checker == "sql_parser_pg+db_txn")
        and type(scope.scoped_tables) is int and scope.scoped_tables >= 0
        and type(scope.shared_reference_tables) is int and scope.shared_reference_tables >= 0
    )


def _parse_tenant_scope(value: Any) -> AkumaTenantScopeReceipt:
    fields = {"mode", "verified", "scopedTables", "sharedReferenceTables", "rlsArmed", "checker"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid tenant scope")
    scope = AkumaTenantScopeReceipt(
        mode=value["mode"],
        verified=value["verified"],
        scoped_tables=value["scopedTables"],
        shared_reference_tables=value["sharedReferenceTables"],
        rls_armed=value["rlsArmed"],
        checker=value["checker"],
    )
    if not _valid_scope(scope):
        raise ValueError("invalid tenant scope")
    return scope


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
    kind = payload.get("kind")
    if "kind" in payload and kind not in ("inline_dictionary", "lookup_table"):
        raise ValueError("invalid decode kind")
    if kind == "inline_dictionary" and "categoryOrScope" in payload:
        raise ValueError("inline target contains categoryOrScope")
    return AkumaConfirmedDecodeColumn(
        kind=kind,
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
    column = _parse_confirmed_decode_column(payload)
    inline = column.kind == "inline_dictionary"
    lookup_fields = ("lookupSchema", "lookupTable", "codeColumn", "labelColumn", "scopeColumn")
    if inline and any(key in payload for key in lookup_fields):
        raise ValueError("inline target contains lookup fields")
    return AkumaConfirmedDecodeTarget(
        kind=column.kind,
        source_schema=column.source_schema,
        source_table=column.source_table,
        source_column=column.source_column,
        lookup_schema=None if inline else _cd_text(payload, "lookupSchema", required=True),
        lookup_table=None if inline else _cd_text(payload, "lookupTable", required=True),
        code_column=None if inline else _cd_text(payload, "codeColumn", required=True),
        label_column=None if inline else _cd_text(payload, "labelColumn", required=True),
        scope_column=_cd_optional_text(payload, "scopeColumn"),
    )


def _valid_inline_value(value: object, limit: int) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and "\x00" not in value
            and len(value.encode("utf-8")) <= limit)


def _valid_inline_dictionary(pairs: object) -> bool:
    return isinstance(pairs, dict) and 1 <= len(pairs) <= 100 and all(
        _valid_inline_value(key, 64) and _valid_inline_value(label, 128)
        for key, label in pairs.items()
    )


def _already_confirmed(payload: dict[str, Any]) -> bool:
    value = payload["alreadyConfirmed"]
    if not isinstance(value, bool):
        raise ValueError("alreadyConfirmed must be a boolean")
    return value


def _parse_suggestions(
    result: dict[str, Any], target: AkumaConfirmedDecodeColumn | None
) -> AkumaSuggestConfirmedDecodesResponse:
    if target is None:
        if result["mode"] != "discover" or len(result) != 3:
            raise ValueError("expected discovery")
        lookups = _confirmed_entries(result, "lookupCandidates")
        inline = _confirmed_entries(result, "inlineCandidates")
        if len(lookups) > 25 or len(inline) > 25:
            raise ValueError("too many candidates")
        lookup_candidates = []
        for item in lookups:
            column = _parse_confirmed_decode_column(item)
            if item["reason"] not in ("foreign_key", "name_match"):
                raise ValueError("invalid lookup reason")
            lookup_candidates.append(AkumaSuggestedLookupCandidate(
                source_schema=column.source_schema,
                source_table=column.source_table,
                source_column=column.source_column,
                lookup_schema=_cd_text(item, "lookupSchema", required=True),
                lookup_table=_cd_text(item, "lookupTable", required=True),
                code_column=_cd_text(item, "codeColumn", required=True),
                label_column=_cd_text(item, "labelColumn", required=True),
                scope_column=(_cd_text(item, "scopeColumn", required=True)
                              if "scopeColumn" in item else None),
                reason=item["reason"],
                already_confirmed=_already_confirmed(item),
            ))
        inline_candidates = []
        for item in inline:
            column = _parse_confirmed_decode_column(item)
            estimate = _cd_int(item, "estimatedDistinct", minimum=0)
            if estimate > 100:
                raise ValueError("invalid distinct estimate")
            inline_candidates.append(AkumaSuggestedInlineCandidate(
                source_schema=column.source_schema,
                source_table=column.source_table,
                source_column=column.source_column,
                source_type=_cd_text(item, "sourceType", required=True),
                estimated_distinct=estimate,
                already_confirmed=_already_confirmed(item),
            ))
        return AkumaSuggestConfirmedDecodesResponse(
            mode="discover", lookup_candidates=lookup_candidates,
            inline_candidates=inline_candidates,
        )

    codes = result["codes"]
    if result["mode"] != "codes" or not isinstance(codes, list):
        raise ValueError("expected codes")
    if result["status"] == "refused":
        if codes or len(result) != 4:
            raise ValueError("invalid refusal")
        return AkumaSuggestConfirmedDecodesResponse(
            mode="codes", status="refused", codes=[],
            refusal_reason=_cd_text(result, "refusalReason", required=True),
        )
    if (result["status"] != "ok" or len(result) != 8
            or _parse_confirmed_decode_column(result) != target
            or not 1 <= len(codes) <= 100
            or not all(_valid_inline_value(code, 64) for code in codes)
            or len(set(codes)) != len(codes)):
        raise ValueError("invalid observed codes")
    return AkumaSuggestConfirmedDecodesResponse(
        mode="codes", status="ok", codes=codes, source_schema=target.source_schema,
        source_table=target.source_table, source_column=target.source_column,
        source_type=_cd_text(result, "sourceType", required=True),
        already_confirmed=_already_confirmed(result),
    )


def _parse_confirmed_decode_selection(
    payload: dict[str, Any], target: AkumaConfirmedDecodeTarget
) -> AkumaConfirmedDecodeSelection:
    # categoryOrScope is required on the wire: a string, or null when scopeless.
    if "categoryOrScope" not in payload:
        raise ValueError("categoryOrScope is required")
    meanings = payload["codeToMeaning"]
    if not isinstance(meanings, dict) or not all(
        isinstance(code, str) and isinstance(label, str) for code, label in meanings.items()
    ):
        raise ValueError("codeToMeaning must map strings to strings")
    if target.kind == "inline_dictionary" and (
        payload["categoryOrScope"] is not None or not _valid_inline_dictionary(meanings)
    ):
        raise ValueError("invalid inline selection")
    if target.kind != "inline_dictionary" and not 1 <= len(meanings) <= 250:
        raise ValueError("lookup selection must contain 1–250 pairs")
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
        unused_declared_code_count=(
            _cd_int(payload, "unusedDeclaredCodeCount")
            if "unusedDeclaredCodeCount" in payload else None
        ),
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
    binding = _parse_confirmed_decode_target(_cd_required_object(result, "target"))
    return AkumaCheckConfirmedDecodeResponse(
        verdict=verdict, checks=checks, warnings=warnings,
        target=binding,
        verification_id=_cd_text(result, "verificationId", required=True),
        expires_at=_cd_text(result, "expiresAt", required=True),
        expected_active_version=_cd_int(result, "expectedActiveVersion", minimum=0),
        preview=_parse_confirmed_decode_selection(_cd_required_object(result, "preview"), binding),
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
    target = _parse_confirmed_decode_target(_cd_required_object(payload, "target"))
    return AkumaActiveConfirmedDecode(
        id=_cd_text(payload, "id", required=True), version=_cd_int(payload, "version"),
        confirmed_at=_cd_text(payload, "confirmedAt", required=True),
        target=target,
        selection=_parse_confirmed_decode_selection(
            _cd_required_object(payload, "selection"), target
        ),
        digests=_parse_confirmed_decode_digests(_cd_required_object(payload, "digests")),
    )


class AsyncAkumaClient:
    """Async source operations sharing the parent client's HTTP pool and settings."""

    def __init__(self, client: AkumaClient) -> None:
        self._client = client

    async def execute_verified(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
    ) -> list[dict[str, Any]]:
        return await self._client.execute_verified_async(
            reply, conn, tenant_id=tenant_id, rls_setting=rls_setting, timeout_ms=timeout_ms
        )

    async def list_curation(self, source_id: str) -> AkumaCurationResponse:
        return await asyncio.to_thread(self._client.list_curation, source_id)

    async def upsert_curation_rule(
        self, source_id: str, request: AkumaCurationInput
    ) -> AkumaCurationRule:
        return await asyncio.to_thread(self._client.upsert_curation_rule, source_id, request)

    async def delete_curation_rule(self, source_id: str, rule_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_curation_rule, source_id, rule_id)

    async def list_saved_queries(self, source_id: str) -> AkumaSavedQueriesResponse:
        return await asyncio.to_thread(self._client.list_saved_queries, source_id)

    async def create_saved_query(
        self, source_id: str, request: AkumaCreateSavedQueryRequest
    ) -> AkumaSavedQuery:
        return await asyncio.to_thread(self._client.create_saved_query, source_id, request)

    async def update_saved_query(
        self, source_id: str, query_id: str, request: AkumaUpdateSavedQueryRequest
    ) -> AkumaSavedQuery:
        return await asyncio.to_thread(
            self._client.update_saved_query, source_id, query_id, request
        )

    async def delete_saved_query(self, source_id: str, query_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_saved_query, source_id, query_id)

    async def verify_saved_query(
        self, source_id: str, query_id: str, request: AkumaVerifySavedQueryRequest | None = None
    ) -> AkumaSavedQuery:
        return await asyncio.to_thread(
            self._client.verify_saved_query, source_id, query_id, request
        )

    async def unverify_saved_query(self, source_id: str, query_id: str) -> AkumaSavedQuery:
        return await asyncio.to_thread(self._client.unverify_saved_query, source_id, query_id)

    async def run_saved_query(
        self, source_id: str, query_id: str, request: AkumaRunSavedQueryRequest | None = None
    ) -> AkumaSavedQueryRun:
        return await asyncio.to_thread(self._client.run_saved_query, source_id, query_id, request)

    async def list_alerts(self, source_id: str) -> AkumaAlertsResponse:
        return await asyncio.to_thread(self._client.list_alerts, source_id)

    async def create_alert(
        self, source_id: str, request: AkumaCreateAlertRequest
    ) -> AkumaAlertRule:
        return await asyncio.to_thread(self._client.create_alert, source_id, request)

    async def update_alert(
        self, source_id: str, alert_id: str, request: AkumaUpdateAlertRequest
    ) -> AkumaAlertRule:
        return await asyncio.to_thread(self._client.update_alert, source_id, alert_id, request)

    async def delete_alert(self, source_id: str, alert_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_alert, source_id, alert_id)

    async def list_alert_events(self, source_id: str, alert_id: str) -> AkumaAlertEventsResponse:
        return await asyncio.to_thread(self._client.list_alert_events, source_id, alert_id)

    async def evaluate_alert(
        self, source_id: str, alert_id: str, request: AkumaEvaluateAlertRequest | None = None
    ) -> AkumaAlertEvent:
        return await asyncio.to_thread(self._client.evaluate_alert, source_id, alert_id, request)
