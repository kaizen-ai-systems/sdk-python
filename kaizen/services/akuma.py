from __future__ import annotations

import asyncio
import inspect
import re
import socket
import threading
from collections.abc import Awaitable, Generator, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
from typing import Any, Callable, Literal, NamedTuple, cast
from urllib.parse import quote, urlencode

from .._types import AkumaTruncation, QueryMode, SQLDialect
from ..errors import KaizenError, KaizenResultTruncatedError
from ..http import HttpClient, as_sent
from ..models import (
    AKUMA_CODE_JOIN_FANOUT_UNPROVEN,
    AkumaActivatedTenantPolicy,
    AkumaActiveConfirmedDecode,
    AkumaAlertEvent,
    AkumaAlertEventsResponse,
    AkumaAlertRule,
    AkumaAlertsResponse,
    AkumaCheckConfirmedDecodeRequest,
    AkumaCheckConfirmedDecodeResponse,
    AkumaClarification,
    AkumaClarificationOption,
    AkumaClarificationReply,
    AkumaColumnEnum,
    AkumaColumnMetadata,
    AkumaColumnUnit,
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
    AkumaContractIdentity,
    AkumaCreateAlertRequest,
    AkumaCreateMetricDefinitionResponse,
    AkumaCreateSavedQueryRequest,
    AkumaCurationInput,
    AkumaCurationResponse,
    AkumaCurationRule,
    AkumaDraftReportingContract,
    AkumaEvaluateAlertRequest,
    AkumaExplainResponse,
    AkumaFollowUp,
    AkumaForgetMetricDefinitionResponse,
    AkumaInteractiveQueryResponse,
    AkumaInventoryTable,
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
    AkumaPolicyChange,
    AkumaPolicyDiff,
    AkumaPolicyProblem,
    AkumaPolicyReplayBundle,
    AkumaPolicyReplayEngine,
    AkumaPolicyReplayReport,
    AkumaPolicyReplayRequest,
    AkumaPolicyReview,
    AkumaProvenance,
    AkumaProvenanceAggregations,
    AkumaProvenanceFilter,
    AkumaProvenanceJoin,
    AkumaProvenanceProjection,
    AkumaProvenanceWarning,
    AkumaQueryExecution,
    AkumaQueryResponse,
    AkumaReasonTotal,
    AkumaRebound,
    AkumaReportingContract,
    AkumaReportingContractProblem,
    AkumaReportingContractValidation,
    AkumaReportingReceipt,
    AkumaReportingRules,
    AkumaRestoredTenantPolicy,
    AkumaRevokeConfirmedDecodeRequest,
    AkumaRowBound,
    AkumaRunSavedQueryRequest,
    AkumaSavedPolicyTestCase,
    AkumaSavedPolicyTestCaseInput,
    AkumaSavedQueriesResponse,
    AkumaSavedQuery,
    AkumaSavedQueryRun,
    AkumaSchemaInventory,
    AkumaSchemaResponse,
    AkumaSource,
    AkumaSourceMutationResponse,
    AkumaSourceReportingContract,
    AkumaSourcesResponse,
    AkumaSourceTenantPolicy,
    AkumaStreamResult,
    AkumaSuggestConfirmedDecodesRequest,
    AkumaSuggestConfirmedDecodesResponse,
    AkumaSuggestedInlineCandidate,
    AkumaSuggestedLookupCandidate,
    AkumaSuggestion,
    AkumaSuggestionsResponse,
    AkumaTable,
    AkumaTableResolution,
    AkumaTableScope,
    AkumaTenantPolicyDraft,
    AkumaTenantPolicyInput,
    AkumaTenantPolicyValidation,
    AkumaTenantPolicyVersion,
    AkumaTenantPolicyVersionList,
    AkumaTenantPolicyWarning,
    AkumaTenantScopeReceipt,
    AkumaTenantTokenRequest,
    AkumaTenantTokenResponse,
    AkumaUnansweredQuestion,
    AkumaUnansweredQuestionsResponse,
    AkumaUpdateAlertRequest,
    AkumaUpdateSavedQueryRequest,
    AkumaVerifiedResult,
    AkumaVerifySavedQueryRequest,
    AkumaVersionReportingContract,
    AkumaViaScope,
    Guardrails,
)
from ._akuma_receipt import parse_scope_summary, valid_receipt, valid_scope_summary
from ._akuma_replay import (
    bundle_body,
    parse_engine,
    parse_report,
    parse_saved_case,
    parse_saved_cases,
    request_body,
    saved_case_body,
)
from ._akuma_stream import (
    StreamRun,
    dict_rows,
    not_idle,
    require_async_connection,
    require_sync_connection,
    require_timezone,
    stream_mysql,
    stream_mysql_async,
    stream_postgres,
    timezone_errors,
    unique_columns,
)
from ._akuma_turns import is_stateless_token, parse_clarification_ref, valid_stateless_form

