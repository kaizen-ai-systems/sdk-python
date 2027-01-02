from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from .._types import AkumaTruncation

# The `code` of an abstained reply when the source's keys do not show that a join
# leaves each row of a total once. Present no answer. `code` is an open set: treat a
# value that you do not know in the same way.
AKUMA_CODE_JOIN_FANOUT_UNPROVEN = "join_fanout_unproven"


@dataclass
class Guardrails:
    """Security guardrails for Akuma queries."""

    read_only: bool = True
    # An empty list disables the table check except on sample sources,
    # which retain their two-table limit in all modes.
    # Nonempty requires postgres/mysql extraction; unsupported SQL fails closed.
    # Qualification is exact; unquoted Postgres entries fold, quoted entries are
    # byte-exact, and MySQL is case-sensitive. See https://www.kaizenaisystems.com/docs for limits.
    allow_tables: list[str] | None = None
    deny_tables: list[str] | None = None
    deny_columns: list[str] | None = None
    max_rows: int | None = None
    timeout_secs: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"readOnly": self.read_only}
        if self.allow_tables:
            payload["allowTables"] = self.allow_tables
        if self.deny_tables:
            payload["denyTables"] = self.deny_tables
        if self.deny_columns:
            payload["denyColumns"] = self.deny_columns
        if self.max_rows:
            payload["maxRows"] = self.max_rows
        if self.timeout_secs:
            payload["timeoutSecs"] = self.timeout_secs
        return payload


@dataclass
class AkumaQueryExecution:
    """What the code that runs an interactive reply can do. Tenant tokens only.

    `row_probe` says that whatever runs the reply returns at most
    `row_bound.cap` rows and reports whether more exist, as
    `execute_verified_result` does. `session_timezone` says that the SQL will run in
    the time zone of the tenant token, as every runner of this SDK runs it. A token
    with a time zone needs it, and any other token ignores it. SDK 0.26.0 and older
    runners refuse a reply that uses either one.
    """

    row_probe: bool = False
    session_timezone: bool = False

    def to_dict(self) -> dict[str, Any]:
        declared = {"rowProbe": self.row_probe, "sessionTimezone": self.session_timezone}
        return {name: True for name, value in declared.items() if value}


@dataclass
class AkumaClarificationReply:
    """The choice that answers a stateless clarification.

    `answer_clarification` builds it with the rest of the request.
    """

    token: str
    option_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"token": self.token, "optionId": self.option_id}


@dataclass
class AkumaRebound:
    """Asks for a new LIMIT in place of the one that Kai added to submitted SQL.

    `receipt` is the one that came with that SQL.
    """

    receipt: str

    def to_dict(self) -> dict[str, Any]:
        return {"receipt": self.receipt}


@dataclass
class AkumaFollowUp:
    """An earlier question, the SQL that answered it and the receipt for both.

    `follow_up_from` builds it from a completed reply. Each member is exactly as it
    was sent or received. It never carries result rows.
    """

    prior_question: str
    prior_sql: str
    receipt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "priorQuestion": self.prior_question,
            "priorSql": self.prior_sql,
            "receipt": self.receipt,
        }


@dataclass
class AkumaQueryResponse:
    """Response from Akuma query."""

    sql: str
    rows: list[dict[str, Any]] | None = None
    explanation: str | None = None
    tables: list[str] | None = None
    warnings: list[str] | None = None
    error: str | None = None


@dataclass
class AkumaClarificationRef:
    """What an option of a stateless clarification stands for.

    A host can map it to its own display name.
    """

    # table, column, time_column, enum_value or measure.
    kind: str
    # "schema.table", or the table alone with tenant_schema. A measure has none.
    table: str | None = None
    # The table is in the tenant's own schema, which is not named.
    tenant_schema: bool = False
    # On a column, a time_column and an enum_value.
    column: str | None = None
    # The value of an enum_value.
    code: str | None = None
    # The name of a measure.
    name: str | None = None


@dataclass
class AkumaClarificationOption:
    """One disambiguation choice presented in a needs_clarification response.

    `label` is text to display, and can contain names from your schema.
    """

    id: str
    label: str
    description: str | None = None
    # On every option of a tenant_stateless clarification.
    ref: AkumaClarificationRef | None = None


@dataclass
class AkumaClarification:
    """Structured payload returned alongside a needs_clarification status.

    `clarification_token` is opaque; clients echo it back verbatim. Answer the kind
    tenant_stateless with `answer_clarification` and any other kind with
    `consume_clarification`.
    """

    clarification_token: str
    question: str
    options: list[AkumaClarificationOption]
    expires_at: str
    kind: str | None = None
    metric_candidates: list[AkumaMetricCandidate] | None = None


@dataclass
class AkumaProvenanceJoin:
    """One join recovered from the executed SQL."""

    type: str
    left: str | None = None
    right: str | None = None
    condition: str | None = None


@dataclass
class AkumaProvenanceFilter:
    """One WHERE/HAVING predicate recovered from the executed SQL."""

    clause: str
    expression: str


@dataclass
class AkumaProvenanceProjection:
    """One select-list entry recovered from the executed SQL."""

    expression: str
    alias: str | None = None


@dataclass
class AkumaProvenanceAggregations:
    """Grouping shape of the executed SQL."""

    group_by: list[str]
    functions: list[str]


@dataclass
class AkumaProvenanceWarning:
    """Enumerated server-side provenance warning.

    Known categories: parser_extraction_failed, dialect_provenance_limited,
    statement_shape_unsupported; the set is additive over time.
    """

    category: str
    detail: str | None = None


@dataclass
class AkumaProvenance:
    """Structured, server-derived facts about how a completed result was produced.

    `provenance_fidelity` is `full` only when parser-backed extraction succeeded
    (postgres/mysql); otherwise `limited` (generation-metadata fallback). Never
    present `limited` provenance as equivalent to `full`.
    """

    provenance_fidelity: str
    dialect: str
    tables: list[str]
    joins: list[AkumaProvenanceJoin]
    filters: list[AkumaProvenanceFilter]
    projections: list[AkumaProvenanceProjection]
    aggregations: AkumaProvenanceAggregations
    warnings: list[AkumaProvenanceWarning]


@dataclass
class AkumaViaScope:
    """The parent of a table: `column` holds the value of `parent_key`, a unique key of `parent`."""

    column: str
    parent: str
    parent_key: str

    def to_dict(self) -> dict[str, Any]:
        return {"column": self.column, "parent": self.parent, "parentKey": self.parent_key}


