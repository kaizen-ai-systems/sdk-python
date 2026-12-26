"""Replies with a time zone, and what a runner leaves behind on the connection."""

import ast
import asyncio
import re
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kaizen import (
    AkumaQueryExecution,
    AkumaReportingReceipt,
    AkumaRowBound,
    AkumaTenantScopeReceipt,
    AkumaTenantTokenRequest,
    KaizenError,
)
from kaizen.models import AkumaInteractiveQueryResponse, AkumaQueryResponse, AkumaReportingRules
from kaizen.services import akuma
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

SQL = "SELECT i.id FROM public.invoices AS i WHERE i.org_id = 'a'"
ZONE = "America/Chicago"
TIMEOUT = "SELECT pg_catalog.set_config('statement_timeout', %s, true)"
TIMEZONE = "SELECT pg_catalog.set_config('TimeZone', %s, true)"
SETTING = "SELECT pg_catalog.set_config(%s, %s, true)"
STEPS = ["BEGIN READ ONLY", TIMEOUT, TIMEZONE, SETTING, SQL, "COMMIT"]
OPTIONS = {"tenant_id": "a", "rls_setting": "app.tenant"}
CHECKERS = [
    "sql_parser_pg", "sql_parser_pg+db_txn", "sql_parser_mysql",
    "sql_parser_pg+session_tz", "sql_parser_pg+db_txn+session_tz",
    "sql_parser_pg+row_probe", "sql_parser_pg+db_txn+row_probe", "sql_parser_mysql+row_probe",
    "sql_parser_pg+session_tz+row_probe", "sql_parser_pg+db_txn+session_tz+row_probe",
]


def _reply(timezone=ZONE, sql=SQL, **scope):
    checker = "sql_parser_pg+session_tz" if timezone else "sql_parser_pg"
    fields = {"mode": "column_ast", "rls_armed": False, "checker": checker, **scope}
    return AkumaInteractiveQueryResponse(
        "completed", result=AkumaQueryResponse(f"{sql};"),
        tenant_scope=AkumaTenantScopeReceipt(
            verified=True, scoped_tables=1, shared_reference_tables=0, **fields
        ),
        reporting=AkumaReportingReceipt(
            True, "reporting_ast_pg", None, None, AkumaReportingRules(0, 0, 0, []), timezone
        ) if timezone else None,
    )


class _Connection:
    """A driver's connection that fails, or never answers, at the given texts.

    `calls` has the texts and their arguments, `ended` how the connection was
    closed. asyncpg's `$1` is written as `%s`, to compare the drivers.
    """

    autocommit = True
    description = [("id",)]

    def __init__(self, fail=None, stuck=None, answer=ZONE):
        self.fail, self.stuck, self.answer = fail or {}, stuck, answer
        self.calls, self.ended = [], []

    def run(self, text, *args, **options):
        text = re.sub(r"\$\d", "%s", text)
        self.calls.append((text, *args, *options.items()))
        if text in self.fail:
            raise self.fail[text]
        self.rows = [(self.answer if text == TIMEZONE else 1,)]

    @property
    def texts(self):
        return [call[0] for call in self.calls]


class _Sync(_Connection):
    def cursor(self):
        return SimpleNamespace(
            execute=self.run, fetchall=lambda: self.rows, description=self.description,
            close=lambda: None,
        )

    def close(self):
        self.ended.append("close")


class _Async(_Connection):
    async def wait(self, *args, **options):
        self.run(*args, **options)
        if self.texts[-1] == self.stuck:
            await asyncio.Event().wait()

    def cursor(self):
        async def fetchall():
            return self.rows

        async def close():
            pass

        return SimpleNamespace(
            execute=self.wait, fetchall=fetchall, description=self.description, close=close
        )

    async def close(self):
        self.ended.append("close")


