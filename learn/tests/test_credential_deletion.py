from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from typing import Any, Sequence

from tests.helpers import MockRequest, load_worker, make_env

worker = load_worker()

UNLINK_SQL = "UPDATE credentials SET user_id=NULL, certificate_id=NULL WHERE user_id=?"
ENROLLMENTS_SQL = "DELETE FROM enrollments WHERE user_id=?"
CART_ITEMS_SQL = "DELETE FROM activity_cart_items WHERE cart_id=?"
CART_LOOKUP_SQL = "SELECT id FROM activity_carts WHERE user_id=?"
RECORD_PAYMENT_EXCEPTIONS_SQL = worker._RECORD_OPEN_SESSIONS_SQL

Args = tuple[Any, ...]


def is_write(sql: str) -> bool:
    return not sql.lstrip().upper().startswith("SELECT")


class _Bound:
    def __init__(self, db: "_DB", sql: str, args: Args) -> None:
        self.db, self.sql, self.args = db, sql, args

    async def run(self) -> SimpleNamespace:
        return await self.db.execute(self.sql, self.args)

    async def all(self) -> SimpleNamespace:
        return await self.db.execute(self.sql, self.args)


class _Stmt:
    def __init__(self, db: "_DB", sql: str) -> None:
        self.db, self.sql = db, sql

    def bind(self, *args: Any) -> _Bound:
        return _Bound(self.db, self.sql, args)


class _DB:
    def __init__(
        self,
        *,
        batch_error: str | None = None,
        missing_table: str | None = None,
        fail_cart_lookup: bool = False,
        carts: bool = False,
        fail_sql: str | None = None,
        fail_payments: bool = False,
    ) -> None:
        self.batch_error = batch_error
        self.missing_table = missing_table
        self.fail_cart_lookup = fail_cart_lookup
        self.carts = carts
        self.fail_sql = fail_sql
        self.fail_payments = fail_payments
        self.events: list[tuple[Any, ...]] = []
        self.cart_lookups: list[Args] = []
        self.batch_attempts: list[list[tuple[str, Args]]] = []

    def prepare(self, sql: str) -> _Stmt:
        return _Stmt(self, sql)

    async def execute(self, sql: str, args: Args) -> SimpleNamespace:
        self.events.append(("exec", sql, args))
        if sql == CART_LOOKUP_SQL:
            self.cart_lookups.append(args)
            if self.fail_cart_lookup:
                raise RuntimeError("cart lookup failed")
            return SimpleNamespace(results=[SimpleNamespace(id="cart-1")] if self.carts else [])
        if self.fail_sql and sql.startswith(self.fail_sql):
            raise RuntimeError("cleanup failed")
        return SimpleNamespace(results=[], meta={"changes": 1})

    async def batch(self, stmts: Sequence[_Bound]) -> None:
        payload = [(s.sql, s.args) for s in stmts]
        self.batch_attempts.append(payload)
        if self.fail_payments and any(
            sql == RECORD_PAYMENT_EXCEPTIONS_SQL
            for sql, _ in payload
        ):

            raise RuntimeError("payment_exceptions write failed")
        # Simulate a specific missing table.
        if self.missing_table and any(
            self.missing_table in sql for sql, _ in payload
        ):
            raise RuntimeError(f"no such table: {self.missing_table}")

        # Preserve the existing credentials-table failure behavior.
        if self.batch_error:
            has_unlink = any(sql == UNLINK_SQL for sql, _ in payload)
            if has_unlink or "credentials" not in self.batch_error:
                raise RuntimeError(self.batch_error)

        self.events.append(("batch", payload))

    def writes(self) -> list[str]:
        out: list[str] = []
        for e in self.events:
            if e[0] == "exec" and is_write(e[1]):
                out.append(e[1])
            elif e[0] == "batch":
                out.extend(sql for sql, _ in e[1])
        return out


def _delete_request() -> MockRequest:
    token = worker.create_token("u1", "someone", "member", "test-jwt-secret")
    return MockRequest(
        method="DELETE",
        url="http://localhost/api/profile",
        headers={"Authorization": "Bearer " + token},
        body=json.dumps({"confirmation": "DELETE"}),
    )


async def _delete(db: _DB) -> Any:
    env = make_env(db=db)
    env.SENTRY_DSN = ""
    return await worker.api_delete_account(_delete_request(), env)