@dataclass
class AkumaTableScope:
    """How one table shows which tenant a row belongs to. Set exactly one member.

    `tenant_column` is the table's own tenant column. `via` takes the tenant from
    the row's parent. A server that does not accept `via` refuses the policy with the
    problem `table_scope_via_unavailable`. One that accepts no table scopes refuses
    every table scope with the problem `table_scopes_unavailable`.
    """

    tenant_column: str | None = None
    via: AkumaViaScope | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.tenant_column is not None:
            payload["tenantColumn"] = self.tenant_column
        if self.via is not None:
            payload["via"] = self.via.to_dict()
        return payload


@dataclass
class AkumaTenantPolicyWarning:
    """Something about a policy that its owner should know. Ignore an unknown `code`."""

    code: str
    table: str | None = None
    problem: str | None = None


@dataclass
class AkumaTenantPolicyInput:
    """Use column_scope or schema_per_tenant on a connected PostgreSQL source.

    `table_scopes` names the tables whose tenant column is not `tenant_column`, by
    their names in `allowed_tables`. With None, the API refuses to replace a policy
    that has scopes (HTTP 409). An empty dict removes them.
    """

    mode: str
    tenant_column: str | None = None
    tenant_value_type: str | None = None
    rls_session_setting: str | None = None
    allowed_tables: list[str] | None = None
    shared_reference_tables: list[str] | None = None
    tenant_schema_prefix: str | None = None
    shared_reference_schemas: list[str] | None = None
    table_scopes: dict[str, AkumaTableScope] | None = None

    def to_dict(self) -> dict[str, Any]:
        scopes = self.table_scopes
        payload = {
            "mode": self.mode,
            "tenantColumn": self.tenant_column,
            "tenantValueType": self.tenant_value_type,
            "rlsSessionSetting": self.rls_session_setting,
            "allowedTables": self.allowed_tables,
            "sharedReferenceTables": self.shared_reference_tables,
            "tenantSchemaPrefix": self.tenant_schema_prefix,
            "sharedReferenceSchemas": self.shared_reference_schemas,
            "tableScopes": None
            if scopes is None
            else {table: scope.to_dict() for table, scope in scopes.items()},
        }
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaSourceTenantPolicy:
    """A stored policy.

    `table_scopes` is None for a policy without scopes, so sending back what was
    read keeps it. `warnings` says why the policy is not in force, and which
    tables the present schema no longer supports.
    """

    source_id: str
    policy_revision: int
    created_at: str
    updated_at: str
    mode: str
    tenant_column: str | None
    tenant_value_type: str | None
    rls_session_setting: str | None
    allowed_tables: list[str]
    shared_reference_tables: list[str]
    tenant_schema_prefix: str | None
    shared_reference_schemas: list[str]
    table_scopes: dict[str, AkumaTableScope] | None = None
    warnings: list[AkumaTenantPolicyWarning] = field(default_factory=list)

    def to_input(self) -> AkumaTenantPolicyInput:
        """Return the writable fields for a policy update."""
        return AkumaTenantPolicyInput(
            mode=self.mode,
            tenant_column=self.tenant_column,
            tenant_value_type=self.tenant_value_type,
            rls_session_setting=self.rls_session_setting,
            allowed_tables=self.allowed_tables,
            shared_reference_tables=self.shared_reference_tables,
            tenant_schema_prefix=self.tenant_schema_prefix,
            shared_reference_schemas=self.shared_reference_schemas,
            table_scopes=self.table_scopes,
        )


@dataclass
class AkumaTableResolution:
    """How queries on one allowed table are held to one tenant.

    `kind` is "tenant_column" (by `column`), "shared" (not at all) or "via" (by
    `parent` and `parent_key`). `evidence` is what the source's schema establishes.
    """

    table: str
    kind: str
    depth: int
    evidence: list[str]
    column: str | None = None
    parent: str | None = None
    parent_key: str | None = None


@dataclass
class AkumaTenantPolicyValidation:
    """The result of a check that stores nothing. `policy` can be sent as it is."""

    valid: bool
    policy: AkumaTenantPolicyInput
    resolution: list[AkumaTableResolution]
    warnings: list[AkumaTenantPolicyWarning]


@dataclass
class AkumaVersionReportingContract:
    """The reporting contract that was live beside a version.

    `state` is "recorded", "absent" or "not_applicable".
    """

    state: str
    revision: int | None
    hash: str | None


@dataclass
class AkumaTenantPolicyVersion:
    """A policy that was live.

    `event` is "baseline", "saved", "restored", "draft_activated" or "deleted". More
    can follow. `provenance` is "trigger", or "migration" for the version that was
    live when the history began. `policy_digest` names the content, and is None when
    `event` is "deleted". `policy` is set only by get_tenant_policy_version, for every
    `event` but "deleted".
    """

    policy_revision: int
    event: str
    provenance: str
    recorded_at: str
    restored_from_revision: int | None
    policy_digest: str | None
    reporting_contract: AkumaVersionReportingContract
    live: bool
    policy: AkumaTenantPolicyInput | None = None


@dataclass
class AkumaTenantPolicyVersionList:
    """A page of versions, the newest first and without their policies.

    `next_before` is the `before` of the next page, and None on the last one.
    """

    versions: list[AkumaTenantPolicyVersion]
    next_before: int | None = None


@dataclass
class AkumaPolicyChange:
    """One difference between two policies. `path` is a JSON pointer into the policy.

    `op` is "add" (`from_` is None), "remove" (`to` is None) or "replace". A list is
    a set: a name that joins or leaves it is an "add" or a "remove" at the path of
    the list.
    """

    path: str
    op: str
    from_: Any = None
    to: Any = None


@dataclass
class AkumaPolicyDiff:
    """What differs between two policies. `from_` and `to` are as they were requested."""

    from_: str
    to: str
    changes: list[AkumaPolicyChange]


@dataclass
class AkumaPolicyReview:
    """What somebody reviewed.

    The write changes nothing and returns HTTP 409 when it would save another policy,
    leave another contract in place, or judge the policy against another schema.
    `contract_hash` is the contract that is live afterwards, and None for none.
    """

    policy_digest: str
    contract_hash: str | None
    schema_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "policyDigest": self.policy_digest,
            "contractHash": self.contract_hash,
            "schemaDigest": self.schema_digest,
        }


