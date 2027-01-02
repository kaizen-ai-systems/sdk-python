"""The tenant handles: `KaizenClient.tenant(id)` and `KaizenClient.async_tenant(id)`.

Invariants, and what holds each. The numbers are those of the TypeScript handle
(sdks/typescript/src/clients/tenant.ts).

 K1. Only a completed reply with the full proof touches the database. The two _run methods
     are the only ones that call a factory, and they get a reply that require_proof
     accepted.
 K2. A status or a proof that this version does not know is INVALID_RESPONSE, and so is
     every HTTP status below 400 but 200. No redirect is followed.
 K3. A request for a tenant carries only a token that was minted for that tenant, for the
     configured source, by the same configuration generation. _check_mint and the session
     hold it, and every id is a plain str (_plain), so two spellings are two tenants. The
     ids of a handle are read-only, so no other value takes their place later.
 K4. One mint at most is open per generation, capability and tenant (the session).
 K5. A failed mint is never stored, and an old token replaces one only after a transient
     failure (the session). A mint that was refused is a refusal also when its body does not
     arrive (_tenant_http.send).
 K6. The stored tokens and the open mint requests are bounded (the session).
 K7. No text that the API sent reaches the caller with the configured key, a tenant token or
     a clarification token in it. read_body registers the credentials of a body before
     anything validates the body, and those of a mint reach every call that waited for it.
     Each call has a registry of its own, and answer() starts with what its question has
     seen. Every value leaves through the safe functions. Every error is a new one, raised
     after the `except` block that caught its reason, so neither __cause__ nor __context__
     leads to what the SDK caught. Two things are the caller's own and pass unchanged: the
     rows, and the errors of the run on the caller's database.
 K8. The SQL that runs is the reply's, never the caller's text.
 K9. After a reset of the client, a call that began before it sends nothing more and begins
     no work on the database. Work that had begun there is finished. Operation.check stands
     after every wait, right before every request, around the checkout of the connection and
     last in outcome().
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Generic, Literal, NamedTuple, TypeVar, Union, cast

from ._tenant_http import (
    HandleError,
    HandleRequest,
    Proxies,
    Reply,
    environment_proxies,
    local,
    mismatch,
    read_body,
    unknown_reply,
)
from ._tenant_projection import (
    MAX_CLARIFICATION_TEXT,
    MAX_MESSAGE,
    Secrets,
    parse_expiry,
    safe_code,
    safe_expiry,
    safe_option_id,
    safe_request_id,
    safe_text,
    strip_space,
)
from ._tenant_session import (
    Capability,
    HandleSession,
    Operation,
    Steps,
    TokenKey,
    drive,
    drive_async,
    reconfigured,
)
from ._types import AkumaTruncation
from .errors import KaizenError
from .models import AkumaInteractiveQueryResponse, AkumaScopeSummary, AkumaVerifiedResult
from .services._akuma_receipt import valid_scope_summary
from .services._akuma_turns import answer_clarification
from .services.akuma import (
    INTERACTIVE_PATH,
    VERIFY_PATH,
    AkumaClient,
    is_one_statement,
    is_plain_checker,
    parse_tenant_token,
    tenant_token_path,
)

KaiDialect = Literal["postgres", "mysql", "mariadb"]
# A call of db or async_db gives a context manager, which gives one exclusive connection.
ConnectionFactory = Callable[[], "AbstractContextManager[Any]"]
AsyncConnectionFactory = Callable[[], "AbstractAsyncContextManager[Any]"]

# The cap that the server gives a request without max_rows.
HANDLE_ROW_CAP = 1000
# The largest offset that the server's row bound accepts: ten digits.
HANDLE_MAX_OFFSET = 9_999_999_999


# The results.


@dataclass(frozen=True)
class KaiCompleted:
    """The SQL ran on your database inside one tenant."""

    status: Literal["completed"] = field(default="completed", init=False)
    sql: str
    """The statement that ran, exactly as Kaizen verified it."""
    scope_summary: AkumaScopeSummary
    rows: list[dict[str, Any]] = field(repr=False)
    row_count: int
    row_cap: int
    truncation: AkumaTruncation
    truncated: bool
    """The cap was reached: `truncation` is "exact" or "possible"."""


@dataclass(frozen=True)
class KaiOption:
    """One choice of a clarification."""

    id: str
    label: str


AnswerT = TypeVar("AnswerT")


@dataclass(frozen=True)
class KaiNeedsClarification(Generic[AnswerT]):
    """Kai asks which meaning you want. Nothing ran.

    Only `ask` returns it, and only when both hold: your call set `clarifications`, and the
    API that you call has tenant clarifications turned on.
    """

    status: Literal["needs_clarification"] = field(default="needs_clarification", init=False)
    question: str
    options: tuple[KaiOption, ...]
    expires_at: str
    """A time in UTC, in ISO form."""
    # A function, whose closure holds the token of the clarification.
    _send: Callable[[str], AnswerT] = field(repr=False, compare=False)

    def answer(self, option_id: str) -> AnswerT:
        """Sends the choice. It is a second billed question. Await the result when the
        question was one of `async_tenant`."""
        return self._send(option_id)


@dataclass(frozen=True)
class KaiAbstained:
    """Kaizen could not prove the statement for this tenant. Nothing ran."""

    status: Literal["abstained"] = field(default="abstained", init=False)
    code: str
    """The reason, for example "tenant_scope_unproven"."""
    hint: str
    """One sentence for a developer. Not for an end user."""


@dataclass(frozen=True)
class KaiRejected:
    """The API refused the question or the statement as it was sent.

    Sending the same thing again gets the same answer. Nothing ran.
    """

    status: Literal["rejected"] = field(default="rejected", init=False)
    http_status: int
    """200 for a rejected reply, else the status of the refusal: 400 or 409."""
    message: str
    """The API's error text, at most 500 characters, without control characters and
    credentials."""
    code: str | None = None
    """The body's code when it has one, for example "clarification_stale"."""
    request_id: str | None = None
    """Set only when the API sent an id in its own format."""


