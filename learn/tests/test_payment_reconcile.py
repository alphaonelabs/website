from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from tests.helpers import load_worker

worker = load_worker()

SCHEMA = """
CREATE TABLE users (id TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
CREATE TABLE activity_checkout_sessions (
    stripe_session_id TEXT PRIMARY KEY,
    user_id TEXT,
    status TEXT,
    amount_total INTEGER,
    currency TEXT
);
INSERT INTO users VALUES ('deleted-user', 'deleted:x'), ('active-user', 'hash');
INSERT INTO activity_checkout_sessions VALUES
    ('cs_unpaid',    'deleted-user', 'unpaid',  4500, 'INR'),
    ('cs_pending',   'deleted-user', 'pending',  100, 'USD'),
    ('cs_paid',      'deleted-user', 'paid',     900, 'USD'),
    ('free_paid',    'deleted-user', 'paid',       0, 'USD'),
    ('free_pending', 'deleted-user', 'pending',    0, 'USD'),
    ('cs_active',    'active-user',  'unpaid',     5, 'USD');
"""


class SqliteStatement:
    def __init__(self, conn: sqlite3.Connection, sql: str) -> None:
        self.conn = conn
        self.sql = sql
        self.params: tuple[Any, ...] = ()

    def bind(self, *params: Any) -> "SqliteStatement":
        self.params = params
        return self

    async def run(self) -> SimpleNamespace:
        cursor = self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return SimpleNamespace(meta=SimpleNamespace(changes=cursor.rowcount))

    async def first(self) -> SimpleNamespace | None:
        row = self.conn.execute(self.sql, self.params).fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    async def all(self) -> SimpleNamespace:
        rows = self.conn.execute(self.sql, self.params).fetchall()
        return SimpleNamespace(results=[SimpleNamespace(**dict(r)) for r in rows])


class SqliteD1:
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def prepare(self, sql: str) -> SqliteStatement:
        return SqliteStatement(self.conn, sql)


class FailingRecordDB(SqliteD1):
    """Fails only when the exception-recording statement is prepared."""

    def prepare(self, sql: str) -> SqliteStatement:
        if sql == worker._RECONCILE_OPEN_SESSIONS_SQL:
            raise RuntimeError("insert failed")
        return super().prepare(sql)


class BrokenDB:
    def prepare(self, sql: str) -> "BrokenDB":
        return self

    def bind(self, *params: Any) -> "BrokenDB":
        return self

    async def run(self) -> None:
        raise RuntimeError("db down")


def _exception_rows(db: SqliteD1) -> dict[str, dict[str, Any]]:
    return {
        r["stripe_session_id"]: dict(r)
        for r in db.conn.execute("SELECT * FROM payment_exceptions")
    }


def _session_ids(db: SqliteD1) -> set[str]:
    return {
        r["stripe_session_id"]
        for r in db.conn.execute("SELECT stripe_session_id FROM activity_checkout_sessions")
    }


@pytest.mark.asyncio
async def test_reconcile_records_open_sessions_of_deleted_owners_and_purges_copies() -> None:
    db = SqliteD1()  # payment_exceptions does not exist yet: reconcile must create it

    recorded = await worker.reconcile_deleted_owner_payments(SimpleNamespace(DB=db))

    assert recorded == 2
    rows = _exception_rows(db)
    assert set(rows) == {"cs_unpaid", "cs_pending"}
    assert rows["cs_unpaid"]["amount_total"] == 4500
    assert rows["cs_unpaid"]["currency"] == "INR"
    assert rows["cs_unpaid"]["reason"] == "open_session_at_deletion"
    # Every local session of the deleted account is gone; the active user's is untouched.
    assert _session_ids(db) == {"cs_active"}


@pytest.mark.asyncio
async def test_reconcile_is_idempotent() -> None:
    db = SqliteD1()
    env = SimpleNamespace(DB=db)

    assert await worker.reconcile_deleted_owner_payments(env) == 2
    assert await worker.reconcile_deleted_owner_payments(env) == 0

    assert len(_exception_rows(db)) == 2
    assert _session_ids(db) == {"cs_active"}


@pytest.mark.asyncio
async def test_reconcile_does_not_reopen_resolved_exceptions() -> None:
    db = SqliteD1()
    db.conn.execute(worker._PAYMENT_EXCEPTIONS_DDL)
    db.conn.execute(
        "INSERT INTO payment_exceptions"
        " (id, stripe_session_id, amount_total, currency, reason, resolved_at, resolution)"
        " VALUES ('x', 'cs_unpaid', 4500, 'INR', 'open_session_at_deletion', '2026-12-01', 'refunded')"
    )
    db.conn.commit()

    recorded = await worker.reconcile_deleted_owner_payments(SimpleNamespace(DB=db))

    assert recorded == 1  # only cs_pending is new
    rows = _exception_rows(db)
    assert rows["cs_unpaid"]["resolution"] == "refunded"
    assert rows["cs_unpaid"]["resolved_at"] == "2026-12-01"
    assert "cs_unpaid" not in _session_ids(db)  # local copy still purged


@pytest.mark.asyncio
async def test_reconcile_keeps_sessions_when_recording_fails() -> None:
    db = FailingRecordDB()

    recorded = await worker.reconcile_deleted_owner_payments(SimpleNamespace(DB=db))

    assert recorded == 0
    # Nothing may be purged when the durable copy was not written.
    assert _session_ids(db) == {
    "cs_unpaid",
    "cs_pending",
    "cs_paid",
    "free_paid",
    "free_pending",
    "cs_active",
}


@pytest.mark.asyncio
async def test_reconcile_never_raises_when_the_database_fails() -> None:
    assert await worker.reconcile_deleted_owner_payments(SimpleNamespace(DB=BrokenDB())) == 0