@dataclass
class AkumaContractIdentity:
    revision: int
    hash: str


@dataclass
class AkumaRestoredTenantPolicy(AkumaSourceTenantPolicy):
    """The policy that is live after a restore.

    It has a new `policy_revision`, so every earlier tenant token is invalid.
    `contract_kept` is the reporting contract that stays live, or None.
    """

    restored_from_revision: int = 0
    tokens_invalidated: bool = True
    contract_kept: AkumaContractIdentity | None = None


@dataclass
class AkumaActivatedTenantPolicy(AkumaSourceTenantPolicy):
    """The policy that is live after the activation of a draft.

    It has a new `policy_revision`, so every earlier tenant token is invalid.
    `reporting_contract` is the reporting contract that is live now, or None.
    """

    tokens_invalidated: bool = True
    reporting_contract: AkumaContractIdentity | None = None


@dataclass
class AkumaPolicyProblem:
    """A reason to refuse a policy.

    `path` is a JSON pointer into the request that saved it. Handle a `code` that you
    do not know as a refusal without a known reason.
    """

    path: str
    code: str
    detail: str | None = None


@dataclass
class AkumaTenantTokenRequest:
    """Bind exactly one tenant value or schema.

    `timezone` is a canonical IANA name, such as America/Chicago or UTC. Days and
    "today" in the tenant's answers are then those of that zone. PostgreSQL
    sources only.
    """

    tenant_value: str | None = None
    tenant_schema: str | None = None
    ttl_seconds: int | None = None
    timezone: str | None = None
    # Lets the token call verify_tenant_sql.
    allow_sql_verify: bool = False
    # From 1,001 to 100,000. Lets a request that sets execution.row_probe ask for up
    # to that many rows. A streaming runner runs the reply. Without it the token's
    # ceiling is 1,000 rows.
    export_max_rows: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "tenantValue": self.tenant_value,
            "tenantSchema": self.tenant_schema,
            "ttlSeconds": self.ttl_seconds,
            "timezone": self.timezone,
            "allowSqlVerify": self.allow_sql_verify or None,
            "exportMaxRows": self.export_max_rows,
        }
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaTenantTokenResponse:
    token: str
    expires_at: str
    policy_revision: int
    mode: str
    source_id: str
    timezone: str | None = None
    # The requested export_max_rows. The server can lower the ceiling or turn export
    # off later, for this token too.
    export_max_rows: int | None = None


@dataclass
class AkumaUnansweredQuestion:
    prompt_sha256: str
    count: int
    distinct_tenant_count: int
    reason: str
    scoped: bool
    last_seen_at: str
    sample_prompt: str | None


@dataclass
class AkumaUnansweredQuestionsResponse:
    source_id: str
    window: str
    total_unanswered: int
    questions: list[AkumaUnansweredQuestion]


@dataclass
class AkumaSuggestion:
    """Counts tenant queries that were refused on a table or a column.

    Or answers that filtered on a code column without declared meanings. `reason`,
    `action` and `detail` are open strings: handle a value you do not know as one
    without advice.
    """

    reason: str
    schema: str
    table: str
    # Empty when the count is about the table.
    column: str
    events: int
    last_seen_day: str
    action: str
    detail: str


@dataclass
class AkumaReasonTotal:
    """Counts the refused and withheld tenant queries of one reason."""

    reason: str
    events: int


@dataclass
class AkumaSuggestionsResponse:
    source_id: str
    days: int
    # The first UTC day that is counted.
    since: str
    # True under a schema_per_tenant policy, where a schema name can name a tenant.
    # `signals` is then empty.
    subjects_suppressed: bool
    signals: list[AkumaSuggestion]
    reason_totals: list[AkumaReasonTotal]
    # True when more signals exist than the API returns.
    truncated: bool


@dataclass
class AkumaInventoryTable:
    name: str
    columns: list[str]
    # The schema.table under which a tenant query finds the table. None when tenant
    # queries skip it.
    served_as: str | None = None


@dataclass
class AkumaSchemaInventory:
    """The names in the schema that tenant queries are checked against.

    `schema_revision` is 0 while the source has no schema.
    """

    source_id: str
    dialect: str
    schema_revision: int
    tables: list[AkumaInventoryTable]


@dataclass
class AkumaTenantScopeReceipt:
    """Value-free proof of tenant isolation on a completed query."""

    mode: str
    verified: bool
    scoped_tables: int
    shared_reference_tables: int
    rls_armed: bool
    checker: str


@dataclass
class AkumaRowBound:
    """The outermost row limit of the SQL in a completed tenant reply.

    `cap` is the most rows a runner may return. `sql_limit` is the LIMIT in the
    SQL, and it is `cap + 1` exactly when `probe` is true. `source` is who wrote
    it: "injected" by Kai, "query" for the generated query itself, or "saved"
    for submitted SQL. `probe` says that Kai asked for one row past the cap,
    which shows whether more rows exist. `rebound` says that Kai replaced its own
    earlier limit, because the request set `rebound`.
    """

    cap: int
    sql_limit: int
    source: str
    probe: bool
    probe_requested: bool
    offset: int | None = None
    rebound: bool = False


@dataclass
class AkumaScopeSummary:
    """What the SQL of a completed tenant reply reads and how it is limited.

    The server derives it from the proven SQL, never from a model. `text` renders
    the other members in English. It holds table and column names of the source,
    so show it as plain text and never as HTML or a prompt.

    `detail` is "full", "partial" or "minimal"; treat another value as "minimal".
    `complete` says that `detail` is "full". `unlisted` counts the conditions that
    `filters` does not describe. The nested objects keep their names in the API. A
    table in the tenant's own schema has `tenantSchema` set and no schema in
    `table`. `crossJoins` in `structure` counts the joins without a join condition.
    The `aggregate` of a unit is "none", "sum", "avg", "min", "max" or "other". The
    `type` of a sort key, when the server knows it, is "number", "date", "boolean"
    or "text".

    The `kind` of a filter is "comparison", "period", "required" (a filter that the
    reporting contract requires, with a `test` or an `expression`) or "enum" (codes
    that it declares, each with a `code` and a `label`). The `polarity` of an enum
    filter is "include" or "exclude", and `excludesEmpty` says that an exclusion can
    also leave out rows without a value. `timezone` is that of the tenant token.
    """

    version: int
    detail: str
    complete: bool
    text: str
    reads: list[dict[str, Any]]
    tenant: dict[str, Any]
    structure: dict[str, Any]
    filters: list[dict[str, Any]]
    unlisted: dict[str, Any]
    grouping: list[dict[str, Any]]
    units: list[dict[str, Any]]
    sort: list[dict[str, Any]]
    limit: dict[str, Any]
    timezone: str | None = None