async def test_critical_changes_commit_in_one_batch_before_any_other_write() -> None:
    db = _DB(carts=True)
    resp = await _delete(db)
    assert resp.status == 200

    assert len(db.batch_attempts) == 1
    ensure, record, revoke, unlink, enrollments, anonymize = db.batch_attempts[0]
    assert ensure == (worker._PAYMENT_EXCEPTIONS_DDL, ())
    assert record == (RECORD_PAYMENT_EXCEPTIONS_SQL, ("u1",))

    assert revoke[0].startswith("UPDATE credentials SET status='revoked'")
    assert revoke[1] == ("u1",)

    assert unlink == (UNLINK_SQL, ("u1",))
    assert enrollments == (ENROLLMENTS_SQL, ("u1",))

    assert anonymize[0].startswith("UPDATE users SET username_hash")
    assert anonymize[1][-1] == "u1"

    batch_idx = next(i for i, e in enumerate(db.events) if e[0] == "batch")
    assert [e for e in db.events[:batch_idx] if e[0] == "exec" and is_write(e[1])] == []

    cart_delete = next(i for i, e in enumerate(db.events) if e[0] == "exec" and e[1] == CART_ITEMS_SQL)
    assert cart_delete > batch_idx
    assert db.events[cart_delete][2] == ("cart-1",)
    assert ENROLLMENTS_SQL not in [e[1] for e in db.events if e[0] == "exec"]


async def test_batch_failure_changes_nothing_and_aborts() -> None:
    db = _DB(batch_error="disk I/O error")
    resp = await _delete(db)
    assert resp.status == 500
    assert len(db.batch_attempts) == 2          # the injected error was actually hit
    assert db.writes() == []                    # nothing committed, nothing executed


async def test_cart_lookup_failure_aborts_before_any_change() -> None:
    db = _DB(fail_cart_lookup=True)
    resp = await _delete(db)
    assert resp.status == 500
    assert db.cart_lookups == [("u1",)]         # the lookup itself raised
    assert db.batch_attempts == []
    assert db.writes() == []

async def test_missing_credentials_table_retries_without_unlink() -> None:
    db = _DB(batch_error="no such table: credentials")
    resp = await _delete(db)

    assert resp.status == 200
    assert len(db.batch_attempts) == 2

    first = db.batch_attempts[0]
    assert len(first) == 6

    assert first[0] == (worker._PAYMENT_EXCEPTIONS_DDL, ())
    assert first[1] == (RECORD_PAYMENT_EXCEPTIONS_SQL, ("u1",))
    assert first[2][0].startswith(
        "UPDATE credentials SET status='revoked'"
    )
    assert first[2][1] == ("u1",)
    assert first[3] == (UNLINK_SQL, ("u1",))
    assert first[4] == (ENROLLMENTS_SQL, ("u1",))
    assert first[5][0].startswith("UPDATE users SET username_hash")

    second = db.batch_attempts[1]
    assert len(second) == 4

    assert second[0] == (worker._PAYMENT_EXCEPTIONS_DDL, ())
    assert second[1] == (RECORD_PAYMENT_EXCEPTIONS_SQL, ("u1",))
    assert second[2] == (ENROLLMENTS_SQL, ("u1",))
    assert second[3][0].startswith("UPDATE users SET username_hash")

    assert all(sql != UNLINK_SQL for sql, _ in second)


async def test_payment_exceptions_table_is_created_inside_the_deletion_batch() -> None:
    db = _DB(carts=True)
    resp = await _delete(db)
    assert resp.status == 200
    first = db.batch_attempts[0]
    assert first[0] == (worker._PAYMENT_EXCEPTIONS_DDL, ())
    assert first[1] == (RECORD_PAYMENT_EXCEPTIONS_SQL, ("u1",))

async def test_payment_exceptions_failure_preserves_sessions_and_deletes_account() -> None:
    db = _DB(missing_table="payment_exceptions", carts=True)

    resp = await _delete(db)

    assert resp.status == 200
    assert len(db.batch_attempts) == 2

    # First attempt includes payment preservation and fails.
    first = db.batch_attempts[0]
    assert first[0] == (worker._PAYMENT_EXCEPTIONS_DDL, ())
    assert first[1] == (RECORD_PAYMENT_EXCEPTIONS_SQL, ("u1",))

    # Second attempt retries only the core account-deletion operations.
    second = db.batch_attempts[1]
    assert all(
        sql not in (
            worker._PAYMENT_EXCEPTIONS_DDL,
            RECORD_PAYMENT_EXCEPTIONS_SQL,
        )
        for sql, _ in second
    )

    assert any(sql.startswith("UPDATE users SET username_hash") for sql, _ in second)

    # Payment-related cart and checkout data must remain untouched.
    executed_sql = [
        event[1]
        for event in db.events
        if event[0] == "exec"
    ]
    assert CART_ITEMS_SQL not in executed_sql
    assert "DELETE FROM activity_carts WHERE user_id=?" not in executed_sql
    assert "DELETE FROM activity_checkout_sessions WHERE user_id=?" not in executed_sql

