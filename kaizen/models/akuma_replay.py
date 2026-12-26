from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from .akuma import (
    AkumaReportingContract,
    AkumaSourceTenantPolicy,
    AkumaTable,
    AkumaTenantPolicyInput,
)


class _TenantScope(TypedDict, total=False):
    mode: str
    scopedTables: int
    sharedReferenceTables: int
    rlsArmed: bool
    checker: str


class _ReportingRules(TypedDict, total=False):
    requiredFilters: int
    enumColumns: int
    unitColumns: int
    measures: list[str]


class _Reporting(TypedDict, total=False):
    checker: str
    timezone: str
    contractHash: str
    rules: _ReportingRules


class _Enum(TypedDict, total=False):
    type: str
    values: dict[str, str]


class _Unit(TypedDict, total=False):
    unit: str
    scale: int
    currencyColumn: str
    currency: str
    currencyOutput: str


class _Column(TypedDict, total=False):
    index: int
    name: str
    table: str
    column: str
    aggregate: str
    measure: str
    enum: _Enum
    unit: _Unit


class _RowBound(TypedDict, total=False):
    cap: int
    sqlLimit: int
    source: str
    probe: bool
    probeRequested: bool
    offset: int


class _SummaryTenant(TypedDict, total=False):
    state: Literal["all_scoped", "mixed", "shared_only"]
    rls: bool


class _SummaryReadOptional(TypedDict, total=False):
    instances: int


class _SummaryRead(_SummaryReadOptional):
    table: str
    role: Literal["tenant_column", "parent_key", "tenant_schema", "shared_reference"]


class _SummaryLiteral(TypedDict, total=False):
    type: str
    literal: str
    suppressed: bool
    code: str
    label: str


class _SummaryPeriod(TypedDict, total=False):
    name: str
    count: int
    unit: str
    andLater: bool


class _SummaryFilter(TypedDict, total=False):
    kind: Literal["required", "enum", "comparison", "period"]
    appliesTo: str
    table: str
    tenantSchema: bool
    column: str
    operator: str
    values: list[_SummaryLiteral]
    period: _SummaryPeriod
    test: str
    expression: str
    polarity: Literal["include", "exclude"]
    excludesEmpty: bool


class _SummaryGroup(TypedDict, total=False):
    table: str
    tenantSchema: bool
    column: str
    bucket: str
    calculated: bool


class _SummaryUnit(TypedDict, total=False):
    position: int
    unit: str
    aggregate: str
    currencyPosition: int
    currency: str


class _SummaryLimit(TypedDict, total=False):
    rows: int
    sqlLimit: int
    source: str
    probe: bool
    offset: int


class _ScopeSummary(TypedDict, total=False):
    detail: Literal["full", "partial", "minimal"]
    complete: bool
    timezone: str
    tenant: _SummaryTenant
    reads: list[_SummaryRead]
    filters: list[_SummaryFilter]
    grouping: list[_SummaryGroup]
    units: list[_SummaryUnit]
    limit: _SummaryLimit


class _ExpectationOptional(TypedDict, total=False):
    code: Literal[
        "tenant_scope_unproven",
        "reporting_contract_unproven",
        "join_fanout_unproven",
        "row_bound_unproven",
    ]
    reason: str
    tenantScope: _TenantScope
    reporting: _Reporting
    columnMetadata: list[_Column]
    rowBound: _RowBound
    scopeSummary: _ScopeSummary


class AkumaPolicyTestExpectation(_ExpectationOptional):
    """What a check must get, as the JSON document itself.

    Only the members that are set are compared, each with the member of the same
    name in a verification's reply. A list must match the whole list, but
    `scopeSummary.filters` can name some of the filters, and `columnMetadata` some of
    the columns. `outcome` "not_verified" is either "abstained" or "rejected": use it
    for SQL that must be withheld. `code` is required with "abstained" and allowed
    with nothing else, and `reason` is optional below it. The other members go with
    "verified" only.
    """

    outcome: Literal["verified", "abstained", "rejected", "not_verified"]


def _present(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value is not None}


@dataclass
class AkumaPolicyTestCaseInput:
    """One check: a statement, the test tenant it is for, and what it must get.

    Use a test tenant and test values, because the SQL is sent as it is. Set exactly
    one of `tenant_value` and `tenant_schema`. `id` is your name for the check, unique
    in a request: a lower-case letter or a digit, then up to 62 of those, "_" and "-".
    `max_rows` defaults to 1,000. `export_max_rows` is the row ceiling of the tenant
    token, from 1,001 to 100,000, and `timezone` its time zone (PostgreSQL only).
    """

    id: str
    sql: str
    expect: AkumaPolicyTestExpectation
    tenant_value: str | None = None
    tenant_schema: str | None = None
    title: str | None = None
    max_rows: int | None = None
    row_probe: bool | None = None
    export_max_rows: int | None = None
    timezone: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _present(
            {
                "id": self.id,
                "title": self.title,
                "sql": self.sql,
                "tenant": _present(
                    {"tenantValue": self.tenant_value, "tenantSchema": self.tenant_schema}
                ),
                "maxRows": self.max_rows,
                "rowProbe": self.row_probe,
                "exportMaxRows": self.export_max_rows,
                "timezone": self.timezone,
                "expect": self.expect,
            }
        )


