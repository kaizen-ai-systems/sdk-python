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
A tenant token answers a clarification in another way, described below under
"Clarifications".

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
process. It exposes `akuma.query_interactive` and `akuma.verify_tenant_sql`.
Completed queries can include a `tenantScope` receipt. Present no answer for
`abstained`. The owner report withholds sample prompts for groups containing
tenant events.

### Tables with another tenant column

Set `table_scopes` when some tables name the tenant differently from the policy's
`tenant_column`. Every table it names must also be in `allowed_tables`. The server must
have table scopes turned on, and the source needs schema evidence for each allowed
table: sync a connected PostgreSQL source again, or upload a schema with
`key_evidence=1` and `facts` on its tables and columns.

```python
from kaizen import AkumaTableScope

policy = AkumaTenantPolicyInput(
    mode="column_scope", tenant_column="org_id", tenant_value_type="text",
    allowed_tables=["public.orders", "public.ledger"],
    table_scopes={"public.ledger": AkumaTableScope(tenant_column="owner_id")},
)
akuma.validate_tenant_policy(source_id, policy)
akuma.upsert_tenant_policy(source_id, policy)
```

- `validate_tenant_policy` makes every check of `upsert_tenant_policy`
  and stores nothing, so tokens stay valid. Validation errors in a policy with
  `table_scopes` return HTTP 400 with `code: tenant_policy_invalid` and a `problems`
  list, which the error keeps in `data`. Other rejected requests, such as an
  invalid policy without `table_scopes`, unavailable table scopes or a policy that
  omits stored `table_scopes`, can return a different error or HTTP 409.
- `table_scopes=None` leaves the member out. When the stored policy has scopes, the
  API then returns HTTP 409 with `code: tenant_policy_table_scopes_required` and
  changes nothing. Send back what `get_tenant_policy` returned to keep them, or `{}`
  to remove them.
- `warnings` on a policy names the tables that the present schema no longer
  supports. Queries on them are refused, and the other tables keep working.
- `via` takes the tenant from a parent table:
  `AkumaTableScope(via=AkumaViaScope(column="order_id", parent="public.orders", parent_key="id"))`.
  A server that does not accept `via` refuses the policy with the problem
  `table_scope_via_unavailable`. One that accepts no table scopes refuses every
  table scope with the problem `table_scopes_unavailable`.
  While a policy has a `via`, a query whose totals the source's keys do not prove
  returns the status `abstained` with the code `AKUMA_CODE_JOIN_FANOUT_UNPROVEN`.

### Safe updates, earlier versions and drafts

Pass the revision that you read, and a change that somebody else made in the meantime is
not overwritten. The API then returns HTTP 409 with `code: tenant_policy_conflict`:

```python
current = akuma.get_tenant_policy(source_id)
policy = current.to_input()
policy.allowed_tables = [*current.allowed_tables, "public.invoices"]
akuma.upsert_tenant_policy(source_id, policy, expected_revision=current.policy_revision)
```

Pass `expected_revision=0` for a source that has no policy yet. A server without this check
returns HTTP 400. Do not send the policy again without the revision.

The next methods need a server with policy history turned on, and return HTTP 404 without it.

```python
live, earlier, *_ = akuma.list_tenant_policy_versions(source_id).versions
print(akuma.diff_tenant_policy_versions(source_id, "live", earlier.policy_revision).changes)

restored = akuma.restore_tenant_policy_version(
    source_id, earlier.policy_revision,
    expected_policy_revision=live.policy_revision,
    expected_contract_revision=0,  # the source has no reporting contract
)
print(restored.policy_revision, restored.warnings)
```

- `set_tenant_policy_draft` stores a proposed policy without changing the live one. Read its
  `problems`, and make it live with `activate_tenant_policy_draft`.
- A restore and an activation save a policy with a new revision, so mint new tenant tokens.
- `client.async_akuma` has the same methods.

### Try a tenant policy on your own checks

`replay_policy` runs a list of SQL statements against a policy and says which ones would
verify. No SQL runs on any database, and nothing is stored. The server must have policy
replay turned on, and the client needs the source owner's key.