class _Asyncpg(_Async):
    cursor = None

    def transaction(self, readonly):
        assert readonly

        async def begin():
            await self.wait("BEGIN READ ONLY")

        async def end(kind, exc, tb):
            await self.wait("ROLLBACK" if kind else "COMMIT")

        return type("Transaction", (), {
            "__aenter__": lambda tx: begin(), "__aexit__": lambda tx, *args: end(*args),
        })()

    async def execute(self, text, *args):
        await self.wait(text, *([args] if args else []))

    async def fetchval(self, text, *args):
        await self.execute(text, *args)
        return self.rows[0][0]

    async def fetch(self, text):
        await self.wait(text)
        return [{"id": 1}]

    async def prepare(self, text, *, name):
        async def fetch():
            await self.wait(text, name=name)
            return [{"id": 1}]

        return SimpleNamespace(fetch=fetch)

    def terminate(self):
        self.ended.append("terminate")


def _driver(name, base):
    return type("Connection", (base,), {"__module__": name})


PSYCOPG2 = _driver("psycopg2.extensions", _Sync)
PSYCOPG = _driver("psycopg", _Sync)
PSYCOPG_ASYNC = _driver("psycopg.connection_async", _Async)
ASYNCPG = _driver("asyncpg.pool", _Asyncpg)
DRIVERS = [PSYCOPG2, PSYCOPG, PSYCOPG_ASYNC, ASYNCPG]
ASYNC = [PSYCOPG_ASYNC, ASYNCPG]
_ids = {"ids": lambda driver: driver.__module__}


def _run(reply, conn, **options):
    options = {**OPTIONS, **options}
    if isinstance(conn, _Async):
        client = AsyncAkumaClient(AkumaClient(None))
        return asyncio.run(client.execute_verified(reply, conn, **options))
    return AkumaClient(None).execute_verified(reply, conn, **options)


def _error(reply, conn, **options):
    with pytest.raises(BaseException) as raised:
        _run(reply, conn, **options)
    return raised.value


@pytest.mark.parametrize("driver", DRIVERS, **_ids)
def test_the_zone_comes_before_the_sql(driver):
    fresh = {PSYCOPG: [("prepare", False)], PSYCOPG_ASYNC: [("prepare", False)],
             ASYNCPG: [("name", "")]}.get(driver, [])
    conn = driver()
    assert _run(_reply(), conn, expected_timezone=ZONE) == [{"id": 1}]
    assert conn.calls == [
        ("BEGIN READ ONLY",), (TIMEOUT, ("5000ms",)), (TIMEZONE, (ZONE,)),
        (SETTING, ("app.tenant", "a")), (SQL, *fresh), ("COMMIT",),
    ]
    # A reply without a zone sets none.
    conn = driver()
    assert _run(_reply(None), conn) == [{"id": 1}]
    assert conn.calls == [
        ("BEGIN READ ONLY",), (TIMEOUT, ("5000ms",)), (SETTING, ("app.tenant", "a")),
        (SQL, *fresh), ("COMMIT",),
    ]


@pytest.mark.parametrize("base", [_Sync, _Async, _Asyncpg])
@pytest.mark.parametrize("module", ["app.db", "psycopg2cffi", "asyncpg_proxy", "sqlalchemy.pool"])
def test_refuses_a_driver_that_it_does_not_know(base, module):
    conn = _driver(module, base)()
    conn.cursor = conn.transaction = lambda **_: pytest.fail("called")
    error = _error(_reply(), conn)
    assert error.code == "INVALID_REQUEST"
    assert str(error) == "a time zone reply requires an asyncpg, psycopg or psycopg2 connection"
    assert conn.calls == conn.ended == []
    assert _run(_reply(None), _driver(module, base)()) == [{"id": 1}]


@pytest.mark.parametrize("driver", DRIVERS, **_ids)
def test_runs_only_the_expected_zone(driver):
    for reply, expected in [(_reply(), "UTC"), (_reply(), ""), (_reply(None), ZONE)]:
        conn = driver()
        assert _error(reply, conn, expected_timezone=expected).code == "TIMEZONE_MISMATCH"
        assert conn.calls == []


