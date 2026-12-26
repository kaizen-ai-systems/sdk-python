import ast
import asyncio
import inspect
import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from kaizen import (
    AkumaQueryExecution,
    AkumaReportingReceipt,
    AkumaReportingRules,
    AkumaRowBound,
    KaizenResultTruncatedError,
)
from kaizen.errors import KaizenError
from kaizen.models import (
    AkumaInteractiveQueryResponse,
    AkumaQueryResponse,
    AkumaTenantScopeReceipt,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

# The fixture is shared byte for byte with the server and the other SDKs.
CONTRACT = json.loads((Path(__file__).parent / "row_bound_contract.json").read_text("utf-8"))
CHECKERS = {c["checker"]: c for c in CONTRACT["checkers"]}
SQL = "SELECT id FROM s.t LIMIT 4"
PROBE = {"cap": 3, "sqlLimit": 4, "source": "injected", "probe": True, "probeRequested": True}
PLAIN = {"cap": 3, "sqlLimit": 3, "source": "injected", "probe": False, "probeRequested": False}
# asyncpg-wrapper is a caller's own object that has fetch() and no cursor() or prepare().
KINDS = (
    "dbapi", "dbapi-autocommit", "async", "async-autocommit", "asyncpg", "asyncpg-wrapper",
)


def named(cases):
    return pytest.mark.parametrize("case", cases, ids=[c["name"] for c in cases])


ZONE = "Europe/Paris"
# The runners of a synchronous MySQL connection limit its cleanup through its socket.
WIRE = socket.socketpair()


def zoned(checker):
    return isinstance(checker, str) and CHECKERS.get(checker, {}).get("sessionTz", False)


def bound_for(checker):
    return PROBE if CHECKERS[checker]["rowProbe"] else PLAIN


def body(checker, row_bound, sql=SQL, **scope):
    """A reply. A null rowBound in the fixture is a reply without the member."""
    receipt = {"mode": "column_ast", "verified": True, "rlsArmed": False, "scopedTables": 1,
               "sharedReferenceTables": 0, "checker": checker, **scope}
    reply = {"status": "completed", "result": {"sql": sql}, "tenantScope": receipt}
    if zoned(checker):
        reply["reporting"] = {
            "verified": True, "checker": "reporting_ast_pg", "timezone": ZONE,
            "rules": {"requiredFilters": 0, "enumColumns": 0, "unitColumns": 0, "measures": []},
        }
    return reply if row_bound is None else {**reply, "rowBound": row_bound}


def parse(payload):
    http = SimpleNamespace(post=lambda path, data: payload)
    return AkumaClient(http).query_interactive("postgres", "Rows?")


def forged(checker, row_bound, sql=SQL):
    """A reply built without the parser, as a caller can."""
    if isinstance(row_bound, dict):
        row_bound = AkumaRowBound(
            cap=row_bound["cap"], sql_limit=row_bound["sqlLimit"], source=row_bound["source"],
            probe=row_bound["probe"], probe_requested=row_bound.get("probeRequested"),
            offset=row_bound.get("offset"), rebound=row_bound.get("rebound", False),
        )
    return AkumaInteractiveQueryResponse(
        "completed", result=AkumaQueryResponse(sql), row_bound=row_bound,
        tenant_scope=AkumaTenantScopeReceipt("column_ast", True, 1, 0, False, checker),
        reporting=AkumaReportingReceipt(
            True, "reporting_ast_pg", None, None, AkumaReportingRules(0, 0, 0, []), ZONE
        ) if zoned(checker) else None,
    )


class Driver:
    """A driver that returns `available` rows, whatever the SQL says."""

    def __init__(self, checker, available, kind, sql=SQL):
        self.sql, self.available, self.texts, self.read = sql, available, [], 0
        self.during = lambda: None  # what the caller does while a statement runs
        self.mysql = CHECKERS.get(checker, {}).get("dialect") == "mysql"
        self.asynchronous = kind.startswith("async")
        run = self._async if self.asynchronous else (lambda fn: fn)
        self.cursor_object = SimpleNamespace(
            description=None, execute=run(self._execute), fetchall=run(self._fetchall),
            fetchmany=run(self._fetchmany), close=run(lambda: None),
        )
        # A reply with a time zone runs only on the connections of drivers it knows.
        module = {"dbapi": "psycopg2.extensions", "async": "psycopg", "asyncpg": "asyncpg"}.get(
            kind.removesuffix("-autocommit") if zoned(checker) else "", "types"
        )
        connection = type("Connection", (SimpleNamespace,), {"__module__": module})
        self.conn = connection(
            autocommit=kind.endswith("autocommit"), cursor=lambda: self.cursor_object,
            commit=run(lambda: self.texts.append("commit")),
            rollback=run(lambda: self.texts.append("rollback")),
            close=lambda: self.texts.append("close"),
            _sock=WIRE[0] if self.mysql else None,
        )
        self.counts = kind != "asyncpg-wrapper" or self.mysql  # stops at the count asked for
        if kind.startswith("asyncpg") and not self.mysql:
            self.conn = connection(
                transaction=lambda readonly: self._Transaction(self, readonly),
                execute=run(self._execute), fetch=run(self._fetch), fetchval=run(self._fetchval),
            )
            if kind == "asyncpg":
                # These two can run a statement from asyncpg's cache.
                self.conn.fetch = self.conn.cursor = self._cached
                self.conn.prepare = self._prepare

    class _Transaction:
        def __init__(self, driver, readonly):
            self.driver, self.readonly = driver, readonly

        async def __aenter__(self):
            self.driver.texts.append("begin read only" if self.readonly else "begin")

        async def __aexit__(self, kind, exc, tb):
            self.driver.texts.append("rollback" if exc else "commit")

    @staticmethod
    def _async(fn):
        async def call(*args, **options):
            await asyncio.sleep(0)
            return fn(*args, **options)
        return call

    def _execute(self, text, *args, prepare=False):
        assert prepare is False
        self.texts.append(text)
        self.during()
        self.rows = []
        if text == self.sql:
            self.rows = [(i,) for i in range(self.available)]
        elif text == "SELECT VERSION()":
            self.rows = [("8.0.46",)]
        elif text.startswith("SELECT @@"):
            self.rows = [("", "utf8mb4", "utf8mb4", 0)]
        elif "'TimeZone'" in text:
            self.rows = [args[0] if isinstance(args[0], tuple) else args]
            self.cursor_object.description = [("set_config",)]
            return
        names = "id" if text == self.sql else "abcd"
        self.cursor_object.description = (
            [(name,) for name in ([names] if text == self.sql else names)]
            if text.startswith("SELECT") else None
        )

    def _fetchmany(self, size):
        self.during()
        taken, self.rows = self.rows[:size], self.rows[size:]
        self.read += len(taken) if self.texts[-1] == self.sql else 0
        return taken

    def _fetchall(self):
        return self._fetchmany(len(self.rows))

    def _fetchval(self, text, *args):
        self._execute(text, *args)
        return self.rows[0][0]

    def _fetch(self, text):
        self._execute(text)
        return [{"id": row[0]} for row in self._fetchall()]

    @staticmethod
    def _cached(text):
        raise AssertionError("the statement cache could answer")

    async def _prepare(self, text, *, name):
        """cursor(): awaiting it runs the SQL, and fetch(n) reads n rows."""
        assert name == ""
        fetch = self._async(lambda size: [{"id": row[0]} for row in self._fetchmany(size)])

        async def opened():
            await self._async(self._execute)(text)
            return SimpleNamespace(fetch=fetch)
        return SimpleNamespace(cursor=opened, fetch=lambda: self._async(self._fetch)(text))

    def run(self, method, reply, **options):
        options = {"tenant_id": "a", **options}
        client = AkumaClient(None)
        if not self.asynchronous:
            return getattr(client, method)(reply, self.conn, **options)
        return asyncio.run(getattr(client, method + "_async")(reply, self.conn, **options))


def refuses_driver(checker, kind):
    """A reply with a time zone never runs on a connection whose class hides the driver."""
    if not zoned(checker) or kind != "asyncpg-wrapper":
        return False
    driver = Driver(checker, 1, kind)
    reply = parse(body(checker, bound_for(checker)))
    refused("INVALID_REQUEST", driver.run, "execute_verified_result", reply)
    assert driver.texts == []
    return True


def refused(code, fn, *args, **kwargs):
    with pytest.raises(KaizenError) as error:
        fn(*args, **kwargs)
    assert error.value.code == code
    return error.value


def test_checker_contract():
    accepted = 0
    for checker, facts in CHECKERS.items():
        for mode in ("column_ast", "schema_per_tenant", "column_ast_and_rls"):
            for armed in (False, True):
                payload = body(checker, bound_for(checker), mode=mode, rlsArmed=armed)
                if armed == (mode == "column_ast_and_rls") and (not armed or facts["dbTxn"]):
                    accepted += 1
                    assert parse(payload).tenant_scope.checker == checker
                else:
                    refused("INVALID_RESPONSE", parse, payload)
    assert accepted == 24
    for checker in [*CONTRACT["invalidCheckers"], None, 1, ["sql_parser_pg"]]:
        refused("INVALID_RESPONSE", parse, body(checker, PLAIN))
        driver = Driver("sql_parser_pg", 0, "dbapi")
        refused("INVALID_REQUEST", driver.run, "execute_verified_result", forged(checker, PLAIN))
        assert driver.texts == []


def test_checkers_are_named_only_in_the_table():
    found = []
    for path in (Path(__file__).parents[1] / "kaizen").rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        docs = {
            id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)
        }
        found += [node.value for node in ast.walk(tree)
                  if isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and "sql_parser_" in node.value and id(node) not in docs]
    assert sorted(found) == sorted(CHECKERS)


