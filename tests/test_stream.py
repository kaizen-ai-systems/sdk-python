"""The streaming runners on fakes of the drivers. sdks/stream-gates runs them on real
databases."""

import asyncio
import dataclasses
import socket
import sys
import time
from types import SimpleNamespace

import pytest
from test_row_bound import CONTRACT, SQL, ZONE, body, forged, named, parse, refused

from kaizen import AkumaStreamResult
from kaizen.errors import KaizenError
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient

AKUMA = AkumaClient(None)
DRIVERS = ("asyncpg", "psycopg", "aiomysql", "pymysql")
ASYNC = DRIVERS[:3]
READ_TIMEOUT = 77
SOCKETS = []


class LostError(Exception):
    pass


class SSCursor:
    pass


class SSDictCursor:
    pass


class Database:
    """A server and one connection to it. It has `available` rows, whatever the SQL
    says. `during` maps the start of a statement to what happens while it runs."""

    def __init__(self, driver, available=0, during=None, answers=None, sql="SELECT n."):
        self.driver, self.available, self.during = driver, available, during or {}
        self.answers, self.sql = answers or {}, sql
        self.log, self.read, self.running = [], 0, 0
        self.open, self.transaction = True, False
        self.rows, self.columns, self.batch = [], None, 0
        self.autocommit = True
        self.longest = 31  # seconds, for a read of a run with the usual budget
        self.names = ["id"]
        self.conn = {"asyncpg": Asyncpg, "psycopg": Psycopg, "aiomysql": Aiomysql,
                     "pymysql": Pymysql}[driver](self)

    def start(self, text):
        assert self.open, f"{text} on a closed connection"
        assert not self.running, "two calls at once"
        self.log.append(text)

    def finish(self, text, args=()):
        self.rows, self.columns = [], None
        if text in ("COMMIT", "ROLLBACK"):
            self.transaction = False
        elif text.startswith("BEGIN") or not self.autocommit:
            self.transaction = True
        if text.startswith("FETCH FORWARD"):
            size = int(text.split()[2])
            self.rows, self.columns = self.take(size), self.names
        elif text.startswith(self.sql):
            self.columns = self.names
        elif text.startswith("SELECT"):
            default = "8.0.46" if "VERSION" in text else "on"
            key, default = (text, default) if not args else (args[0], args[-1])
            answer = self.answers.get("TimeZone" if "'TimeZone'" in text else key, default)
            row = ("", "utf8mb4", "utf8mb4", "123") if "@@session" in text else (answer,)
            self.rows, self.columns = [row], [f"c{i}" for i in range(len(row))]

    def take(self, size):
        size = min(size, self.available - self.read)
        self.read += size
        return [(self.read - size + i,) * len(self.names) for i in range(size)]

    async def call(self, text, *args):
        self.start(text)
        self.running += 1
        try:
            act = next((v for k, v in self.during.items() if text.startswith(k)), None)
            await asyncio.sleep(0)
            if act is not None:
                value = act()
                if asyncio.iscoroutine(value):
                    await value
            if not self.connected():
                raise LostError("connection lost")
            self.finish(text, args)
        finally:
            self.running -= 1

    def call_now(self, text, *args):
        self.start(text)
        act = next((v for k, v in self.during.items() if text.startswith(k)), None)
        if act is not None:
            act()
        self.finish(text, args)

    async def lost(self):
        """Wait like a call on a stalled network: until the socket is closed."""
        while self.connected():
            await asyncio.sleep(0.001)

    def connected(self):
        return self.open and not getattr(self.conn, "shut_down", bool)()

    def close(self):
        self.log.append("closed")
        self.open = False


def described(names):
    return names and [(name,) for name in names]


class Asyncpg:
    def __init__(self, db):
        self.db = db

    def is_in_transaction(self):
        return self.db.transaction

    async def execute(self, text):
        await self.db.call(text)

    async def fetchval(self, text, *args):
        await self.db.call(text, *args)
        return self.db.rows[0][0]

    async def prepare(self, text, *, name):
        assert name == ""
        before = len(self.db.log)

        async def fetch():
            assert len(self.db.log) == before, "another statement can have replaced this one"
            await self.db.call(text)
            return [dict(zip(self.db.names, row)) for row in self.db.rows]

        return SimpleNamespace(
            fetch=fetch, get_attributes=lambda: [SimpleNamespace(name=n) for n in self.db.names]
        )

    def terminate(self):
        self.db.close()


