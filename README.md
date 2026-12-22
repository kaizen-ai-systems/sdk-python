# kaizen-ai-sdk

Official Python SDK for [Kaizen AI Systems](https://www.kaizenaisystems.com).

## Installation

```bash
pip install kaizen-ai-sdk

# With pandas support (for to_dataframe)
pip install "kaizen-ai-sdk[pandas]"
```

`kaizen-ai-sdk` is published on PyPI and requires Python 3.9 or later. The
package installs as `kaizen-ai-sdk` and imports as `kaizen`. The source is open
under the MIT license in the public
[`kaizen-ai-systems/sdk-python`](https://github.com/kaizen-ai-systems/sdk-python)
repository.

To install from source instead:

```bash
git clone https://github.com/kaizen-ai-systems/sdk-python.git
pip install ./sdk-python
```

## Examples

[Setup and run instructions](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/README.md) cover API keys, expected output and optional writes.
For database examples, use an internet-reachable, read-only PostgreSQL or MySQL connection such as Neon, Supabase or RDS. Hosted Kaizen rejects `localhost` and `127.0.0.1`.

- [GPU deal finder](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/gpu_deal_finder.py) ranks training-ready offers.
- [Unanswered questions](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/unanswered_to_glossary.py) reviews groups and optionally saves a glossary label.
- [Embedded Kai](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/embedded_multitenant_fastapi.py) scopes a backend handler to one tenant.
- [SQL quickstart](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/quickstart.py) generates SQL without executing it.

## Quick Start

```python
import os

from kaizen import KaizenClient

kaizen = KaizenClient(api_key=os.environ["KAIZEN_API_KEY"])

# Akuma: Natural Language → SQL
response = kaizen.akuma.query(
    dialect="postgres",
    prompt="Top 10 customers by MRR last month",
    mode="sql-and-results",
    source_id=os.environ["KAIZEN_SOURCE_ID"],  # a connected data source
)
print(response.sql)

# Enzan: spend per model
spend = kaizen.enzan.costs_by_model(window="7d")
print(spend.rows)

# Sōzō: Synthetic Data
data = kaizen.sozo.generate(schema_name="saas_customers_v1", records=1000, seed=42)
df = data.to_dataframe()  # requires pandas
```

The package also exposes module-level `akuma`, `enzan` and `sozo` clients bound
to a default client that reads `KAIZEN_API_KEY` at import; reconfigure them
with the package-level `set_api_key(...)` and `set_base_url(...)` functions. The
examples below use an explicit `KaizenClient`.

## Akuma (NL→SQL)

Persisted source APIs (`set_schema`, `list_sources`, `create_source`, `sync_source`, `delete_source`) require a dashboard-created DB-backed API key. Demo keys remain schema-less.

```python
from kaizen import Guardrails, KaizenClient

kaizen = KaizenClient()  # reads KAIZEN_API_KEY
akuma = kaizen.akuma

# Generate SQL from natural language
response = akuma.query(
    dialect="postgres",  # postgres, mysql, snowflake, bigquery
    prompt="Show revenue by month for 2024",
    mode="sql-and-results",  # sql-only, sql-and-results, explain
    source_id="src_123",  # sql-and-results executes on a connected source
    guardrails=Guardrails(
        read_only=True,
        allow_tables=["orders", "customers"],
        deny_columns=["ssn", "password"],
        max_rows=1000
    )
)
print(response.sql)
print(response.rows)  # If mode is sql-and-results

# Explain a SQL query
explanation = akuma.explain("SELECT * FROM users WHERE active = true")
print(explanation.explanation)

# Set schema context (optional but recommended for accuracy)
from kaizen import AkumaColumn, AkumaTable

akuma.set_schema(
    name="Warehouse Manual Schema",
    dialect="postgres",
    version="2026-02-17",
    tables=[
        AkumaTable(
            name="orders",
            description="Customer orders",
            columns=[
                AkumaColumn(name="id", type="uuid"),
                AkumaColumn(name="customer_id", type="uuid"),
                AkumaColumn(name="total_amount", type="numeric"),
            ],
            primary_key=["id"],
        )
    ],
)

# Route a query through a persisted source
response = akuma.query(
    dialect="postgres",
    prompt="Show revenue by month for 2024",
    source_id="src_123",
)

# Manage persisted sources (Postgres/MySQL live sync)
created = akuma.create_source(
    name="Warehouse",
    dialect="postgres",
    connection_string="postgres://user:password@db.example.com:5432/app",
    target_schemas=["public"],
)
if not created.source_id:
    raise RuntimeError("create_source returned no source id")

for source in akuma.list_sources():
    print(source.id, source.name, source.status)
akuma.sync_source(created.source_id)

# Delete only the source you created, by its returned id. Deleting a source
# also removes its confirmed meanings, so never delete by list position.
akuma.delete_source(created.source_id)
```

`query` calls the legacy `POST /v1/akuma/query` endpoint. Use
`query_interactive` (`POST /v1/akuma/queries/interactive`) for clarifications,
provenance and Kai confirmed meanings, and branch on `status`:
`completed`, `needs_clarification` (answer with `consume_clarification`),
`rejected`, or `abstained`. Treat any other status as not completed.

### Tenant scoping and unanswered questions

Use a database-backed owner key on your backend with tenant scoping enabled.
This example assumes a PostgreSQL source with a text `org_id` column. Connected
and manual PostgreSQL sources support policies, and so do manual MySQL sources,
which also cover MariaDB. A connected MySQL source does not. Set the policy
once. Replacing or deleting it invalidates outstanding tokens. Mint a token for
the authenticated organization when starting its session.

```python
from kaizen import AkumaTenantPolicyInput, AkumaTenantTokenRequest

source_id = "your-source-uuid"
akuma.upsert_tenant_policy(source_id, AkumaTenantPolicyInput(
    mode="column_scope", tenant_column="org_id", tenant_value_type="text",
))

issued = akuma.mint_tenant_token(source_id, AkumaTenantTokenRequest(tenant_value="org_a"))
report = akuma.list_unanswered_questions(source_id, scope="scoped")
print(issued.expires_at, report.total_unanswered)
```

Use `get_tenant_policy` to read the policy and `delete_tenant_policy` to remove it.
Pass `issued.token` (a `kzt_v1.` token) as `KAIZEN_API_KEY` to the tenant's MCP
process. It exposes only `akuma.query_interactive`. Completed queries can
include a `tenantScope` receipt. Present no answer for `abstained`. The owner
report withholds sample prompts for groups containing tenant events.

### Run Kai behind your VPC

Register a manual source with `kai schema export`, using `--dialect postgres`,
`--dialect mysql` or `--dialect mariadb`, and apply the tenant policy above. Use
the authenticated session's tenant ID to mint a token and create a tenant-scoped
Akuma client (`kai`). Pass its original reply directly to the runner. Never
accept SQL or a receipt from the browser.

```python
reply = kai.query_interactive(dialect="postgres", prompt=prompt, mode="sql-only")
rows = kai.execute_verified(
    reply, conn, tenant_id=session_tenant_id,
    timeout_ms=5000, rls_setting="app.current_tenant",
)
```

Use an idle PostgreSQL DB-API connection. The runner commits or rolls back
its transaction and leaves the connection open. For asyncpg or async psycopg,
use `await kai.execute_verified_async(...)` or
`await client.async_akuma.execute_verified(...)` with the same arguments.

The runner requires completed SQL with a verified tenant receipt. It runs
locally in a read-only transaction with a five-second default statement
timeout. Omit the optional RLS setting unless your policies use it. The
tenant ID must match the session that obtained the reply. The receipt
contains no tenant value for the SDK to compare.

The runner refuses SQL with any semicolon except one at the end, even inside
a quoted string, and results with duplicate column names. If the receipt
reports `rls_armed`, the RLS setting is required. It also refuses a
psycopg or asyncpg connection with an open transaction.

**MySQL and MariaDB.** Send `dialect="mysql"` for both. Pass an idle DB-API
connection from PyMySQL, mysqlclient or MySQL Connector/Python. Open a
mysqlclient connection with `multi_statements=False`, because the runner refuses
its default. With aiomysql, use `execute_verified_async`. The reply's checker
(`sql_parser_mysql`) selects the runner, so there is no dialect option.
Requires MySQL 8.0+ or MariaDB 10.6+.

- Neither server has row-level security, so an RLS setting is refused. The
  isolation comes from Kaizen's proof of the SQL. Export the schema again after
  you change a tenant column or replace a table with a view.
- Text tenant values match byte for byte (`CAST('org_a' AS BINARY)`), so
  `ORG_A` is another tenant. Text holds 1–128 ASCII letters, digits or `_.:@+-`,
  UUIDs must be lowercase and integers positive.
- The connection must be idle. An open transaction is refused and left as it
  was. The runner restores the session's own query timeout afterwards. If it
  cannot, it closes the connection.
- The runner refuses the SQL modes `ORACLE`, `PIPES_AS_CONCAT` and
  `HIGH_NOT_PRECEDENCE`, which change what the checked SQL means.
- The statement timeout is `max_execution_time` or `max_statement_time`, and a
  stricter one already on the session wins. MariaDB can exceed it while
  planning a query, so set the driver's read timeout too.
- Use a login that can only read, and no temporary table that hides an exported
  one.

```python
import ssl
import pymysql

conn = pymysql.connect(
    host="db.internal", user="kai_readonly", password=password,
    ssl=ssl.create_default_context(),  # For a private CA, pass cafile="/path/to/ca.pem".
)
reply = kai.query_interactive(dialect="mysql", prompt=prompt, mode="sql-only")
rows = kai.execute_verified(reply, conn, tenant_id=session_tenant_id)
```

### Embedded Multi-Tenant Kai (End-to-End)

[`examples/embedded_multitenant_fastapi.py`](https://github.com/kaizen-ai-systems/sdk-python/blob/main/examples/embedded_multitenant_fastapi.py)
is a complete backend handler for a multi-tenant app. It takes the tenant from
your server-side session, mints a five-minute `kzt_v1.` token for that tenant
and queries with a client that holds only that token. It handles `completed`,
`abstained`, `needs_clarification` and `rejected`, and returns an answer only
for `completed` with a verified `tenant_scope` receipt. The handler needs no
web framework. The file ends with an optional FastAPI route.

### Kai v1: confirmed meanings (PostgreSQL and MySQL 8.0.17+)

Kai lets a source owner confirm what a coded column means using a lookup table
or an inline dictionary. The routes are off unless the Kaizen API has confirmed
meanings enabled (otherwise they return 404) and require a dashboard-created
DB-backed API key. Use a live PostgreSQL or MySQL 8.0.17+ source with full admission
and at most 100 tables. For MySQL, use InnoDB base tables and supply database
names in the schema fields in place of the example's `public`. A lookup can have up to 250 rows in the checked scope, including
rows with a null code or label. Without a scope, the whole table counts.

For an inline Check, set `kind` to `"inline_dictionary"` and supply `code_to_meaning`
with 1–100 string pairs. Omit the lookup and scope fields. Every non-null
source code must be covered. Review unused codes in the preview before confirming.

```python
import uuid

from kaizen import AkumaCheckConfirmedDecodeRequest, AkumaConfirmConfirmedDecodeRequest

source_id = "your-source-uuid"

# 1. Check the decode against live data (read-only; nothing is confirmed yet).
check = akuma.check_confirmed_decode(source_id, AkumaCheckConfirmedDecodeRequest(
    source_schema="public", source_table="orders", source_column="status_code",
    lookup_schema="public", lookup_table="order_statuses",
    code_column="code", label_column="label",
))
if check.verdict != "DataCompatible":
    print(check.verdict, check.reason, check.failed_check)  # nothing was staged
else:
    # The SDK validates these on every DataCompatible verdict.
    assert check.preview and check.verification_id
    assert check.expected_active_version is not None  # 0 when nothing was active

    # 2. Show the source owner the preview AND every warning. DataCompatible is
    #    not approval: warnings can report competing meanings for this column.
    print(check.preview.code_to_meaning)
    for warning in check.warnings or []:
        print(warning.code, warning.alternate_label_columns, warning.competing_scope_count)

    # 3. Confirm only on the owner's explicit sign-off after that review, within
    #    15 minutes of the Check.
    owner_approved = False  # set from the owner's decision, never from the verdict
    if owner_approved:
        # Generate ONE key for this approved confirmation, before the first
        # attempt. Every retry resends this same key with the identical
        # request; a new confirmation gets a fresh key.
        idempotency_key = str(uuid.uuid4())
        confirm_request = AkumaConfirmConfirmedDecodeRequest(
            verification_id=check.verification_id,
            expected_active_version=check.expected_active_version,
        )
        confirmed = akuma.confirm_confirmed_decode(
            source_id, confirm_request, idempotency_key=idempotency_key,
        )
        decode = confirmed.confirmed_decode
        print(decode.id, decode.version)

# 4. Interactive sql-and-results answers can now use confirmed meanings.
answer = akuma.query_interactive(
    dialect="postgres", prompt="Orders by status last month",
    mode="sql-and-results", source_id=source_id,
)
if answer.status == "completed" and answer.result:
    print(answer.result.rows, answer.confirmed_semantics)
elif answer.status == "abstained":
    print("No answer", answer.drifted_semantics)
elif answer.status == "needs_clarification" and answer.clarification:
    print(answer.clarification.question)
elif answer.status == "rejected":
    print("Question rejected.")
else:
    print("Unknown status. No answer shown.")

# List the source's active and drifted confirmed meanings.
listing = akuma.list_confirmed_decodes(source_id)
for active in listing.active:
    print(active.id, active.version, active.target.source_column)
for drift in listing.drifted:
    print(drift.id, drift.reason)
```

`DataCompatible` means the mapping fits the live data; it does not mean
the meaning is the right one. Its `warnings` can name other label columns that
also decode the column and count competing scopes (`rival_scan_passing`), or
report that the competing-meaning scan did not finish (`rival_scan_incomplete`,
`rival_scan_policy_skipped`). Show the owner the preview and every warning, and
call `confirm_confirmed_decode` only on their explicit approval.

Generate one `idempotency_key` per approved confirmation, before the first
attempt. Reuse the same key and an identical request body on every retry of
that confirmation (a same-key, same-body replay returns the original
confirmation with `replayed` set); generate a fresh key for each new
confirmation.

To revoke, target one decode the owner selected. Revocation ends that version
and scrubs its stored values; to use the meaning again, run Check and Confirm
again.

```python
from kaizen import AkumaRevokeConfirmedDecodeRequest

decode_id_to_revoke = "decode-id-the-owner-selected"

current = akuma.list_confirmed_decodes(source_id)
selected = next((d for d in current.active if d.id == decode_id_to_revoke), None)
if selected:
    akuma.revoke_confirmed_decode(
        source_id, selected.id,
        AkumaRevokeConfirmedDecodeRequest(expected_active_version=selected.version),
    )
```

Route errors are raised as `KaizenError`; read the server's code with
`error.data.get("code")` (for example `verification_expired` or
`version_conflict`), not from the error's own `code`. Some errors carry no
server code, so `get` returns `None` for them.

## Enzan (GPU Cost)

```python
from kaizen import EnzanCreateAlertRequest, EnzanResource, KaizenClient

enzan = KaizenClient().enzan

# Get cost summary
summary = enzan.summary(
    window="24h",  # 1h, 24h, 7d, 30d
    group_by=["project", "model"],
    filters={"projects": ["fraud-api"]}
)
print(f"Total: ${summary.total.cost_usd:.2f}")

by_model = enzan.costs_by_model(window="30d")
for model_row in by_model.rows:
    print(model_row.model, model_row.cost_usd, [c.category for c in (model_row.categories or [])])

model_pricing = enzan.list_model_pricing()
for price in model_pricing:
    print(price.provider, price.model, price.input_cost_per_1k_tokens_usd, price.output_cost_per_1k_tokens_usd)

# Get burn rate
burn = enzan.burn()
print(f"Burn rate: ${burn.burn_rate_usd_per_hour:.2f}/hr")

# Register GPU resource
enzan.register_resource(EnzanResource(
    id="gpu-001",
    provider="aws",
    gpu_type="a100_80gb",
    gpu_count=8,
    hourly_rate=32.77,
    labels={"project": "ml-training"}
))

# Create alert
enzan.create_alert(EnzanCreateAlertRequest(
    id="alert-001",
    name="High spend",
    type="cost_threshold",
    threshold=1000,
    window="24h"  # required for cost_threshold
))

# daily_summary is a fixed one-day UTC summary; omit window or pass "24h"
enzan.create_alert(EnzanCreateAlertRequest(
    name="Daily summary",
    type="daily_summary",
))
```

### Live GPU offer search

`search_pricing` calls `POST /v1/enzan/pricing/search` and returns active live
GPU offers ranked deterministically by the server. Rates and cluster sizes are
per buyable instance; a `gpu_type` ending in `-<count>x` is GPUs per instance.

```python
from kaizen import EnzanPricingSearchRequest

search = enzan.search_pricing(EnzanPricingSearchRequest(
    gpu_types=["h100"],         # a family matches every h100 shape
    min_cluster_size=2,          # buyable instances, not GPUs
    max_hourly_rate=40.0,        # USD per instance-hour
    ranking_mode="cheapest",     # cheapest | cheapest_under_anchor | best_training_fit | best_alternative
    limit=10,                    # 1-100; omitted means 20
))
print(search.freshness, search.source_mix)
for offer in search.results:
    print(offer.provider, offer.gpu_type, offer.hourly_rate_usd, offer.freshness, offer.reasons)
```

`cheapest_under_anchor` requires `anchor_rate_usd`, and `best_training_fit`
returns only training-ready offers.

## Sōzō (Synthetic Data)

```python
from kaizen import KaizenClient

sozo = KaizenClient().sozo

# Generate with predefined schema
data = sozo.generate(schema_name="saas_customers_v1", records=10000)

# Generate with custom schema
data = sozo.generate(
    records=5000,
    schema={
        "user_id": "uuid4",
        "email": "email",
        "name": "name",
        "company": "company",
        "plan": "choice:free,starter,pro,enterprise",
        "mrr": "float:0-500",
        "joined_at": "datetime:past-2y",
        "churned": "boolean:0.18"
    },
    correlations={"plan:mrr": "positive", "churned:mrr": "negative"},
    seed=42  # reproducible; seed=0 is also an explicit seed
)

# Access data
print(data.columns)
print(data.rows[:5])
print(data.stats)

# Export
csv_str = data.to_csv()
jsonl_str = data.to_jsonl()
df = data.to_dataframe()  # Requires pandas

# List schemas
schemas = sozo.list_schemas()
for s in schemas:
    print(f"{s.name}: {list(s.columns.keys())}")
```

### Built-in `schema_name` options

| Name | Description |
| --- | --- |
| `saas_customers_v1` | SaaS customer + subscription metrics (plan, seats, MRR, churn) |
| `ecommerce_orders_v1` | Ecommerce orders with channel, totals, status, and timestamps |
| `users_v1` | Generic SaaS user directory with contact + lifecycle fields |

Use `sozo.list_schemas()` to inspect the full column definitions programmatically.

### Seeds

Pass `seed` to make a generation reproducible: the same seed, schema, records
and correlations return the same columns and rows. An explicit `seed=0` is a
seed like any other. When `seed` is omitted (`None`), the server draws a fresh
`crypto/rand` seed on each request, so unseeded output is not reproducible.
Datetime values are relative to the request time, so a seeded datetime repeats
as the same offset into its window, not the same instant.

### Schema DSL

| Type | Example | Description |
|------|---------|-------------|
| `uuid4` | `"uuid4"` | UUID v4 |
| `email` | `"email"` | Random email |
| `name` | `"name"` | Person name |
| `company` | `"company"` | Company name |
| `choice` | `"choice:a,b,c"` or `"choice:a,b,c:0.5,0.3,0.2"` | Random choice, optionally weighted (one weight per value) |
| `float` | `"float:0-500"` | Float range |
| `int` | `"int:1-100"`, `"int:-10--1"` | Integer range (signed 64-bit bounds) |
| `boolean` | `"boolean:0.18"` | `true` with the given probability |
| `datetime` | `"datetime:past-2y"` | Within the past `N` days (`d`), 30-day months (`m`) or 365-day years (`y`) |
| `string` | `"string:10"` | Random string of length 0–4,096 |

The server enforces request limits (1–100,000 records, at most 256 columns and
64 correlations); invalid specs return HTTP 400. See `/docs` for the full list.

## Configuration

```python
from kaizen import KaizenClient

# Create custom client
client = KaizenClient(
    api_key="your-api-key",
    base_url="https://api.kaizenaisystems.com",
    timeout=30.0
)

# Or use environment variable
# export KAIZEN_API_KEY=your-api-key
client = KaizenClient()
```

## Error Handling

```python
from kaizen import (
    KaizenError,
    KaizenAuthError,
    KaizenRateLimitError,
    KaizenValidationError,
)

try:
    response = kaizen.akuma.query(dialect="postgres", prompt="Top 10 customers by MRR")
except KaizenAuthError:
    print("Invalid API key")
except KaizenRateLimitError as e:
    print(f"Rate limited. Retry after {e.retry_after}s")
except KaizenValidationError as e:
    print(f"Validation error: {e} (field: {e.field})")
except KaizenError as e:
    print(f"API error: {e} (status: {e.status}, code: {e.data.get('code')})")
```

## License

MIT © Kaizen AI Systems
