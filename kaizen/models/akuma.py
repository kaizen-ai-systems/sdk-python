from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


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
class AkumaQueryResponse:
    """Response from Akuma query."""

    sql: str
    rows: list[dict[str, Any]] | None = None
    explanation: str | None = None
    tables: list[str] | None = None
    warnings: list[str] | None = None
    error: str | None = None


@dataclass
class AkumaClarificationOption:
    """One disambiguation choice presented in a needs_clarification response."""

    id: str
    label: str
    description: str | None = None


@dataclass
class AkumaClarification:
    """Structured payload returned alongside a needs_clarification status.

    `clarification_token` is opaque; clients echo it back verbatim on consume.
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
class AkumaTenantPolicyInput:
    """Use column_scope or schema_per_tenant on a connected PostgreSQL source."""

    mode: str
    tenant_column: str | None = None
    tenant_value_type: str | None = None
    rls_session_setting: str | None = None
    allowed_tables: list[str] | None = None
    shared_reference_tables: list[str] | None = None
    tenant_schema_prefix: str | None = None
    shared_reference_schemas: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "mode": self.mode,
            "tenantColumn": self.tenant_column,
            "tenantValueType": self.tenant_value_type,
            "rlsSessionSetting": self.rls_session_setting,
            "allowedTables": self.allowed_tables,
            "sharedReferenceTables": self.shared_reference_tables,
            "tenantSchemaPrefix": self.tenant_schema_prefix,
            "sharedReferenceSchemas": self.shared_reference_schemas,
        }
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaSourceTenantPolicy:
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
        )


@dataclass
class AkumaTenantTokenRequest:
    """Bind exactly one tenant value or schema."""

    tenant_value: str | None = None
    tenant_schema: str | None = None
    ttl_seconds: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "tenantValue": self.tenant_value,
            "tenantSchema": self.tenant_schema,
            "ttlSeconds": self.ttl_seconds,
        }
        return {k: v for k, v in payload.items() if v is not None}


@dataclass
class AkumaTenantTokenResponse:
    token: str
    expires_at: str
    policy_revision: int
    mode: str
    source_id: str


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
class AkumaTenantScopeReceipt:
    """Value-free proof of tenant isolation on a completed query."""

    mode: str
    verified: bool
    scoped_tables: int
    shared_reference_tables: int
    rls_armed: bool
    checker: str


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
    them.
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


@dataclass
class AkumaExplainResponse:
    """Response from Akuma explain."""

    sql: str
    explanation: str


@dataclass
class AkumaColumn:
    """Schema column description for Akuma context."""

    name: str
    type: str
    nullable: bool = False
    description: str = ""
    examples: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "description": self.description,
        }
        if self.examples:
            payload["examples"] = self.examples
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
class AkumaTable:
    """Schema table description for Akuma context."""

    name: str
    columns: list[AkumaColumn]
    description: str = ""
    primary_key: list[str] | None = None
    foreign_keys: list[AkumaForeignKey] | None = None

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
    """Mutation response for Akuma source operations."""

    status: str
    source_id: str | None = None
    tables: int | None = None
    source: AkumaSource | None = None
    already_existed: bool | None = None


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
