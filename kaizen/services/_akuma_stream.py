"""Streaming runners for verified replies. AkumaClient checks the reply first.

Invariants:
 1. The sink gets at most the reply's cap of rows, in order, in one call at a time.
 2. A runner returns only after its transaction ended cleanly.
 3. A runner never ends while a call that it made still uses the connection.
 4. After a failure of the sink, the budget or the row count, and after a
    cancellation, the socket is closed before the runner raises. After another
    PostgreSQL failure the connection is kept only if a ROLLBACK left it idle. MySQL
    keeps none after a failed read, because its unread rows would come first.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import socket
import sys
import time
from collections.abc import Awaitable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from importlib import import_module
from typing import Any, Callable, Optional, Protocol, TypeVar

from ..errors import KaizenError

_T = TypeVar("_T")
Rows = list[dict[str, Any]]
# A MySQL runner's statements. None says that the connection must be closed.
MySQLSteps = Generator[Optional[str], tuple[list[str], Rows], Rows]

# How long a runner waits for a call of its own after the run failed.
_CLEANUP_SECONDS = 5.0


def _refused(message: str) -> KaizenError:
    return KaizenError(message, code="INVALID_REQUEST")


def not_idle() -> KaizenError:
    return _refused("connection must be idle before running a verified reply")


def unique_columns(names: Iterable[str]) -> list[str]:
    columns = list(names)
    if len(columns) != len(set(columns)):
        raise KaizenError("Query returned duplicate column names", code="INVALID_RESPONSE")
    return columns


def dict_rows(cur: Any, rows: Any) -> Rows:
    # Check the description, because a mapping row has already lost duplicates.
    columns = unique_columns(col[0] for col in cur.description)
    return [
        dict(row) if isinstance(row, Mapping) else dict(zip(columns, row)) for row in rows
    ]


@contextmanager
def timezone_errors() -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        # invalid_parameter_value, in psycopg 3 and asyncpg, and in psycopg2
        if "22023" in (getattr(exc, "sqlstate", None), getattr(exc, "pgcode", None)):
            raise _unknown_timezone() from exc
        raise


def require_timezone(answer: Any, timezone: str) -> None:
    """Check what set_config returned for the reply's time zone."""
    if answer != timezone:
        raise _unknown_timezone()


def _unknown_timezone() -> KaizenError:
    return KaizenError(
        "PostgreSQL does not know the time zone of this reply", code="TIMEZONE_UNSUPPORTED"
    )


class StreamRun:
    """The budget, the sink and the counts of one run."""

    def __init__(
        self,
        cap: int,
        sql_limit: int,
        batch_rows: int,
        timeout_ms: int,
        on_rows: Callable[[Rows], Any],
    ) -> None:
        self.batch_rows = batch_rows
        self.on_rows = on_rows
        self.fetched = 0
        self.passed = 0
        # The connection may not be used again, whatever state it reports.
        self.spoiled = False
        self._cap = cap
        self._sql_limit = sql_limit
        self._deadline = time.monotonic() + timeout_ms / 1000

    def left(self) -> float:
        """The seconds that are left of the budget."""
        return max(0.0, self._deadline - time.monotonic())

    def left_ms(self) -> int:
        return max(1, int(self.left() * 1000))

    def check(self, in_sink: bool = False) -> None:
        if self.left() == 0:
            raise self.expired(in_sink)

    def expired(self, in_sink: bool = False) -> KaizenError:
        self.spoiled = True
        if in_sink:
            return KaizenError(
                "The sink did not finish within the run's timeout_ms", code="STREAM_SINK_TIMEOUT"
            )
        return KaizenError("The run did not finish within its timeout_ms", code="TIMEOUT")

    def accept(self, batch: Rows) -> Rows:
        """Count a batch and return its rows up to the cap."""
        self.fetched += len(batch)
        if self.fetched > self._sql_limit:
            self.spoiled = True
            raise KaizenError(
                "The database returned more rows than the verified SQL allows",
                code="INVALID_RESPONSE",
            )
        rows = batch[: self._cap - self.passed]
        self.passed += len(rows)
        return rows


# --- Connections ----------------------------------------------------------------