Asyncpg.__module__, Asyncpg.__qualname__ = "asyncpg.connection", "Connection"


class Psycopg:
    def __init__(self, db):
        self.db = db
        self.ours, self.theirs = socket.socketpair()
        SOCKETS.extend((self.ours, self.theirs))
        self.pgconn = self

    pipeline_status = 0

    @property
    def transaction_status(self):
        return 2 if self.db.transaction else 0

    @property
    def socket(self):
        return self.ours.fileno()

    def shut_down(self):
        self.theirs.setblocking(False)
        try:
            return self.theirs.recv(1) == b""
        except BlockingIOError:
            return False

    def finish(self):
        assert not self.db.running, "freed under a call that still ran"
        self.db.close()

    def cursor(self, row_factory):
        assert row_factory == "tuple_row"
        db = self.db

        class Cursor:
            async def execute(self, text, params=None, *, prepare):
                assert prepare is False
                await db.call(text, *(params or ()))
                self.description = described(db.columns)

            async def fetchone(self):
                return db.rows[0]

            async def fetchall(self):
                return db.rows

        return Cursor()


Psycopg.__module__, Psycopg.__qualname__ = "psycopg", "AsyncConnection"


class Aiomysql:
    _result = None

    def __init__(self, db):
        self.db = db

    def cursor(self, kind):
        assert kind in (SSCursor, SSDictCursor)
        db = self.db

        class Cursor:
            async def execute(self, text):
                await db.call(text)
                self.description = described(db.columns)

            async def fetchmany(self, size):
                await db.call(f"read {size}")
                return db.take(size)

            async def fetchall(self):
                return db.rows

            async def close(self):
                raise AssertionError("reads the rest of the result")

        done = asyncio.get_running_loop().create_future()
        done.set_result(Cursor())
        return done

    def close(self):
        self.db.close()


Aiomysql.__module__, Aiomysql.__qualname__ = "aiomysql.connection", "Connection"


class Pymysql:
    _result = None
    client_flag = 0

    def __init__(self, db):
        self.db = db
        self._read_timeout = READ_TIMEOUT

    def cursor(self, kind):
        assert kind in (SSCursor, SSDictCursor)
        db, conn = self.db, self

        class Cursor:
            def execute(self, text):
                assert 0 < conn._read_timeout <= db.longest
                db.call_now(text)
                self.description = described(db.columns)

            def fetchone(self):
                assert 0 < conn._read_timeout <= db.longest
                return next(iter(db.take(1)), None)

            def fetchall(self):
                return db.rows

            def close(self):
                raise AssertionError("reads the rest of the result")

        return Cursor()

    def close(self):
        self.db.close()


Pymysql.__module__, Pymysql.__qualname__ = "pymysql.connections", "Connection"


@pytest.fixture(autouse=True)
def modules(monkeypatch):
    """The parts of the drivers' modules that the runners look up."""
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(__path__=[]))
    monkeypatch.setitem(sys.modules, "psycopg.rows", SimpleNamespace(tuple_row="tuple_row"))
    for name in ("aiomysql.cursors", "pymysql.cursors"):
        cursors = SimpleNamespace(SSCursor=SSCursor, SSDictCursor=SSDictCursor, Cursor=object)
        monkeypatch.setitem(sys.modules, name, cursors)
    yield
    while SOCKETS:
        SOCKETS.pop().close()


def reply_for(driver, cap, limit=None, **members):
    limit = cap + 1 if limit is None else limit
    probe = limit == cap + 1
    checker = f"sql_parser_{'pg' if driver in ('asyncpg', 'psycopg') else 'mysql'}"
    bound = {"cap": cap, "sqlLimit": limit, "source": "injected", "probe": probe,
             "probeRequested": True, **members}
    sql = f"SELECT n.id FROM s.n n WHERE n.note <> '%s' LIMIT {limit}"
    return forged(checker + ("+row_probe" if probe else ""), bound, sql)


def run(db, reply, on_rows, *, batch_rows=1000, timeout_ms=30000, rls=None, cursor=SSCursor):
    if db.driver == "pymysql":
        return AKUMA._stream(
            reply, db.conn, "acme", on_rows, rls, timeout_ms, batch_rows, cursor
        )
    return asyncio.run(AKUMA._stream_async(
        reply, db.conn, "acme", on_rows, rls, timeout_ms, batch_rows, cursor
    ))