async def test_other_missing_table_is_not_swallowed() -> None:
    db = _DB(batch_error="no such table: enrollments")
    resp = await _delete(db)
    assert resp.status == 500
    assert len(db.batch_attempts) == 2
    assert db.writes() == []


async def test_cleanup_failure_after_commit_does_not_fail_the_deletion() -> None:
    db = _DB(carts=True, fail_sql="DELETE FROM activity_cart_items")
    resp = await _delete(db)
    assert resp.status == 200
    assert len(db.batch_attempts) == 1
    execs = [(e[1], e[2]) for e in db.events if e[0] == "exec"]
    failed = execs.index((CART_ITEMS_SQL, ("cart-1",)))
    later = execs[failed + 1:]

    assert ("DELETE FROM user_profiles WHERE user_id=?", ("u1",)) in later
    assert (
        "UPDATE activities SET status='archived' WHERE host_id=? AND status <> 'archived'",
        ("u1",),
    ) in later


def _enroll_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, password_hash TEXT);
        CREATE TABLE enrollments (
            id TEXT PRIMARY KEY, activity_id TEXT, user_id TEXT,
            role TEXT, status TEXT DEFAULT 'active', UNIQUE (activity_id, user_id));
        INSERT INTO users VALUES ('active', 'abc'), ('gone', 'deleted:xyz');
        """
    )
    return conn


def test_join_insert_is_skipped_for_a_deleted_account() -> None:
    conn = _enroll_db()
    for uid, expected in (("active", 1), ("gone", 0)):
        cur = conn.execute(worker._JOIN_ENROLL_SQL, ("e-" + uid, "a1", uid, "participant", uid))
        assert cur.rowcount == expected


def test_checkout_insert_is_skipped_for_a_deleted_account() -> None:
    conn = _enroll_db()
    for uid, expected in (("active", 1), ("gone", 0)):
        cur = conn.execute(
            worker._CHECKOUT_ENROLL_SQL, ("e-" + uid, "a1", uid, "participant", "active", uid)
        )
        assert cur.rowcount == expected

def test_production_password_updates_skip_deleted_accounts() -> None:
    for sql in (worker._RESET_PASSWORD_SQL, worker._CHANGE_PASSWORD_SQL):
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(
                "CREATE TABLE users (id TEXT PRIMARY KEY, password_hash TEXT, email_verified INTEGER);"
                "INSERT INTO users VALUES ('active','old',0), ('gone','deleted:xyz',0);"
            )
            assert conn.execute(sql, ("new", "active")).rowcount == 1
            assert conn.execute(sql, ("new", "gone")).rowcount == 0
            assert conn.execute(
                "SELECT password_hash FROM users WHERE id='gone'"
            ).fetchone()[0] == "deleted:xyz"
        finally:
            conn.close()

def test_mark_paid_updates_an_active_account():
    conn = _checkout_db()
    try:
        assert _mark_paid(conn) == 1

        status = conn.execute(
            "SELECT status FROM activity_checkout_sessions"
            " WHERE stripe_session_id=?",
            ("cs_test",),
        ).fetchone()[0]

        assert status == "paid"
    finally:
        conn.close()

def _checkout_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            password_hash TEXT
        );

        CREATE TABLE activity_checkout_sessions (
            stripe_session_id TEXT PRIMARY KEY,
            user_id TEXT,
            owner_kind TEXT,
            status TEXT,
            completed_at TEXT,
            amount_total INTEGER
        );

        INSERT INTO users VALUES ('active', 'abc');

        INSERT INTO activity_checkout_sessions
            (stripe_session_id, user_id, owner_kind, status, amount_total)
        VALUES
            ('cs_test', 'active', 'user', 'pending', 0);
        """
    )
    return conn

def _mark_paid(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        worker._MARK_CHECKOUT_PAID_SQL,
        (3500, "cs_test", "active", "active"),
    )
    return cur.rowcount

async def test_payment_insert_failure_preserves_sessions_and_deletes_account() -> None:
    db = _DB(fail_payments=True, carts=True)

    resp = await _delete(db)

    assert resp.status == 200
    assert len(db.batch_attempts) == 2

    first = db.batch_attempts[0]
    assert any(sql == RECORD_PAYMENT_EXCEPTIONS_SQL for sql, _ in first)

    second = db.batch_attempts[1]
    assert all(
        sql != RECORD_PAYMENT_EXCEPTIONS_SQL
        and sql != worker._PAYMENT_EXCEPTIONS_DDL
        for sql, _ in second
    )

    executed_sql = [
        event[1]
        for event in db.events
        if event[0] == "exec"
    ]
    assert CART_ITEMS_SQL not in executed_sql
    assert "DELETE FROM activity_carts WHERE user_id=?" not in executed_sql
    assert "DELETE FROM activity_checkout_sessions WHERE user_id=?" not in executed_sql