# The classes of the connections that a runner knows how to close. A wrapper or a
# subclass can hide what happens to the connection, so it is refused.
_ASYNC_POSTGRES = {
    ("asyncpg.connection", "Connection"): "asyncpg",
    ("asyncpg.pool", "PoolConnectionProxy"): "asyncpg",
    ("psycopg", "AsyncConnection"): "psycopg",
}
_AIOMYSQL = ("aiomysql.connection", "Connection")
_PYMYSQL = ("pymysql.connections", "Connection")
_MYSQLCLIENT = ("MySQLdb.connections", "Connection")


def _class_of(conn: Any) -> tuple[str, str]:
    kind = type(conn)
    return kind.__module__, kind.__qualname__


def require_sync_connection(conn: Any, mysql: bool, stream_cursor: Any) -> None:
    """Refuse every connection whose reads from a stalled network could last forever.

    A timeout on the server does not help there, because its error never arrives.
    psycopg 3 and psycopg2 have no timeout for reads, and mysqlclient does not tell
    whether it has one.
    """
    kind = _class_of(conn)
    if mysql and kind not in (_PYMYSQL, _MYSQLCLIENT):
        raise _refused("Export needs a PyMySQL connection itself, not a wrapper.")
    limit = getattr(conn, "_read_timeout", None) if kind == _PYMYSQL else None
    if not mysql or not isinstance(limit, (int, float)) or limit <= 0:
        raise _refused(
            "Export on a synchronous connection needs a client-side read timeout."
            " Use the async runner."
        )
    _require_mysql_stream(conn, "pymysql", stream_cursor)


def require_async_connection(conn: Any, mysql: bool, stream_cursor: Any) -> None:
    kind = _class_of(conn)
    if mysql:
        if kind != _AIOMYSQL:
            raise _refused("Export needs an aiomysql connection itself, not a wrapper.")
        _require_mysql_stream(conn, "aiomysql", stream_cursor)
        return
    driver = _ASYNC_POSTGRES.get(kind)
    pooled = getattr(conn, "_con", None) if kind[1] == "PoolConnectionProxy" else conn
    if driver is None or _ASYNC_POSTGRES.get(_class_of(pooled)) != driver:
        raise _refused(
            "Export needs an asyncpg or async psycopg 3 connection itself, not a wrapper."
        )


def _require_mysql_stream(conn: Any, driver: str, stream_cursor: Any) -> None:
    cursors = sys.modules.get(f"{driver}.cursors")
    unbuffered = [getattr(cursors, name, None) for name in ("SSCursor", "SSDictCursor")]
    if stream_cursor is None or stream_cursor not in unbuffered:
        raise _refused(
            f"Export on MySQL and MariaDB needs stream_cursor={driver}.cursors.SSCursor."
        )
    if getattr(getattr(conn, "_result", None), "unbuffered_active", False):
        raise not_idle()


class _Connection(Protocol):
    """What the async runners need of a driver."""

    def idle(self) -> bool: ...

    async def run(self, sql: str) -> None: ...

    def cut(self) -> None:
        """End the socket. A call that is waiting for the server fails soon after."""

    def finish(self) -> None:
        """Free the connection, once no call uses it."""


class _PostgresConnection(_Connection, Protocol):
    async def value(self, sql: str, *args: str) -> Any: ...

    async def fetch(self, sql: str) -> Rows: ...


class _Asyncpg:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def idle(self) -> bool:
        return not self._conn.is_in_transaction()

    async def run(self, sql: str) -> None:
        # Without arguments this is the simple protocol, so the server analyzes the
        # text again each time.
        await self._conn.execute(sql)

    async def value(self, sql: str, *args: str) -> Any:
        return await self._conn.fetchval(sql, *args)

    async def fetch(self, sql: str) -> Rows:
        # The driver's own cache could hold the same text with the columns of an earlier
        # cursor. Prepared for each batch, because a sink that uses the connection can
        # replace the unnamed statement, and its rows would then come here.
        statement = await self._conn.prepare(sql, name="")
        records = await statement.fetch()
        unique_columns(column.name for column in statement.get_attributes())
        return [dict(record) for record in records]

    def cut(self) -> None:
        self._conn.terminate()

    def finish(self) -> None:
        pass


