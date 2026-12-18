
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import load_worker


worker = load_worker()

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "0018_payment_exceptions.sql"
)


class SqliteD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(MIGRATION.read_text(encoding="utf-8"))

    def prepare(self, sql):
        return SqliteStatement(self.conn, sql)


class SqliteStatement:
    def __init__(self, conn, sql):
        self.conn = conn
        self.sql = sql
        self.params = ()

    def bind(self, *params):
        self.params = params
        return self

    async def run(self):
        cursor = self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return SimpleNamespace(
            meta=SimpleNamespace(changes=cursor.rowcount)
        )

    async def first(self):
        row = self.conn.execute(self.sql, self.params).fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    async def all(self):
        rows = self.conn.execute(self.sql, self.params).fetchall()
        return SimpleNamespace(
            results=[SimpleNamespace(**dict(row)) for row in rows]
        )


@pytest.fixture
def db():
    database = SqliteD1()
    yield database
    database.conn.close()


def test_migration_creates_expected_schema(db):
    columns = {
        row["name"]
        for row in db.conn.execute("PRAGMA table_info(payment_exceptions)")
    }

    assert columns == {
        "id",
        "stripe_session_id",
        "amount_total",
        "currency",
        "reason",
        "created_at",
        "resolved_at",
        "resolution",
    }

    assert not {"user_id", "email", "name"} & columns


def test_open_sessions_are_recorded_for_unpaid_cs_sessions_only():
    conn = sqlite3.connect(":memory:")

    try:
        conn.executescript(MIGRATION.read_text(encoding="utf-8"))

        conn.executescript("""
            CREATE TABLE activity_checkout_sessions (
                stripe_session_id TEXT,
                user_id TEXT,
                status TEXT,
                amount_total INTEGER,
                currency TEXT
            );

            INSERT INTO activity_checkout_sessions VALUES
                ('cs_unpaid','u1','unpaid',4500,'INR'),
                ('cs_pending','u1','pending',100,'USD'),
                ('cs_paid','u1','paid',1,'USD'),
                ('free_x','u1','paid',0,'USD'),
                ('cs_other','u2','unpaid',5,'USD');
        """)

        for _ in range(2):
            conn.execute(worker._RECORD_OPEN_SESSIONS_SQL, ("u1",))

        ids = {
            row[0]
            for row in conn.execute(
                "SELECT stripe_session_id FROM payment_exceptions"
            )
        }

        assert ids == {"cs_unpaid", "cs_pending"}

    finally:
        conn.close()


def test_ddl_and_migration_define_the_same_payment_exceptions_columns():
    ddl = next(
        s for s in worker._DDL
        if "TABLE IF NOT EXISTS payment_exceptions" in s
    )

    a = sqlite3.connect(":memory:")
    b = sqlite3.connect(":memory:")

    try:
        a.execute(ddl)
        b.executescript(MIGRATION.read_text(encoding="utf-8"))

        def get_columns(conn):
            return [
                row[1:3]
                for row in conn.execute("PRAGMA table_info(payment_exceptions)")
            ]

        assert get_columns(a) == get_columns(b)
    finally:
        a.close()
        b.close()


def test_stripe_session_id_must_be_unique(db):
    sql = (
        "INSERT INTO payment_exceptions "
        "(id, stripe_session_id, amount_total, currency, reason) "
        "VALUES (?, ?, ?, ?, ?)"
    )

    db.conn.execute(
        sql,
        ("exc-1", "cs_test_1", 4500, "INR", "paid_for_inactive_account"),
    )

    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            sql,
            ("exc-2", "cs_test_1", 4500, "INR", "another_reason"),
        )


@pytest.mark.asyncio
async def test_record_payment_exception_persists_data(db):
    result = await worker._record_payment_exception(
        SimpleNamespace(DB=db),
        "cs_test_2",
        4500,
        "inr",
        "paid_for_inactive_account",
    )

    assert result == "recorded"

    row = await db.prepare(
        "SELECT * FROM payment_exceptions WHERE stripe_session_id=?"
    ).bind("cs_test_2").first()

    assert row is not None
    assert row.amount_total == 4500
    assert row.currency == "INR"
    assert row.reason == "paid_for_inactive_account"


@pytest.mark.asyncio
async def test_recording_same_unresolved_session_does_not_duplicate(db):
    env = SimpleNamespace(DB=db)

    first = await worker._record_payment_exception(
        env, "cs_test_3", 4500, "inr", "open_session_at_deletion"
    )
    second = await worker._record_payment_exception(
        env, "cs_test_3", 5000, "usd", "paid_for_inactive_account"
    )

    assert first == "recorded"
    assert second == "recorded"

    rows = await db.prepare(
        "SELECT * FROM payment_exceptions WHERE stripe_session_id=?"
    ).bind("cs_test_3").all()

    assert len(rows.results) == 1
    assert rows.results[0].amount_total == 5000
    assert rows.results[0].currency == "USD"
    assert rows.results[0].reason == "paid_for_inactive_account"


@pytest.mark.asyncio
async def test_recording_resolved_session_does_not_claim_success(db):
    env = SimpleNamespace(DB=db)

    await worker._record_payment_exception(
        env, "cs_test_4", 4500, "inr", "paid_for_inactive_account"
    )

    await db.prepare(
        "UPDATE payment_exceptions "
        "SET resolved_at=datetime('now'), resolution='refunded' "
        "WHERE stripe_session_id=?"
    ).bind("cs_test_4").run()

    result = await worker._record_payment_exception(
        env, "cs_test_4", 5000, "usd", "paid_for_inactive_account"
    )

    assert result == "already_resolved"

    row = await db.prepare(
        "SELECT * FROM payment_exceptions WHERE stripe_session_id=?"
    ).bind("cs_test_4").first()

    assert row.resolution == "refunded"
    assert row.amount_total == 4500


@pytest.mark.asyncio
async def test_not_paid_exception_is_reopened_by_a_later_payment(db):
    env = SimpleNamespace(DB=db)
    await worker._record_payment_exception(env, "cs_test_5", 4500, "inr", "open_session_at_deletion")
    await db.prepare(
        "UPDATE payment_exceptions SET resolved_at=datetime('now'), resolution='not_paid'"
        " WHERE stripe_session_id=?"
    ).bind("cs_test_5").run()

    result = await worker._record_payment_exception(
        env, "cs_test_5", 4500, "inr", "paid_for_inactive_account"
    )

    assert result == "recorded"
    row = await db.prepare(
        "SELECT * FROM payment_exceptions WHERE stripe_session_id=?"
    ).bind("cs_test_5").first()
    assert row.resolved_at is None
    assert row.resolution is None
    assert row.reason == "paid_for_inactive_account"


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["refunded", "fulfilled_manually"])
async def test_refunded_and_manual_exceptions_stay_closed(db, resolution):
    env = SimpleNamespace(DB=db)
    await worker._record_payment_exception(env, "cs_test_6", 4500, "inr", "paid_for_inactive_account")
    await db.prepare(
        "UPDATE payment_exceptions SET resolved_at=datetime('now'), resolution=?"
        " WHERE stripe_session_id=?"
    ).bind(resolution, "cs_test_6").run()

    result = await worker._record_payment_exception(
        env, "cs_test_6", 9999, "usd", "paid_for_inactive_account"
    )

    assert result == "already_resolved"
    row = await db.prepare(
        "SELECT * FROM payment_exceptions WHERE stripe_session_id=?"
    ).bind("cs_test_6").first()
    assert row.resolution == resolution
    assert row.amount_total == 4500