@dataclass
class AkumaVerifiedResult:
    """What `execute_verified_result` read.

    `row_cap` is None when `truncation` is "unknown". `truncated` says that the
    cap was reached: `truncation` is "exact" or "possible".
    """

    rows: list[dict[str, Any]]
    row_count: int
    row_cap: int | None
    truncation: AkumaTruncation
    truncated: bool


@dataclass
class AkumaStreamResult:
    """What a streaming runner read. It has no rows, because the sink got them.

    `truncated` says that the cap was reached: `truncation` is "exact" or "possible".
    """

    row_count: int
    row_cap: int
    truncation: AkumaTruncation
    truncated: bool


@dataclass
class AkumaReportingRules:
    """How many rules applied to the SQL, and the measures a result column calculates."""

    required_filters: int
    enum_columns: int
    unit_columns: int
    measures: list[str]


@dataclass
class AkumaReportingReceipt:
    """Every rule of the source's reporting contract that applies to the SQL holds,
    and the SQL is fit to run in `timezone`.

    This is no proof that the SQL answers the question. A receipt has a contract,
    a time zone or both. Without a contract, its revision and hash are None.
    """

    verified: bool
    checker: str
    contract_revision: int | None
    contract_hash: str | None
    rules: AkumaReportingRules
    timezone: str | None = None


@dataclass
class AkumaColumnEnum:
    """The label of each stored code. An integer code is a decimal string."""

    type: str
    values: dict[str, str]


@dataclass
class AkumaColumnUnit:
    """An amount in minor units. Divide by 10 to the power of `scale` for the major unit.

    `currency` is the one currency of every row, and `currency_output` the
    result column that holds the currency of each row.
    """

    unit: str
    scale: int
    currency_column: str | None = None
    currency: str | None = None
    currency_output: str | None = None


@dataclass
class AkumaColumnMetadata:
    """What the reporting contract says about one result column.

    Match it by `index`: names can repeat and can be empty. A column without an
    entry is unknown, which does not mean that it has no unit or codes.
    """

    index: int
    name: str
    table: str | None = None
    column: str | None = None
    enum: AkumaColumnEnum | None = None
    aggregate: str | None = None
    measure: str | None = None
    unit: AkumaColumnUnit | None = None


class AkumaReportingContractEnum(TypedDict):
    type: Literal["integer", "string"]
    values: dict[str, str]


class _ReportingContractUnitOptional(TypedDict, total=False):
    currencyColumn: str
    currency: str


class AkumaReportingContractUnit(_ReportingContractUnitOptional):
    unit: Literal["minor"]
    scale: int


class AkumaReportingContractColumn(TypedDict, total=False):
    """Sets at least one member."""

    enum: AkumaReportingContractEnum
    unit: AkumaReportingContractUnit
    timestamp: Literal["utc"]


class AkumaReportingContractTable(TypedDict, total=False):
    requiredFilters: list[str]
    columns: dict[str, AkumaReportingContractColumn]


class _ReportingContractMeasureOptional(TypedDict, total=False):
    unit: str
    description: str


class AkumaReportingContractMeasure(_ReportingContractMeasureOptional):
    table: str
    expression: str


class _ReportingContractOptional(TypedDict, total=False):
    measures: dict[str, AkumaReportingContractMeasure]


class AkumaReportingContract(_ReportingContractOptional):
    """An owner's rules for the SQL of tenant answers, as the JSON document itself.

    `tables` is keyed by schema (the database on MySQL and MariaDB) and then by
    table name.
    """

    version: Literal[1]
    tables: dict[str, dict[str, AkumaReportingContractTable]]


@dataclass
class AkumaReportingContractProblem:
    """A problem or a warning. `path` is a JSON pointer into the contract."""

    path: str
    code: str


@dataclass
class AkumaSourceReportingContract:
    """A stored contract in its normal form, which can differ from the upload.

    `unchanged` is set by set_reporting_contract only: the stored content was
    already the same.
    """

    source_id: str
    dialect: str
    format_version: int
    contract_revision: int
    contract_hash: str
    contract: AkumaReportingContract
    warnings: list[AkumaReportingContractProblem]
    created_at: str
    updated_at: str
    unchanged: bool | None = None


@dataclass
class AkumaReportingContractValidation:
    valid: bool
    contract_hash: str
    contract: AkumaReportingContract
    warnings: list[AkumaReportingContractProblem]


@dataclass
class AkumaDraftReportingContract:
    """What the activation of a draft does with the reporting contract.

    `disposition` is "keep", "replace" or "remove". `contract`, in its normal form,
    and `contract_hash` are set with "replace" only.
    """

    disposition: str
    warnings: list[AkumaReportingContractProblem]
    contract: AkumaReportingContract | None = None
    contract_hash: str | None = None


@dataclass
class AkumaTenantPolicyDraft:
    """The draft of a source.

    It is never in force: only activate_tenant_policy_draft makes it the policy.
    `draft_digest` names what would be activated. `base_policy_revision` and
    `base_contract_revision` were live when the draft was saved, and are None for
    none. `valid` says whether the policy and the contract fit the source as it is
    now, and `problems` why not. A server that does not accept table scopes, or
    changes to a contract, refuses to activate a valid draft that needs them.
    `policy` can break the rules of a policy.
    """

    draft_id: str
    draft_version: int
    draft_digest: str
    base_policy_revision: int | None
    base_contract_revision: int | None
    policy: AkumaTenantPolicyInput
    reporting_contract: AkumaDraftReportingContract
    valid: bool
    problems: list[AkumaPolicyProblem]
    warnings: list[AkumaTenantPolicyWarning]
    updated_at: str