class _Psycopg:
    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._cur = conn.cursor(row_factory=import_module("psycopg.rows").tuple_row)

    def idle(self) -> bool:
        state = self._conn.pgconn
        return int(state.transaction_status) == 0 and int(state.pipeline_status) == 0

    async def run(self, sql: str) -> None:
        await self._cur.execute(sql, prepare=False)

    async def value(self, sql: str, *args: str) -> Any:
        await self._cur.execute(re.sub(r"\$\d", "%s", sql), args or None, prepare=False)
        row = await self._cur.fetchone()
        return row[0] if row else None

    async def fetch(self, sql: str) -> Rows:
        await self.run(sql)
        return dict_rows(self._cur, await self._cur.fetchall())

    def cut(self) -> None:
        # Not finish(), which would close a descriptor that a waiting call still
        # watches. Another socket could get the same number.
        with socket.socket(fileno=os.dup(self._conn.pgconn.socket)) as shared:
            shared.shutdown(socket.SHUT_RDWR)

    def finish(self) -> None:
        # Not close(), which can give the connection back to its pool.
        self._conn.pgconn.finish()


class _Aiomysql:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def idle(self) -> bool:
        return True  # MySQLSteps end their own transaction.

    async def run(self, sql: str) -> None:
        raise NotImplementedError

    def cut(self) -> None:
        self._conn.close()

    def finish(self) -> None:
        pass


# What the steps get for a statement whose rows went to the sink.
_STREAMED: tuple[list[str], Rows] = ([""], [])
_NO_ROWS: tuple[list[str], Rows] = ([], [])
_ENDED = object()


def _advance(step: Callable[[Any], str | None], value: Any) -> Any:
    """The next statement of the steps, or _ENDED.

    Only here does StopIteration mean that they ended. A sink can raise it too, and
    that is a failure like any other.
    """
    try:
        return step(value)
    except StopIteration:
        return _ENDED


# --- Async runners --------------------------------------------------------------

# The event loop keeps only weak references to tasks.
_abandoned: set[asyncio.Future[Any]] = set()


def _abandon(task: asyncio.Future[Any]) -> None:
    """Cancel a task that nobody waits for any more."""

    def ended(done: asyncio.Future[Any]) -> None:
        _abandoned.discard(done)
        if not done.cancelled():
            done.exception()  # Otherwise asyncio logs it as never retrieved.

    _abandoned.add(task)
    task.add_done_callback(ended)
    task.cancel()


async def _settled(task: asyncio.Future[Any]) -> asyncio.CancelledError | None:
    """Wait for a task for a limited time, through any number of cancellations, and
    return the first of them. asyncio.shield would return to the caller, and with it
    the connection, while the task still ran."""
    cancelled = None
    end = time.monotonic() + _CLEANUP_SECONDS
    while not task.done() and time.monotonic() < end:
        try:
            await asyncio.wait({task}, timeout=end - time.monotonic())
        except asyncio.CancelledError as error:
            cancelled = cancelled or error
    return cancelled


class _AsyncCalls:
    """Makes the calls of one run, each in a task of its own that this waits for.

    So a cancellation of the runner never reaches into a driver.
    """

    def __init__(self, run: StreamRun, conn: _Connection) -> None:
        self.run = run
        self._conn = conn
        self._open: asyncio.Future[Any] | None = None

    async def wait(self, work: Awaitable[_T]) -> _T:
        """Wait for one call to the database, until the budget ends."""
        call = asyncio.ensure_future(work)
        self._open = call
        await asyncio.wait({call}, timeout=self.run.left())
        if not call.done():
            raise self.run.expired()
        self._open = None
        value = call.result()
        self.run.check()
        return value

    async def give(self, batch: Rows) -> None:
        """Count a batch, give the sink its rows and wait for it."""
        rows = self.run.accept(batch)
        self.run.check()
        if not rows:
            return

        async def call_sink() -> None:
            value = self.run.on_rows(rows)
            if inspect.isawaitable(value):
                await value

        call = asyncio.ensure_future(call_sink())
        try:
            await asyncio.wait({call}, timeout=self.run.left())
            if not call.done():
                raise self.run.expired(in_sink=True)
            call.result()
            self.run.check(in_sink=True)
        except BaseException:
            self.run.spoiled = True
            if not call.done():
                _abandon(call)
            raise

    async def recover(self, error: BaseException) -> None:
        """After an error, end the transaction, or the connection if anything about it
        is uncertain. A cancellation that arrives here is raised in its place."""
        cancelled = None
        keep = not self.run.spoiled and self._open is None and isinstance(error, Exception)
        if keep and not self._idle():
            rollback = asyncio.ensure_future(self._conn.run("ROLLBACK"))
            self._open = rollback
            cancelled = await _settled(rollback)
            keep = (
                cancelled is None and rollback.done() and not rollback.cancelled()
                and rollback.exception() is None and self._idle()
            )
        if not keep:
            with suppress(Exception):
                self._conn.cut()
            if self._open is not None:
                late = await _settled(self._open)
                cancelled = cancelled or late
                _abandon(self._open)
            with suppress(Exception):
                self._conn.finish()
        if cancelled is not None and not isinstance(error, asyncio.CancelledError):
            raise cancelled from error

    def _idle(self) -> bool:
        try:
            return self._conn.idle()
        except Exception:
            return False