@named(CONTRACT["rowBounds"])
def test_row_bound_contract(case):
    checker, wire = case["checker"], case["rowBound"]
    driver = Driver(checker, 0, "dbapi")
    if not case["valid"]:
        refused("INVALID_RESPONSE", parse, body(checker, wire))
        for method in ("execute_verified", "execute_verified_result"):
            for kind in ("dbapi", "async"):
                driver = Driver(checker, 0, kind)
                refused("INVALID_REQUEST", driver.run, method, forged(checker, wire))
                assert driver.texts == []
        return
    reply = parse(body(checker, wire))
    assert reply.row_bound == forged(checker, wire).row_bound
    if wire["cap"] > 1000:
        for method in ("execute_verified", "execute_verified_result"):
            error = refused("INVALID_REQUEST", driver.run, method, reply)
            assert str(error) == (
                f"This runner reads at most 1000 rows and the reply's cap is {wire['cap']}."
                " Use execute_verified_stream_async or execute_verified_stream."
            )
        assert driver.texts == []
        return
    result = driver.run("execute_verified_result", reply)
    assert (result.rows, result.row_cap, result.truncation) == ([], wire["cap"], "none")


def test_row_bound_needs_a_receipt():
    completed = {"status": "completed", "result": {"sql": SQL}}
    receipt = body("sql_parser_pg", None)
    for payload in (
        {**completed, "rowBound": PLAIN},
        {**completed, "rowBound": None},
        {**receipt, "rowBound": None},
        {**receipt, "rowBound": {**PLAIN, "offset": None}},
        {**completed, "code": "row_bound_unproven"},
        {"status": "abstained", "code": "row_bound_unproven", "rowBound": PLAIN},
    ):
        refused("INVALID_RESPONSE", parse, payload)
    reply = parse({"status": "abstained", "code": "row_bound_unproven"})
    assert (reply.code, reply.row_bound) == ("row_bound_unproven", None)