@dataclass
class AkumaInteractiveQueryResponse:
    """Response from the interactive Akuma query protocol.

    Either `result` (completed/rejected) or `clarification` (needs_clarification)
    is set; `abstained` carries no clarification and no answer-bearing result:
    its only `result` is an oversized clarification replay's warning-only
    placeholder (an empty `sql` plus non-empty `warnings`). Future statuses pass
    through `raw_response` only. `provenance` is present only on completed results that
    carry executed SQL. `confirmed_semantics` and `drifted_semantics` are set,
    possibly empty, on completed, rejected and abstained envelopes executed
    while confirmed lookup decodes were enabled, and None when the server omits
    them. `reporting` is set on a completed tenant answer whose source has a
    reporting contract, and `column_metadata`, possibly empty, only with it.
    """

    status: str
    result: AkumaQueryResponse | None = None
    clarification: AkumaClarification | None = None
    provenance: AkumaProvenance | None = None
    raw_response: dict[str, Any] | None = None
    metric: AkumaMetric | None = None
    confirmed_semantics: list[AkumaConfirmedSemantic] | None = None
    drifted_semantics: list[AkumaConfirmedDecodeDrift] | None = None
    tenant_scope: AkumaTenantScopeReceipt | None = None
    code: str | None = None
    # Set on a completed tenant answer whose source has a reporting contract or whose
    # token has a time zone. column_metadata, possibly empty, needs a contract.
    reporting: AkumaReportingReceipt | None = None
    column_metadata: list[AkumaColumnMetadata] | None = None
    # Set with tenant_scope, unless the reply predates it.
    row_bound: AkumaRowBound | None = None
    # On completed tenant replies.
    scope_summary: AkumaScopeSummary | None = None
    # Set when the request asked for it. Keep it on your server with the reply. It
    # is opaque, and only Kaizen can check its signature.
    receipt: str | None = None


@dataclass
class AkumaExplainResponse:
    """Response from Akuma explain."""

    sql: str
    explanation: str


@dataclass
class AkumaColumnFacts:
    """What the database's catalog says about a column.

    `type_kind` is "base", "domain" or "other". `collation_deterministic`
    applies to PostgreSQL only, and `unsigned` to integer columns of MySQL and
    MariaDB. `unsigned` needs `key_evidence=1` on `set_schema`.
    """

    not_null: bool
    type_kind: str
    collation: str | None = None
    collation_deterministic: bool | None = None
    unsigned: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"notNull": self.not_null, "typeKind": self.type_kind}
        if self.collation is not None:
            payload["collation"] = self.collation
        if self.collation_deterministic is not None:
            payload["collationDeterministic"] = self.collation_deterministic
        if self.unsigned is not None:
            payload["unsigned"] = self.unsigned
        return payload


@dataclass
class AkumaColumn:
    """Schema column description for Akuma context.

    `facts` None means unknown. Reporting contracts and table scopes use `facts`
    and never read `nullable`.
    """

    name: str
    type: str
    nullable: bool = False
    description: str = ""
    examples: list[str] | None = None
    facts: AkumaColumnFacts | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "description": self.description,
        }
        if self.examples:
            payload["examples"] = self.examples
        if self.facts is not None:
            payload["facts"] = self.facts.to_dict()
        return payload


@dataclass
class AkumaForeignKey:
    """Schema foreign key relationship for Akuma context."""

    columns: list[str]
    ref_table: str
    ref_columns: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "columns": self.columns,
            "refTable": self.ref_table,
            "refColumns": self.ref_columns,
        }


@dataclass
class AkumaTableFacts:
    """Facts about the rows of a table. All four are required, also when a list is empty.

    `ancestors` are the tables that this one inherits from or is a partition of, and
    `partition_descendants` the partitions below it, at any depth.
    `partition_descendants_complete` is False when a partition is missing from that
    list. `key_gaps` can hold "primary_key_semantics" and "column_grants". On MySQL
    and MariaDB the four are always [], False, [] and True.
    """

    ancestors: list[str]
    ordinary_children: bool
    partition_descendants: list[str]
    partition_descendants_complete: bool
    key_gaps: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ancestors": self.ancestors,
            "ordinaryChildren": self.ordinary_children,
            "partitionDescendants": self.partition_descendants,
            "partitionDescendantsComplete": self.partition_descendants_complete,
        }
        if self.key_gaps is not None:
            payload["keyGaps"] = self.key_gaps
        return payload


@dataclass
class AkumaTable:
    """Schema table description for Akuma context.

    `unique_keys` lists the unique keys beside `primary_key` that the database
    enforces for every row, each in key order. `facts` says whether the table's rows
    can be read through another table. None means unknown, and a policy with
    `table_scopes` then refuses the table. Both need `key_evidence=1` on `set_schema`.
    """

    name: str
    columns: list[AkumaColumn]
    description: str = ""
    primary_key: list[str] | None = None
    foreign_keys: list[AkumaForeignKey] | None = None
    unique_keys: list[list[str]] | None = None
    facts: AkumaTableFacts | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "columns": [column.to_dict() for column in self.columns],
        }
        if self.primary_key:
            payload["primaryKey"] = self.primary_key
        if self.foreign_keys:
            payload["foreignKeys"] = [fk.to_dict() for fk in self.foreign_keys]
        if self.unique_keys is not None:
            payload["uniqueKeys"] = self.unique_keys
        if self.facts is not None:
            payload["facts"] = self.facts.to_dict()
        return payload


@dataclass
class AkumaSource:
    """Persisted Akuma data source."""

    id: str
    name: str
    dialect: str
    is_manual: bool
    target_schemas: list[str]
    status: str
    created_at: str
    updated_at: str
    last_error: str | None = None
    last_synced_at: str | None = None
    admission_mode: str | None = None
    above_cap: bool | None = None
    table_count_visible: int | None = None
    is_sample: bool = False


@dataclass
class AkumaSourcesResponse:
    """Persisted sources and Orders Sample availability."""

    sources: list[AkumaSource]
    count: int
    sample_available: bool


@dataclass
class AkumaSourceMutationResponse:
    """Mutation response for Akuma source operations.

    `policy_warnings` names the tables of the source's tenant policy that an
    uploaded schema no longer supports. After an upload with a `tenant_policy` it
    has the warnings of that policy save too. `tenant_policy_revision` is the live
    policy revision after an upload that sent `expected_tenant_policy_revision`,
    and 0 when the source has no policy.
    """

    status: str
    source_id: str | None = None
    tables: int | None = None
    source: AkumaSource | None = None
    already_existed: bool | None = None
    policy_warnings: list[AkumaTenantPolicyWarning] | None = None
    tenant_policy_revision: int | None = None


AkumaSchemaResponse = AkumaSourceMutationResponse


@dataclass
class AkumaMetricFilter:
    column: str
    keep: bool


@dataclass
class AkumaMetricRecipe:
    table: str
    measure: str
    date_column: str
    filter: AkumaMetricFilter | None