def each(drivers=DRIVERS):
    return pytest.mark.parametrize("driver", drivers)


def ignore(rows):
    pass


def fail(rows):
    raise LostError("the sink failed")


# --- What a run gives -----------------------------------------------------------


@pytest.mark.parametrize("batch_rows", [1, 7, 1000])
@named(CONTRACT["truncation"])
def test_truncation(case, batch_rows):
    """The buffered runners' contract holds for streams too."""
    mysql, state = "mysql" in case["checker"], case["state"]
    for driver in ("aiomysql", "pymysql") if mysql else ("asyncpg", "psycopg"):
        reply = parse(body(case["checker"], case["rowBound"]))
        db, got = Database(driver, case["fetched"], sql=SQL), []
        if case["rowBound"] is None:
            refused("INVALID_REQUEST", run, db, reply, got.extend)
            assert db.log == []
            continue
        if state == "invalid":
            # With more rows than the case names, a runner that reads on is seen.
            for more in (0, 5):
                db, got = Database(driver, case["fetched"] + more, sql=SQL), []
                refused("INVALID_RESPONSE", run, db, reply, got.extend, batch_rows=batch_rows)
                assert not db.open and len(got) <= reply.row_bound.cap
            continue
        result = run(db, reply, got.extend, batch_rows=batch_rows)
        assert got == [{"id": i} for i in range(case["returned"])]
        assert vars(result) == {
            "row_count": case["returned"], "row_cap": reply.row_bound.cap, "truncation": state,
            "truncated": state in ("exact", "possible"),
        }
        assert db.open and not db.transaction


@each()
def test_batches(driver):
    db, sizes = Database(driver, 2501), []
    result = run(db, reply_for(driver, 2500), lambda rows: sizes.append(len(rows)))
    # The row past the cap shows that there are more, and never reaches the sink.
    assert sizes == [1000, 1000, 500]
    assert result == AkumaStreamResult(2500, 2500, "exact", True)
    db, sizes = Database(driver, 2000), []
    result = run(db, reply_for(driver, 2000), lambda rows: sizes.append(len(rows)))
    assert result.truncation == "none"
    assert sizes == [1000, 1000]  # no call without rows


def test_the_statements_of_a_postgres_run():
    for driver in ("asyncpg", "psycopg"):
        db = Database(driver, 3)
        reply = reply_for(driver, 2000)
        reply.tenant_scope.mode, reply.tenant_scope.rls_armed = "column_ast_and_rls", True
        reply.tenant_scope.checker = "sql_parser_pg+db_txn+row_probe"
        run(db, reply, ignore, rls="app.tenant", timeout_ms=90000)
        value = "$1, $2" if driver == "asyncpg" else "%s, %s"
        setting = f"SELECT pg_catalog.set_config({value}, true)"
        assert db.log == [
            "SELECT pg_catalog.current_setting('idle_in_transaction_session_timeout', true)",
            "BEGIN READ ONLY", setting, setting, setting,
            "SELECT pg_catalog.current_setting('transaction_read_only')",
            f"DECLARE kaizen_verified NO SCROLL CURSOR WITHOUT HOLD FOR {reply.result.sql}",
            "FETCH FORWARD 1000 FROM kaizen_verified", "CLOSE kaizen_verified", "COMMIT",
        ]


def zoned_reply(**reporting):
    reply = parse(body("sql_parser_pg+db_txn+session_tz+row_probe", {
        "cap": 2000, "sqlLimit": 2001, "source": "injected", "probe": True, "probeRequested": True,
    }, mode="column_ast_and_rls", rlsArmed=True))
    reply.reporting = dataclasses.replace(reply.reporting, **reporting)
    return reply


@each(("asyncpg", "psycopg"))
def test_the_time_zone_comes_before_the_cursor(driver):
    db = Database(driver, 3, sql=SQL)
    assert run(db, zoned_reply(), ignore, rls="app.tenant").row_count == 3
    value, pair = ("$1", "$1, $2") if driver == "asyncpg" else ("%s", "%s, %s")
    setting = f"SELECT pg_catalog.set_config({pair}, true)"
    assert db.log[1:8] == [
        "BEGIN READ ONLY", setting, setting,
        f"SELECT pg_catalog.set_config('TimeZone', {value}, true)", setting,
        "SELECT pg_catalog.current_setting('transaction_read_only')",
        f"DECLARE kaizen_verified NO SCROLL CURSOR WITHOUT HOLD FOR {SQL}",
    ]