INTERACTIVE_PATH = "/v1/akuma/queries/interactive"
VERIFY_PATH = "/v1/akuma/queries/verify"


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
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> list[dict[str, Any]]:
        """Run an original tenant-scoped reply on an idle DB-API connection.

        The reply's checker selects PostgreSQL, or MySQL and MariaDB. Prefer
        `execute_verified_result`, which also says whether the rows are complete.
        This method raises KaizenResultTruncatedError when a row probe shows that
        they are not.

        `expected_reporting_contract_hash` refuses a reply that was not checked
        against the reporting contract with that hash, and `expected_timezone` a
        reply whose time zone is not that one. A reply with a time zone runs in
        it, on a psycopg or psycopg2 connection only.

        The runner closes the connection when it cannot tell that the transaction
        has ended.
        """
        return _complete_rows(self.execute_verified_result(
            reply, conn, tenant_id=tenant_id, rls_setting=rls_setting, timeout_ms=timeout_ms,
            expected_reporting_contract_hash=expected_reporting_contract_hash,
            expected_timezone=expected_timezone,
        ))

    def execute_verified_result(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaVerifiedResult:
        """Run a reply as `execute_verified` does and report whether the row cap was reached.

        It never returns more than `row_cap` rows.
        """
        sql, mysql, bound, timezone = _verified_query(
            reply, tenant_id, rls_setting, timeout_ms, expected_reporting_contract_hash,
            expected_timezone,
        )
        if mysql:
            return _bound_rows(bound, _run_mysql(conn, sql, timeout_ms, bound))
        _require_timezone_driver(conn, timezone)
        _require_idle(conn)
        autocommit = bool(getattr(conn, "autocommit", False))
        cur = conn.cursor()
        try:
            cur.execute("BEGIN READ ONLY" if autocommit else "SET TRANSACTION READ ONLY")
            cur.execute(_DBAPI_TIMEOUT, (f"{timeout_ms}ms",))
            if timezone is not None:
                with timezone_errors():
                    cur.execute(_DBAPI_TIMEZONE, (timezone,))
                require_timezone(_only_value(dict_rows(cur, cur.fetchall())), timezone)
            if rls_setting:
                cur.execute(_DBAPI_RLS, (rls_setting, tenant_id))
            cur.execute(sql, **_unprepared(conn, cur))
            rows = _allowed_rows(bound, dict_rows(cur, _fetch(cur, bound)))
            if autocommit:
                cur.execute("COMMIT")
            else:
                conn.commit()
        except BaseException as exc:
            _roll_back(
                conn, exc, lambda: cur.execute("ROLLBACK") if autocommit else conn.rollback()
            )
            with suppress(BaseException):
                cur.close()
            raise
        cur.close()
        return _bound_rows(bound, rows)

    async def execute_verified_async(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> list[dict[str, Any]]:
        """Run on an idle asyncpg or psycopg async connection, or on aiomysql
        for a MySQL or MariaDB reply. The options are those of execute_verified. Prefer
        `execute_verified_result_async`."""
        return _complete_rows(await self.execute_verified_result_async(
            reply, conn, tenant_id=tenant_id, rls_setting=rls_setting, timeout_ms=timeout_ms,
            expected_reporting_contract_hash=expected_reporting_contract_hash,
            expected_timezone=expected_timezone,
        ))

    async def execute_verified_result_async(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaVerifiedResult:
        """`execute_verified_result` for the connections of `execute_verified_async`."""
        sql, mysql, bound, timezone = _verified_query(
            reply, tenant_id, rls_setting, timeout_ms, expected_reporting_contract_hash,
            expected_timezone,
        )
        if mysql:
            return _bound_rows(bound, await _run_mysql_async(conn, sql, timeout_ms, bound))
        _require_timezone_driver(conn, timezone)
        if callable(getattr(conn, "fetch", None)) and callable(getattr(conn, "transaction", None)):
            in_transaction = getattr(conn, "is_in_transaction", None)
            if callable(in_transaction) and in_transaction():
                raise not_idle()
            transaction = conn.transaction(readonly=True)
            try:
                await transaction.__aenter__()
            except BaseException as exc:
                # The server can still run a BEGIN that the client gave up on.
                if not isinstance(exc, Exception) or isinstance(
                    exc, (TimeoutError, asyncio.TimeoutError)
                ):
                    await _close_async(conn)
                raise
            try:
                await conn.execute(
                    "SELECT pg_catalog.set_config('statement_timeout', $1, true)",
                    f"{timeout_ms}ms",
                )
                if timezone is not None:
                    with timezone_errors():
                        name = await conn.fetchval(
                            "SELECT pg_catalog.set_config('TimeZone', $1, true)", timezone
                        )
                    require_timezone(name, timezone)
                if rls_setting:
                    await conn.execute(
                        "SELECT pg_catalog.set_config($1, $2, true)", rls_setting, tenant_id
                    )
                # The statement cache behind fetch() and cursor() could hold the same text
                # from before the session's time zone changed. A wrapper can lack prepare()
                # and cursor().
                prepare, statement = getattr(conn, "prepare", None), None
                if callable(prepare):
                    # Without a name nothing of it stays on the server.
                    unnamed = {"name": ""} if "name" in _parameters(prepare) else {}
                    statement = await prepare(sql, **unnamed)
                if bound is not None and callable(getattr(conn, "cursor", None)):
                    # A cursor binds the same SQL to a portal. PostgreSQL stops at the
                    # count it is asked for, and uses no parallel workers.
                    cursor = await (statement.cursor() if statement else conn.cursor(sql))
                    records = await cursor.fetch(bound.sql_limit + 1)
                else:
                    # There is no count to stop at. The rows are counted below.
                    records = await (statement.fetch() if statement else conn.fetch(sql))
                if records:
                    # Record.keys() repeats a duplicate name. dict() drops it.
                    unique_columns(records[0].keys())
                rows = _allowed_rows(bound, [dict(record) for record in records])
                await transaction.__aexit__(None, None, None)
            except BaseException as exc:
                details = type(exc), exc, exc.__traceback__
                await _roll_back_async(conn, exc, lambda: transaction.__aexit__(*details))
                raise
            return _bound_rows(bound, rows)

        _require_idle(conn)
        autocommit = bool(getattr(conn, "autocommit", False))
        cur = conn.cursor()
        if inspect.isawaitable(cur):
            cur = await cur
        try:
            await cur.execute("BEGIN READ ONLY" if autocommit else "SET TRANSACTION READ ONLY")
            await cur.execute(_DBAPI_TIMEOUT, (f"{timeout_ms}ms",))
            if timezone is not None:
                with timezone_errors():
                    await cur.execute(_DBAPI_TIMEZONE, (timezone,))
                require_timezone(_only_value(dict_rows(cur, await cur.fetchall())), timezone)
            if rls_setting:
                await cur.execute(_DBAPI_RLS, (rls_setting, tenant_id))
            await cur.execute(sql, **_unprepared(conn, cur))
            rows = _allowed_rows(bound, dict_rows(cur, await _fetch(cur, bound)))
            if autocommit:
                await cur.execute("COMMIT")
            else:
                await conn.commit()
        except BaseException as exc:
            await _roll_back_async(
                conn, exc, lambda: cur.execute("ROLLBACK") if autocommit else conn.rollback()
            )
            with suppress(BaseException):
                await cur.close()
            raise
        await cur.close()
        return _bound_rows(bound, rows)

    def execute_verified_stream(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        on_rows: Callable[[list[dict[str, Any]]], Any],
        rls_setting: str | None = None,
        timeout_ms: int = 30000,
        batch_rows: int = 1000,
        stream_cursor: Any = None,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaStreamResult:
        """`execute_verified_stream_async` on a PyMySQL connection.

        No other synchronous connection can stream. The connection must have been
        opened with `read_timeout`. During the run that timeout is no longer than what
        is left of `timeout_ms`. Nothing can interrupt `on_rows`: a run whose sink
        returns too late fails then.
        """
        _require_batch_rows(batch_rows)
        return self._stream(
            reply, conn, tenant_id, on_rows, rls_setting, timeout_ms, batch_rows, stream_cursor,
            expected_reporting_contract_hash, expected_timezone,
        )

    # Takes any positive batch_rows, for tests.
    def _stream(
        self, reply: AkumaInteractiveQueryResponse, conn: Any, tenant_id: str,
        on_rows: Callable[[list[dict[str, Any]]], Any], rls_setting: str | None,
        timeout_ms: int, batch_rows: int, stream_cursor: Any,
        expected_hash: str | None = None, expected_timezone: str | None = None,
    ) -> AkumaStreamResult:
        sql, mysql, bound, timezone = _stream_query(
            reply, tenant_id, rls_setting, timeout_ms, expected_hash, expected_timezone, on_rows
        )
        require_sync_connection(conn, mysql, stream_cursor)
        _refuse_multiple_statements(conn)
        run = StreamRun(bound.cap, bound.sql_limit, batch_rows, timeout_ms, on_rows)
        stream_mysql(run, conn, _mysql_steps(sql, timeout_ms, bound), sql, stream_cursor)
        return _stream_result(run, bound)

    async def execute_verified_stream_async(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        on_rows: Callable[[list[dict[str, Any]]], Any],
        rls_setting: str | None = None,
        timeout_ms: int = 30000,
        batch_rows: int = 1000,
        stream_cursor: Any = None,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaStreamResult:
        """Run a reply on an idle connection and give its rows to `on_rows` in batches.

        This is how to run a reply whose `row_bound.cap` is above 1,000. The rows are
        final only when this returns. If it raises, discard every row that `on_rows`
        got. `on_rows` gets a list of at most `batch_rows` rows (100 to 5,000) and may
        be async. The next batch is read after it finished. `timeout_ms` limits the
        whole run, the time in `on_rows` included. When it ends, or the caller is
        cancelled, an async `on_rows` is cancelled and the connection is closed.

        PostgreSQL needs an asyncpg connection, or an async psycopg 3 connection in
        autocommit mode. MySQL and MariaDB need an aiomysql connection and
        `stream_cursor=aiomysql.SSCursor`.
        """
        _require_batch_rows(batch_rows)
        return await self._stream_async(
            reply, conn, tenant_id, on_rows, rls_setting, timeout_ms, batch_rows, stream_cursor,
            expected_reporting_contract_hash, expected_timezone,
        )

    # Takes any positive batch_rows, for tests.
    async def _stream_async(
        self, reply: AkumaInteractiveQueryResponse, conn: Any, tenant_id: str,
        on_rows: Callable[[list[dict[str, Any]]], Any], rls_setting: str | None,
        timeout_ms: int, batch_rows: int, stream_cursor: Any,
        expected_hash: str | None = None, expected_timezone: str | None = None,
    ) -> AkumaStreamResult:
        sql, mysql, bound, timezone = _stream_query(
            reply, tenant_id, rls_setting, timeout_ms, expected_hash, expected_timezone, on_rows
        )
        require_async_connection(conn, mysql, stream_cursor)
        run = StreamRun(bound.cap, bound.sql_limit, batch_rows, timeout_ms, on_rows)
        if mysql:
            steps = _mysql_steps(sql, timeout_ms, bound)
            await stream_mysql_async(run, conn, steps, sql, stream_cursor)
        else:
            await stream_postgres(run, conn, sql, tenant_id, rls_setting, timezone)
        return _stream_result(run, bound)

    def query_interactive(
        self,
        dialect: SQLDialect,
        prompt: str,
        mode: QueryMode = "sql-only",
        max_rows: int | None = None,
        guardrails: Guardrails | None = None,
        source_id: str | None = None,
        metric_action: str | None = None,
        execution: AkumaQueryExecution | None = None,
        receipts: Literal["signed"] | None = None,
        clarifications: Literal["stateless"] | None = None,
        clarification_reply: AkumaClarificationReply | None = None,
        follow_up: AkumaFollowUp | None = None,
    ) -> AkumaInteractiveQueryResponse:
        """Run a fresh query through the interactive Akuma protocol.

        `execution`, `receipts`, `clarifications`, `clarification_reply` and
        `follow_up` are for tenant tokens and are sent only when you pass them.
        `receipts="signed"` asks for a receipt with a completed reply.
        `clarifications="stateless"` lets Kai return two or three choices when the
        question could mean different things. A clarified answer is two billed
        questions. `follow_up_from` builds `follow_up` from an earlier reply.

        Answer a needs_clarification response with `consume_clarification` or, when
        its kind is tenant_stateless, by passing the arguments that
        `answer_clarification` builds.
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
        if execution is not None:
            payload["execution"] = execution.to_dict()
        if receipts is not None:
            payload["receipts"] = receipts
        if clarifications is not None:
            payload["clarifications"] = clarifications
        if clarification_reply is not None:
            payload["clarificationReply"] = clarification_reply.to_dict()
        if follow_up is not None:
            payload["followUp"] = follow_up.to_dict()

        result = self._http.post(INTERACTIVE_PATH, payload)
        return self._parse_interactive_response(result)

    def verify_tenant_sql(
        self,
        sql: str,
        dialect: Literal["postgres", "mysql"],
        *,
        max_rows: int | None = None,
        execution: AkumaQueryExecution | None = None,
        rebound: AkumaRebound | None = None,
    ) -> AkumaInteractiveQueryResponse:
        """Prove SQL that you already have for the tenant of the client's token.

        The token must have been minted with `allow_sql_verify`. Kaizen does not run
        the SQL. A proven statement comes back completed, as a query reply does, and
        `execute_verified_result` runs it, or a streaming runner when `row_bound.cap`
        is above 1,000. A refused one comes back abstained with a `code`. A completed
        reply that is not for this request is an INVALID_RESPONSE. Verification is not
        permission to run SQL that an end user wrote.

        `max_rows` is the row cap, up to the token's ceiling. None and 0 ask for 1,000.

        `rebound` asks for a new LIMIT, for the `max_rows` of this request, in place
        of the one that Kai added to `sql`. Another LIMIT is part of the query, and the
        server answers 409 with the code `row_bound_fixed`.
        """
        if (
            not _tenant_text(sql)
            or not _tenant_text(dialect)
            or (max_rows is not None and (type(max_rows) is not int or max_rows < 0))
            or (rebound is not None
                and not str(getattr(rebound, "receipt", "")).startswith("kzr_v1."))
        ):
            raise KaizenError("invalid tenant SQL verification request", code="INVALID_REQUEST")
        payload: dict[str, Any] = {"sql": sql, "dialect": dialect}
        if max_rows is not None:
            payload["maxRows"] = max_rows
        if execution is not None:
            payload["execution"] = execution.to_dict()
        if rebound is not None:
            payload["rebound"] = rebound.to_dict()
        sent = as_sent(payload)
        declared = sent.get("execution", {})
        probe = declared.get("rowProbe") is True
        zoned = declared.get("sessionTimezone") is True
        cap = sent.get("maxRows") or _DEFAULT_ROW_CAP  # 0 asks for the default too
        if not probe:
            cap = min(cap, _DEFAULT_ROW_CAP)
        result = self._http.post(VERIFY_PATH, sent)
        return self._parse_verify_reply(
            result, sent["sql"], sent["dialect"], cap=cap, probe=probe, zoned=zoned,
            rebound="rebound" in sent,
        )

    def _parse_verify_reply(
        self,
        result: Any,
        sql: str,
        dialect: str,
        *,
        cap: int,
        probe: bool = False,
        zoned: bool = False,
        rebound: bool = False,
    ) -> AkumaInteractiveQueryResponse:
        """Parse the reply to a verification, and refuse a completed one that is not for
        a request on these terms."""
        reply = self._parse_interactive_response(result)
        # The parser has checked each member and that they match each other. What is
        # left is that they prove this SQL on the terms of this request.
        scope, bound = reply.tenant_scope, reply.row_bound
        # A verification runs nothing, so no transaction can be behind its proof. A
        # time zone needs the caller's word that the SQL will run in it.
        checker = None if scope is None else _TENANT_SCOPE_CHECKERS[scope.checker]
        proven: str | None = sql
        if rebound and bound is not None:
            # Only the number after the last LIMIT may change. Nothing may follow it.
            head, limit, count = sql.rpartition(" LIMIT ")
            replaceable = limit and re.fullmatch(r"[1-9][0-9]*", count)
            proven = f"{head} LIMIT {bound.sql_limit}" if replaceable else None
        if reply.status == "completed" and not (
            reply.result is not None
            and reply.result.sql == proven
            and checker is not None
            and bound is not None
            and reply.scope_summary is not None
            and not checker.db_txn
            and (zoned or not checker.session_tz)
            and dialect.lower() == ("mysql" if checker.mysql else "postgres")
            and bound.source == ("injected" if rebound else "saved")
            and bound.rebound is rebound
            and bound.cap == cap
            and bound.probe_requested is probe
        ):
            raise KaizenError(
                "completed verification does not match the request",
                code="INVALID_RESPONSE",
                data=result,
            )
        return reply

    def consume_clarification(
        self,
        clarification_token: str,
        option_id: str,
        idempotency_key: str,
        *,
        execution: AkumaQueryExecution | None = None,
    ) -> AkumaInteractiveQueryResponse:
        """Consume a previously-issued clarification by selecting an option.

        `idempotency_key` is required and is sent as the Idempotency-Key
        header. First successful consume wins; same-key retries replay the
        persisted result; different-key retries are rejected with a 409
        KaizenError. `execution` repeats the declaration of the query: the API needs
        it here too.
        """
        if not isinstance(clarification_token, str) or clarification_token.strip() == "":
            raise KaizenError(
                "clarification_token is required", code="INVALID_REQUEST"
            )
        if is_stateless_token(clarification_token):
            raise KaizenError(
                "this clarification is stateless: answer it with answer_clarification "
                "and query_interactive",
                code="INVALID_REQUEST",
            )
        if not isinstance(option_id, str) or option_id.strip() == "":
            raise KaizenError("option_id is required", code="INVALID_REQUEST")
        if not isinstance(idempotency_key, str) or idempotency_key.strip() == "":
            raise KaizenError(
                "idempotency_key is required for consume", code="INVALID_REQUEST"
            )
        body: dict[str, Any] = {
            "clarificationToken": clarification_token,
            "optionId": option_id,
        }
        if execution is not None:
            body["execution"] = execution.to_dict()
        result = self._http.request(
            "POST",
            INTERACTIVE_PATH,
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
        if status == "completed" and result.get("code") in (
            "tenant_scope_unproven", "row_bound_unproven", "reporting_contract_unproven"
        ):
            raise KaizenError(
                "completed query cannot have an unproven code", code="INVALID_RESPONSE"
            )
        if status == "completed" and result.get("code") == AKUMA_CODE_JOIN_FANOUT_UNPROVEN:
            raise KaizenError(
                "completed query cannot have unproven totals", code="INVALID_RESPONSE"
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
        try:
            row_bound = _parse_row_bound(result, tenant_scope)
        except ValueError as error:
            raise KaizenError(
                "invalid interactive rowBound", code="INVALID_RESPONSE", data=result
            ) from error
        scope_summary = None
        if "scopeSummary" in result:
            try:
                if tenant_scope is None:
                    raise ValueError("scopeSummary requires tenantScope")
                scope_summary = parse_scope_summary(result["scopeSummary"])
            except ValueError as error:
                raise KaizenError(
                    "invalid interactive scopeSummary", code="INVALID_RESPONSE", data=result
                ) from error

        response = AkumaInteractiveQueryResponse(
            status=status,
            code=result.get("code"),
            tenant_scope=tenant_scope,
            row_bound=row_bound,
            scope_summary=scope_summary,
            receipt=result.get("receipt"),
            result=parsed_result,
            clarification=parsed_clarification,
            provenance=parsed_provenance,
            raw_response=result,
            metric=parsed_metric,
            confirmed_semantics=parsed_confirmed,
            drifted_semantics=parsed_drifted,
        )
        try:
            _parse_reporting(result, response)
        except (KeyError, TypeError, ValueError) as error:
            raise KaizenError(
                "invalid interactive reporting or columnMetadata",
                code="INVALID_RESPONSE",
                data=result,
            ) from error
        if "receipt" in result and (
            tenant_scope is None
            or parsed_result is None
            or not valid_receipt(
                response.receipt, parsed_result.sql, tenant_scope.checker,
                _TENANT_SCOPE_CHECKERS[tenant_scope.checker].mysql, row_bound, response.reporting,
            )
        ):
            raise KaizenError(
                "invalid interactive receipt", code="INVALID_RESPONSE", data=result
            )
        return response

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
                    ref=parse_clarification_ref(entry.get("ref")),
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
        clarification = AkumaClarification(
            clarification_token=token,
            question=question,
            options=options,
            expires_at=expires_at,
            kind=payload.get("kind"),
            metric_candidates=candidates,
        )
        if not valid_stateless_form(clarification):
            raise KaizenError(
                "invalid stateless clarification", code="INVALID_RESPONSE", data=raw
            )
        return clarification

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
        self,
        source_id: str,
        policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy,
        *,
        expected_revision: int | None = None,
    ) -> AkumaSourceTenantPolicy:
        """Replace the policy and invalidate earlier tenant tokens.

        `expected_revision` is the `policy_revision` that was read, and 0 means that the
        source has no policy. When it is not the live one, the error has status 409 and
        `code: tenant_policy_conflict` in its `data`, and nothing changes: read the
        policy again. A server without this check returns HTTP 400. Do not send the
        policy again without it.
        """
        path = _tenant_path(source_id, "tenant-policy")
        payload = _tenant_policy_payload(policy)
        if expected_revision is not None:
            payload["expectedRevision"] = _revision(expected_revision, 0)
        return _parse_tenant_policy(self._http.request("PUT", path, payload))

    def validate_tenant_policy(
        self, source_id: str, policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy
    ) -> AkumaTenantPolicyValidation:
        """Check a policy as upsert_tenant_policy would, and store nothing.

        Tokens stay valid. The problems of an invalid policy with `table_scopes` are
        in the error's `data`.
        """
        path = _tenant_path(source_id, "tenant-policy/validate")
        result = self._http.post(path, _tenant_policy_payload(policy))
        try:
            if not isinstance(result, dict) or result.get("valid") is not True:
                raise ValueError("invalid validation")
            return AkumaTenantPolicyValidation(
                valid=True,
                policy=AkumaTenantPolicyInput(
                    **_parse_tenant_policy_fields(_cd_required_object(result, "policy"))
                ),
                resolution=[
                    _parse_table_resolution(entry)
                    for entry in _confirmed_entries(result, "resolution")
                ],
                warnings=_parse_policy_warnings(result),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise KaizenError(
                "invalid tenant policy validation response", code="INVALID_RESPONSE"
            ) from error

    def delete_tenant_policy(self, source_id: str) -> None:
        """Remove the policy. A successful delete has no body."""
        path = _tenant_path(source_id, "tenant-policy")
        self._http.delete_no_content(path)

    def list_tenant_policy_versions(
        self, source_id: str, *, limit: int | None = None, before: int | None = None
    ) -> AkumaTenantPolicyVersionList:
        """List the policies that were live, the newest first.

        `limit` is 1-100, and 50 by default. `before` is the `next_before` of the
        previous page.
        """
        path = _tenant_path(source_id, "tenant-policy/versions")
        if limit is not None and (not _count(limit, 1) or limit > 100):
            raise KaizenError("invalid tenant policy versions page", code="INVALID_REQUEST")
        page = {"limit": limit, "before": None if before is None else _revision(before)}
        query = urlencode({k: v for k, v in page.items() if v is not None})
        result = self._http.get(path + ("?" + query if query else ""))
        try:
            return AkumaTenantPolicyVersionList(
                versions=[
                    _parse_policy_version(entry) for entry in _confirmed_entries(result, "versions")
                ],
                next_before=_cd_int(result, "nextBefore") if "nextBefore" in result else None,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise _policy_response_error("versions") from error

    def get_tenant_policy_version(self, source_id: str, revision: int) -> AkumaTenantPolicyVersion:
        """Read one version with its policy."""
        result = self._http.get(_policy_version_path(source_id, revision))
        try:
            version = _parse_policy_version(result)
            if version.policy_revision != revision or (version.policy is None) != (
                version.event == "deleted"
            ):
                raise ValueError("another version, or one without its policy")
            return version
        except (KeyError, TypeError, ValueError) as error:
            raise _policy_response_error("version") from error

    def diff_tenant_policy_versions(
        self, source_id: str, from_: int | str, to: int | str
    ) -> AkumaPolicyDiff:
        """List what changes from one policy to the other.

        Each of them is a policy revision, "live" or "draft".
        """
        path = _tenant_path(source_id, "tenant-policy/versions/diff")
        sides = [
            str(side if side in ("live", "draft") else _revision(side)) for side in (from_, to)
        ]
        result = self._http.get(path + "?" + urlencode({"from": sides[0], "to": sides[1]}))
        try:
            changes = [_parse_policy_change(item) for item in _confirmed_entries(result, "changes")]
            if [result["from"], result["to"]] != sides:
                raise ValueError("another comparison")
            return AkumaPolicyDiff(from_=sides[0], to=sides[1], changes=changes)
        except (KeyError, TypeError, ValueError) as error:
            raise _policy_response_error("diff") from error

    def restore_tenant_policy_version(
        self,
        source_id: str,
        revision: int,
        *,
        expected_policy_revision: int,
        expected_contract_revision: int,
        clear_table_scopes: bool = False,
        reviewed: AkumaPolicyReview | None = None,
    ) -> AkumaRestoredTenantPolicy:
        """Make the policy of an earlier version the live one.

        It is stored as a new revision, so every earlier tenant token becomes invalid.
        The reporting contract stays as it is. The expected revisions are the live ones
        that were read, and 0 means that there is none. When one is not the live one,
        the error has status 409 and nothing changes: read both again.
        `clear_table_scopes` lets a version without table scopes remove those of the
        live policy. A version that has scopes returns HTTP 400 with it.
        """
        path = _policy_version_path(source_id, revision, "/restore")
        payload = _reviewed_write(expected_policy_revision, expected_contract_revision, reviewed)
        if not isinstance(clear_table_scopes, bool):
            raise KaizenError("clear_table_scopes must be a boolean", code="INVALID_REQUEST")
        if clear_table_scopes:
            payload["clearTableScopes"] = True
        result = self._http.post(path, payload)
        try:
            if _cd_int(result, "restoredFromRevision") != revision:
                raise ValueError("another version")
            return AkumaRestoredTenantPolicy(
                restored_from_revision=revision,
                contract_kept=_parse_contract_identity(result["contractKept"]),
                **_parse_written_policy(result),
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise _policy_response_error("restore") from error

    def get_tenant_policy_draft(self, source_id: str) -> AkumaTenantPolicyDraft:
        """Read the source's draft, and check it against what is live now.

        A source without a draft raises a KaizenError with status 404.
        """
        return _parse_policy_draft(self._http.get(_tenant_path(source_id, "tenant-policy/draft")))

    def set_tenant_policy_draft(
        self,
        source_id: str,
        policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy,
        *,
        contract_disposition: str | None = None,
        contract: AkumaReportingContract | None = None,
        expected_draft_id: str | None = None,
        expected_draft_version: int | None = None,
    ) -> AkumaTenantPolicyDraft:
        """Store the source's draft, or replace it. The live policy does not change.

        A policy that breaks the rules is stored, and the `problems` of the draft say
        why it cannot be activated. `contract_disposition` says what the activation does
        with the reporting contract: "keep" (the default), "replace" (with `contract`)
        or "remove". `expected_draft_id` and `expected_draft_version` are those of the
        draft that was read, and version 0 means that there was none. Without them the
        draft replaces whatever is stored.
        """
        path = _tenant_path(source_id, "tenant-policy/draft")
        payload: dict[str, Any] = {"policy": _tenant_policy_payload(policy, draft=True)}
        if (
            contract_disposition not in (None, "keep", "replace", "remove")
            or (contract_disposition == "replace") != isinstance(contract, dict)
            or (contract_disposition != "replace" and contract is not None)
            or (expected_draft_id is not None and not _tenant_text(expected_draft_id))
        ):
            raise KaizenError("invalid tenant policy draft", code="INVALID_REQUEST")
        if contract_disposition is not None:
            payload["reportingContract"] = {"disposition": contract_disposition}
            if contract is not None:
                payload["reportingContract"]["contract"] = contract
        if expected_draft_id is not None:
            payload["expectedDraftId"] = expected_draft_id
        if expected_draft_version is not None:
            payload["expectedDraftVersion"] = _revision(expected_draft_version, 0)
        return _parse_policy_draft(self._http.request("PUT", path, payload))

    def delete_tenant_policy_draft(self, source_id: str) -> None:
        """Discard the draft. A successful delete has no body."""
        self._http.delete_no_content(_tenant_path(source_id, "tenant-policy/draft"))

    def activate_tenant_policy_draft(
        self,
        source_id: str,
        *,
        draft_id: str,
        draft_digest: str,
        expected_policy_revision: int,
        expected_contract_revision: int,
        reviewed: AkumaPolicyReview | None = None,
    ) -> AkumaActivatedTenantPolicy:
        """Make the draft the live policy, and discard the draft.

        What the draft says about the reporting contract happens with it. Every earlier
        tenant token becomes invalid. The expected revisions are the live ones that were
        read, and 0 means that there is none. When one of them or the draft is not the
        current one, the error has status 409 and nothing changes: read them again.
        """
        path = _tenant_path(source_id, "tenant-policy/draft/activate")
        write = _reviewed_write(expected_policy_revision, expected_contract_revision, reviewed)
        if not _tenant_text(draft_id) or not _valid_hash(draft_digest):
            raise KaizenError("invalid tenant policy activation request", code="INVALID_REQUEST")
        result = self._http.post(path, {"draftId": draft_id, "draftDigest": draft_digest, **write})
        try:
            return AkumaActivatedTenantPolicy(
                reporting_contract=_parse_contract_identity(result["reportingContract"]),
                **_parse_written_policy(result),
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise _policy_response_error("activation") from error

    def get_reporting_contract(self, source_id: str) -> AkumaSourceReportingContract:
        """Read the source's reporting contract with an owner's key.

        A source without one raises a KaizenError with status 404.
        """
        path = _tenant_path(source_id, "reporting-contract")
        return _parse_reporting_contract(self._http.get(path))

    def set_reporting_contract(
        self,
        source_id: str,
        contract: AkumaReportingContract,
        *,
        expected_revision: int | None = None,
    ) -> AkumaSourceReportingContract:
        """Store a contract, which every later tenant answer of the source must satisfy.

        `expected_revision` makes the write conditional, and 0 means that none is
        stored. The problems of an invalid contract are in the error's `data`.
        """
        path = _tenant_path(source_id, "reporting-contract")
        if not isinstance(contract, dict) or (
            expected_revision is not None
            and (type(expected_revision) is not int or expected_revision < 0)
        ):
            raise KaizenError("invalid reporting contract request", code="INVALID_REQUEST")
        payload: dict[str, Any] = {"contract": contract}
        if expected_revision is not None:
            payload["expectedRevision"] = expected_revision
        return _parse_reporting_contract(self._http.request("PUT", path, payload))

    def delete_reporting_contract(self, source_id: str) -> None:
        """Remove the contract. Later tenant answers are not checked against one."""
        self._http.delete_no_content(_tenant_path(source_id, "reporting-contract"))

    def validate_reporting_contract(
        self, source_id: str, contract: AkumaReportingContract
    ) -> AkumaReportingContractValidation:
        """Check a contract against the source's schema and tenant policy, and store nothing."""
        path = _tenant_path(source_id, "reporting-contract/validate")
        if not isinstance(contract, dict):
            raise KaizenError("invalid reporting contract request", code="INVALID_REQUEST")
        result = self._http.post(path, {"contract": contract})
        try:
            if not isinstance(result, dict) or result.get("valid") is not True:
                raise ValueError("invalid validation")
            return AkumaReportingContractValidation(True, *_parse_contract_result(result))
        except (KeyError, TypeError, ValueError) as error:
            raise KaizenError(
                "invalid reporting contract validation response", code="INVALID_RESPONSE"
            ) from error

    def replay_policy(
        self, source_id: str, request: AkumaPolicyReplayRequest
    ) -> AkumaPolicyReplayReport:
        """Run checks against the source's stored policy, or another one that `target` names.

        This needs an owner's key. Nothing is stored, and no SQL runs on any database.
        A report that comes back says nothing by itself: read `summary.state`. The
        problems of a refused request are in the error's `data`. A large run can take
        up to 40 seconds, longer than the default timeout of the client.
        """
        path = _tenant_path(source_id, "policy-replay")
        body = request_body(request, _tenant_policy_payload)
        return parse_report(self._http.post(path, body.payload), body)

    def evaluate_policy_replay(self, bundle: AkumaPolicyReplayBundle) -> AkumaPolicyReplayReport:
        """Run checks against a schema, a policy and a contract that the request brings.

        The bundle is sent to Kaizen for the run and is not stored. See replay_policy.
        """
        body = bundle_body(bundle, _tenant_policy_payload)
        return parse_report(
            self._http.post("/v1/akuma/policy-replay/evaluate", body.payload), body
        )

    def get_policy_replay_engine(self) -> AkumaPolicyReplayEngine:
        """Read which engine runs the checks on the server."""
        return parse_engine(self._http.get("/v1/akuma/policy-replay/engine"))

    def list_policy_test_cases(self, source_id: str) -> list[AkumaSavedPolicyTestCase]:
        """List every check that is saved for the source, in the order of their keys."""
        return parse_saved_cases(self._http.get(_tenant_path(source_id, "policy-test-cases")))

    def save_policy_test_case(
        self, source_id: str, test_case: AkumaSavedPolicyTestCaseInput
    ) -> AkumaSavedPolicyTestCase:
        """Keep a check with the source. A `case_key` that is saved already is replaced.

        Whether its SQL can be verified is not asked, so you can save one that must be
        refused.
        """
        path = _tenant_path(source_id, "policy-test-cases")
        return parse_saved_case(self._http.post(path, saved_case_body(test_case, named=True)))

    def get_policy_test_case(self, source_id: str, case_id: str) -> AkumaSavedPolicyTestCase:
        """Read one saved check by its `id`."""
        return parse_saved_case(self._http.get(_test_case_path(source_id, case_id)))

    def update_policy_test_case(
        self, source_id: str, case_id: str, test_case: AkumaSavedPolicyTestCaseInput
    ) -> AkumaSavedPolicyTestCase:
        """Replace all of a saved check but its `case_key`."""
        path = _test_case_path(source_id, case_id)
        body = saved_case_body(test_case, named=False)
        return parse_saved_case(self._http.request("PUT", path, body))

    def delete_policy_test_case(self, source_id: str, case_id: str) -> None:
        self._http.delete_no_content(_test_case_path(source_id, case_id))

    def delete_all_policy_test_cases(self, source_id: str) -> None:
        """Delete every saved check of the source."""
        self._http.delete_no_content(_tenant_path(source_id, "policy-test-cases?confirm=all"))

    def mint_tenant_token(
        self, source_id: str, request: AkumaTenantTokenRequest
    ) -> AkumaTenantTokenResponse:
        """Mint a bearer token for one tenant."""
        path = tenant_token_path(source_id)
        if not isinstance(request, AkumaTenantTokenRequest):
            raise KaizenError("tenant token request is required", code="INVALID_REQUEST")
        value, schema, ttl = request.tenant_value, request.tenant_schema, request.ttl_seconds
        timezone, export = request.timezone, request.export_max_rows
        if (
            (value is None) == (schema is None)
            or not _tenant_text(value if value is not None else schema)
            or (ttl is not None and (type(ttl) is not int or not 60 <= ttl <= 86400))
            or (timezone is not None and not _valid_timezone(timezone))
            or type(request.allow_sql_verify) is not bool
            or (export is not None
                and (type(export) is not int or not _DEFAULT_ROW_CAP < export <= 100000))
        ):
            raise KaizenError("invalid tenant token request", code="INVALID_REQUEST")
        sent = as_sent(request.to_dict())
        return parse_tenant_token(
            self._http.post(path, sent), sent.get("timezone"), sent.get("exportMaxRows")
        )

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

    def list_suggestions(
        self, source_id: str, *, days: int | None = None
    ) -> AkumaSuggestionsResponse:
        """List what tenant queries were refused on or filtered on, and what to do now.

        `days` is how many UTC days to count, today included, from 1 to 30.
        """
        path = _tenant_path(source_id, "suggestions")
        if days is not None:
            if type(days) is not int or not 1 <= days <= 30:
                raise KaizenError("invalid suggestions filters", code="INVALID_REQUEST")
            path += f"?days={days}"
        result = self._http.get(path)
        try:
            return _parse_tenant_suggestions(result, days)
        except (TypeError, ValueError) as error:
            raise KaizenError("invalid suggestions response", code="INVALID_RESPONSE") from error

    def get_schema_inventory(self, source_id: str) -> AkumaSchemaInventory:
        """Return the names of a source's stored tables and columns.

        The API reads what is stored and opens no connection to the database.
        """
        result = self._http.get(_tenant_path(source_id, "schema-inventory"))
        try:
            return AkumaSchemaInventory(
                tables=[_parse_inventory_table(t) for t in _confirmed_entries(result, "tables")],
                source_id=_cd_text(result, "sourceId", required=True),
                dialect=_cd_text(result, "dialect", required=True),
                schema_revision=_cd_int(result, "schemaRevision", minimum=0),
            )
        except (TypeError, ValueError) as error:
            raise KaizenError(
                "invalid schema inventory response", code="INVALID_RESPONSE"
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
        key_evidence: int | None = None,
        expected_tenant_policy_revision: int | None = None,
        tenant_policy: AkumaTenantPolicyInput | None = None,
    ) -> AkumaSchemaResponse:
        """Upload a schema without connecting a database.

        `key_evidence` is the version of the rules for `AkumaTable.unique_keys`,
        `AkumaTable.facts` and `AkumaColumnFacts.unsigned`. Set it to 1 with any of them.

        `expected_tenant_policy_revision`, only with `source_id`, is the live
        `policy_revision` you read, and 0 when the source has no policy. When another
        one is live, the API returns HTTP 409 with the code `tenant_policy_conflict`
        and writes nothing. Without it the upload is not guarded. `tenant_policy`, only
        with that revision, is put in force together with this schema, in one commit.
        It cannot have `table_scopes`. Earlier tenant tokens stop working.

        An error with a status from 400 to 499 means that nothing was written. After
        any other error the outcome is unknown: read the policy again before you repeat
        the request.
        """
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
        if key_evidence is not None:
            payload["keyEvidence"] = key_evidence
        if expected_tenant_policy_revision is not None:
            payload["expectedTenantPolicyRevision"] = _revision(expected_tenant_policy_revision, 0)
        if tenant_policy is not None:
            payload["tenantPolicy"] = _tenant_policy_payload(tenant_policy)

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
    try:
        warnings = (
            _parse_policy_warnings(result, "policyWarnings") if "policyWarnings" in result else None
        )
        policy_revision = _cd_optional_int(result, "tenantPolicyRevision", minimum=0)
    except ValueError as error:
        raise KaizenError("invalid schema response", code="INVALID_RESPONSE") from error
    return AkumaSourceMutationResponse(
        status=result.get("status", ""),
        source_id=result.get("sourceId"),
        tables=result.get("tables"),
        source=source,
        already_existed=result.get("alreadyExisted"),
        policy_warnings=warnings,
        tenant_policy_revision=policy_revision,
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


def _path_segment(item: str, name: str) -> str:
    """An id that can only be one segment of a path."""
    if (
        not isinstance(item, str)
        or item in ("", ".", "..")
        or any(c.isspace() or c in "/?#" for c in item)
    ):
        raise KaizenError(f"invalid {name}", code="INVALID_REQUEST")
    return quote(item, safe="")


def _tenant_path(source_id: str, resource: str) -> str:
    return f"/v1/akuma/sources/{_path_segment(source_id, 'source_id')}/{resource}"


def tenant_token_path(source_id: str) -> str:
    return _tenant_path(source_id, "tenant-tokens")


def parse_tenant_token(
    result: Any, timezone: str | None = None, export: int | None = None
) -> AkumaTenantTokenResponse:
    """Parse the reply to a mint, and refuse a token on other terms."""
    try:
        if not isinstance(result, dict) or result.get("mode") not in (
            "column_scope", "schema_per_tenant"
        ):
            raise ValueError("invalid policy mode")
        token = _cd_text(result, "token", required=True)
        if not token.startswith("kzt_v1."):
            raise ValueError("invalid tenant token prefix")
        if _member(result, "timezone") != timezone:
            raise ValueError("the token is for another time zone")
        if _member(result, "exportMaxRows") != export:
            raise ValueError("the token has another export ceiling")
        return AkumaTenantTokenResponse(
            token=token,
            expires_at=_cd_text(result, "expiresAt", required=True),
            policy_revision=_cd_int(result, "policyRevision"),
            mode=result["mode"],
            source_id=_cd_text(result, "sourceId", required=True),
            timezone=timezone,
            export_max_rows=export,
        )
    except ValueError as error:
        raise KaizenError("invalid tenant token response", code="INVALID_RESPONSE") from error


def _test_case_path(source_id: str, case_id: str) -> str:
    return _tenant_path(source_id, "policy-test-cases/" + _path_segment(case_id, "case_id"))


def _tenant_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_table_scopes(scopes: object) -> bool:
    if not isinstance(scopes, dict) or len(scopes) > 100 or not all(map(_tenant_text, scopes)):
        return False
    for scope in scopes.values():
        if not isinstance(scope, dict):
            return False
        # Exactly one of the two members, and a null one is there, too.
        if "via" not in scope:
            valid = _tenant_text(scope.get("tenantColumn"))
        else:
            keys, via = ("column", "parent", "parentKey"), scope["via"]
            valid = (
                "tenantColumn" not in scope
                and isinstance(via, dict)
                and all(_tenant_text(via.get(key)) for key in keys)
            )
        if not valid:
            return False
    return True


def _tenant_policy_payload(
    policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy, *, draft: bool = False
) -> dict[str, Any]:
    """The writable fields. `tableScopes` is left out for None and sent for {}.

    A draft can break the rules of a policy.
    """
    if isinstance(policy, AkumaSourceTenantPolicy):
        policy = policy.to_input()
    if not isinstance(policy, AkumaTenantPolicyInput):
        raise KaizenError("tenant policy is required", code="INVALID_REQUEST")
    try:
        payload = policy.to_dict()
    except AttributeError:  # table_scopes holds something else than AkumaTableScope
        payload = {}
    if not (_valid_draft_policy(payload) if draft else _valid_tenant_policy(payload)):
        raise KaizenError("invalid tenant policy", code="INVALID_REQUEST")
    return payload


def _valid_draft_policy(p: dict[str, Any]) -> bool:
    return isinstance(p.get("mode"), str) and _valid_table_scopes(p.get("tableScopes", {}))


def _valid_tenant_policy(p: dict[str, Any]) -> bool:
    if not _valid_table_scopes(p.get("tableScopes", {})):
        return False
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
        and not p.get("tableScopes")
        and (p.get("tenantSchemaPrefix") is None or _tenant_text(p["tenantSchemaPrefix"]))
    )


def _parse_table_scope(scope: dict[str, Any]) -> AkumaTableScope:
    via = scope.get("via")
    return AkumaTableScope(
        tenant_column=scope.get("tenantColumn"),
        via=None if via is None else AkumaViaScope(via["column"], via["parent"], via["parentKey"]),
    )


def _parse_tenant_policy_fields(value: Any) -> dict[str, Any]:
    """The writable fields of a policy that the API returned."""
    if not isinstance(value, dict) or not _valid_tenant_policy(value):
        raise ValueError("invalid policy")
    return _policy_fields(value)


def _parse_draft_policy(value: Any) -> AkumaTenantPolicyInput:
    """A policy that can break the rules. Only `tableScopes` can be missing."""
    if (
        not isinstance(value, dict)
        or not _valid_draft_policy(value)
        or not _optional_texts(
            value["tenantColumn"],
            value["tenantValueType"],
            value["rlsSessionSetting"],
            value["tenantSchemaPrefix"],
        )
        or not all(
            _texts(value[key])
            for key in ("allowedTables", "sharedReferenceTables", "sharedReferenceSchemas")
        )
    ):
        raise ValueError("invalid policy")
    return AkumaTenantPolicyInput(**_policy_fields(value))


def _policy_fields(value: dict[str, Any]) -> dict[str, Any]:
    scopes = value.get("tableScopes")
    return {
        "mode": value["mode"],
        "tenant_column": value["tenantColumn"],
        "tenant_value_type": value["tenantValueType"],
        "rls_session_setting": value["rlsSessionSetting"],
        "allowed_tables": value["allowedTables"],
        "shared_reference_tables": value["sharedReferenceTables"],
        "tenant_schema_prefix": value["tenantSchemaPrefix"],
        "shared_reference_schemas": value["sharedReferenceSchemas"],
        "table_scopes": None
        if scopes is None
        else {table: _parse_table_scope(scope) for table, scope in scopes.items()},
    }


def _parse_policy_warnings(
    payload: dict[str, Any], key: str = "warnings"
) -> list[AkumaTenantPolicyWarning]:
    return [
        AkumaTenantPolicyWarning(
            code=_cd_text(warning, "code", required=True),
            table=_cd_optional_text(warning, "table"),
            problem=_cd_optional_text(warning, "problem"),
        )
        for warning in _confirmed_entries(payload, key)
    ]


def _parse_tenant_suggestions(result: Any, days: int | None) -> AkumaSuggestionsResponse:
    signals = [_parse_suggestion_signal(s) for s in _confirmed_entries(result, "signals")]
    suppressed, truncated = result.get("subjectsSuppressed"), result.get("truncated")
    counted = _cd_int(result, "days")
    if type(suppressed) is not bool or type(truncated) is not bool or (suppressed and signals):
        raise ValueError("invalid flags")
    if counted > 30 or days not in (None, counted):
        raise ValueError("the reply is for other days")
    return AkumaSuggestionsResponse(
        source_id=_cd_text(result, "sourceId", required=True),
        days=counted,
        since=_cd_text(result, "since", required=True),
        subjects_suppressed=suppressed,
        signals=signals,
        reason_totals=[
            AkumaReasonTotal(
                reason=_cd_text(total, "reason", required=True), events=_cd_int(total, "events")
            )
            for total in _confirmed_entries(result, "reasonTotals")
        ],
        truncated=truncated,
    )


def _parse_suggestion_signal(signal: dict[str, Any]) -> AkumaSuggestion:
    column, detail = signal.get("column"), signal.get("detail")
    if not isinstance(column, str) or not isinstance(detail, str):
        raise ValueError("column and detail must be strings")
    return AkumaSuggestion(
        reason=_cd_text(signal, "reason", required=True),
        schema=_cd_text(signal, "schema", required=True),
        table=_cd_text(signal, "table", required=True),
        column=column,
        events=_cd_int(signal, "events"),
        last_seen_day=_cd_text(signal, "lastSeenDay", required=True),
        action=_cd_text(signal, "action", required=True),
        detail=detail,
    )


def _parse_inventory_table(table: dict[str, Any]) -> AkumaInventoryTable:
    columns = table.get("columns")
    if not isinstance(columns, list) or not all(map(_tenant_text, columns)):
        raise ValueError("columns must be an array of names")
    return AkumaInventoryTable(
        name=_cd_text(table, "name", required=True),
        columns=columns,
        served_as=_cd_text(table, "servedAs", required=True) if "servedAs" in table else None,
    )


def _parse_table_resolution(entry: dict[str, Any]) -> AkumaTableResolution:
    evidence = entry["evidence"]
    if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
        raise ValueError("evidence must be an array of strings")
    return AkumaTableResolution(
        table=_cd_text(entry, "table", required=True),
        kind=_cd_text(entry, "kind", required=True),
        depth=_cd_int(entry, "depth", minimum=0),
        evidence=evidence,
        column=_cd_optional_text(entry, "column"),
        parent=_cd_optional_text(entry, "parent"),
        parent_key=_cd_optional_text(entry, "parentKey"),
    )


def _parse_tenant_policy(value: Any) -> AkumaSourceTenantPolicy:
    try:
        return AkumaSourceTenantPolicy(**_parse_stored_policy(value))
    except (KeyError, ValueError) as error:
        raise KaizenError("invalid tenant policy response", code="INVALID_RESPONSE") from error


def _parse_stored_policy(value: Any) -> dict[str, Any]:
    fields = _parse_tenant_policy_fields(value)
    return {
        "source_id": _cd_text(value, "sourceId", required=True),
        "policy_revision": _cd_int(value, "policyRevision"),
        "created_at": _cd_text(value, "createdAt", required=True),
        "updated_at": _cd_text(value, "updatedAt", required=True),
        "warnings": _parse_policy_warnings(value) if "warnings" in value else [],
        **fields,
    }


def _policy_response_error(what: str) -> KaizenError:
    return KaizenError(f"invalid tenant policy {what} response", code="INVALID_RESPONSE")


def _revision(value: object, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise KaizenError(f"a revision must be an integer >= {minimum}", code="INVALID_REQUEST")
    return value


def _policy_version_path(source_id: str, revision: int, suffix: str = "") -> str:
    return _tenant_path(source_id, "tenant-policy/versions/") + f"{_revision(revision)}{suffix}"


def _reviewed_write(
    policy_revision: int, contract_revision: int, reviewed: AkumaPolicyReview | None
) -> dict[str, Any]:
    """The members that a restore and an activation have in common."""
    payload: dict[str, Any] = {
        "expectedPolicyRevision": _revision(policy_revision, 0),
        "expectedContractRevision": _revision(contract_revision, 0),
    }
    if reviewed is not None:
        if (
            not isinstance(reviewed, AkumaPolicyReview)
            or not _valid_hash(reviewed.policy_digest)
            or not _valid_hash(reviewed.schema_digest)
            or (reviewed.contract_hash is not None and not _valid_hash(reviewed.contract_hash))
        ):
            raise KaizenError("invalid reviewed digests", code="INVALID_REQUEST")
        payload["reviewed"] = reviewed.to_dict()
    return payload


def _parse_written_policy(value: dict[str, Any]) -> dict[str, Any]:
    if value["tokensInvalidated"] is not True or "warnings" not in value:
        raise ValueError("incomplete policy")
    return {"tokens_invalidated": True, **_parse_stored_policy(value)}


def _parse_contract_identity(value: Any) -> AkumaContractIdentity | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not _valid_hash(value["hash"]):
        raise ValueError("invalid contract identity")
    return AkumaContractIdentity(revision=_cd_int(value, "revision"), hash=value["hash"])


def _nullable_revision(value: dict[str, Any], key: str) -> int | None:
    """A member that must be there and can be null."""
    return None if value[key] is None else _cd_int(value, key)


def _parse_policy_version(value: Any) -> AkumaTenantPolicyVersion:
    if not isinstance(value, dict):
        raise ValueError("version must be an object")
    contract = _cd_required_object(value, "reportingContract")
    event, digest = _cd_text(value, "event", required=True), value["policyDigest"]
    if (
        type(value["live"]) is not bool
        or (digest is not None if event == "deleted" else not _valid_hash(digest))
        or (contract["hash"] is not None and not _valid_hash(contract["hash"]))
    ):
        raise ValueError("invalid version")
    policy = None
    if "policy" in value:
        policy = AkumaTenantPolicyInput(**_parse_tenant_policy_fields(value["policy"]))
    return AkumaTenantPolicyVersion(
        policy_revision=_cd_int(value, "policyRevision"),
        event=event,
        provenance=_cd_text(value, "provenance", required=True),
        recorded_at=_cd_text(value, "recordedAt", required=True),
        restored_from_revision=_nullable_revision(value, "restoredFromRevision"),
        policy_digest=digest,
        reporting_contract=AkumaVersionReportingContract(
            state=_cd_text(contract, "state", required=True),
            revision=_nullable_revision(contract, "revision"),
            hash=contract["hash"],
        ),
        live=value["live"],
        policy=policy,
    )


def _parse_policy_change(entry: dict[str, Any]) -> AkumaPolicyChange:
    path, op = entry["path"], entry["op"]
    if (
        not isinstance(path, str)
        or op not in ("add", "remove", "replace")
        or ("from" in entry) == (op == "add")
        or ("to" in entry) == (op == "remove")
    ):
        raise ValueError("invalid change")
    return AkumaPolicyChange(path=path, op=op, from_=entry.get("from"), to=entry.get("to"))


def _parse_policy_draft(value: Any) -> AkumaTenantPolicyDraft:
    try:
        if not isinstance(value, dict) or type(value["valid"]) is not bool:
            raise ValueError("invalid draft")
        return AkumaTenantPolicyDraft(
            draft_id=_cd_text(value, "draftId", required=True),
            draft_version=_cd_int(value, "draftVersion"),
            draft_digest=_digest(value["draftDigest"]),
            base_policy_revision=_nullable_revision(value, "basePolicyRevision"),
            base_contract_revision=_nullable_revision(value, "baseContractRevision"),
            policy=_parse_draft_policy(value["policy"]),
            reporting_contract=_parse_draft_contract(
                _cd_required_object(value, "reportingContract")
            ),
            valid=value["valid"],
            problems=[
                AkumaPolicyProblem(
                    path=_required_member(problem, "path"),
                    code=_cd_text(problem, "code", required=True),
                    detail=_member(problem, "detail"),
                )
                for problem in _confirmed_entries(value, "problems")
            ],
            warnings=_parse_policy_warnings(value),
            updated_at=_cd_text(value, "updatedAt", required=True),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise _policy_response_error("draft") from error


def _digest(value: Any) -> str:
    if not _valid_hash(value):
        raise ValueError("invalid digest")
    return cast(str, value)


def _required_member(value: dict[str, Any], key: str) -> str:
    """A string that must be there and can be empty."""
    if not isinstance(value[key], str):
        raise ValueError(f"{key} must be a string")
    return cast(str, value[key])


def _parse_draft_contract(value: dict[str, Any]) -> AkumaDraftReportingContract:
    disposition = value["disposition"]
    if disposition == "replace":
        digest, contract, warnings = _parse_contract_result(value)
        return AkumaDraftReportingContract(disposition, warnings, contract, digest)
    if disposition not in ("keep", "remove") or "contract" in value or "contractHash" in value:
        raise ValueError("invalid contract of a draft")
    return AkumaDraftReportingContract(disposition, _parse_contract_warnings(value))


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
_DBAPI_TIMEZONE = "SELECT pg_catalog.set_config('TimeZone', %s, true)"
_DBAPI_RLS = "SELECT pg_catalog.set_config(%s, %s, true)"

# Seconds for a server to answer a cleanup statement, such as ROLLBACK.
_CLEANUP_TIMEOUT = 5.0


def _require_idle(conn: Any) -> None:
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
        raise not_idle()


class _RowBound(NamedTuple):
    """A copy of a reply's row bound that nothing can change.

    The caller still holds the reply while the query runs. Every check and every
    count uses this copy, so a later change to the reply cannot lift the cap.
    """

    cap: int
    sql_limit: int
    source: str
    probe: bool
    probe_requested: bool
    offset: int | None
    rebound: bool


def _driver(conn: Any) -> str:
    return type(conn).__module__.partition(".")[0]


def _require_timezone_driver(conn: Any, timezone: str | None) -> None:
    """A reply with a time zone needs a driver whose connections the runner can close
    for good, and whose statement cache it can pass by."""
    if timezone is not None and _driver(conn) not in ("asyncpg", "psycopg", "psycopg2"):
        raise KaizenError(
            "a time zone reply requires an asyncpg, psycopg or psycopg2 connection",
            code="INVALID_REQUEST",
        )


# Cleanup. Invariants:
#  1. A connection stays open only after its cleanup was seen to succeed. The next
#     user of any other one could be in this tenant's transaction.
#  2. Cleanup takes a limited time, also when the server does not answer.
#  3. The first error is the one raised, but a cancellation or an interrupt that
#     comes during the cleanup is never lost.


def _roll_back(conn: Any, error: BaseException, rollback: Callable[[], Any]) -> None:
    try:
        with _time_limit(conn):
            rollback()
    except BaseException as failed:
        with suppress(Exception):
            _close(conn)
        if isinstance(error, Exception) and not isinstance(failed, Exception):
            raise


async def _roll_back_async(
    conn: Any, error: BaseException, rollback: Callable[[], Awaitable[Any]]
) -> None:
    try:
        await _in_time(conn, rollback())
    except BaseException as failed:
        await _close_async(conn)
        if isinstance(error, Exception) and not isinstance(failed, Exception):
            raise


def _close(conn: Any) -> Any:
    """Close for good. close() alone can return a pooled connection to its pool."""
    for owner, name in (
        (conn, "invalidate"),
        (conn, "disconnect"),
        (conn, "terminate"),  # asyncpg
        (getattr(conn, "pgconn", None), "finish"),  # psycopg 3
        (conn, "close"),
    ):
        method = getattr(owner, name, None)
        if callable(method):
            return method()
    return None


async def _close_async(conn: Any) -> None:
    with suppress(Exception):
        closing = _close(conn)
        if inspect.isawaitable(closing):
            await asyncio.wait({_own_task(closing)}, timeout=_CLEANUP_TIMEOUT)


def _own_task(work: Awaitable[Any]) -> asyncio.Future[Any]:
    """Run a step of the cleanup where a cancellation of the caller does not reach it."""
    step = asyncio.ensure_future(work)
    # asyncio logs an error that nobody reads.
    step.add_done_callback(lambda ended: ended.cancelled() or ended.exception())
    return step


@contextmanager
def _time_limit(conn: Any) -> Iterator[None]:
    """Fail the driver call inside if it takes too long.

    Python cannot interrupt the call, but it ends when its socket is shut down.
    A PostgreSQL driver that hides its socket has only its own timeouts.
    """
    handle = _socket(conn)
    if handle is None:
        yield
        return
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        with suppress(OSError):
            handle.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(_CLEANUP_TIMEOUT, expire)
    timer.daemon = True
    with handle:
        timer.start()
        try:
            yield
        finally:
            timer.cancel()
            timer.join()
    if expired.is_set():
        raise TimeoutError("cleanup timed out")


async def _in_time(conn: Any, work: Awaitable[Any]) -> Any:
    """Await a step of the cleanup for a limited time."""
    step = _own_task(work)
    try:
        await asyncio.wait({step}, timeout=_CLEANUP_TIMEOUT)
        if not step.done():
            raise TimeoutError("cleanup timed out")
        return step.result()
    finally:
        if not step.done():
            handle = _socket(conn)
            if handle is None:
                step.cancel()
            else:
                with handle, suppress(OSError):
                    handle.shutdown(socket.SHUT_RDWR)
            # Until it ends, psycopg watches a descriptor whose number the next
            # connection can get.
            await asyncio.wait({step}, timeout=1)


def _socket(conn: Any) -> socket.socket | None:
    """A handle of our own on the connection's socket, where the driver has one:
    psycopg, psycopg2 and mysqlclient show it, and PyMySQL and the pure Python
    form of Connector/Python keep it in an attribute."""
    owners: tuple[Any, ...] = (
        conn,
        getattr(conn, "_sock", None),
        getattr(getattr(conn, "_socket", None), "sock", None),
    )
    for owner in owners:
        with suppress(Exception):
            return socket.fromfd(owner.fileno(), socket.AF_INET, socket.SOCK_STREAM)
    return None


def _parameters(method: Any) -> Mapping[str, inspect.Parameter]:
    try:
        return inspect.signature(method).parameters
    except (TypeError, ValueError):  # written in C
        return {}


def _unprepared(conn: Any, cur: Any) -> dict[str, bool]:
    """What makes psycopg 3 send a query's text again.

    Otherwise it runs a statement that it prepared for the same text before, and
    PostgreSQL reads some literals in the time zone in which it analyzed that. Other
    drivers send the text each time.
    """
    parameters = _parameters(cur.execute)
    # A tracing wrapper takes the driver's arguments as **kwargs.
    passes_on = any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters.values())
    if (
        "prepare" in parameters
        or _driver(conn) == "psycopg"
        or (passes_on and hasattr(conn, "prepare_threshold"))
    ):
        return {"prepare": False}
    return {}


def _only_value(rows: list[dict[str, Any]]) -> Any:
    values = [value for row in rows for value in row.values()]
    return values[0] if len(values) == 1 else None


def _fetch(cur: Any, bound: _RowBound | None) -> Any:
    """Take up to one row past the statement's own limit, enough to see that the
    database returned too many. Async cursors return an awaitable."""
    return cur.fetchall() if bound is None else cur.fetchmany(bound.sql_limit + 1)


def _allowed_rows(
    bound: _RowBound | None, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if bound is not None and len(rows) > bound.sql_limit:
        raise KaizenError(
            "The database returned more rows than the verified SQL allows",
            code="INVALID_RESPONSE",
        )
    return rows


def _truncation(bound: _RowBound, fetched: int) -> AkumaTruncation:
    """What a number of fetched rows, at most sql_limit, shows about the rest."""
    if bound.probe and fetched > bound.cap:
        return "exact"
    if bound.probe or fetched < bound.sql_limit:
        return "none"
    return "possible" if bound.sql_limit == bound.cap else "limit_reached"


def _bound_rows(
    bound: _RowBound | None, fetched: list[dict[str, Any]]
) -> AkumaVerifiedResult:
    """Apply the cap to rows that _allowed_rows accepted. The cap is counted here
    and never written into the SQL."""
    rows = fetched if bound is None else fetched[: bound.cap]
    truncation = "unknown" if bound is None else _truncation(bound, len(fetched))
    return AkumaVerifiedResult(
        rows=rows,
        row_count=len(rows),
        row_cap=None if bound is None else bound.cap,
        truncation=truncation,
        truncated=truncation in ("exact", "possible"),
    )


def _complete_rows(result: AkumaVerifiedResult) -> list[dict[str, Any]]:
    if result.truncation == "exact" and result.row_cap is not None:
        raise KaizenResultTruncatedError(result.row_cap)
    return result.rows


def is_one_statement(sql: str) -> bool:
    """Whether a text is one statement, with nothing around it that a runner would strip."""
    try:
        return _single_statement(sql) == sql
    except KaizenError:
        return False


def _single_statement(text: str) -> str:
    """Strip one terminator and refuse any other semicolon, even in a literal.

    Drivers using the simple query protocol run every statement in the text, so
    a second one could end the read-only transaction.
    """
    sql = text.strip().removesuffix(";").strip()
    if not sql or ";" in sql:
        raise KaizenError("Expected exactly one SQL statement", code="INVALID_REQUEST")
    return sql


class _VerifiedQuery(NamedTuple):
    sql: str
    mysql: bool
    bound: _RowBound | None
    timezone: str | None


def _verified_query(
    reply: AkumaInteractiveQueryResponse,
    tenant_id: str,
    rls_setting: str | None,
    timeout_ms: int,
    expected_hash: str | None,
    expected_timezone: str | None,
    stream: bool = False,
) -> _VerifiedQuery:
    """Check everything before any I/O and return all that a runner may use after it."""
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
    if not _valid_reporting(reply):
        raise KaizenError(
            "Expected a valid reporting receipt and column metadata", code="INVALID_REQUEST"
        )
    if expected_hash is not None and (
        reply.reporting is None or reply.reporting.contract_hash != expected_hash
    ):
        raise KaizenError(
            "The reply was not checked against the expected reporting contract",
            code="REPORTING_CONTRACT_MISMATCH",
        )
    if expected_timezone is not None and (
        reply.reporting is None or reply.reporting.timezone != expected_timezone
    ):
        raise KaizenError(
            "The reply does not have the expected time zone", code="TIMEZONE_MISMATCH"
        )
    declared, bound = reply.row_bound, None
    if isinstance(declared, AkumaRowBound):
        bound = _RowBound(
            declared.cap, declared.sql_limit, declared.source,
            declared.probe, declared.probe_requested, declared.offset, declared.rebound,
        )
    if (bound is None) != (declared is None) or not _valid_row_bound(bound, reply.tenant_scope):
        raise KaizenError(
            "Expected a row_bound that matches the reply's checker", code="INVALID_REQUEST"
        )
    if bound is not None and bound.cap > _DEFAULT_ROW_CAP and not stream:
        raise KaizenError(
            f"This runner reads at most {_DEFAULT_ROW_CAP} rows and the reply's cap is"
            f" {bound.cap}. Use execute_verified_stream_async or execute_verified_stream.",
            code="INVALID_REQUEST",
        )
    sql = _single_statement(reply.result.sql)
    # The row bound describes these exact characters, so nothing may be trimmed.
    if bound is not None and sql != reply.result.sql:
        raise KaizenError("Expected the reply's SQL unchanged", code="INVALID_REQUEST")
    if reply.scope_summary is not None and not valid_scope_summary(reply.scope_summary):
        raise KaizenError("Expected the reply's scope_summary unchanged", code="INVALID_REQUEST")
    mysql = _TENANT_SCOPE_CHECKERS[reply.tenant_scope.checker].mysql
    if reply.receipt is not None and not valid_receipt(
        reply.receipt, sql, reply.tenant_scope.checker, mysql, bound, reply.reporting
    ):
        raise KaizenError("Expected a receipt that matches the reply", code="INVALID_REQUEST")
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
    if mysql:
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
    timezone = reply.reporting.timezone if reply.reporting else None
    return _VerifiedQuery(sql, mysql, bound, timezone)


class _StreamQuery(NamedTuple):
    sql: str
    mysql: bool
    bound: _RowBound
    timezone: str | None


def _stream_query(
    reply: AkumaInteractiveQueryResponse,
    tenant_id: str,
    rls_setting: str | None,
    timeout_ms: int,
    expected_hash: str | None,
    expected_timezone: str | None,
    on_rows: Any,
) -> _StreamQuery:
    if not callable(on_rows):
        raise KaizenError("on_rows is required", code="INVALID_REQUEST")
    sql, mysql, bound, timezone = _verified_query(
        reply, tenant_id, rls_setting, timeout_ms, expected_hash, expected_timezone, stream=True
    )
    if bound is None:
        raise KaizenError("This runner needs a reply with a row_bound", code="INVALID_REQUEST")
    return _StreamQuery(sql, mysql, bound, timezone)


def _require_batch_rows(batch_rows: Any) -> None:
    if type(batch_rows) is not int or not 100 <= batch_rows <= 5000:
        raise KaizenError("Invalid batch_rows", code="INVALID_REQUEST")


def _stream_result(run: StreamRun, bound: _RowBound) -> AkumaStreamResult:
    truncation = _truncation(bound, run.fetched)
    return AkumaStreamResult(
        row_count=run.passed,
        row_cap=bound.cap,
        truncation=truncation,
        truncated=truncation in ("exact", "possible"),
    )


_MySQLResult = tuple[list[str], list[dict[str, Any]]]


class _Cleanup(str):
    """A statement for which the runner waits a limited time."""


# These modes read valid SQL differently from the checker. ANSI_QUOTES and
# NO_BACKSLASH_ESCAPES are harmless: checked SQL has neither character.
_MYSQL_FORBIDDEN_MODE = re.compile(r"ORACLE|PIPES_AS_CONCAT|HIGH_NOT_PRECEDENCE", re.IGNORECASE)
_MYSQL_MULTI_STATEMENTS = 1 << 16


def _mysql_steps(
    sql: str, timeout_ms: int, bound: _RowBound | None
) -> Generator[str | None, _MySQLResult, list[dict[str, Any]]]:
    """Yield each statement for the caller to run, or None to close the connection.

    The caller sends back the columns and rows, or throws the driver's error.

    Invariants:
     1. SET TRANSACTION fails with 1568 inside a transaction, before anything
        could commit or roll back the caller's work.
     2. The SQL runs unchanged between START TRANSACTION READ ONLY and ROLLBACK.
     3. The connection leaves with its own timeout restored, or closed.
     4. No row is returned when there are more than the SQL's own limit.
    """
    try:
        return (yield from _mysql_sequence(sql, timeout_ms, bound))
    except (Exception, GeneratorExit):
        raise
    except BaseException:
        # An interrupt or a cancelled task can leave a half-read reply behind, which
        # a ROLLBACK would take for its own. So none is sent.
        yield None
        raise


def _mysql_sequence(
    sql: str, timeout_ms: int, bound: _RowBound | None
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

    rollback, restore = _Cleanup("ROLLBACK"), _Cleanup(f"SET SESSION {name} = {saved}")
    try:
        yield "SET TRANSACTION READ ONLY"
    except Exception as exc:
        if 1568 in (getattr(exc, "errno", None), *exc.args[:1]):
            raise not_idle() from exc
        yield None
        raise
    try:
        yield "START TRANSACTION READ ONLY"
        yield f"SET SESSION {name} = {limit}"
        columns, rows = yield sql
        if not columns:
            raise KaizenError("Query returned no result set", code="INVALID_RESPONSE")
        _allowed_rows(bound, rows)
    except Exception:
        try:
            yield rollback
            yield restore
        except Exception:
            yield None
        raise
    try:
        yield rollback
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


def _refuse_multiple_statements(conn: Any) -> None:
    # aiomysql always sets this flag, so the async runners cannot refuse it. All
    # runners refuse every semicolon, so the SQL is one statement either way.
    client_flag = getattr(conn, "client_flag", 0)
    if isinstance(client_flag, int) and client_flag & _MYSQL_MULTI_STATEMENTS:
        raise KaizenError(
            "Refusing a MySQL connection that allows multiple statements."
            " With mysqlclient, connect with multi_statements=False",
            code="INVALID_REQUEST",
        )


def _run_mysql(
    conn: Any, sql: str, timeout_ms: int, bound: _RowBound | None
) -> list[dict[str, Any]]:
    _require_mysql(conn)
    _refuse_multiple_statements(conn)
    # Without it nothing ends a cleanup that the server does not answer. The C
    # extension also takes a timeout only when it connects, and its cursor() sends a ping.
    handle = _socket(conn)
    if handle is None:
        raise KaizenError(
            "Refusing a MySQL connection that shows no open socket, because its cleanup could"
            " wait without end. With MySQL Connector/Python, connect with use_pure=True",
            code="INVALID_REQUEST",
        )
    handle.close()
    steps = _mysql_steps(sql, timeout_ms, bound)
    cur = conn.cursor()
    try:
        statement = next(steps)
        while True:
            if statement is None:
                with suppress(BaseException):
                    _close(conn)
                statement = steps.send(([], []))
                continue
            try:
                with _time_limit(conn) if isinstance(statement, _Cleanup) else nullcontext():
                    # No arguments, so the driver never interprets a % in the SQL.
                    cur.execute(statement)
                    limit = bound if statement == sql else None
                    result = _mysql_result(cur, _fetch(cur, limit) if cur.description else [])
            except BaseException as exc:
                statement = steps.throw(exc)
            else:
                statement = steps.send(result)
    except StopIteration as done:
        returned: list[dict[str, Any]] = done.value
        return returned
    finally:
        with suppress(Exception):
            cur.close()


async def _run_mysql_async(
    conn: Any, sql: str, timeout_ms: int, bound: _RowBound | None
) -> list[dict[str, Any]]:
    _require_mysql(conn)
    steps = _mysql_steps(sql, timeout_ms, bound)
    cur = await _awaited(conn.cursor())
    try:
        statement = next(steps)
        while True:
            if statement is None:
                await _close_async(conn)
                statement = steps.send(([], []))
                continue
            try:
                executing = _awaited(cur.execute(statement))
                if isinstance(statement, _Cleanup):
                    await _in_time(conn, executing)
                else:
                    await executing
                rows = _fetch(cur, bound if statement == sql else None) if cur.description else []
                result = _mysql_result(cur, await _awaited(rows))
            except BaseException as exc:
                statement = steps.throw(exc)
            else:
                statement = steps.send(result)
    except StopIteration as done:
        returned: list[dict[str, Any]] = done.value
        return returned
    finally:
        with suppress(Exception):
            await _awaited(cur.close())


def _mysql_result(cur: Any, rows: Any) -> _MySQLResult:
    if not cur.description:
        return [], []
    return [col[0] for col in cur.description], dict_rows(cur, rows)


async def _awaited(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class _TenantScopeChecker(NamedTuple):
    """What a tenantScope.checker says: the database, whether the API ran the SQL in a
    transaction, whether the SQL needs the time zone of the reply, and whether its
    limit asks for one row past the cap."""

    mysql: bool = False
    db_txn: bool = False
    session_tz: bool = False
    row_probe: bool = False


# Every checker value, looked up whole and never split. This is the only place
# that names one. A value that is not here is refused.
_TENANT_SCOPE_CHECKERS = {
    "sql_parser_pg": _TenantScopeChecker(),
    "sql_parser_pg+db_txn": _TenantScopeChecker(db_txn=True),
    "sql_parser_pg+session_tz": _TenantScopeChecker(session_tz=True),
    "sql_parser_pg+db_txn+session_tz": _TenantScopeChecker(db_txn=True, session_tz=True),
    "sql_parser_pg+row_probe": _TenantScopeChecker(row_probe=True),
    "sql_parser_pg+db_txn+row_probe": _TenantScopeChecker(db_txn=True, row_probe=True),
    "sql_parser_pg+session_tz+row_probe": _TenantScopeChecker(session_tz=True, row_probe=True),
    "sql_parser_pg+db_txn+session_tz+row_probe": _TenantScopeChecker(
        db_txn=True, session_tz=True, row_probe=True
    ),
    "sql_parser_mysql": _TenantScopeChecker(mysql=True),
    "sql_parser_mysql+row_probe": _TenantScopeChecker(mysql=True, row_probe=True),
}


def is_plain_checker(checker: str, mysql: bool) -> bool:
    """Whether a checker is the one of this database, with no transaction, no time zone
    and no probe."""
    return _TENANT_SCOPE_CHECKERS.get(checker) == _TenantScopeChecker(mysql=mysql)


def _valid_scope(scope: AkumaTenantScopeReceipt) -> bool:
    checker = (
        _TENANT_SCOPE_CHECKERS.get(scope.checker) if isinstance(scope.checker, str) else None
    )
    return (
        checker is not None
        and scope.verified is True
        and scope.mode in ("column_ast", "column_ast_and_rls", "schema_per_tenant")
        # db_txn alone does not mean that a setting was armed.
        and scope.rls_armed is (scope.mode == "column_ast_and_rls")
        and (not scope.rls_armed or checker.db_txn)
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


# The largest cap a request gets without declaring the row probe, and the most
# rows these runners hold in memory.
_DEFAULT_ROW_CAP = 1000


def _valid_row_bound(
    bound: AkumaRowBound | _RowBound | None, scope: AkumaTenantScopeReceipt
) -> bool:
    """Whether the bound is one the server issues with this valid receipt. Only a
    reply without a probe may omit it."""
    row_probe = _TENANT_SCOPE_CHECKERS[scope.checker].row_probe
    if bound is None:
        return not row_probe
    if (
        # bool is an int, so compare types exactly.
        type(bound.cap) is not int or bound.cap < 1
        or type(bound.sql_limit) is not int or bound.sql_limit < 1
        or bound.source not in ("injected", "query", "saved")
        or bound.probe is not row_probe
        or type(bound.probe_requested) is not bool
        or (bound.offset is not None and (type(bound.offset) is not int or bound.offset < 0))
        or type(bound.rebound) is not bool
        or (bound.rebound and bound.source != "injected")
        or (bound.cap > _DEFAULT_ROW_CAP and not bound.probe_requested)
    ):
        return False
    if bound.probe:
        return bound.probe_requested and bound.sql_limit == bound.cap + 1
    return bound.sql_limit <= bound.cap


def _parse_row_bound(
    envelope: dict[str, Any], scope: AkumaTenantScopeReceipt | None
) -> AkumaRowBound | None:
    bound = None
    if "rowBound" in envelope:
        value = envelope["rowBound"]
        if (
            scope is None
            or not isinstance(value, dict)
            or not {"cap", "sqlLimit", "source", "probe", "probeRequested"} <= set(value)
            or value.get("offset", 0) is None
        ):
            raise ValueError("invalid row bound")
        bound = AkumaRowBound(
            cap=value["cap"],
            sql_limit=value["sqlLimit"],
            source=value["source"],
            probe=value["probe"],
            probe_requested=value["probeRequested"],
            offset=value.get("offset"),
            rebound=value.get("rebound", False),
        )
    if scope is not None and not _valid_row_bound(bound, scope):
        raise ValueError("invalid row bound")
    return bound


_CONTRACT_HASH = re.compile(r"[0-9a-f]{64}")


def _valid_hash(value: object) -> bool:
    return isinstance(value, str) and _CONTRACT_HASH.fullmatch(value) is not None


_TIMEZONE = re.compile(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}")


def _valid_timezone(value: object) -> bool:
    """The server's limit is 64 characters too."""
    return isinstance(value, str) and len(value) <= 64 and _TIMEZONE.fullmatch(value) is not None


def _count(value: object, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _texts(values: object) -> bool:
    return isinstance(values, list) and all(isinstance(value, str) for value in values)


def _valid_reporting(reply: AkumaInteractiveQueryResponse) -> bool:
    """Check a reply's reporting receipt and column metadata, if any.

    Runs on a parsed reply and again before execute_verified, whose caller can
    build or change one.
    """
    reporting, entries = reply.reporting, reply.column_metadata
    scope = reply.tenant_scope
    checker = _TENANT_SCOPE_CHECKERS[scope.checker] if scope and _valid_scope(scope) else None
    if reporting is None:
        return entries is None and not (checker and checker.session_tz)
    if (
        not isinstance(reporting, AkumaReportingReceipt)
        or reply.status != "completed"
        or reply.code not in (None, "")
        or checker is None
    ):
        return False
    rules = reporting.rules
    if (
        reporting.verified is not True
        or reporting.checker != ("reporting_ast_mysql" if checker.mysql else "reporting_ast_pg")
        or not isinstance(rules, AkumaReportingRules)
        or not all(map(_count, (rules.required_filters, rules.enum_columns, rules.unit_columns)))
        or not _texts(rules.measures)
    ):
        return False
    # A receipt names a contract, a time zone or both.
    if not (_valid_timezone(reporting.timezone) if checker.session_tz
            else reporting.timezone is None):
        return False
    if reporting.contract_revision is None and reporting.contract_hash is None:
        return checker.session_tz and entries is None
    if not _count(reporting.contract_revision, 1) or not _valid_hash(reporting.contract_hash):
        return False
    if entries is None:
        return True
    if not isinstance(entries, list) or not all(map(_valid_column_metadata, entries)):
        return False
    if len({entry.index for entry in entries}) != len(entries):
        return False
    # The currency is read from exactly one other column.
    return all(
        entry.unit is None
        or entry.unit.currency_output is None
        or sum(o is not entry and o.name == entry.unit.currency_output for o in entries) == 1
        for entry in entries
    )


def _valid_column_metadata(entry: object) -> bool:
    if (
        not isinstance(entry, AkumaColumnMetadata)
        or not _count(entry.index)
        or not isinstance(entry.name, str)
        or not _optional_texts(entry.table, entry.column, entry.aggregate, entry.measure)
    ):
        return False
    codes, unit = entry.enum, entry.unit
    if codes is not None and (
        not isinstance(codes, AkumaColumnEnum)
        or codes.type not in ("integer", "string")
        or not isinstance(codes.values, dict)
        or not _texts([*codes.values, *codes.values.values()])
    ):
        return False
    return unit is None or (
        isinstance(unit, AkumaColumnUnit)
        and unit.unit == "minor"
        and _count(unit.scale)
        and unit.scale <= 6
        and _optional_texts(unit.currency_column, unit.currency, unit.currency_output)
    )


def _optional_texts(*values: object) -> bool:
    return all(value is None or isinstance(value, str) for value in values)


def _member(value: dict[str, Any], key: str) -> Any:
    """An optional member: None when absent, and never null."""
    if key in value and value[key] is None:
        raise ValueError(f"{key} must not be null")
    return value.get(key)


def _parse_reporting(payload: dict[str, Any], reply: AkumaInteractiveQueryResponse) -> None:
    """Set reporting and column_metadata, ignoring members that this SDK does not know."""
    receipt, entries = _member(payload, "reporting"), _member(payload, "columnMetadata")
    if receipt is not None:
        rules = receipt["rules"]
        reply.reporting = AkumaReportingReceipt(
            verified=receipt["verified"],
            checker=receipt["checker"],
            contract_revision=_member(receipt, "contractRevision"),
            contract_hash=_member(receipt, "contractHash"),
            rules=AkumaReportingRules(
                required_filters=rules["requiredFilters"],
                enum_columns=rules["enumColumns"],
                unit_columns=rules["unitColumns"],
                measures=rules["measures"],
            ),
            timezone=_member(receipt, "timezone"),
        )
    if entries is not None:
        if not isinstance(entries, list):
            raise ValueError("columnMetadata must be an array")
        reply.column_metadata = [_parse_column_metadata(entry) for entry in entries]
    if not _valid_reporting(reply):
        raise ValueError("invalid reporting")


def _parse_column_metadata(entry: Any) -> AkumaColumnMetadata:
    if not isinstance(entry, dict):
        raise ValueError("columnMetadata entries must be objects")
    codes, unit = _member(entry, "enum"), _member(entry, "unit")
    return AkumaColumnMetadata(
        index=entry["index"],
        name=entry["name"],
        table=_member(entry, "table"),
        column=_member(entry, "column"),
        enum=None if codes is None else AkumaColumnEnum(codes["type"], codes["values"]),
        aggregate=_member(entry, "aggregate"),
        measure=_member(entry, "measure"),
        unit=None
        if unit is None
        else AkumaColumnUnit(
            unit=unit["unit"],
            scale=unit["scale"],
            currency_column=_member(unit, "currencyColumn"),
            currency=_member(unit, "currency"),
            currency_output=_member(unit, "currencyOutput"),
        ),
    )


def _parse_contract_result(
    value: dict[str, Any],
) -> tuple[str, AkumaReportingContract, list[AkumaReportingContractProblem]]:
    """What a stored contract and a validated one have in common."""
    digest, contract = value["contractHash"], value["contract"]
    if (
        not _valid_hash(digest)
        or not isinstance(contract, dict)
        or not _count(contract["version"], 1)
        or contract["version"] != 1
        or not isinstance(contract["tables"], dict)
    ):
        raise ValueError("invalid contract")
    return digest, cast(AkumaReportingContract, contract), _parse_contract_warnings(value)


def _parse_contract_warnings(value: dict[str, Any]) -> list[AkumaReportingContractProblem]:
    return [
        AkumaReportingContractProblem(
            path=_cd_text(warning, "path"), code=_cd_text(warning, "code", required=True)
        )
        for warning in _confirmed_entries(value, "warnings")
    ]


def _parse_reporting_contract(value: Any) -> AkumaSourceReportingContract:
    try:
        if (
            not isinstance(value, dict)
            or value.get("dialect") not in ("postgres", "mysql")
            or type(value.get("formatVersion")) is not int
            or value["formatVersion"] != 1
            or not isinstance(value.get("unchanged", False), bool)
        ):
            raise ValueError("invalid reporting contract")
        digest, contract, warnings = _parse_contract_result(value)
        return AkumaSourceReportingContract(
            source_id=_cd_text(value, "sourceId", required=True),
            dialect=value["dialect"],
            format_version=1,
            contract_revision=_cd_int(value, "contractRevision"),
            contract_hash=digest,
            contract=contract,
            warnings=warnings,
            created_at=_cd_text(value, "createdAt", required=True),
            updated_at=_cd_text(value, "updatedAt", required=True),
            unchanged=value.get("unchanged"),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise KaizenError("invalid reporting contract response", code="INVALID_RESPONSE") from error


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
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> list[dict[str, Any]]:
        return await self._client.execute_verified_async(
            reply,
            conn,
            tenant_id=tenant_id,
            rls_setting=rls_setting,
            timeout_ms=timeout_ms,
            expected_reporting_contract_hash=expected_reporting_contract_hash,
            expected_timezone=expected_timezone,
        )

    async def get_tenant_policy(self, source_id: str) -> AkumaSourceTenantPolicy:
        return await asyncio.to_thread(self._client.get_tenant_policy, source_id)

    async def upsert_tenant_policy(
        self,
        source_id: str,
        policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy,
        *,
        expected_revision: int | None = None,
    ) -> AkumaSourceTenantPolicy:
        return await asyncio.to_thread(
            self._client.upsert_tenant_policy,
            source_id,
            policy,
            expected_revision=expected_revision,
        )

    async def validate_tenant_policy(
        self, source_id: str, policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy
    ) -> AkumaTenantPolicyValidation:
        return await asyncio.to_thread(self._client.validate_tenant_policy, source_id, policy)

    async def delete_tenant_policy(self, source_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_tenant_policy, source_id)

    async def list_tenant_policy_versions(
        self, source_id: str, *, limit: int | None = None, before: int | None = None
    ) -> AkumaTenantPolicyVersionList:
        return await asyncio.to_thread(
            self._client.list_tenant_policy_versions, source_id, limit=limit, before=before
        )

    async def get_tenant_policy_version(
        self, source_id: str, revision: int
    ) -> AkumaTenantPolicyVersion:
        return await asyncio.to_thread(self._client.get_tenant_policy_version, source_id, revision)

    async def diff_tenant_policy_versions(
        self, source_id: str, from_: int | str, to: int | str
    ) -> AkumaPolicyDiff:
        return await asyncio.to_thread(
            self._client.diff_tenant_policy_versions, source_id, from_, to
        )

    async def restore_tenant_policy_version(
        self,
        source_id: str,
        revision: int,
        *,
        expected_policy_revision: int,
        expected_contract_revision: int,
        clear_table_scopes: bool = False,
        reviewed: AkumaPolicyReview | None = None,
    ) -> AkumaRestoredTenantPolicy:
        return await asyncio.to_thread(
            self._client.restore_tenant_policy_version,
            source_id,
            revision,
            expected_policy_revision=expected_policy_revision,
            expected_contract_revision=expected_contract_revision,
            clear_table_scopes=clear_table_scopes,
            reviewed=reviewed,
        )

    async def get_tenant_policy_draft(self, source_id: str) -> AkumaTenantPolicyDraft:
        return await asyncio.to_thread(self._client.get_tenant_policy_draft, source_id)

    async def set_tenant_policy_draft(
        self,
        source_id: str,
        policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy,
        *,
        contract_disposition: str | None = None,
        contract: AkumaReportingContract | None = None,
        expected_draft_id: str | None = None,
        expected_draft_version: int | None = None,
    ) -> AkumaTenantPolicyDraft:
        return await asyncio.to_thread(
            self._client.set_tenant_policy_draft,
            source_id,
            policy,
            contract_disposition=contract_disposition,
            contract=contract,
            expected_draft_id=expected_draft_id,
            expected_draft_version=expected_draft_version,
        )

    async def delete_tenant_policy_draft(self, source_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_tenant_policy_draft, source_id)

    async def activate_tenant_policy_draft(
        self,
        source_id: str,
        *,
        draft_id: str,
        draft_digest: str,
        expected_policy_revision: int,
        expected_contract_revision: int,
        reviewed: AkumaPolicyReview | None = None,
    ) -> AkumaActivatedTenantPolicy:
        return await asyncio.to_thread(
            self._client.activate_tenant_policy_draft,
            source_id,
            draft_id=draft_id,
            draft_digest=draft_digest,
            expected_policy_revision=expected_policy_revision,
            expected_contract_revision=expected_contract_revision,
            reviewed=reviewed,
        )

    async def list_suggestions(
        self, source_id: str, *, days: int | None = None
    ) -> AkumaSuggestionsResponse:
        return await asyncio.to_thread(self._client.list_suggestions, source_id, days=days)

    async def get_schema_inventory(self, source_id: str) -> AkumaSchemaInventory:
        return await asyncio.to_thread(self._client.get_schema_inventory, source_id)

    async def get_reporting_contract(self, source_id: str) -> AkumaSourceReportingContract:
        return await asyncio.to_thread(self._client.get_reporting_contract, source_id)

    async def set_reporting_contract(
        self,
        source_id: str,
        contract: AkumaReportingContract,
        *,
        expected_revision: int | None = None,
    ) -> AkumaSourceReportingContract:
        return await asyncio.to_thread(
            self._client.set_reporting_contract,
            source_id,
            contract,
            expected_revision=expected_revision,
        )

    async def delete_reporting_contract(self, source_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_reporting_contract, source_id)

    async def validate_reporting_contract(
        self, source_id: str, contract: AkumaReportingContract
    ) -> AkumaReportingContractValidation:
        return await asyncio.to_thread(
            self._client.validate_reporting_contract, source_id, contract
        )

    async def replay_policy(
        self, source_id: str, request: AkumaPolicyReplayRequest
    ) -> AkumaPolicyReplayReport:
        return await asyncio.to_thread(self._client.replay_policy, source_id, request)

    async def evaluate_policy_replay(
        self, bundle: AkumaPolicyReplayBundle
    ) -> AkumaPolicyReplayReport:
        return await asyncio.to_thread(self._client.evaluate_policy_replay, bundle)

    async def get_policy_replay_engine(self) -> AkumaPolicyReplayEngine:
        return await asyncio.to_thread(self._client.get_policy_replay_engine)

    async def list_policy_test_cases(self, source_id: str) -> list[AkumaSavedPolicyTestCase]:
        return await asyncio.to_thread(self._client.list_policy_test_cases, source_id)

    async def save_policy_test_case(
        self, source_id: str, test_case: AkumaSavedPolicyTestCaseInput
    ) -> AkumaSavedPolicyTestCase:
        return await asyncio.to_thread(self._client.save_policy_test_case, source_id, test_case)

    async def get_policy_test_case(
        self, source_id: str, case_id: str
    ) -> AkumaSavedPolicyTestCase:
        return await asyncio.to_thread(self._client.get_policy_test_case, source_id, case_id)

    async def update_policy_test_case(
        self, source_id: str, case_id: str, test_case: AkumaSavedPolicyTestCaseInput
    ) -> AkumaSavedPolicyTestCase:
        return await asyncio.to_thread(
            self._client.update_policy_test_case, source_id, case_id, test_case
        )

    async def delete_policy_test_case(self, source_id: str, case_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_policy_test_case, source_id, case_id)

    async def delete_all_policy_test_cases(self, source_id: str) -> None:
        return await asyncio.to_thread(self._client.delete_all_policy_test_cases, source_id)

    async def execute_verified_result(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        rls_setting: str | None = None,
        timeout_ms: int = 5000,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaVerifiedResult:
        return await self._client.execute_verified_result_async(
            reply, conn, tenant_id=tenant_id, rls_setting=rls_setting, timeout_ms=timeout_ms,
            expected_reporting_contract_hash=expected_reporting_contract_hash,
            expected_timezone=expected_timezone,
        )

    async def execute_verified_stream(
        self,
        reply: AkumaInteractiveQueryResponse,
        conn: Any,
        *,
        tenant_id: str,
        on_rows: Callable[[list[dict[str, Any]]], Any],
        rls_setting: str | None = None,
        timeout_ms: int = 30000,
        batch_rows: int = 1000,
        stream_cursor: Any = None,
        expected_reporting_contract_hash: str | None = None,
        expected_timezone: str | None = None,
    ) -> AkumaStreamResult:
        return await self._client.execute_verified_stream_async(
            reply, conn, tenant_id=tenant_id, on_rows=on_rows, rls_setting=rls_setting,
            timeout_ms=timeout_ms, batch_rows=batch_rows, stream_cursor=stream_cursor,
            expected_reporting_contract_hash=expected_reporting_contract_hash,
            expected_timezone=expected_timezone,
        )

    async def verify_tenant_sql(
        self,
        sql: str,
        dialect: Literal["postgres", "mysql"],
        *,
        max_rows: int | None = None,
        execution: AkumaQueryExecution | None = None,
        rebound: AkumaRebound | None = None,
    ) -> AkumaInteractiveQueryResponse:
        return await asyncio.to_thread(
            self._client.verify_tenant_sql,
            sql, dialect, max_rows=max_rows, execution=execution, rebound=rebound,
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
