import os
from typing import cast

from kaizen import KaizenClient, KaizenError, SQLDialect

# Set KAIZEN_DIALECT to mysql, snowflake or bigquery for another database.
dialect = cast(SQLDialect, os.getenv("KAIZEN_DIALECT", "postgres"))

try:
    with KaizenClient() as client:
        if base_url := os.getenv("KAIZEN_API_BASE_URL"):
            client.set_base_url(base_url)
        response = client.akuma.query(
            dialect=dialect,
            prompt="Top 10 customers by MRR last month",
            mode="sql-only",
            source_id=os.getenv("KAIZEN_SOURCE_ID"),
        )
except KaizenError as error:
    # Network failures and timeouts have no HTTP status.
    status = "" if error.status is None else f" ({error.status})"
    raise SystemExit(f"Query failed{status}: {error}") from None

if response.error:
    raise SystemExit(response.error)

print(response.sql)