@pytest.mark.parametrize("driver", DRIVERS, **_ids)
def test_stops_when_postgresql_does_not_set_the_zone(driver):
    refused, lost = ValueError("invalid value"), ValueError("terminated")
    setattr(refused, "pgcode" if driver is PSYCOPG2 else "sqlstate", "22023")
    lost.sqlstate = lost.pgcode = "57P01"
    for conn, code in [
        (driver({TIMEZONE: refused}), "TIMEZONE_UNSUPPORTED"),
        (driver(answer="UTC"), "TIMEZONE_UNSUPPORTED"),
        (driver(answer=None), "TIMEZONE_UNSUPPORTED"),
        (driver({TIMEZONE: lost}), None),
    ]:
        conn.rollback = lambda: pytest.fail("called")
        error = _error(_reply(), conn)
        assert error is lost if code is None else error.code == code
        assert conn.texts == ["BEGIN READ ONLY", TIMEOUT, TIMEZONE, "ROLLBACK"]
        assert conn.ended == []


def _broken(driver, step, failure):
    """A connection that fails at a step, and then at the rollback."""
    return driver({step: failure, "ROLLBACK": RuntimeError("no rollback")})


@pytest.mark.parametrize("driver", DRIVERS, **_ids)
@pytest.mark.parametrize("step", STEPS)
def test_a_connection_without_a_rollback_is_closed(driver, step):
    closed = ["terminate" if driver is ASYNCPG else "close"]
    for reply in [_reply()] if step == TIMEZONE else [_reply(), _reply(None)]:
        interrupt = asyncio.CancelledError() if driver in ASYNC else KeyboardInterrupt()
        for failure in (ValueError("step failed"), interrupt):
            # The server can still run a BEGIN that was given up. asyncpg does not roll it back.
            begun = driver is not ASYNCPG or step != "BEGIN READ ONLY"
            conn = driver({step: failure})
            assert _error(reply, conn) is failure
            assert (conn.texts[-1] == "ROLLBACK") is begun
            assert conn.ended == ([] if begun or isinstance(failure, ValueError) else closed)
            if begun:
                conn = _broken(driver, step, failure)
                assert _error(reply, conn) is failure
                assert conn.texts[-1] == "ROLLBACK" and conn.ended == closed


def test_a_begin_that_timed_out_is_closed():
    for failure in (TimeoutError(), asyncio.TimeoutError()):
        conn = ASYNCPG({"BEGIN READ ONLY": failure})
        assert _error(_reply(), conn) is failure and conn.ended == ["terminate"]


def test_close_does_not_return_the_connection_to_a_pool():
    # psycopg_pool's close_returns, and pools of other packages.
    for name, close in [("pgconn", "finish"), ("invalidate", None), ("disconnect", None)]:
        for driver in (PSYCOPG, PSYCOPG_ASYNC):
            conn = _broken(driver, SQL, ValueError("step failed"))
            finish = lambda conn=conn, name=name: conn.ended.append(name)  # noqa: E731
            setattr(conn, name, SimpleNamespace(**{close: finish}) if close else finish)
            assert str(_error(_reply(), conn)) == "step failed"
            assert conn.ended == [name]
    # A connection that cannot be closed does not hide the error.
    conn = _broken(PSYCOPG, SQL, ValueError("step failed"))
    conn.close = lambda: 1 / 0
    assert str(_error(_reply(), conn)) == "step failed"


async def _reaches(conn, step, task):
    while step not in conn.texts and not task.done():
        await asyncio.sleep(0)


def _cancel_at(conn, step, reply, again=False):
    """Cancel the runner while it waits at a step, and once more in the rollback."""

    async def main():
        conn.stuck = step
        client = AsyncAkumaClient(AkumaClient(None))
        task = asyncio.ensure_future(client.execute_verified(reply, conn, **OPTIONS))
        await _reaches(conn, step, task)
        if again:
            conn.stuck = "ROLLBACK"
        task.cancel()
        if again:
            await _reaches(conn, "ROLLBACK", task)
            task.cancel()
        await asyncio.wait({task}, timeout=2)
        others = asyncio.all_tasks() - {asyncio.current_task()}
        return task.cancelled(), len(others)

    return asyncio.run(main())