```python
from kaizen import (
    AkumaPolicyReplayCandidate,
    AkumaPolicyReplayRequest,
    AkumaPolicyTestCaseInput,
)

report = akuma.replay_policy(source_id, AkumaPolicyReplayRequest(
    target=AkumaPolicyReplayCandidate(policy),
    baseline="live",
    cases=[
        AkumaPolicyTestCaseInput(
            id="own-orders", tenant_value="org_test",
            sql="SELECT o.id FROM public.orders o WHERE o.org_id = 'org_test' LIMIT 5",
            expect={"outcome": "verified"},
        ),
        AkumaPolicyTestCaseInput(
            id="no-tenant-filter", tenant_value="org_test",
            sql="SELECT o.id FROM public.orders o LIMIT 5",
            expect={"outcome": "not_verified"},
        ),
    ],
))
if report.summary.state != "passed":
    raise SystemExit(f"{report.summary.failed} of {report.summary.total} checks failed")
```

- A returned report does not mean that the checks passed. Only the state `passed` does.
- `target="live"`, the default, checks the stored policy. `baseline="live"` compares every
  check with the stored policy. A candidate keeps the source's reporting contract unless
  you set `reporting_contract` or `without_reporting_contract=True`.
- The SQL is sent to Kaizen as it is, so use a test tenant and test values.
- By default the report repeats none of your SQL, names or ids, and `ordinal` is the
  position of a check. `detail="full"` returns them too.
- `evaluate_policy_replay` takes the dialect, the tables and the policy in the request
  instead of a source. `get_policy_replay_engine` says which engine runs the checks.
- `target` can also be `AkumaPolicyReplayDraft`, `AkumaPolicyReplayRevision` or
  `AkumaPolicyReplayRestorePreview`, when the server has policy history turned on.
- `client.async_akuma` has the same methods.
- A report is not a receipt, and no runner accepts it. A check that passed does not
  authorize its SQL to run. That takes a proof from `verify_tenant_sql`, and the hosted API
  does not support SQL verification yet.

A server with saved checks turned on can keep up to 200 of them with a source.
`cases="saved"` then runs those that are enabled.

```python
from kaizen import AkumaPolicyReplayRequest, AkumaSavedPolicyTestCaseInput

akuma.save_policy_test_case(source_id, AkumaSavedPolicyTestCaseInput(
    case_key="no-tenant-filter", origin="manual", tenant_value="org_test",
    sql="SELECT o.id FROM public.orders o LIMIT 5",
    expect={"outcome": "not_verified"},
    test_data_attested=True,
))
report = akuma.replay_policy(source_id, AkumaPolicyReplayRequest("saved"))
```

- Kaizen stores the SQL, the title, the tenant and the expectation as readable text. With
  `test_data_attested=True` you say that all of it is test data. Nothing is sent without it.
- A `case_key` that is saved already is replaced. `list_policy_test_cases`,
  `get_policy_test_case`, `update_policy_test_case`, `delete_policy_test_case` and
  `delete_all_policy_test_cases` do the rest.
- Without an enabled check the state is `empty`, not `passed`.

### Ask for one tenant

`client.tenant(id).ask()` runs on your server. One call mints a token for the tenant, asks the
question, checks the proof in the reply and runs the SQL on your own database in a read-only
transaction. It needs SDK 0.30.0, and a manual source with a `column_scope` tenant policy.
`kai ticket` of the Kai CLI creates both from a schema dump.

```python
import os

from kaizen import KaizenClient
from psycopg_pool import ConnectionPool

pool = ConnectionPool(os.environ["DATABASE_REPLICA_URL"])
client = KaizenClient(
    source_id=os.environ["KAIZEN_SOURCE_ID"],
    dialect="postgres",
    db=pool.connection,
    timeout_ms=5000,
    rls_setting="app.current_tenant",  # optional, when using PostgreSQL RLS
)


# Read session_tenant_id from the signed-in session, never from the request.
def overdue_invoices(session_tenant_id):
    answer = client.tenant(session_tenant_id).ask(
        "Which of our open invoices are more than 30 days overdue?"
        " Show id, due date, and amount ordered by due date."
    )
    if answer.status == "completed":
        return {"status": answer.status, "rows": answer.rows}
    return {"status": answer.status}
```

With asyncio, pass `async_db` and use `async_tenant`. Its methods are the same, and you await them.
One client can have both, and they share the tokens.

```python
client = KaizenClient(source_id=source_id, dialect="postgres", async_db=asyncpg_pool.acquire)
answer = await client.async_tenant(session_tenant_id).ask("How many orders are open?")
```

| Status | What happened |
| --- | --- |
| `completed` | The SQL ran. The result has `rows`, `row_count`, `row_cap`, `truncation`, `truncated`, `sql` and `scope_summary`, as described in the next section. |
| `abstained` | Kaizen could not prove the SQL for this tenant. Nothing ran. `hint` is a sentence for a developer, not for your user. |
| `rejected` | The API refused the question as it was sent. Nothing ran. `http_status`, `code` and `message` say why. |
| `needs_clarification` | Kai asks which meaning you want. Nothing ran. `answer.answer(option_id)` sends the choice, as a second billed question. |