@each(("asyncpg", "psycopg"))
def test_a_run_stops_when_postgresql_does_not_set_the_time_zone(driver):
    def refuse():
        error = LostError("invalid value")
        error.sqlstate = "22023"
        raise error

    for options in (
        {"answers": {"TimeZone": "UTC"}},
        {"during": {"SELECT pg_catalog.set_config('TimeZone'": refuse}},
    ):
        db = Database(driver, 3, sql=SQL, **options)
        refused("TIMEZONE_UNSUPPORTED", run, db, zoned_reply(), fail, rls="app.tenant")
        assert db.log[-1] == "ROLLBACK" and db.open and not db.transaction
        assert not any(text.startswith("DECLARE") for text in db.log)


@each(("asyncpg", "psycopg"))
def test_a_run_has_the_expected_zone_and_contract(driver):
    digest = "ab" * 32
    contracted = {"contract_hash": digest, "contract_revision": 2}

    def public(reply, **options):
        db = Database(driver, 3, sql=SQL)
        try:
            return asyncio.run(AsyncAkumaClient(AKUMA).execute_verified_stream(
                reply, db.conn, tenant_id="acme", on_rows=ignore, rls_setting="app.tenant",
                **options)).row_count
        except KaizenError as error:
            assert db.log == []
            return error.code

    assert public(zoned_reply(), expected_timezone="UTC") == "TIMEZONE_MISMATCH"
    assert public(reply_for(driver, 2000), expected_timezone=ZONE) == "TIMEZONE_MISMATCH"
    mismatch = "REPORTING_CONTRACT_MISMATCH"
    assert public(zoned_reply(), expected_reporting_contract_hash=digest) == mismatch
    changed = zoned_reply(**contracted)
    assert public(changed, expected_reporting_contract_hash="cd" * 32) == mismatch
    assert public(changed, expected_timezone=ZONE, expected_reporting_contract_hash=digest) == 3
    changed.reporting = None
    assert public(changed) == "INVALID_REQUEST"


def test_the_statements_of_a_mysql_run():
    for driver in ("aiomysql", "pymysql"):
        db, reply = Database(driver, 3), reply_for(driver, 2000)
        run(db, reply, ignore)
        assert [text for text in db.log if not text.startswith("read ")] == [
            "SELECT VERSION()",
            "SELECT @@session.sql_mode, @@character_set_client, @@character_set_connection,"
            " @@session.max_execution_time",
            "SET TRANSACTION READ ONLY", "START TRANSACTION READ ONLY",
            "SET SESSION max_execution_time = 123", reply.result.sql, "ROLLBACK",
            "SET SESSION max_execution_time = 123",
        ]
        assert getattr(db.conn, "_read_timeout", READ_TIMEOUT) == READ_TIMEOUT


def test_the_async_client_streams():
    db, got = Database("asyncpg", 3), []

    async def sink(rows):
        await asyncio.sleep(0)
        got.extend(rows)

    result = asyncio.run(AsyncAkumaClient(AKUMA).execute_verified_stream(
        reply_for("asyncpg", 2000), db.conn, tenant_id="acme", on_rows=sink))
    assert result == AkumaStreamResult(3, 2000, "none", False) and len(got) == 3


# --- What a run refuses ---------------------------------------------------------


def test_options():
    for driver in DRIVERS:
        db, reply = Database(driver, 3), reply_for(driver, 2000)
        db.longest = READ_TIMEOUT

        def public(**options):
            options = {
                "tenant_id": "acme", "on_rows": ignore, "stream_cursor": SSCursor, **options
            }
            if driver == "pymysql":
                return AKUMA.execute_verified_stream(
                    options.pop("reply", reply), db.conn, **options)
            return asyncio.run(AKUMA.execute_verified_stream_async(
                options.pop("reply", reply), db.conn, **options))

        for bad in (
            {"batch_rows": 99}, {"batch_rows": 5001}, {"batch_rows": True}, {"batch_rows": 100.0},
            {"timeout_ms": 0}, {"timeout_ms": 300001}, {"tenant_id": ""}, {"on_rows": None},
            {"reply": forged("sql_parser_pg", None)}, {"reply": None},
        ):
            refused("INVALID_REQUEST", public, **bad)
        assert db.log == []
        for good in ({"batch_rows": 100}, {"batch_rows": 5000}, {"timeout_ms": 300000}):
            assert public(**good).row_cap == 2000