@pytest.mark.parametrize("driver", ASYNC, **_ids)
@pytest.mark.parametrize("step", STEPS)
def test_cancel(driver, step):
    closed = ["terminate" if driver is ASYNCPG else "close"]
    conn = driver()
    begun = driver is not ASYNCPG or step != "BEGIN READ ONLY"
    assert _cancel_at(conn, step, _reply()) == (True, 0)
    assert conn.ended == ([] if begun else closed)
    if begun:
        conn = driver()
        assert _cancel_at(conn, step, _reply(), again=True) == (True, 0)
        assert conn.ended == closed


@pytest.mark.parametrize("driver", ASYNC, **_ids)
def test_a_cancellation_in_the_rollback_is_not_lost(driver):
    async def main():
        conn = driver({SQL: ValueError("step failed")}, stuck="ROLLBACK")
        client = AsyncAkumaClient(AkumaClient(None))
        task = asyncio.ensure_future(client.execute_verified(_reply(), conn, **OPTIONS))
        await _reaches(conn, "ROLLBACK", task)
        task.cancel()
        await asyncio.wait({task}, timeout=2)
        return task.cancelled(), len(conn.ended)

    assert asyncio.run(main()) == (True, 1)


@pytest.mark.parametrize("driver", [PSYCOPG2, PSYCOPG], **_ids)
def test_an_interrupt_in_the_rollback_closes_the_connection(driver):
    first, second = KeyboardInterrupt(), KeyboardInterrupt()
    for failure, raised in ((ValueError("step failed"), second), (first, first)):
        for reply in (_reply(), _reply(None)):
            conn = driver({SQL: failure, "ROLLBACK": second})
            assert _error(reply, conn) is raised and conn.ended == ["close"]


@pytest.fixture
def short_cleanup(monkeypatch):
    """Cleanup has 50 ms. A test that takes seconds found a step without that limit."""
    monkeypatch.setattr(akuma, "_CLEANUP_TIMEOUT", 0.05)
    started = time.monotonic()
    yield
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("driver", ASYNC, **_ids)
def test_a_rollback_without_an_answer(driver, short_cleanup):
    for reply in (_reply(), _reply(None)):
        conn = driver({SQL: ValueError("step failed")}, stuck="ROLLBACK")
        assert str(_error(reply, conn)) == "step failed"
        assert len(conn.ended) == 1


class _Wire:
    """The two ends of a connection. A read ends when the runner shuts the socket down."""

    def __init__(self):
        self.near, self.far = socket.socketpair()

    def read(self):
        assert self.near.recv(1) == b""
        raise OSError("connection lost")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.near.close()
        self.far.close()


@pytest.mark.parametrize("driver", [PSYCOPG2, PSYCOPG], **_ids)
def test_a_rollback_without_an_answer_blocks_no_thread(driver, short_cleanup):
    with _Wire() as wire:
        conn = driver({SQL: ValueError("step failed")})
        conn.autocommit, conn.rollback, conn.fileno = False, wire.read, wire.near.fileno
        assert str(_error(_reply(), conn)) == "step failed"
        assert conn.ended == ["close"]
    # A rollback that ends as the time does is not trusted, because the socket is cut.
    with _Wire() as wire:
        conn = driver({SQL: ValueError("step failed")})
        conn.autocommit, conn.fileno = False, wire.near.fileno
        conn.rollback = lambda: wire.near.recv(1)
        assert str(_error(_reply(), conn)) == "step failed"
        assert conn.ended == ["close"]
    # In time, the socket stays as it is, and no thread is left.
    with _Wire() as wire:
        conn = driver({SQL: ValueError("step failed")})
        conn.fileno = wire.near.fileno
        assert str(_error(_reply(), conn)) == "step failed" and conn.ended == []
        wire.near.send(b"x")
        assert wire.far.recv(1) == b"x"
    assert threading.active_count() == 1


def test_an_async_step_lets_go_of_the_socket_before_it_closes(short_cleanup):
    with _Wire() as wire:
        conn = PSYCOPG_ASYNC({SQL: ValueError("step failed")})
        conn.autocommit, conn.fileno = False, wire.near.fileno

        async def rollback():
            loop, readable = asyncio.get_running_loop(), asyncio.Event()
            loop.add_reader(wire.near, readable.set)
            try:
                await readable.wait()
            finally:
                loop.remove_reader(wire.near)
                conn.ended.append("let go")

        conn.rollback = rollback
        assert str(_error(_reply(), conn)) == "step failed"
        assert conn.ended == ["let go", "close"]