@named(CONTRACT["runnerSQL"])
def test_runner_sql(case):
    checker = "sql_parser_mysql" if case["dialect"] == "mysql" else "sql_parser_pg"
    for kind in KINDS:
        driver = Driver(checker, 1, kind, case["sql"])
        reply = forged(checker, PLAIN, case["sql"])
        if case["accepted"]:
            assert driver.run("execute_verified_result", reply).row_count == 1
            assert driver.texts.count(case["sql"]) == 1
        else:
            refused("INVALID_REQUEST", driver.run, "execute_verified_result", reply)
            assert driver.texts == []


@pytest.mark.parametrize("kind", KINDS)
@named(CONTRACT["truncation"])
def test_truncation(case, kind):
    checker, state = case["checker"], case["state"]
    reply = parse(body(checker, case["rowBound"]))
    if state == "invalid":
        for method in ("execute_verified", "execute_verified_result"):
            # Five more rows than the case names, so that a runner that reads on is seen.
            driver = Driver(checker, case["fetched"] + 5, kind)
            refused("INVALID_RESPONSE", driver.run, method, reply)
            assert "rollback" in [text.lower() for text in driver.texts]
            assert "commit" not in [text.lower() for text in driver.texts]
            assert driver.read == (
                reply.row_bound.sql_limit + 1 if driver.counts else driver.available
            )
        return
    result = Driver(checker, case["fetched"], kind).run("execute_verified_result", reply)
    rows = [{"id": i} for i in range(case["returned"])]
    assert (result.rows, result.row_count, result.truncation) == (rows, len(rows), state)
    assert result.row_cap == (reply.row_bound.cap if reply.row_bound else None)
    assert result.truncated is (state in ("exact", "possible"))
    legacy = Driver(checker, case["fetched"], kind)
    if state != "exact":
        assert legacy.run("execute_verified", reply) == rows
        return
    error = refused("RESULT_TRUNCATED", legacy.run, "execute_verified", reply)
    assert isinstance(error, KaizenResultTruncatedError)
    assert error.row_cap == case["returned"]
    assert str(error) == (
        f"The result has more rows than the cap of {error.row_cap}. Use execute_verified_result"
        f" to read the first {error.row_cap} and see that rows were left out."
    )


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("checker", CHECKERS)
def test_a_runner_reads_one_row_past_the_statement(checker, kind):
    """The reader has its own limit, whatever the database sends."""
    if refuses_driver(checker, kind):
        return
    reply = parse(body(checker, PROBE if CHECKERS[checker]["rowProbe"] else {**PLAIN, "cap": 4,
                                                                            "sqlLimit": 4}))
    for method in ("execute_verified", "execute_verified_result"):
        driver = Driver(checker, 25, kind)
        refused("INVALID_RESPONSE", driver.run, method, reply)
        assert driver.read == (5 if driver.counts else 25)
        assert "rollback" in [text.lower() for text in driver.texts]