def test_connections_that_cannot_stream():
    """Every refusal comes before any statement."""
    class Wrapper:
        def __getattr__(self, name):
            raise AssertionError(f"used {name}")

    class Mine(Asyncpg):
        pass

    pg, my = reply_for("asyncpg", 2000), reply_for("pymysql", 2000)

    def make(module, name):
        return type(name, (Wrapper,), {"__module__": module})()

    proxied = type("PoolConnectionProxy", (), {"__module__": "asyncpg.pool"})()
    proxied._con = Mine(None)
    needs = "Export needs an asyncpg or async psycopg 3 connection itself, not a wrapper."
    for conn in (None, Wrapper(), Mine(None), proxied, make("psycopg", "Connection"),
                 make("aiomysql.connection", "Connection")):
        error = refused("INVALID_REQUEST", asyncio.run, AKUMA.execute_verified_stream_async(
            pg, conn, tenant_id="acme", on_rows=ignore))
        assert str(error) == needs
    needs = "Export needs an aiomysql connection itself, not a wrapper."
    for conn in (None, Wrapper(), Database("pymysql").conn, Database("asyncpg").conn):
        error = refused("INVALID_REQUEST", asyncio.run, AKUMA.execute_verified_stream_async(
            my, conn, tenant_id="acme", on_rows=ignore, stream_cursor=SSCursor))
        assert str(error) == needs

    def sync(reply, conn):
        return str(refused("INVALID_REQUEST", AKUMA.execute_verified_stream, reply, conn,
                           tenant_id="acme", on_rows=ignore, stream_cursor=SSCursor))

    needs = ("Export on a synchronous connection needs a client-side read timeout."
             " Use the async runner.")
    for conn in (make("psycopg", "Connection"), make("psycopg2.extensions", "connection"),
                 Database("asyncpg").conn, Database("pymysql").conn, None):
        assert sync(pg, conn) == needs
    unbounded = Database("pymysql").conn
    for value in (None, 0, "1"):
        unbounded._read_timeout = value
        assert sync(my, unbounded) == needs
    assert sync(my, type("Connection", (), {"__module__": "MySQLdb.connections"})()) == needs
    for conn in (Wrapper(), Database("aiomysql").conn):
        assert sync(my, conn) == "Export needs a PyMySQL connection itself, not a wrapper."


@each(("aiomysql", "pymysql"))
def test_mysql_connections_that_are_not_ready(driver):
    db, reply = Database(driver, 3), reply_for(driver, 2000)
    for cursor in (None, object, "SSCursor"):
        error = refused("INVALID_REQUEST", run, db, reply, ignore, cursor=cursor)
        assert f"stream_cursor={driver}.cursors.SSCursor" in str(error)
    db.conn._result = SimpleNamespace(unbuffered_active=True)
    assert "must be idle" in str(refused("INVALID_REQUEST", run, db, reply, ignore))
    assert db.log == []
    db.conn._result = None
    assert run(db, reply, ignore, cursor=SSDictCursor).row_count == 3
    if driver == "pymysql":
        db.conn.client_flag = 1 << 16
        assert "multiple statements" in str(refused("INVALID_REQUEST", run, db, reply, ignore))


@each(("asyncpg", "psycopg"))
def test_postgres_connections_that_are_not_ready(driver):
    db, reply = Database(driver, 3), reply_for(driver, 2000)
    db.transaction = True
    assert "must be idle" in str(refused("INVALID_REQUEST", run, db, reply, ignore))
    assert db.log == [] and db.transaction
    probe = "SELECT pg_catalog.current_setting('idle_in_transaction_session_timeout', true)"
    # The driver begins a transaction by itself. It is the runner's to roll back.
    db = Database(driver, 3)
    db.autocommit = False
    error = refused("INVALID_REQUEST", run, db, reply, ignore)
    assert str(error) == "Export needs a connection in autocommit mode."
    assert db.log == [probe, "ROLLBACK"] and db.open and db.autocommit is False


