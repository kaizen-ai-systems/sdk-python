from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Guardrails:
    """Security guardrails for Akuma queries."""

    read_only: bool = True
    # Canonical physical names in all modes; empty disables this check.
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


@dataclass
class AkumaSourceMutationResponse:
    """Mutation response for Akuma source operations."""

    status: str
    source_id: str | None = None
    tables: int | None = None
    source: AkumaSource | None = None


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
    lookup_schema: str
    lookup_table: str
    code_column: str
    label_column: str
    scope_column: str | None = None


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


@dataclass
class AkumaCheckConfirmedDecodeRequest:
    """Names a source column and the lookup table that decodes it."""

    source_schema: str
    source_table: str
    source_column: str
    lookup_schema: str
    lookup_table: str
    code_column: str
    label_column: str
    scope_column: str | None = None
    category_or_scope: str | None = None
    guardrails: Guardrails | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sourceSchema": self.source_schema,
            "sourceTable": self.source_table,
            "sourceColumn": self.source_column,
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
        return payload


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