KaiGuardResult = Union[KaiCompleted, KaiAbstained, KaiRejected]
KaiAskResult = Union[
    KaiCompleted, KaiNeedsClarification[KaiGuardResult], KaiAbstained, KaiRejected
]
AsyncKaiAskResult = Union[
    KaiCompleted, KaiNeedsClarification[Awaitable[KaiGuardResult]], KaiAbstained, KaiRejected
]


# The configuration.


def _invalid(message: str) -> KaizenError:
    return KaizenError(message, code="INVALID_REQUEST")


def _plain(value: Any) -> Any:
    """The same characters without the methods of a subclass of str, whose __eq__ and
    __hash__ could take one tenant for another. What is no str comes back as it is."""
    return str.__str__(value) if isinstance(value, str) else value


@dataclass(frozen=True)
class HandleConfig:
    """What KaizenClient was created with. tenant() and async_tenant() check it, so a
    client without these arguments works as before."""

    source_id: str | None = None
    dialect: KaiDialect | None = None
    db: ConnectionFactory | None = None
    async_db: AsyncConnectionFactory | None = None
    timeout_ms: int = 5000
    rls_setting: str | None = None
    token_ttl_seconds: int = 300
    token_cache_size: int = 1000
    timeout: float | None = 30.0

    def __post_init__(self) -> None:
        for name in ("source_id", "dialect", "rls_setting"):
            object.__setattr__(self, name, _plain(getattr(self, name)))

    def proxies(self) -> Proxies:
        """What the handles use. A client without a source has no handle, and asks httpx for
        nothing private."""
        return environment_proxies() if self.source_id else {}

    def check(self, method: str, factory: Literal["db", "async_db"]) -> None:
        for name in ("source_id", "dialect", factory):
            if not getattr(self, name):
                raise _invalid(f"{method}() needs {name}. Pass it to KaizenClient.")
        if not callable(getattr(self, factory)):
            raise _invalid(
                f"{factory} must be a function without arguments that returns a context manager,"
                " for example the connection method of your pool and not the pool"
            )
        tenant_token_path(self.source_id or "")
        if self.dialect not in ("postgres", "mysql", "mariadb"):
            raise _invalid("dialect must be postgres, mysql or mariadb")
        if self.rls_setting and self.dialect != "postgres":
            raise _invalid(
                "rls_setting is PostgreSQL only. MySQL and MariaDB have no row-level security."
            )
        for name, low, high in (
            ("timeout_ms", 1, 300_000), ("token_ttl_seconds", 60, 3600),
            ("token_cache_size", 1, 10_000),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise _invalid(f"{name} must be a whole number from {low} to {high}")
        # The public methods also take the forms of httpx, which limit each phase. A handle
        # has one limit for a request.
        limit = self.timeout
        if limit is not None and (type(limit) not in (int, float) or not limit > 0):
            raise _invalid("timeout must be a number of seconds above 0, or None for no limit")


def _checked_tenant_id(tenant_id: str) -> str:
    plain: str = _plain(tenant_id)
    valid = isinstance(plain, str) and plain != "" and "\0" not in plain
    # Half of a surrogate pair has no UTF-8 form, and the API would read another character.
    if not valid or any("\ud800" <= char <= "\udfff" for char in plain):
        raise _invalid("The tenant id must be Unicode text that is not empty and has no NUL")
    return plain


# The proof.


class ProofTerms(NamedTuple):
    """What a completed reply has to prove."""

    mysql: bool  # the database is MySQL or MariaDB
    sql: str | None  # the text that guard() sent, or None for ask()
    secrets: Secrets


def require_proof(reply: AkumaInteractiveQueryResponse, terms: ProofTerms) -> None:
    """Refuses a completed reply that does not prove the request that the handle sent.

    The parser has checked that the reply is well formed. It accepts the proof of every
    request that the API serves, and the handle sends only two of them.
    """
    scope, bound, result = reply.tenant_scope, reply.row_bound, reply.result
    raw = reply.raw_response or {}
    members = raw.get("result")
    if reply.code or (isinstance(members, dict) and members.get("error", "") != ""):
        raise mismatch("completed", "error member")
    if (
        scope is None or scope.mode != "column_ast" or scope.rls_armed is not False
        or scope.scoped_tables + scope.shared_reference_tables < 1
    ):
        raise mismatch("completed", "policy mode")
    if reply.reporting is not None and reply.reporting.timezone is not None:
        raise mismatch("completed", "time zone")
    if not is_plain_checker(scope.checker, terms.mysql):
        raise mismatch("completed", "checker")

    if (
        bound is None or bound.probe_requested or bound.probe or bound.rebound
        or bound.cap != HANDLE_ROW_CAP or not 1 <= bound.sql_limit <= bound.cap
        or (bound.offset is not None and not 0 <= bound.offset <= HANDLE_MAX_OFFSET)
    ):
        raise mismatch("completed", "row bound")
    # The caller brought the statement, or the model wrote its LIMIT, or the server appended
    # one. The server appends the cap itself, and next to an offset only on PostgreSQL.
    if terms.sql is not None:
        source = bound.source == "saved"
    else:
        source = bound.source == "query" or (
            bound.source == "injected" and bound.sql_limit == bound.cap
            and not (terms.mysql and bound.offset is not None)
        )
    if not source:
        raise mismatch("completed", "row bound")

    if (
        not valid_scope_summary(reply.scope_summary)
        or terms.secrets.held_by(raw.get("scopeSummary"))
    ):
        raise mismatch("completed", "scope summary")
    sql = None if result is None else result.sql
    if (
        not isinstance(sql, str) or not is_one_statement(sql)
        or (terms.sql is not None and sql != terms.sql) or terms.secrets.found_in(sql)
    ):
        raise mismatch("completed", "sql")


_MINT_TOKEN = re.compile(r"kzt_v1\.[\x21-\x7e]+")  # visible ASCII, which no header can break at
_ASCII_LOWER = {upper: upper + 32 for upper in range(ord("A"), ord("Z") + 1)}


def _check_mint(body: Any, source_id: str) -> None:
    """Refuses a mint reply that is not for this source or whose policy the handle does
    not support."""
    reply = body if isinstance(body, dict) else {}
    token, source = reply.get("token"), reply.get("sourceId")
    if not isinstance(token, str) or not _MINT_TOKEN.fullmatch(token):
        raise mismatch("mint", "token")
    if (
        not isinstance(source, str)
        or source.translate(_ASCII_LOWER) != source_id.translate(_ASCII_LOWER)
    ):
        raise mismatch("mint", "source")
    if reply.get("mode") != "column_scope":
        raise mismatch("mint", "policy mode")
    if parse_expiry(reply.get("expiresAt")) is None:
        raise mismatch("mint", "expiry")


def _check_clarification(value: Any, secrets: Secrets) -> None:
    """Refuses a clarification with a term that the handle cannot use. It stands before the
    parser, which refuses some of these terms with a text of its own."""
    clarification = value if isinstance(value, dict) else {}
    token, options = clarification.get("clarificationToken"), clarification.get("options")
    if clarification.get("kind") != "tenant_stateless":
        raise mismatch("clarification", "kind")
    if not isinstance(token, str) or strip_space(token) == "":
        raise mismatch("clarification", "token")
    for option in options if isinstance(options, list) else []:
        option_id = safe_option_id(option.get("id") if isinstance(option, dict) else None, secrets)
        if option_id is None or strip_space(option_id) == "":
            raise mismatch("clarification", "option id")
    if safe_expiry(clarification.get("expiresAt"), secrets) is None:
        raise mismatch("clarification", "expiry")


_HINTS = {
    "row_bound_unproven": "Add a plain LIMIT of at most 1000 as the last clause of the statement.",
    "tenant_scope_unproven": "Every tenant table in the statement needs the tenant column compared"
    " to this tenant's value as a literal.",
    "join_fanout_unproven": "A join can repeat rows before an aggregate. Aggregate in a subquery"
    " first, then join.",
    "reporting_contract_unproven":
        "The statement does not follow the source's reporting contract.",
    "model_abstained": "Kai did not answer this question. kai unanswered lists such questions.",
}
_REFUSED = "The API refused the request."


# The calls.


@dataclass(frozen=True, repr=False, eq=False)
class _Call:
    """One question or one statement, on its way to an answer."""

    op: Operation
    tenant_id: str
    secrets: Secrets
    question: dict[str, Any] | None = None  # the request of ask() and answer()
    sql: str | None = None  # of guard()


@dataclass(frozen=True, repr=False, eq=False)
class _Outcome:
    """What a call has before the database. One member is set."""

    error: KaizenError | None = None
    result: Any = None
    proven: AkumaInteractiveQueryResponse | None = None


# Makes the function of a clarification that sends an answer. Its argument begins the call.
AnswerWith = Callable[[Callable[[str], _Call]], Callable[[str], Any]]


class Handles:
    """What the handles of one client share: its configuration and its session."""

    def __init__(
        self, config: HandleConfig, proxies: Proxies, session: HandleSession, akuma: AkumaClient
    ) -> None:
        self.config = config
        self.session = session
        self.akuma = akuma
        # Read once, as httpx.Client does. On macOS a child of a fork must not ask for them.
        session.proxies = proxies
        self.mysql = config.dialect != "postgres"
        self.wire_dialect: Literal["postgres", "mysql"] = "mysql" if self.mysql else "postgres"

    def ask(self, tenant_id: str, question: str, clarifications: str | None) -> _Call:
        if not isinstance(question, str):
            raise _invalid("The question must be a string")
        asked = {"dialect": self.wire_dialect, "mode": "sql-only", "prompt": question}
        if clarifications is not None:
            asked["clarifications"] = clarifications
        op = self.session.begin()
        return _Call(op, tenant_id, Secrets(op.api_key), question=asked)

    def guard(self, tenant_id: str, sql: str) -> _Call:
        text = strip_space(_plain(sql)) if isinstance(sql, str) else ""
        text = strip_space(text.removesuffix(";"))
        if text == "":
            raise _invalid("guard() needs one SQL statement")
        op = self.session.begin()
        return _Call(op, tenant_id, Secrets(op.api_key), sql=text)

    def outcome(self, call: _Call, answer_with: AnswerWith) -> Steps[_Outcome]:
        """Every step before the database. It raises nothing that it caught: the caller of
        these steps raises `error` where no exception is being handled."""
        try:
            outcome = yield from self._judge(call, answer_with)
            call.op.check()
        except Exception as error:
            # An error of an old generation is no answer either.
            failure = call.op.refusal() or error
            if isinstance(failure, HandleError):
                outcome = _Outcome(error=failure.public(call.secrets))
            else:
                text = safe_text(str(failure), MAX_MESSAGE, call.secrets, "Unexpected error")
                outcome = _Outcome(error=KaizenError(text))
        return outcome

    def _judge(self, call: _Call, answer_with: AnswerWith) -> Steps[_Outcome]:
        """The result of a call that needs no run, or the reply whose SQL may run."""
        exchanged = yield from self._exchange(call)
        if isinstance(exchanged, KaiRejected):
            return _Outcome(result=exchanged)
        reply = self._parse(call, exchanged)
        secrets, code = call.secrets, safe_code(reply.code, call.secrets)
        if reply.status == "completed":
            require_proof(reply, ProofTerms(self.mysql, call.sql, secrets))
            return _Outcome(proven=reply)
        if reply.status == "abstained" and code is not None:
            hint = _HINTS.get(code, "Kaizen could not prove this statement for the tenant.")
            return _Outcome(result=KaiAbstained(code, hint))
        if call.question is not None and reply.status == "needs_clarification":
            return _Outcome(result=self._clarified(call, call.question, reply, answer_with))
        if call.question is not None and reply.status == "rejected":
            error = None if reply.result is None else reply.result.error
            message = safe_text(error, MAX_MESSAGE, secrets, _REFUSED)
            return _Outcome(result=KaiRejected(200, message, code))
        raise unknown_reply()

    def _exchange(self, call: _Call) -> Steps[Any]:
        """The JSON of a 200, or the result for an HTTP error that judges the question or
        the statement. A token that the API refuses is replaced once."""
        session, op, secrets = self.session, call.op, call.secrets
        capability: Capability = "ask"
        path, payload = INTERACTIVE_PATH, call.question
        if payload is None:
            capability = "guard"
            path, payload = VERIFY_PATH, {"sql": call.sql, "dialect": self.wire_dialect}
        key, retry = TokenKey(self.config.source_id or "", capability, call.tenant_id), False
        while True:
            # Outside the try: a refusal of the mint is no judgment of the question.
            token = yield from session.token(
                op, key, self.config.token_ttl_seconds, self.config.token_cache_size,
                partial(self._mint, key), secrets.add,
            )
            secrets.add(token.value)  # one from the cache was learned by an earlier call
            request = HandleRequest(
                op, token.value, path, payload, token=token,
                refused=partial(session.evict, op, token),
            )
            try:
                reply = yield from session.request(request)
                op.check()
                return read_body(reply, False, secrets.add)
            except HandleError as failure:
                op.check()
                if failure.status == 401 and not retry:
                    retry = True
                    continue
                rejected = self._rejected(call, failure)
                if rejected is None:
                    raise
                return rejected

    async def _mint(self, key: TokenKey, op: Operation, learn: Callable[[str], None]) -> str:
        """Asks for a token. It is the task of a flight, and ends when the request has
        settled."""
        payload: dict[str, Any] = {
            "tenantValue": key.tenant_id, "ttlSeconds": self.config.token_ttl_seconds,
        }
        if key.capability == "guard":
            payload["allowSqlVerify"] = True
        reply: Reply = await self.session.send(
            HandleRequest(op, op.api_key, tenant_token_path(key.source_id), payload, mint=True)
        )
        body = read_body(reply, True, learn)
        _check_mint(body, key.source_id)
        try:
            return parse_tenant_token(body).token
        except KaizenError as error:
            refused = local(str(error), "INVALID_RESPONSE")  # a fixed text
        raise refused

    def _rejected(self, call: _Call, failure: HandleError) -> KaiRejected | None:
        """The result for an HTTP error that judges the question or the statement."""
        code, question = failure.body_code, call.question
        stale = (
            failure.status == 409 and question is not None and "clarificationReply" in question
            and code == "clarification_stale"
        )
        if failure.status is not None and (failure.status == 400 or stale):
            error = failure.body.get("error") if isinstance(failure.body, dict) else None
            return KaiRejected(
                failure.status, safe_text(error, MAX_MESSAGE, call.secrets, _REFUSED),
                safe_code(code, call.secrets), safe_request_id(failure.request_id, call.secrets),
            )
        if question is None and failure.status == 403 and code == "verify_not_enabled":
            raise HandleError(
                "SQL verification is not enabled on this API.", "VERIFY_NOT_ENABLED", status=403,
                request_id=failure.request_id, body=failure.body,
            )
        return None

    def _parse(self, call: _Call, body: Any) -> AkumaInteractiveQueryResponse:
        if isinstance(body, dict) and body.get("status") == "needs_clarification":
            # The answer to a clarification does not ask for another one.
            if (call.question or {}).get("clarifications") != "stateless":
                raise unknown_reply()
            _check_clarification(body.get("clarification"), call.secrets)
        try:
            if call.sql is None:
                return self.akuma._parse_interactive_response(body)
            return self.akuma._parse_verify_reply(
                body, call.sql, self.wire_dialect, cap=HANDLE_ROW_CAP
            )
        except KaizenError as error:
            # Its text can quote the body, and its data is the body.
            failure = HandleError(str(error), "INVALID_RESPONSE")
        except Exception:  # a form that the parser does not expect
            failure = unknown_reply()
        raise failure

    def _clarified(
        self, call: _Call, question: dict[str, Any], reply: AkumaInteractiveQueryResponse,
        answer_with: AnswerWith,
    ) -> KaiNeedsClarification[Any]:
        """The result for a clarification that _check_clarification and the parser accepted."""
        clarification, seen = reply.clarification, call.secrets.snapshot()
        if clarification is None:
            raise unknown_reply()

        def begin(option_id: str) -> _Call:
            op = self.session.begin()
            if op.generation != call.op.generation:
                raise reconfigured().public(seen)
            answer = answer_clarification(question, reply, option_id)
            answer["clarificationReply"] = answer.pop("clarification_reply").to_dict()
            # A copy for this answer alone, so that no answer changes what another one shows.
            return _Call(op, call.tenant_id, seen.snapshot(), question=answer)

        return KaiNeedsClarification(
            question=safe_text(
                clarification.question, MAX_CLARIFICATION_TEXT, seen, "Which one do you mean?"
            ),
            options=tuple(
                KaiOption(option.id, safe_text(
                    option.label, MAX_CLARIFICATION_TEXT, seen,
                    "This option has no text that can be shown.",
                ))
                for option in clarification.options
            ),
            expires_at=safe_expiry(clarification.expires_at, seen) or "",
            _send=answer_with(begin),
        )

    def run_options(self, call: _Call) -> dict[str, Any]:
        return {
            "tenant_id": call.tenant_id, "rls_setting": self.config.rls_setting,
            "timeout_ms": self.config.timeout_ms,
        }


def _completed(
    call: _Call, reply: AkumaInteractiveQueryResponse, rows: AkumaVerifiedResult | None,
    refused: HandleError | None, factory: str,
) -> KaiCompleted:
    """The result of a checkout that raised nothing."""
    if refused is not None:
        raise refused.public(call.secrets)
    if rows is None or reply.result is None or reply.scope_summary is None:
        raise _invalid(
            f"The context manager of {factory} hid an error of the run. It must not do that."
        )
    return KaiCompleted(
        sql=reply.result.sql, scope_summary=reply.scope_summary, rows=rows.rows,
        row_count=rows.row_count, row_cap=rows.row_cap or HANDLE_ROW_CAP,
        truncation=rows.truncation, truncated=rows.truncated,
    )


def _wrong_factory(factory: str, kind: str, given: Any) -> HandleError:
    if inspect.iscoroutine(given):
        given.close()  # or Python warns that nobody awaited it
    return local(f"{factory} must return {kind} that gives a connection", "INVALID_REQUEST")


class _Handle:
    def __init__(self, handles: Handles, tenant_id: str) -> None:
        self._handles = handles
        self._tenant_id = _checked_tenant_id(tenant_id)
        # HandleConfig.check has seen to it that both are set.
        self._source_id = cast(str, handles.config.source_id)
        self._dialect = cast(KaiDialect, handles.config.dialect)

    @property
    def tenant_id(self) -> str:
        """The tenant of every call. For another tenant, get another handle."""
        return self._tenant_id

    @property
    def source_id(self) -> str:
        """The connected source that the client was created with."""
        return self._source_id

    @property
    def dialect(self) -> KaiDialect:
        """The database that the client was created with."""
        return self._dialect

    def __repr__(self) -> str:
        return f"{type(self).__name__}(tenant_id={self.tenant_id!r})"


class KaiTenant(_Handle):
    """Asks and guards for one tenant, on the connections of `db`.

    It keeps no token and no connection, so you can hold one for as long as you like and
    call it from any thread. Every error before the run on your database is a KaizenError
    that holds no credential. An error of the run is the driver's own.
    """

    def ask(
        self, question: str, *, clarifications: Literal["stateless"] | None = None
    ) -> KaiAskResult:
        """Asks a question in plain language and runs the proven SQL on your database.

        `clarifications="stateless"` lets Kai answer with a question. A clarified answer is
        two billed questions.
        """
        result: KaiAskResult = self._perform(
            self._handles.ask(self._tenant_id, question, clarifications)
        )
        return result

    def guard(self, sql: str) -> KaiGuardResult:
        """Proves one SELECT that your application wrote and runs it on your database.

        Verification is no permission to run SQL that an end user wrote.
        """
        result: KaiGuardResult = self._perform(self._handles.guard(self._tenant_id, sql))
        return result

    def _perform(self, call: _Call) -> Any:
        outcome = drive(self._handles.outcome(
            call, lambda begin: lambda option_id: self._perform(begin(option_id))
        ))
        if outcome.error is not None:
            raise outcome.error
        if outcome.proven is None:
            return outcome.result
        return self._run(call, outcome.proven)

    def _run(self, call: _Call, reply: AkumaInteractiveQueryResponse) -> KaiCompleted:
        handles, rows, entered = self._handles, None, False
        refused = call.op.refusal()
        try:
            if refused is None and handles.config.db is not None:
                connection = handles.config.db()
                if not all(hasattr(type(connection), name) for name in ("__enter__", "__exit__")):
                    refused = _wrong_factory("db", "a context manager", connection)
                else:
                    with connection as conn:
                        entered = True
                        # A reset during the checkout gives the connection back unused.
                        refused = call.op.refusal()
                        if refused is None:
                            rows = handles.akuma.execute_verified_result(
                                reply, conn, **handles.run_options(call)
                            )
        except Exception:
            if refused is None and not entered:
                refused = call.op.refusal()
            if refused is None:
                raise  # the error of the pool or of the run, unchanged
        return _completed(call, reply, rows, refused, "db")


class AsyncKaiTenant(_Handle):
    """Asks and guards for one tenant, on the connections of `async_db`.

    Its methods are those of KaiTenant, awaitable on any event loop of asyncio.
    """

    async def ask(
        self, question: str, *, clarifications: Literal["stateless"] | None = None
    ) -> AsyncKaiAskResult:
        """`KaiTenant.ask`. Await `answer` of a clarification too."""
        result: AsyncKaiAskResult = await self._perform(
            self._handles.ask(self._tenant_id, question, clarifications)
        )
        return result

    async def guard(self, sql: str) -> KaiGuardResult:
        """`KaiTenant.guard`."""
        result: KaiGuardResult = await self._perform(self._handles.guard(self._tenant_id, sql))
        return result

    async def _answer(self, begin: Callable[[str], _Call], option_id: str) -> Any:
        return await self._perform(begin(option_id))

    async def _perform(self, call: _Call) -> Any:
        outcome = await drive_async(self._handles.outcome(
            call, lambda begin: lambda option_id: self._answer(begin, option_id)
        ))
        if outcome.error is not None:
            raise outcome.error
        if outcome.proven is None:
            return outcome.result
        return await self._run(call, outcome.proven)

    async def _run(self, call: _Call, reply: AkumaInteractiveQueryResponse) -> KaiCompleted:
        handles, rows, entered = self._handles, None, False
        refused = call.op.refusal()
        try:
            if refused is None and handles.config.async_db is not None:
                connection = handles.config.async_db()
                if not all(hasattr(type(connection), name) for name in ("__aenter__", "__aexit__")):
                    refused = _wrong_factory("async_db", "an async context manager", connection)
                else:
                    async with connection as conn:
                        entered = True
                        # A reset during the checkout gives the connection back unused.
                        refused = call.op.refusal()
                        if refused is None:
                            rows = await handles.akuma.execute_verified_result_async(
                                reply, conn, **handles.run_options(call)
                            )
        except Exception:
            if refused is None and not entered:
                refused = call.op.refusal()
            if refused is None:
                raise  # the error of the pool or of the run, unchanged
        return _completed(call, reply, rows, refused, "async_db")