# --- How a run fails --------------------------------------------------------------


SETUP = [
    ({"idle_in_transaction_session_timeout": ""}, "did not accept idle_in"),
    ({"statement_timeout": "0"}, "did not accept statement_timeout"),
    ({"app.tenant": "other"}, "did not accept app.tenant"),
    ({"SELECT pg_catalog.current_setting('transaction_read_only')": "off"}, "read-only"),
]


@each(("asyncpg", "psycopg"))
@pytest.mark.parametrize(("answers", "message"), SETUP, ids=[message for _, message in SETUP])
def test_a_failed_setup_never_sends_the_query(driver, answers, message):
    db = Database(driver, 3, answers=answers)
    with pytest.raises(KaizenError, match=message):
        run(db, reply_for(driver, 2000), ignore, rls="app.tenant")
    assert db.log[-1] == "ROLLBACK" and db.log.count("ROLLBACK") == 1 and db.open
    assert not any(text.startswith("DECLARE") for text in db.log)


@each(("asyncpg", "psycopg"))
@pytest.mark.parametrize("statement", [
    "BEGIN", "SELECT pg_catalog.set_config", "SELECT pg_catalog.current_setting('transaction_read",
])
def test_an_error_in_the_setup_never_sends_the_query(driver, statement):
    db = Database(driver, 3, {statement: lose("refused")})
    with pytest.raises(LostError, match="refused"):
        run(db, reply_for(driver, 2000), ignore)
    assert db.open and not db.transaction
    assert db.log[-1 - ("ROLLBACK" in db.log)].startswith(statement)


def lose(text="lost"):
    def act():
        raise LostError(text)
    return act


@each()
def test_a_failure_of_the_sink_closes_the_connection(driver):
    def interrupt(rows):
        raise KeyboardInterrupt

    # asyncio ends its loop on a KeyboardInterrupt, whoever waits for the task.
    for sink in (fail, interrupt)[: 2 if driver == "pymysql" else 1]:
        db = Database(driver, 5000)
        with pytest.raises((LostError, KeyboardInterrupt)):
            run(db, reply_for(driver, 4999), sink)
        assert not db.open and db.log[-1] == "closed" and "ROLLBACK" not in db.log
        assert db.read == 1000  # the rest was not read


@each()
def test_a_sink_that_raises_stop_iteration(driver):
    """The runner advances a generator of statements. The sink's exception is not the
    end of that generator: it fails the run like any other."""
    raised = []

    def sink(rows):
        try:
            next(iter([]))
        except StopIteration as error:
            raised.append(error)
            raise

    # Python itself turns a StopIteration that leaves a coroutine into a RuntimeError.
    kind = StopIteration if driver == "pymysql" else RuntimeError
    for available in (1, 1000, 5000):
        db, raised[:] = Database(driver, available), []
        with pytest.raises(kind) as error:
            run(db, reply_for(driver, 4999), sink)
        original = error.value if driver == "pymysql" else error.value.__cause__
        assert len(raised) == 1 and original is raised[0]
        assert not db.open and db.log[-1] == "closed"
        assert not {"COMMIT", "ROLLBACK"} & set(db.log)
        assert db.read == min(available, 1000)  # the rest was not read


@each()
def test_a_server_error(driver):
    """PostgreSQL ends its transaction. MySQL would have to read the rest first."""
    query = "FETCH" if driver in ("asyncpg", "psycopg") else "SELECT n."
    db = Database(driver, 5000, {query: lose("division by zero")})
    with pytest.raises(LostError, match="division by zero"):
        run(db, reply_for(driver, 2000), ignore)
    if driver in ("asyncpg", "psycopg"):
        assert db.log[-1] == "ROLLBACK" and db.open and not db.transaction
        db = Database(driver, 5000, {query: lose("division by zero"), "ROLLBACK": lose()})
        with pytest.raises(LostError, match="division by zero"):
            run(db, reply_for(driver, 2000), ignore)
    assert db.log[-1] == "closed" and not db.open


@each()
def test_no_result_when_the_transaction_does_not_end(driver):
    """Every row is with the sink by then (T22)."""
    last = "COMMIT" if driver in ("asyncpg", "psycopg") else "ROLLBACK"
    db, got = Database(driver, 3, {last: lose()}), []
    with pytest.raises(LostError, match="^lost$"):
        run(db, reply_for(driver, 2000), got.extend)
    assert len(got) == 3 and (not db.open or db.log[-1] == "ROLLBACK")