@dataclass
class AkumaSavedPolicyTestCaseInput:
    """A check to keep with a source.

    Kaizen stores all of it as readable text: use a test tenant and test values.
    `test_data_attested` must be True. It says that the SQL, the title, the tenant and
    the expectation are test data, and no customer's. `case_key` is your name for the
    check, unique for the source and written like the `id` of an
    AkumaPolicyTestCaseInput. An update can leave it out and cannot change it.
    `enabled` defaults to True, and a replay of the saved checks leaves out one that
    is not.
    """

    origin: Literal["simulator", "manual", "import"]
    sql: str
    expect: AkumaPolicyTestExpectation
    test_data_attested: bool
    case_key: str | None = None
    tenant_value: str | None = None
    tenant_schema: str | None = None
    title: str | None = None
    max_rows: int | None = None
    row_probe: bool | None = None
    export_max_rows: int | None = None
    timezone: str | None = None
    enabled: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return _present(
            {
                "caseKey": self.case_key,
                "title": self.title,
                "origin": self.origin,
                "sql": self.sql,
                "tenant": _present(
                    {"tenantValue": self.tenant_value, "tenantSchema": self.tenant_schema}
                ),
                "testDataAttested": self.test_data_attested,
                "maxRows": self.max_rows,
                "rowProbe": self.row_probe,
                "exportMaxRows": self.export_max_rows,
                "timezone": self.timezone,
                "expect": self.expect,
                "enabled": self.enabled,
            }
        )


@dataclass
class AkumaSavedPolicyTestCase:
    """A check as the server stored it.

    `captured_policy_revision` and `captured_engine` are what was live when a check of
    origin "simulator" was saved, and None for any other.
    """

    id: str
    case_key: str
    title: str
    origin: str
    sql: str
    test_data_attested: bool
    row_probe: bool
    expect: AkumaPolicyTestExpectation
    enabled: bool
    captured_policy_revision: int | None
    captured_engine: str | None
    created_at: str
    updated_at: str
    tenant_value: str | None = None
    tenant_schema: str | None = None
    max_rows: int | None = None
    export_max_rows: int | None = None
    timezone: str | None = None


@dataclass
class AkumaPolicyReplayCandidate:
    """A policy to try. Nothing is stored.

    `reporting_contract` is the contract to try. With None the run keeps the stored
    one, unless `without_reporting_contract` is True.
    """

    policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy
    reporting_contract: AkumaReportingContract | None = None
    without_reporting_contract: bool = False


@dataclass
class AkumaPolicyReplayDraft:
    """What activating the draft would save.

    With `draft_version` a draft that has changed since you read it is HTTP status 409.
    """

    draft_id: str
    draft_version: int | None = None


@dataclass
class AkumaPolicyReplayRevision:
    """An earlier version exactly as it was saved, with the contract of that time."""

    policy_revision: int


@dataclass
class AkumaPolicyReplayRestorePreview:
    """What restoring an earlier version would save now.

    `clear_table_scopes` says, for a version without table scopes, whether the restore
    would drop the live ones.
    """

    policy_revision: int
    clear_table_scopes: bool | None = None


@dataclass
class AkumaPolicyReplayRequest:
    """Up to 200 checks of one source, or "saved" for the enabled ones that it keeps.

    `target` "live" is the stored policy as it is served now. `baseline` "live" also
    runs every check against the stored policy. A "redacted" report repeats no SQL,
    tenant, title, id, table or column, so it can go into a build log. A "full" one
    also returns what you sent, and the `id` of a saved check is its `case_key`.
    """

    cases: list[AkumaPolicyTestCaseInput] | Literal["saved"]
    target: (
        Literal["live"]
        | AkumaPolicyReplayCandidate
        | AkumaPolicyReplayDraft
        | AkumaPolicyReplayRevision
        | AkumaPolicyReplayRestorePreview
    ) = "live"
    baseline: Literal["live"] | None = None
    detail: Literal["redacted", "full"] = "redacted"