`needs_clarification` needs two things: your call passes `clarifications="stateless"` to `ask`, and
the API you call has tenant clarifications turned on. When they are not turned on, a call that
asks for them is `rejected`.

**The connection.** `db` is a function without arguments that returns a context manager. The
context manager gives one connection that nobody else uses, and takes it back. `async_db` is the same
with an async context manager. Pass the method of the pool and not the pool:

| Driver | Argument |
| --- | --- |
| `psycopg` 3 | `db=pool.connection`, or `async_db=pool.connection` of an `AsyncConnectionPool` |
| `asyncpg`, `aiomysql`, `asyncmy` | `async_db=pool.acquire` |
| `mysql-connector-python` in pure Python | `db=lambda: contextlib.closing(pool.get_connection())` |
| `PyMySQL`, `mysqlclient` | `db=lambda: contextlib.closing(pymysql.connect(**settings))` |

For a pool without such a method, such as the one of `psycopg2`, write the function yourself:

```python
from contextlib import contextmanager


@contextmanager
def connection():
    conn = pool.getconn()
    try:
        yield conn
    finally:
        pool.putconn(conn)
```

Do not pass `lambda: psycopg2.connect(...)`. Such a connection is a context manager too, but its end
leaves the connection open.

- **What is sent.** Kaizen gets the question and the tenant ID. Its model provider gets both,
  with the name of the tenant column and the names and column types of the tables that the
  policy covers. The rows and your database credentials stay with you.
- **Two timeouts.** `timeout_ms` limits the statement on your database, 5,000 ms by default.
  `timeout` limits each request to Kaizen from its start to the last byte of the reply, 30 seconds
  by default. Here it is a number or `None`, and not an `httpx.Timeout`.
- **Tokens** stay in the memory of the client. `token_ttl_seconds` is their lifetime, from 60 to
  3,600 and 300 by default. `token_cache_size` is how many are kept, from 1 to
  10,000 and 1,000 by default. A token that the API refuses is replaced once.
- **Everything else raises.** That is a failed request, a reply without a complete proof or a
  redirect, which is not followed (both `INVALID_RESPONSE`), and an error of your own database,
  which is passed on unchanged.
  `TOKEN_MINT_BUSY` means that 256 mint requests of this client are still open, and
  `TOKEN_LIFETIME` that a token was too close to its end to be sent.
- `set_api_key` and `set_base_url` drop every token. A call that began before them raises
  `CLIENT_RECONFIGURED`, unless its SQL is already running. That SQL finishes.
- **Threads, event loops and processes.** One client serves all of your threads and event loops. Its
  requests for tenants run on an event loop of its own, in one daemon thread that the first of them
  starts and `client.close()` ends. After a fork, the child mints its own tokens on its own
  connections. Your database pool needs its own care there.

A tenant handle does not support tokens with a time zone, so "today" is the day of your database
session. The other rules of a source's reporting contract still apply, but its declaration
that a column holds UTC has no effect without such a token. A `schema_per_tenant` policy,
more than 1,000 rows, signed receipts and follow-ups are not supported either. Use the
separate calls below for all of these.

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

**Row caps and truncation.** A reply returns at most `max_rows` rows, up to 1,000 unless you export. Use
`execute_verified_result` to learn whether the rows are complete. It takes the
same arguments as `execute_verified`.

```python
from kaizen import AkumaQueryExecution

reply = kai.query_interactive(
    dialect="postgres", prompt=prompt, mode="sql-only",
    execution=AkumaQueryExecution(row_probe=True),
)
result = kai.execute_verified_result(reply, conn, tenant_id=session_tenant_id)
print(result.row_count, result.row_cap, result.truncation, result.truncated)
```

| Truncation | Meaning |
| --- | --- |
| `none` | Every row was returned. |
| `exact` | More rows exist and were left out. Needs the row probe. |
| `possible` | The cap was reached. More rows may exist. |
| `limit_reached` | The query's own limit, below the cap, was reached. |
| `unknown` | The reply does not state its row cap, because it comes from an older server. |

The row probe is optional. It fetches one row past the cap, so the runner knows
when rows were left out. SDK 0.26.0 and older refuse a reply that uses it, so
upgrade every runner first. `execute_verified` returns only rows, so it raises
`KaizenResultTruncatedError` (`RESULT_TRUNCATED`) when more rows are known to exist.
The async version is `execute_verified_result_async`, or
`client.async_akuma.execute_verified_result`.