RESTORE = "SET SESSION max_execution_time = 0"


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stuck", ["ROLLBACK", RESTORE])
def test_a_mysql_cleanup_without_an_answer(asynchronous, stuck, short_cleanup):
    for failure in (None, ValueError("step failed")):
        with _Wire() as wire:
            conn = (_Async if asynchronous else _Sync)({SQL: failure} if failure else {}, stuck)
            run = conn.run
            # PyMySQL and Connector/Python. aiomysql has neither.
            if not asynchronous and failure:
                conn._sock = wire.near
            elif not asynchronous:
                conn._socket = SimpleNamespace(sock=wire.near)

            def answer(text, *args, conn=conn, run=run, wire=wire):
                conn.rows = {
                    "SELECT VERSION()": [("8.0.46",)], SQL: [(1,)],
                }.get(text, [("", "utf8mb4", "utf8mb4", 0)])
                rows = conn.rows
                conn.description = [(str(i),) for i in range(len(rows[0]))]
                run(text, *args)
                conn.rows = rows
                if text == stuck and not asynchronous:
                    wire.read()

            conn.run = answer
            conn_cursor = conn.cursor
            conn.cursor = lambda cur=conn_cursor, conn=conn: _live(cur(), conn)
            error = _error(_reply(None, checker="sql_parser_mysql"), conn, rls_setting=None)
            assert error is failure if failure else isinstance(error, OSError)
            assert conn.texts[-1] == stuck and conn.ended == ["close"]
    assert threading.active_count() == 1


def _live(cur, conn):
    """A cursor whose description is that of its last statement."""
    return type("Cursor", (), {
        **{name: staticmethod(getattr(cur, name)) for name in ("execute", "fetchall", "close")},
        "description": property(lambda _: conn.description),
    })()


def test_a_checker_is_valid_in_24_of_60_combinations():
    valid = 0
    for mode in ("column_ast", "column_ast_and_rls", "schema_per_tenant"):
        for checker in CHECKERS:
            for armed in (False, True):
                mysql, zoned = "mysql" in checker, "+session_tz" in checker
                probe = checker.endswith("+row_probe")
                reply = _reply(ZONE if zoned else None, mode=mode, checker=checker, rls_armed=armed)
                if probe:
                    reply.result.sql = SQL
                    reply.row_bound = AkumaRowBound(3, 4, "injected", True, True)
                expected = armed and "+db_txn" in checker if mode == "column_ast_and_rls" else (
                    not armed
                )
                body = {
                    "status": "completed", "result": {"sql": SQL},
                    "tenantScope": {
                        "mode": mode, "verified": True, "scopedTables": 1,
                        "sharedReferenceTables": 0, "rlsArmed": armed, "checker": checker,
                    },
                    **({"reporting": {
                        "verified": True, "checker": "reporting_ast_pg", "timezone": ZONE,
                        "rules": {"requiredFilters": 0, "enumColumns": 0, "unitColumns": 0,
                                  "measures": []},
                    }} if zoned else {}),
                    **({"rowBound": {
                        "cap": 3, "sqlLimit": 4, "source": "injected", "probe": True,
                        "probeRequested": True,
                    }} if probe else {}),
                }
                name = f"{mode}, {checker}, armed {armed}"
                try:
                    parsed = _Http(body).client.query_interactive("postgres", "p")
                    assert parsed.tenant_scope == reply.tenant_scope
                    assert parsed.reporting == reply.reporting
                    accepted = True
                except KaizenError as error:
                    assert error.code == "INVALID_RESPONSE"
                    accepted = False
                assert accepted is expected, name
                conn = PSYCOPG({"BEGIN READ ONLY": OSError(), "SELECT VERSION()": OSError()})
                with _Wire() as wire:
                    conn._sock = wire.near
                    error = _error(reply, conn, rls_setting=None if mysql else "app.tenant")
                assert (type(error) is OSError) is expected, name
                assert bool(conn.calls) is expected, name
                valid += expected
    assert valid == 24