@dataclass
class AkumaMetricFieldStatus:
    table: str
    measure: str
    date: str
    filter: str


@dataclass
class AkumaMetricCandidate:
    option_id: str
    recipe: AkumaMetricRecipe
    field_status: AkumaMetricFieldStatus
    saved_version: int | None = None


@dataclass
class AkumaMetricDefinition:
    id: str
    term: str
    version: int
    created_at: str
    recipe: AkumaMetricRecipe
    field_status: AkumaMetricFieldStatus


@dataclass
class AkumaMetricActive:
    id: str
    version: int
    recipe_digest: str


@dataclass
class AkumaMetricMonth:
    label: str
    start: str
    end_exclusive: str


@dataclass
class AkumaMetricReadBackField:
    field: str
    value: str
    status: str


@dataclass
class AkumaMetricReadBack:
    fields: list[AkumaMetricReadBackField]
    checked: list[str]
    not_verified: list[str]


@dataclass
class AkumaMetric:
    """Applied, then reason, identify executed, note and refusal member sets."""

    applied: bool
    reason: str | None = None
    detail: str | None = None
    term: str | None = None
    definition_id: str | None = None
    version: int | None = None
    origin: str | None = None
    recipe: AkumaMetricRecipe | None = None
    recipe_digest: str | None = None
    sql_digest: str | None = None
    month: AkumaMetricMonth | None = None
    read_back: AkumaMetricReadBack | None = None
    computed_at: str | None = None
    status: str | None = None
    active_at_completion: AkumaMetricActive | None = None
    checked_at: str | None = None
    canonical_prompt: str | None = None


@dataclass
class AkumaMetricDefinitionTokenRequest:
    source_id: str
    clarification_token: str

    def to_dict(self) -> dict[str, Any]:
        return {"sourceId": self.source_id, "clarificationToken": self.clarification_token}


@dataclass
class AkumaMetricDefinitionRestoreRequest:
    source_id: str
    term: str
    restore_version: int
    expected_active_version: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sourceId": self.source_id,
            "term": self.term,
            "restoreVersion": self.restore_version,
            "expectedActiveVersion": self.expected_active_version,
        }


@dataclass
class AkumaCreateMetricDefinitionResponse:
    definition: AkumaMetricDefinition
    superseded_version: int | None


@dataclass
class AkumaListMetricDefinitionsResponse:
    definitions: list[AkumaMetricDefinition]


@dataclass
class AkumaForgetMetricDefinitionResponse:
    definition: AkumaMetricDefinition


@dataclass
class AkumaMetricCodeError:
    """Code stays in transport error.data, never in the transport error's code."""

    error: str
    code: str
    request_id: str


@dataclass
class AkumaConfirmedSemantic:
    """A confirmed decode the final executed SQL was proven to apply (value-free)."""

    id: str
    version: int
    source_schema: str
    source_table: str
    source_column: str
    proof_kind: str
    confirmed_by: str
    confirmed_at: str
    promotion_record_digest: str


@dataclass
class AkumaConfirmedDecodeColumn:
    source_schema: str
    source_table: str
    source_column: str
    kind: str | None = None


@dataclass
class AkumaConfirmedDecodeDrift:
    """A confirmed decode that was not used, with a fixed value-free reason.

    `version` and `target` are set only once the stored row authenticated them.
    """

    reason: str
    id: str | None = None
    version: int | None = None
    target: AkumaConfirmedDecodeColumn | None = None


@dataclass
class AkumaConfirmedDecodeTarget:
    source_schema: str
    source_table: str
    source_column: str
    lookup_schema: str | None = None
    lookup_table: str | None = None
    code_column: str | None = None
    label_column: str | None = None
    scope_column: str | None = None
    kind: str | None = None


@dataclass
class AkumaConfirmedDecodeSelection:
    """The owner's confirmed meanings; `category_or_scope` is None when scopeless."""

    category_or_scope: str | None
    code_to_meaning: dict[str, str]


@dataclass
class AkumaConfirmedDecodeDigests:
    evidence_digest: str
    proposal_digest: str
    verification_digest: str
    object_schema_fingerprint: str
    target_binding_digest: str
    promotion_record_digest: str | None = None
    lookup_data_sha256: str | None = None


@dataclass
class AkumaConfirmedDecodeCheck:
    name: str
    outcome: str
    reason: str
    truncated: bool


@dataclass
class AkumaConfirmedDecodeWarning:
    code: str
    alternate_label_columns: list[str] | None = None
    competing_scope_count: int | None = None
    unused_declared_code_count: int | None = None


@dataclass
class AkumaSuggestConfirmedDecodesRequest:
    """Omit all identifiers for discovery or supply all three for observed codes."""

    source_schema: str | None = None
    source_table: str | None = None
    source_column: str | None = None
    guardrails: Guardrails | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sourceSchema": self.source_schema,
            "sourceTable": self.source_table,
            "sourceColumn": self.source_column,
        }
        if self.guardrails is not None:
            payload["guardrails"] = self.guardrails.to_dict()
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaSuggestedLookupCandidate:
    source_schema: str
    source_table: str
    source_column: str
    lookup_schema: str
    lookup_table: str
    code_column: str
    label_column: str
    reason: str
    already_confirmed: bool
    scope_column: str | None = None


@dataclass
class AkumaSuggestedInlineCandidate:
    source_schema: str
    source_table: str
    source_column: str
    source_type: str
    estimated_distinct: int
    already_confirmed: bool


@dataclass
class AkumaSuggestConfirmedDecodesResponse:
    """Catalog candidates or observed codes. A refusal has an empty codes list."""

    mode: str
    lookup_candidates: list[AkumaSuggestedLookupCandidate] | None = None
    inline_candidates: list[AkumaSuggestedInlineCandidate] | None = None
    status: str | None = None
    refusal_reason: str | None = None
    source_schema: str | None = None
    source_table: str | None = None
    source_column: str | None = None
    source_type: str | None = None
    codes: list[str] | None = None
    already_confirmed: bool | None = None