def _remove(reply):
    reply.row_bound = None


def _set(**members):
    def change(reply):
        for name, value in members.items():
            setattr(reply.row_bound, name, value)
    return change


def _replace(reply):
    reply.row_bound = AkumaRowBound(100, 100, "query", False, False)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("checker", ["sql_parser_pg+row_probe", "sql_parser_mysql+row_probe"])
@pytest.mark.parametrize("change", [
    _remove, _replace, _set(cap=4), _set(cap=1000, sql_limit=1001), _set(cap=4, probe=False),
], ids=["removed", "replaced", "cap raised", "cap and limit raised", "probe dropped"])
def test_a_reply_changed_while_the_query_runs(checker, kind, change):
    """The caller keeps the reply. A change to it must not lift the cap that was checked."""
    def run(method, available):
        reply = parse(body(checker, PROBE))
        checked = reply.row_bound.cap, reply.row_bound.sql_limit, reply.row_bound.probe
        driver = Driver(checker, available, kind)
        driver.during = lambda: change(reply) if reply.row_bound is not None else None
        try:
            return driver.run(method, reply)
        finally:
            # The control: the reply really did change.
            bound = reply.row_bound
            assert bound is None or (bound.cap, bound.sql_limit, bound.probe) != checked

    result = run("execute_verified_result", 4)
    assert (result.rows, result.row_count) == ([{"id": 0}, {"id": 1}, {"id": 2}], 3)
    assert (result.row_cap, result.truncation, result.truncated) == (3, "exact", True)
    assert refused("RESULT_TRUNCATED", run, "execute_verified", 4).row_cap == 3
    for method in ("execute_verified", "execute_verified_result"):
        refused("INVALID_RESPONSE", run, method, 5)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("checker", CHECKERS)
def test_statement_set(checker, kind):
    """Nothing is added to the SQL, bound into it or run beside it."""
    if refuses_driver(checker, kind):
        return
    allowed = {
        "SELECT VERSION()", "SET TRANSACTION READ ONLY", "START TRANSACTION READ ONLY",
        "SELECT @@session.sql_mode, @@character_set_client, @@character_set_connection,"
        " @@session.max_execution_time",
        "SET SESSION max_execution_time = 5000", "SET SESSION max_execution_time = 0",
        "ROLLBACK", "rollback",
    } if CHECKERS[checker]["dialect"] == "mysql" else {
        "BEGIN READ ONLY", "SET TRANSACTION READ ONLY", "begin read only",
        "SELECT pg_catalog.set_config('statement_timeout', %s, true)",
        "SELECT pg_catalog.set_config(%s, %s, true)",
        "SELECT pg_catalog.set_config('statement_timeout', $1, true)",
        "SELECT pg_catalog.set_config($1, $2, true)",
        "COMMIT", "commit", "ROLLBACK", "rollback",
    }
    placeholder = "$1" if kind.startswith("asyncpg") else "%s"
    zone = f"SELECT pg_catalog.set_config('TimeZone', {placeholder}, true)"
    scopes = [{}]
    if CHECKERS[checker]["dbTxn"]:
        scopes.append({"mode": "column_ast_and_rls", "rlsArmed": True})
    for scope in scopes:
        options = {"rls_setting": "app.tenant"} if scope else {}
        for available in (0, 3, 4, 5):
            for method in ("execute_verified", "execute_verified_result"):
                driver = Driver(checker, available, kind)
                try:
                    driver.run(method, parse(body(checker, bound_for(checker), **scope)), **options)
                except KaizenError as error:
                    assert error.code in ("INVALID_RESPONSE", "RESULT_TRUNCATED")
                assert driver.texts.count(SQL) == 1
                assert set(driver.texts) - {SQL, zone} <= allowed
                assert driver.texts.count(zone) == zoned(checker)
                if zoned(checker):
                    assert driver.texts.index(zone) < driver.texts.index(SQL)