@each()
def test_wrong_columns(driver):
    db = Database(driver, 3)
    db.names = ["id", "id"]
    with pytest.raises(KaizenError, match="duplicate column names"):
        run(db, reply_for(driver, 2000), fail)


@each(ASYNC)
def test_a_sink_that_does_not_return(driver):
    cancelled = []

    async def patient(rows):
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.append(True)

    async def stubborn(rows):
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            try:
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                cancelled.append(True)

    for sink in (patient, stubborn):
        db, start = Database(driver, 3), time.monotonic()

        async def main():
            with pytest.raises(KaizenError) as raised:
                await AKUMA._stream_async(
                    reply_for(driver, 2000), db.conn, "acme", sink, None, 100, 1000, SSCursor)
            return raised.value.code, time.monotonic() - start

        code, took = asyncio.run(main())
        assert code == "STREAM_SINK_TIMEOUT" and 0.09 < took < 0.4 and not db.open
        assert cancelled.pop()


@each()
def test_a_sink_that_blocks(driver):
    db = Database(driver, 3)
    error = refused("STREAM_SINK_TIMEOUT", run, db, reply_for(driver, 2000),
                    lambda rows: time.sleep(0.1), timeout_ms=50)
    assert "sink" in str(error) and not db.open


@each(ASYNC)
def test_a_stalled_call(driver):
    stages = ("SELECT V", "SET", "SELECT n.", "read", "ROLLBACK")
    if driver != "aiomysql":
        stages = ("SELECT", "BEGIN", "DECLARE", "FETCH", "CLOSE", "COMMIT")
    for stage in stages:
        db = Database(driver, 3)
        db.during = {stage: db.lost}
        refused("TIMEOUT", run, db, reply_for(driver, 2000), ignore, timeout_ms=60)
        assert not db.open and not db.running and db.log[-2].startswith(stage)


@each(ASYNC)
@pytest.mark.parametrize("times", [1, 3])
def test_cancellations_during_cleanup(driver, times):
    """The runner returns when no call uses the connection any more, and not before."""
    db = Database(driver, 5000)
    stalled = []

    async def slow():
        stalled.append(True)
        await db.lost()
        await asyncio.sleep(0.02)  # the driver still tidies up

    if driver == "aiomysql":
        db.during = {"read": slow}
    else:
        db.during = {"FETCH": lose(), "ROLLBACK": slow}

    async def main():
        task = asyncio.ensure_future(AKUMA._stream_async(
            reply_for(driver, 2000), db.conn, "acme", ignore, None, 30000, 1000, SSCursor))
        while not stalled:
            await asyncio.sleep(0)
        for _ in range(times):
            task.cancel()
            await asyncio.sleep(0.005)
            if driver != "aiomysql":
                assert not task.done(), "returned while the cleanup ran"
        if driver != "aiomysql":
            db.open = False  # the server answers
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not db.running and not db.open

    asyncio.run(main())


def test_the_original_error_is_raised_after_a_stalled_rollback(monkeypatch):
    monkeypatch.setattr("kaizen.services._akuma_stream._CLEANUP_SECONDS", 0.05)
    for driver in ("asyncpg", "psycopg"):
        db = Database(driver, 5000)
        db.during = {"FETCH": lose("division by zero"), "ROLLBACK": db.lost}
        with pytest.raises(LostError, match="division by zero"):
            run(db, reply_for(driver, 2000), ignore)
        assert not db.open and not db.running


def test_a_pymysql_read_that_times_out_ends_the_run():
    db = Database("pymysql", 3)
    db.during = {"SELECT n.": lambda: (time.sleep(0.06), lose("timed out")())}
    refused("TIMEOUT", run, db, reply_for("pymysql", 2000), ignore, timeout_ms=50)
    assert not db.open and db.conn._read_timeout == READ_TIMEOUT


def test_a_sync_run_refuses_an_async_sink():
    async def sink(rows):
        raise AssertionError("ran")

    db = Database("pymysql", 3)
    error = refused("INVALID_REQUEST", run, db, reply_for("pymysql", 2000), sink)
    assert str(error) == "on_rows is async. Use the async runner."
    assert not db.open
