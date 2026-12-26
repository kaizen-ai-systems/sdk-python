from __future__ import annotations

from typing import Literal

SQLDialect = Literal[
    "postgres",
    "mysql",
    "snowflake",
    "bigquery",
]
QueryMode = Literal["sql-only", "sql-and-results", "explain"]
# How the rows of a verified query relate to the statement's full result:
#   none           every row was returned
#   exact          a row past the cap exists and was left out
#   possible       the cap was reached, and nothing shows whether more rows exist
#   limit_reached  the statement's own limit, below the cap, was reached
#   unknown        the reply has no row_bound, because it predates that field
AkumaTruncation = Literal["none", "exact", "possible", "limit_reached", "unknown"]
TimeWindow = Literal["1h", "24h", "7d", "30d"]
GroupByDimension = Literal["project", "model", "team", "provider", "endpoint"]
AlertType = Literal[
    "cost_threshold",
    "cost_anomaly",
    "usage_spike",
    "idle_resource",
    "budget_exceeded",
    "optimization_available",
    "pricing_change",
    "daily_summary",
]
CreatableAlertType = Literal[
    "cost_threshold",
    "cost_anomaly",
    "budget_exceeded",
    "optimization_available",
    "pricing_change",
    "daily_summary",
]
CorrelationType = Literal["positive", "negative"]