def test_refuses_a_checker_that_is_not_in_the_table():
    for checker in [
        "sql_parser_mysql+session_tz", "sql_parser_mysql+db_txn", "sql_parser_pg+session_tz+db_txn",
        "sql_parser_pg+row_probe+session_tz", "sql_parser_mysql+session_tz+row_probe",
        "sql_parser_pg ", "", None, 1, ["sql_parser_pg"],
    ]:
        conn = PSYCOPG()
        assert _error(_reply(checker=checker), conn).code == "INVALID_REQUEST"
        assert conn.calls == []


def test_a_checker_is_a_string_only_in_the_table():
    """A checker compared elsewhere would miss a value that is added later."""
    files = sorted(Path(akuma.__file__).parents[1].rglob("*.py"))
    assert len(files) > 5
    found, table = [], []
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        in_table = {
            id(node)
            for statement in tree.body
            if isinstance(statement, ast.Assign)
            and statement.targets[0].id == "_TENANT_SCOPE_CHECKERS"
            for node in ast.walk(statement)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and "sql_parser_" in str(node.value):
                (table if id(node) in in_table else found).append(node.value)
    assert sorted(table) == sorted(CHECKERS) and found == []


class _Http:
    def __init__(self, response):
        self.calls, self.response = [], response
        self.client = AkumaClient(self)

    def post(self, path, payload):
        self.calls.append(payload)
        return self.response

    def request(self, method, path, payload, extra_headers):
        return self.post(path, payload)


def test_mints_a_token_for_a_time_zone():
    token = {"sourceId": "s", "mode": "column_scope", "policyRevision": 2,
             "token": "kzt_v1.example", "expiresAt": "2026-01-02T01:00:00Z"}
    zoned = {**token, "timezone": ZONE}

    def mint(timezone, response):
        http = _Http(response)
        request = AkumaTenantTokenRequest(tenant_value="a", timezone=timezone)
        try:
            return http.client.mint_tenant_token("s", request).timezone, http.calls
        except KaizenError as error:
            return error.code, http.calls

    assert mint(ZONE, zoned) == (ZONE, [{"tenantValue": "a", "timezone": ZONE}])
    assert mint(None, token) == (None, [{"tenantValue": "a"}])
    # The token must be for the zone of the request.
    for timezone, response in [
        (ZONE, token), (ZONE, {**token, "timezone": "UTC"}), (None, zoned),
        (ZONE, {**token, "timezone": None}), (None, {**token, "timezone": None}),
    ]:
        assert mint(timezone, response)[0] == "INVALID_RESPONSE"
    for timezone in ["", " ", "+05:30", "America/New York", "a/b/c/d", "UTC\n", "a" * 65, 1]:
        assert mint(timezone, zoned) == ("INVALID_REQUEST", [])


def test_declares_the_execution_only_when_the_caller_does():
    for options, sent in [
        ({}, {}), ({"execution": None}, {}),
        ({"execution": AkumaQueryExecution()}, {"execution": {}}),
        ({"execution": AkumaQueryExecution(session_timezone=True)},
         {"execution": {"sessionTimezone": True}}),
        ({"execution": AkumaQueryExecution(session_timezone=True, row_probe=True)},
         {"execution": {"sessionTimezone": True, "rowProbe": True}}),
    ]:
        http = _Http({"status": "abstained"})
        http.client.query_interactive("postgres", "p", **options)
        http.client.consume_clarification("c", "o", "k", **options)
        assert http.calls == [
            {"dialect": "postgres", "prompt": "p", "mode": "sql-only", **sent},
            {"clarificationToken": "c", "optionId": "o", **sent},
        ]


def test_the_runner_checks_a_changed_zone():
    for change in [
        {"timezone": None}, {"timezone": "UTC\n"}, {"timezone": 1}, {"contract_revision": 1},
        {"contract_hash": "a" * 64}, {"contract_revision": 0, "contract_hash": ""},
    ]:
        reply = _reply()
        conn = PSYCOPG()
        reply.reporting = replace(reply.reporting, **change)
        assert _error(reply, conn).code == "INVALID_REQUEST" and conn.calls == []