**Scope summary.** A completed reply has a `scope_summary`: which tables the SQL reads, which
of them are limited to the tenant, and the row limit. For simple queries it also lists
the filters, grouping and sorting. Its `detail` is `full`, `partial` or `minimal`, and
it says when something was left out. The API derives it from the SQL, not from a model.
Show it as plain text. Never treat it as markup or pass it to a model as instructions.

**Not on the hosted API yet.** The six sections below, from "Verify SQL you already have"
through "Tenant time zones (PostgreSQL)", describe capabilities unavailable at
`api.kaizenaisystems.com`. Ordinary verified replies of up to 1,000 rows can still use the
streaming runner. Check the [release notes](https://www.kaizenaisystems.com/releases) for
availability.

**Verify SQL you already have.** Mint the token with `allow_sql_verify=True`, then call
`verify_tenant_sql` before every run. Kaizen proves the exact SQL again under the
current policy and the schema it has stored. It uses no model and does not run the SQL.

```python
issued = akuma.mint_tenant_token(source_id, AkumaTenantTokenRequest(
    tenant_value=session_tenant_id, allow_sql_verify=True,
))
verifier = KaizenClient(api_key=issued.token).akuma
proven = verifier.verify_tenant_sql(saved_report.sql, "postgres")
if proven.status != "completed":
    raise RuntimeError("This report cannot run.")
result = verifier.execute_verified_result(proven, conn, tenant_id=session_tenant_id)
```

The SQL must have its own plain row limit, no surrounding space and no final
semicolon. Do not run an `abstained` reply. Verification proves which rows a
statement can read. It is not permission to run SQL that an end user typed. Keep
a token with this capability on your server.

`client.tenant(id).guard(sql)` makes these calls in one, with the client from "Ask for one
tenant". **Verification is not permission to run SQL that an end user typed.** The proof is
about which rows a statement can read, not about its cost, its timing or its errors. It is
also no defense when your application puts a statement together wrongly inside the tenant.

```python
# account_id comes from your own session code.
if type(account_id) is not int:
    raise TypeError("Expected a whole number.")
report = client.tenant(str(account_id)).guard(
    f"SELECT o.id, o.total_cents FROM public.orders AS o WHERE o.account_id = {account_id}"
    " ORDER BY o.id LIMIT 100"
)
```

- Pass one complete `SELECT` that your application wrote, with a `LIMIT` of at most 1,000 as
  its last clause. The result has the statuses of `ask` without `needs_clarification`.
- Write the tenant's value into the SQL as a literal. There are no bind parameters. PostgreSQL
  accepts `'v'`, a bare integer or `'v'::uuid`. MySQL and MariaDB accept a bare integer, or
  `CAST('v' AS BINARY)` for a text or UUID column.
- Use fixed text and values that your code controls, such as names from an allowlist, numbers
  and dates. Keep free text out. A `;` inside the statement is refused, also in a quoted
  string, and so is a backslash on MySQL and MariaDB.
- `guard` sends the SQL to Kaizen and to no model. It needs the verification route, which the
  hosted API does not have yet. A server with verification turned off gives
  `VERIFY_NOT_ENABLED`.

Each refusal below is a `KaizenRateLimitError` with the seconds to wait in `retry_after`:

| HTTP | `data["code"]` | Meaning |
| --- | --- | --- |
| 429 | `verify_daily_limit` | The daily verification allowance of the account is used up. It resets at 00:00 UTC |
| 429 | none | A limit per minute was reached |

**Export above 1,000 rows.** Mint the token with `export_max_rows`, set `max_rows` and
the row probe, and run the reply with `execute_verified_stream_async`. It gives the rows to your sink in batches.

```python
issued = akuma.mint_tenant_token(source_id, AkumaTenantTokenRequest(
    tenant_value=session_tenant_id, export_max_rows=50000,
))
exporter = KaizenClient(api_key=issued.token).akuma
reply = exporter.query_interactive(
    dialect="postgres", prompt=prompt, mode="sql-only", max_rows=50000,
    execution=AkumaQueryExecution(row_probe=True),
)

async def on_rows(rows):
    await write_rows(temp_file, rows)

async with pool.acquire() as conn:
    result = await exporter.execute_verified_stream_async(
        reply, conn, tenant_id=session_tenant_id, on_rows=on_rows,
    )
print(result.row_count, result.truncation)
```

- **When the runner fails, throw away the rows that your sink got.** Publish the file only after
  the runner has returned without an error.
- Export is off by default on the API. Upgrade every service that runs replies before you mint
  such a token, because older SDKs refuse the reply or read all of it into memory.
- To export the rest of a preview without a new question, send its SQL and receipt to
  `verify_tenant_sql` with `rebound=AkumaRebound(receipt)` and the new `max_rows`. That token also needs
  `allow_sql_verify`.
  A `LIMIT` that is part of the question, such as a "top 10", stays as it is (`row_bound_fixed`).
- PostgreSQL needs the async runner with a connection from asyncpg or psycopg 3. MySQL and MariaDB need
  aiomysql with `stream_cursor=aiomysql.cursors.SSCursor`, or `execute_verified_stream` with a PyMySQL connection
  opened with `read_timeout` and `stream_cursor=pymysql.cursors.SSCursor`. Other connections are refused,
  because a stalled network could block them forever. Pass the connection itself, not a wrapper.
- A batch has 1,000 rows, or `batch_rows` from 100 to 5,000. Memory follows the batch, so lower it for
  large rows. The whole run, with the time in your sink, may take 30 seconds, or `timeout_ms` up to
  five minutes.
- Without an `ORDER BY`, a capped export has arbitrary rows. The export is one read-only
  transaction, which stays open for as long as your sink takes.

**Receipts.** Send `receipts="signed"` with a query to get a signed `receipt`, valid for 24
hours. Kaizen does not store it, and only Kaizen can check it. The runner refuses a
reply that does not match its own receipt.

**Follow-ups.** To let a user refer to an earlier answer, keep its question and its
reply with a receipt, and send them back. The server must have follow-ups enabled.

```python
from kaizen import follow_up_from

question = "Show revenue last quarter"
first = kai.query_interactive("postgres", question, receipts="signed")
second = kai.query_interactive(
    "postgres", "Now by month", receipts="signed", follow_up=follow_up_from(first, question)
)
```

Kai checks the receipt, then writes and proves a complete new query. It never edits the
earlier one, and result rows are never sent. After a policy change the request fails with
HTTP 409 and `followup_receipt_stale`. Ask the whole question again. Each use of a receipt is
a new billed question.

**Clarifications.** A question can mean two or three things in your schema. Send
`clarifications="stateless"` in `sql-only` mode to let Kai ask instead of guessing. The
server must have clarifications enabled.

```python
from typing import Any

from kaizen import answer_clarification

request: dict[str, Any] = {
    "dialect": "postgres", "prompt": "Show revenue last quarter", "clarifications": "stateless",
}
reply = kai.query_interactive(**request)
if reply.status == "needs_clarification" and reply.clarification:
    # ask_user is your own UI.
    option_id = ask_user(reply.clarification.question, reply.clarification.options)
    reply = kai.query_interactive(**answer_clarification(request, reply, option_id))
```

Each option has a `ref` that names its table, column, value or measure, so you can show
your own name for it. Labels can contain names from your schema. Show them as plain text.
Kaizen keeps nothing between the two requests, so the answer repeats the whole original
request. A clarified answer is two billed questions, and a choice expires after 30 minutes.

**Tenant time zones (PostgreSQL).** A token minted with
`timezone="America/Chicago"` makes "today" mean that zone's day, while the
server has the feature on. The query must declare that you will run the SQL in
that zone, and so must `verify_tenant_sql`. Every runner then sets it for its
transaction, the streaming ones too.

```python
reply = kai.query_interactive(
    dialect="postgres", prompt=prompt, mode="sql-only",
    execution=AkumaQueryExecution(session_timezone=True),
)
rows = kai.execute_verified(
    reply, conn, tenant_id=session_tenant_id, expected_timezone="America/Chicago",
)
```

Such a reply needs a connection of `psycopg` 3, `psycopg2` or `asyncpg` 0.25 or
later. Any other class is refused, wrappers included. `TIMEZONE_MISMATCH` means
that the reply is not for `expected_timezone`, and `TIMEZONE_UNSUPPORTED` that
your database does not know the zone. In both cases the SQL was not sent.

**MySQL and MariaDB.** Send `dialect="mysql"` for both. Pass an idle DB-API
connection from PyMySQL, mysqlclient or MySQL Connector/Python. The runner refuses
the defaults of two of them: connect with `multi_statements=False` in mysqlclient,
and with `use_pure=True` in Connector/Python, whose C extension cannot stop waiting
for a server that does not answer. With aiomysql, use `execute_verified_async`. The reply's checker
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

From 0.30.0 on, a redirect is an error too: a `KaizenError` with the status, and nothing of the
reply. The SDK follows none, so `base_url` must be the final address.

## License

MIT © Kaizen AI Systems