async def stream_postgres(
    run: StreamRun, conn: Any, sql: str, tenant_id: str, rls_setting: str | None,
    timezone: str | None,
) -> None:
    """Stream checked SQL through a cursor on an asyncpg or psycopg 3 connection."""
    asyncpg = _ASYNC_POSTGRES[_class_of(conn)] == "asyncpg"
    driver: _PostgresConnection = _Asyncpg(conn) if asyncpg else _Psycopg(conn)
    if not driver.idle():
        raise not_idle()
    calls = _AsyncCalls(run, driver)
    try:
        await _read_cursor(calls, driver, sql, tenant_id, rls_setting, timezone)
    except BaseException as error:
        await calls.recover(error)
        raise


async def _read_cursor(
    calls: _AsyncCalls,
    driver: _PostgresConnection,
    sql: str,
    tenant_id: str,
    rls_setting: str | None,
    timezone: str | None,
) -> None:
    run = calls.run

    async def setting(name: str, wanted: str) -> Any:
        return await calls.wait(
            driver.value("SELECT pg_catalog.set_config($1, $2, true)", name, wanted)
        )

    # Asked before BEGIN, because an unknown setting would abort the transaction.
    idle_timeout = await calls.wait(driver.value(
        "SELECT pg_catalog.current_setting('idle_in_transaction_session_timeout', true)"
    ))
    if not driver.idle():
        # The driver began a transaction by itself. recover() rolls it back.
        raise _refused("Export needs a connection in autocommit mode.")
    if not isinstance(idle_timeout, str):
        raise _refused("Export needs a PostgreSQL server with an idle-in-transaction timeout.")
    await calls.wait(driver.run("BEGIN READ ONLY"))
    for name, wanted in (
        ("statement_timeout", f"{min(run.left_ms(), 60000)}ms"),
        ("idle_in_transaction_session_timeout", f"{run.left_ms()}ms"),
    ):
        # The server spells a duration its own way. "0" would mean no limit.
        if await setting(name, wanted) in (None, "", "0"):
            raise KaizenError(f"The database did not accept {name}", code="INVALID_RESPONSE")
    if timezone is not None:
        # Before the cursor, because PostgreSQL reads some literals in the time zone
        # in which it parses the statement.
        with timezone_errors():
            answer = await calls.wait(
                driver.value("SELECT pg_catalog.set_config('TimeZone', $1, true)", timezone)
            )
        require_timezone(answer, timezone)
    if rls_setting and await setting(rls_setting, tenant_id) != tenant_id:
        raise KaizenError(f"The database did not accept {rls_setting}", code="INVALID_RESPONSE")
    read_only = await calls.wait(
        driver.value("SELECT pg_catalog.current_setting('transaction_read_only')")
    )
    if read_only != "on" or driver.idle():
        raise KaizenError(
            "The database did not open a read-only transaction", code="INVALID_RESPONSE"
        )
    await calls.wait(
        driver.run(f"DECLARE kaizen_verified NO SCROLL CURSOR WITHOUT HOLD FOR {sql}")
    )
    while True:
        rows = await calls.wait(
            driver.fetch(f"FETCH FORWARD {run.batch_rows} FROM kaizen_verified")
        )
        await calls.give(rows)
        if len(rows) < run.batch_rows:
            break
    await calls.wait(driver.run("CLOSE kaizen_verified"))
    await calls.wait(driver.run("COMMIT"))
    if not driver.idle():
        run.spoiled = True
        raise KaizenError("The database did not end the transaction", code="INVALID_RESPONSE")