@pytest.mark.parametrize("kind", ["dbapi", "dbapi-autocommit", "async", "async-autocommit"])
def test_psycopg_does_not_reuse_a_prepared_statement(kind):
    """Only psycopg 3 takes `prepare`, itself or behind a wrapper with **kwargs."""
    reply = parse(body("sql_parser_pg+row_probe", PROBE))

    def run(shape, **members):
        driver, seen = Driver("sql_parser_pg+row_probe", 2, kind), []
        execute = driver.cursor_object.execute

        def psycopg(query, params=None, *, prepare=None, binary=None):
            seen.append((query, prepare))
            return execute(query, *(params or ()))

        def wrapper(*args, **kwargs):
            seen.append((args[0], kwargs.get("prepare")))
            return execute(*args)

        def other(query, params=None):
            seen.append((query, None))
            return execute(query, *(params or ()))

        driver.cursor_object.execute = {
            "psycopg": psycopg, "wrapper": wrapper, "other": other}[shape]
        vars(driver.conn).update(members)
        for method in ("execute_verified", "execute_verified_result"):
            driver.run(method, reply)
        return [prepare for query, prepare in seen if query == SQL]

    assert run("psycopg") == [False, False]
    assert run("wrapper", prepare_threshold=5) == [False, False]
    assert run("wrapper", prepare_threshold=None) == [False, False]
    assert run("wrapper") == [None, None]
    assert run("other", prepare_threshold=5) == [None, None]


def test_asyncpg_prepare_without_a_name():
    """A wrapper's prepare() can take only the query."""
    driver = Driver("sql_parser_pg+row_probe", 2, "asyncpg")
    prepare = driver.conn.prepare
    driver.conn.prepare = lambda query: prepare(query, name="")
    reply = parse(body("sql_parser_pg+row_probe", PROBE))
    assert driver.run("execute_verified", reply) == [{"id": 0}, {"id": 1}]
    # A wrapper with prepare() and no cursor() reads through the statement as well.
    del driver.conn.cursor
    assert driver.run("execute_verified", reply) == [{"id": 0}, {"id": 1}]


def test_async_client_has_the_result_runner():
    driver = Driver("sql_parser_pg+row_probe", 4, "async")
    client = AsyncAkumaClient(AkumaClient(None))
    reply = parse(body("sql_parser_pg+row_probe", PROBE))
    result = asyncio.run(client.execute_verified_result(reply, driver.conn, tenant_id="a"))
    assert (result.row_count, result.truncation) == (3, "exact")


def test_legacy_signatures_only_gain_keywords():
    want = "(self, reply: 'AkumaInteractiveQueryResponse', conn: 'Any', *, tenant_id: 'str'," \
        " rls_setting: 'str | None' = None, timeout_ms: 'int' = 5000," \
        " expected_reporting_contract_hash: 'str | None' = None," \
        " expected_timezone: 'str | None' = None) -> 'list[dict[str, Any]]'"
    for method in (AkumaClient.execute_verified, AkumaClient.execute_verified_async,
                   AsyncAkumaClient.execute_verified):
        assert str(inspect.signature(method)) == want


def test_execution_is_sent_only_when_set():
    sent = []
    http = SimpleNamespace(post=lambda path, data: sent.append(data) or {"status": "abstained"})
    client = AkumaClient(http)
    client.query_interactive("postgres", "Rows?")
    client.query_interactive(
        "postgres", "Rows?", max_rows=50, execution=AkumaQueryExecution(row_probe=True)
    )
    base = {"dialect": "postgres", "prompt": "Rows?", "mode": "sql-only"}
    assert sent == [base, {**base, "maxRows": 50, "execution": {"rowProbe": True}}]