@dataclass
class AkumaCheckConfirmedDecodeRequest:
    """Names a source column and a lookup table or inline dictionary."""

    source_schema: str
    source_table: str
    source_column: str
    lookup_schema: str | None = None
    lookup_table: str | None = None
    code_column: str | None = None
    label_column: str | None = None
    scope_column: str | None = None
    category_or_scope: str | None = None
    guardrails: Guardrails | None = None
    kind: str | None = None
    code_to_meaning: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sourceSchema": self.source_schema,
            "sourceTable": self.source_table,
            "sourceColumn": self.source_column,
            "kind": self.kind,
            "codeToMeaning": self.code_to_meaning,
            "lookupSchema": self.lookup_schema,
            "lookupTable": self.lookup_table,
            "codeColumn": self.code_column,
            "labelColumn": self.label_column,
        }
        if self.scope_column is not None:
            payload["scopeColumn"] = self.scope_column
        if self.category_or_scope is not None:
            payload["categoryOrScope"] = self.category_or_scope
        if self.guardrails is not None:
            payload["guardrails"] = self.guardrails.to_dict()
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaCheckConfirmedDecodeResponse:
    """A Check verdict; only `DataCompatible` sets `verification_id` and `preview`.

    `Contradicted` and `Inconclusive` set `reason`, `failed_check` and, when the
    named columns resolved, `target`. A verdict this SDK version does not know
    sets only `checks` and any present `warnings`; handle it generically.
    """

    verdict: str
    checks: list[AkumaConfirmedDecodeCheck]
    verification_id: str | None = None
    expires_at: str | None = None
    expected_active_version: int | None = None
    target: AkumaConfirmedDecodeTarget | None = None
    preview: AkumaConfirmedDecodeSelection | None = None
    warnings: list[AkumaConfirmedDecodeWarning] | None = None
    digests: AkumaConfirmedDecodeDigests | None = None
    reason: str | None = None
    failed_check: str | None = None


@dataclass
class AkumaConfirmConfirmedDecodeRequest:
    """`expected_active_version` is the Check's (0 when the column had none)."""

    verification_id: str
    expected_active_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "verificationId": self.verification_id,
            "expectedActiveVersion": self.expected_active_version,
        }


@dataclass
class AkumaRevokeConfirmedDecodeRequest:
    expected_active_version: int

    def to_dict(self) -> dict[str, Any]:
        return {"expectedActiveVersion": self.expected_active_version}


@dataclass
class AkumaConfirmedDecodeSummary:
    """Value-free record of one version; `replayed` marks a same-key Confirm replay."""

    id: str
    source_id: str
    version: int
    superseded_version: int | None
    state: str
    replayed: bool
    target: AkumaConfirmedDecodeColumn
    confirmed_at: str
    digests: AkumaConfirmedDecodeDigests
    ended_at: str | None = None
    end_reason: str | None = None


@dataclass
class AkumaConfirmedDecodeMutationResponse:
    confirmed_decode: AkumaConfirmedDecodeSummary


@dataclass
class AkumaActiveConfirmedDecode:
    id: str
    version: int
    confirmed_at: str
    target: AkumaConfirmedDecodeTarget
    selection: AkumaConfirmedDecodeSelection
    digests: AkumaConfirmedDecodeDigests


@dataclass
class AkumaListConfirmedDecodesResponse:
    active: list[AkumaActiveConfirmedDecode]
    drifted: list[AkumaConfirmedDecodeDrift]


@dataclass
class AkumaConfirmedDecodeCodeError:
    """Code stays in transport error.data, never in the transport error's code."""

    error: str
    code: str
    request_id: str

@dataclass
class AkumaCurationInput:
    entity_kind: Literal["table", "column"]
    entity_name: str
    display_name: str | None = None
    excluded_from_onboarding: bool | None = None
    excluded_from_queries: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "entityKind": self.entity_kind,
            "entityName": self.entity_name,
            "displayName": self.display_name,
            "excludedFromOnboarding": self.excluded_from_onboarding,
            "excludedFromQueries": self.excluded_from_queries,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaCurationRule:
    id: str
    entity_kind: Literal["table", "column"]
    entity_name: str
    display_name: str
    excluded_from_onboarding: bool
    excluded_from_queries: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaCurationRule:
        return cls(
            id=data["id"],
            entity_kind=data["entityKind"],
            entity_name=data["entityName"],
            display_name=data["displayName"],
            excluded_from_onboarding=data["excludedFromOnboarding"],
            excluded_from_queries=data["excludedFromQueries"],
        )


@dataclass
class AkumaCurationResponse:
    source_id: str
    rules: list[AkumaCurationRule]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaCurationResponse:
        return cls(
            source_id=data["sourceId"],
            rules=[AkumaCurationRule.from_dict(item) for item in data["rules"]],
        )


@dataclass
class AkumaCreateSavedQueryRequest:
    name: str
    sql: str
    description: str | None = None
    prompt: str | None = None
    favorite: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "name": self.name,
            "sql": self.sql,
            "description": self.description,
            "prompt": self.prompt,
            "favorite": self.favorite,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaUpdateSavedQueryRequest:
    name: str | None = None
    sql: str | None = None
    description: str | None = None
    favorite: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "name": self.name,
            "sql": self.sql,
            "description": self.description,
            "favorite": self.favorite,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaVerifySavedQueryRequest:
    expected_sql_digest: str | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "expectedSqlDigest": self.expected_sql_digest,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaRunSavedQueryRequest:
    expected_sql_digest: str | None = None
    require_verified: bool | None = None
    max_rows: int | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "expectedSqlDigest": self.expected_sql_digest,
            "requireVerified": self.require_verified,
            "maxRows": self.max_rows,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaSavedQuery:
    id: str
    source_id: str
    name: str
    description: str
    prompt: str
    sql: str
    sql_digest: str
    dialect: Literal["postgres", "mysql"]
    favorite: bool
    verification_status: Literal["unverified", "verified", "needs_reverify"]
    verified_by: str
    verified_at: str | None
    verified_schema_revision: int | None
    verified_connection_generation: int | None
    invalidated_reason: str
    invalidated_at: str | None
    last_run_at: str | None
    created_at: str
    updated_at: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaSavedQuery:
        return cls(
            id=data["id"],
            source_id=data["sourceId"],
            name=data["name"],
            description=data["description"],
            prompt=data["prompt"],
            sql=data["sql"],
            sql_digest=data["sqlDigest"],
            dialect=data["dialect"],
            favorite=data["favorite"],
            verification_status=data["verificationStatus"],
            verified_by=data["verifiedBy"],
            verified_at=data["verifiedAt"],
            verified_schema_revision=data["verifiedSchemaRevision"],
            verified_connection_generation=data["verifiedConnectionGeneration"],
            invalidated_reason=data["invalidatedReason"],
            invalidated_at=data["invalidatedAt"],
            last_run_at=data["lastRunAt"],
            created_at=data["createdAt"],
            updated_at=data["updatedAt"],
        )