async def stream_mysql_async(
    run: StreamRun, conn: Any, steps: MySQLSteps, sql: str, stream_cursor: Any
) -> None:
    """Stream checked SQL to its natural end on an aiomysql connection."""
    calls = _AsyncCalls(run, _Aiomysql(conn))
    first: Exception | None = None
    try:
        cur = await conn.cursor(stream_cursor)  # does no I/O and never waits
        statement = _advance(steps.send, None)
        while statement is not _ENDED:
            if statement is None:
                run.spoiled = True
                statement = _advance(steps.send, _NO_ROWS)  # raises the error behind it
                continue
            try:
                await calls.wait(cur.execute(statement))
                if statement == sql:
                    while True:
                        rows = await calls.wait(cur.fetchmany(run.batch_rows))
                        await calls.give(_rows_of(cur, rows))
                        if len(rows) < run.batch_rows:
                            break
                    result = _STREAMED
                else:
                    result = _setup_result(
                        cur, await calls.wait(cur.fetchall()) if cur.description else []
                    )
            except Exception as error:
                first = first or error
                # No statement may follow, not even a ROLLBACK: the driver would read
                # the rest of the result before it.
                run.spoiled = run.spoiled or statement == sql
                if run.spoiled:
                    raise first
                statement = _advance(steps.throw, error)
            else:
                statement = _advance(steps.send, result)
    except BaseException as error:
        await calls.recover(error)
        raise


def _rows_of(cur: Any, rows: Any) -> Rows:
    if not cur.description:
        raise KaizenError("Query returned no result set", code="INVALID_RESPONSE")
    return dict_rows(cur, rows)


def _setup_result(cur: Any, rows: Any) -> tuple[list[str], Rows]:
    return ([col[0] for col in cur.description], dict_rows(cur, rows)) if rows else _NO_ROWS


# --- Sync runner ----------------------------------------------------------------


class _SyncCalls:
    """Makes the calls of one run on a PyMySQL connection.

    The driver applies its read timeout to each read from the socket. While this
    runs, that timeout is no longer than the budget.
    """

    def __init__(self, run: StreamRun, conn: Any) -> None:
        self._run = run
        self._conn = conn

    def make(self, work: Callable[..., _T], *args: Any) -> _T:
        self._run.check()
        left = self._run.left()
        # Not for every row, because the driver makes a system call for each change.
        if self._conn._read_timeout > left + 1:
            self._conn._read_timeout = left
        try:
            value = work(*args)
        except Exception as error:
            if self._run.left() == 0:
                raise self._run.expired() from error
            raise
        self._run.check()
        return value

    def give(self, batch: Rows) -> None:
        rows = self._run.accept(batch)
        if not rows:
            return
        try:
            value = self._run.on_rows(rows)
            if inspect.isawaitable(value):
                if inspect.iscoroutine(value):
                    value.close()
                raise _refused("on_rows is async. Use the async runner.")
            self._run.check(in_sink=True)
        except BaseException:
            self._run.spoiled = True
            raise


def stream_mysql(
    run: StreamRun, conn: Any, steps: MySQLSteps, sql: str, stream_cursor: Any
) -> None:
    """Stream checked SQL to its natural end on a PyMySQL connection."""
    calls = _SyncCalls(run, conn)
    read_timeout = conn._read_timeout
    first: Exception | None = None
    cur = conn.cursor(stream_cursor)
    try:
        statement = _advance(steps.send, None)
        while statement is not _ENDED:
            if statement is None:
                run.spoiled = True
                statement = _advance(steps.send, _NO_ROWS)  # raises the error behind it
                continue
            try:
                calls.make(cur.execute, statement)
                if statement == sql:
                    _read_rows(run, calls, cur)
                    result = _STREAMED
                else:
                    result = _setup_result(
                        cur, calls.make(cur.fetchall) if cur.description else []
                    )
            except Exception as error:
                first = first or error
                run.spoiled = run.spoiled or statement == sql
                if run.spoiled:
                    raise first
                statement = _advance(steps.throw, error)
            else:
                statement = _advance(steps.send, result)
    except BaseException as error:
        if run.spoiled or not isinstance(error, Exception):
            _close_pymysql(conn)
        raise
    finally:
        conn._read_timeout = read_timeout


def _read_rows(run: StreamRun, calls: _SyncCalls, cur: Any) -> None:
    more = True
    while more:
        rows: list[Any] = []
        while more and len(rows) < run.batch_rows:
            row = calls.make(cur.fetchone)
            more = row is not None
            if more:
                rows.append(row)
        calls.give(_rows_of(cur, rows))


def _close_pymysql(conn: Any) -> None:
    # Closing the cursor first would read the rest of the result. So would the
    # result's finalizer, which prints an error once the connection is closed.
    result = getattr(conn, "_result", None)
    if result is not None:
        result.unbuffered_active = False
    with suppress(Exception):
        conn.close()