@dataclass
class AkumaPolicyReplayPin:
    """The digests that you expect, as an earlier report gave them.

    With a digest that differs no check runs.
    """

    schema_digest: str | None = None
    policy_digest: str | None = None
    contract_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _present(
            {
                "schemaDigest": self.schema_digest,
                "policyDigest": self.policy_digest,
                "contractHash": self.contract_hash,
            }
        )


@dataclass
class AkumaPolicyReplayBundle:
    """Everything that a run needs, without a source.

    `tables` and `key_evidence` are those of `set_schema`. The descriptions and
    examples of the tables are not sent. `detail` is as in AkumaPolicyReplayRequest.
    """

    dialect: Literal["postgres", "mysql", "mariadb"]
    tables: list[AkumaTable]
    policy: AkumaTenantPolicyInput | AkumaSourceTenantPolicy
    cases: list[AkumaPolicyTestCaseInput]
    reporting_contract: AkumaReportingContract | None = None
    key_evidence: int | None = None
    pin: AkumaPolicyReplayPin | None = None
    detail: Literal["redacted", "full"] = "redacted"


@dataclass
class AkumaPolicyReplayEngine:
    """The engine of the server. Run your checks again when `conformance_digest` changes.

    `origin` is set in a report only.
    """

    version: str
    conformance_digest: str
    origin: str | None = None


@dataclass
class AkumaPolicyReplayNote:
    """A problem or a warning of a policy, a contract or a schema.

    A redacted report has the `count` of each `code`. A full one has every note with
    its `path` and `detail`.
    """

    code: str
    count: int | None = None
    path: str | None = None
    detail: str | None = None


@dataclass
class AkumaPolicyReplayTarget:
    """A policy with everything its checks were judged against.

    `state` is "available" when the policy is in force. A "revision" whose reporting
    contract has changed since is "companion_unavailable", and no check of it has a
    verdict.
    """

    kind: str
    state: str
    dialect: str
    contract_source: str
    policy_revision: int | None
    policy_digest: str | None
    contract_hash: str | None
    schema_digest: str | None
    config_digest: str | None
    problems: list[AkumaPolicyReplayNote]
    warnings: list[AkumaPolicyReplayNote]


@dataclass
class AkumaPolicyReplayInputChanges:
    """Which inputs of the target differ from those of the baseline."""

    policy: bool
    contract: bool
    schema: bool


@dataclass
class AkumaPolicyReplaySummary:
    """The counts of a run.

    `state` is "passed", "failed", "regressed", "incomplete", "empty", "unavailable" or
    "invalid". Only "passed" says that every check is as you expect: treat every other
    value as no. `classes` counts the checks of each classification.
    """

    state: str
    total: int
    passed: int
    failed: int
    unevaluated: int
    classes: dict[str, int]


@dataclass
class AkumaPolicyReplayOutcome:
    """What a statement must get or got.

    `outcome` "unevaluated" is no verdict, and `reason` says why.
    """

    outcome: str
    code: str | None = None
    reason: str | None = None
    block_reason: str | None = None


@dataclass
class AkumaPolicyReplayMismatch:
    """A member that differs. `path` is a JSON pointer into the expectation.

    Only a full report has the values.
    """

    path: str
    expected: Any = None
    actual: Any = None


@dataclass
class AkumaPolicyReplayCase:
    """The result of one check.

    `ordinal` is its position in the request, from 1. `verdict` is "pass", "fail" or
    "unevaluated". `classification` "exposed", for example, is SQL that must be
    withheld and would verify. The members from `id` on are set in a full report only.
    """

    ordinal: int
    verdict: str
    classification: str
    expected: AkumaPolicyReplayOutcome
    actual: AkumaPolicyReplayOutcome
    mismatches: list[AkumaPolicyReplayMismatch]
    baseline_actual: AkumaPolicyReplayOutcome | None = None
    baseline_unavailable: bool = False
    baseline_also_verified: bool = False
    id: str | None = None
    title: str | None = None
    sql: str | None = None
    sql_sha256: str | None = None
    tenant_value: str | None = None
    tenant_schema: str | None = None
    asserted: dict[str, Any] | None = None


@dataclass
class AkumaPolicyReplayReport:
    """The result of a run. It is no receipt, and no runner of this SDK takes it.

    `cases` has one entry for each check, in the order of the request. `limitations` is
    what the result does not say: show these sentences with it. `raw_response` is the
    report as JSON, with any member that this SDK does not know.
    """

    schema: str
    generated_at: str
    detail: str
    engine: AkumaPolicyReplayEngine
    target: AkumaPolicyReplayTarget
    summary: AkumaPolicyReplaySummary
    cases: list[AkumaPolicyReplayCase]
    report_truncated: bool
    limitations: list[str]
    raw_response: dict[str, Any]
    baseline: AkumaPolicyReplayTarget | None = None
    input_changes: AkumaPolicyReplayInputChanges | None = None