@dataclass
class AkumaSavedQueriesResponse:
    source_id: str
    queries: list[AkumaSavedQuery]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaSavedQueriesResponse:
        return cls(
            source_id=data["sourceId"],
            queries=[AkumaSavedQuery.from_dict(item) for item in data["queries"]],
        )


@dataclass
class AkumaSavedQueryRun:
    id: str
    source_id: str
    name: str
    description: str
    prompt: str
    sql: str
    sql_digest: str
    dialect: Literal["postgres", "mysql"]
    favorite: bool
    verification_status: Literal["unverified", "verified", "needs_reverify"]
    verified_by: str
    verified_at: str | None
    verified_schema_revision: int | None
    verified_connection_generation: int | None
    invalidated_reason: str
    invalidated_at: str | None
    last_run_at: str | None
    created_at: str
    updated_at: str
    rows: list[dict[str, Any]]
    truncated: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaSavedQueryRun:
        return cls(
            id=data["id"],
            source_id=data["sourceId"],
            name=data["name"],
            description=data["description"],
            prompt=data["prompt"],
            sql=data["sql"],
            sql_digest=data["sqlDigest"],
            dialect=data["dialect"],
            favorite=data["favorite"],
            verification_status=data["verificationStatus"],
            verified_by=data["verifiedBy"],
            verified_at=data["verifiedAt"],
            verified_schema_revision=data["verifiedSchemaRevision"],
            verified_connection_generation=data["verifiedConnectionGeneration"],
            invalidated_reason=data["invalidatedReason"],
            invalidated_at=data["invalidatedAt"],
            last_run_at=data["lastRunAt"],
            created_at=data["createdAt"],
            updated_at=data["updatedAt"],
            rows=data["rows"],
            truncated=data["truncated"],
        )


@dataclass
class AkumaCreateAlertRequest:
    name: str
    target_type: Literal["verified_query", "metric_definition"]
    endpoint_id: str
    schedule: Literal["hourly", "daily", "weekly"]
    condition_type: Literal[
        "threshold_gt",
        "threshold_gte",
        "threshold_lt",
        "threshold_lte",
        "pct_change_gt",
        "pct_change_lt",
        "row_count_gt",
        "row_count_eq_zero",
    ]
    saved_query_id: str | None = None
    metric_definition_id: str | None = None
    threshold_value: float | None = None
    value_column: str | None = None
    cooldown_minutes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "name": self.name,
            "targetType": self.target_type,
            "endpointId": self.endpoint_id,
            "schedule": self.schedule,
            "conditionType": self.condition_type,
            "savedQueryId": self.saved_query_id,
            "metricDefinitionId": self.metric_definition_id,
            "thresholdValue": self.threshold_value,
            "valueColumn": self.value_column,
            "cooldownMinutes": self.cooldown_minutes,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaUpdateAlertRequest:
    status: Literal["active", "paused"]

    def to_dict(self) -> dict[str, Any]:
        values = {
            "status": self.status,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaEvaluateAlertRequest:
    dry_run: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        values = {
            "dryRun": self.dry_run,
        }
        return {key: value for key, value in values.items() if value is not None}


@dataclass
class AkumaAlertRule:
    id: str
    source_id: str
    name: str
    target_type: Literal["verified_query", "metric_definition"]
    endpoint_id: str
    schedule: Literal["hourly", "daily", "weekly"]
    condition_type: Literal[
        "threshold_gt",
        "threshold_gte",
        "threshold_lt",
        "threshold_lte",
        "pct_change_gt",
        "pct_change_lt",
        "row_count_gt",
        "row_count_eq_zero",
    ]
    cooldown_minutes: int
    status: Literal["active", "paused", "paused_needs_reverify"]
    pause_reason: str | None
    next_run_at: str
    last_evaluated_at: str | None
    last_triggered_at: str | None
    last_value: float | None
    last_error: str | None
    created_at: str
    updated_at: str
    saved_query_id: str | None = None
    metric_definition_id: str | None = None
    threshold_value: float | None = None
    value_column: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaAlertRule:
        return cls(
            id=data["id"],
            source_id=data["sourceId"],
            name=data["name"],
            target_type=data["targetType"],
            endpoint_id=data["endpointId"],
            schedule=data["schedule"],
            condition_type=data["conditionType"],
            cooldown_minutes=data["cooldownMinutes"],
            status=data["status"],
            pause_reason=data["pauseReason"],
            next_run_at=data["nextRunAt"],
            last_evaluated_at=data["lastEvaluatedAt"],
            last_triggered_at=data["lastTriggeredAt"],
            last_value=data["lastValue"],
            last_error=data["lastError"],
            created_at=data["createdAt"],
            updated_at=data["updatedAt"],
            saved_query_id=data.get("savedQueryId"),
            metric_definition_id=data.get("metricDefinitionId"),
            threshold_value=data.get("thresholdValue"),
            value_column=data.get("valueColumn"),
        )


@dataclass
class AkumaAlertsResponse:
    source_id: str
    alerts: list[AkumaAlertRule]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaAlertsResponse:
        return cls(
            source_id=data["sourceId"],
            alerts=[AkumaAlertRule.from_dict(item) for item in data["alerts"]],
        )


@dataclass
class AkumaAlertEvent:
    id: str
    rule_id: str
    status: Literal[
        "evaluated", "triggered", "cooldown", "paused_needs_reverify", "failed", "dry_run"
    ]
    value: float | None
    matched: bool
    reason: str | None
    created_at: str
    delivery_status: Literal["pending", "delivering", "delivered", "failed", "dead_letter"] | None
    attempts: int
    last_response_code: int | None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaAlertEvent:
        return cls(
            id=data["id"],
            rule_id=data["ruleId"],
            status=data["status"],
            value=data["value"],
            matched=data["matched"],
            reason=data["reason"],
            created_at=data["createdAt"],
            delivery_status=data["deliveryStatus"],
            attempts=data["attempts"],
            last_response_code=data["lastResponseCode"],
        )


@dataclass
class AkumaAlertEventsResponse:
    events: list[AkumaAlertEvent]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AkumaAlertEventsResponse:
        return cls(
            events=[AkumaAlertEvent.from_dict(item) for item in data["events"]],
        )
