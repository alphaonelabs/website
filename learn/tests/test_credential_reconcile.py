
import sqlite3
from types import SimpleNamespace

import pytest

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()


SCHEMA = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
);

CREATE TABLE credentials (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    status TEXT NOT NULL,
    status_list_index INTEGER,
    revoked_at TEXT,
    revoked_reason TEXT
);

INSERT INTO users VALUES
    ('deleted-user', 'deleted:anonymized'),
    ('active-user', 'normal-hash');

INSERT INTO credentials VALUES
    ('deleted-credential', 'deleted-user', 'active', 10, NULL, NULL),
    ('active-credential', 'active-user', 'active', 11, NULL, NULL),
    ('already-revoked', 'active-user', 'revoked', 12, '2026-12-01', 'manual');
"""


class SqliteD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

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

    async def first(self):
        row = self.conn.execute(self.sql, self.params).fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    async def all(self):
        rows = self.conn.execute(self.sql, self.params).fetchall()
        return SimpleNamespace(
            results=[SimpleNamespace(**dict(row)) for row in rows]
        )

    async def run(self):
        cursor = self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return SimpleNamespace(
            meta=SimpleNamespace(changes=cursor.rowcount)
        )


@pytest.mark.asyncio
async def test_reconcile_revokes_only_deleted_owners():
    db = SqliteD1()
    env = SimpleNamespace(DB=db)

    changed = await worker.reconcile_deleted_owner_credentials(env)

    assert changed == 1

    rows = {
        row["id"]: dict(row)
        for row in db.conn.execute("SELECT * FROM credentials").fetchall()
    }

    deleted = rows["deleted-credential"]
    assert deleted["status"] == "revoked"
    assert deleted["revoked_at"] is not None
    assert deleted["revoked_reason"] == "account_deleted"

    active = rows["active-credential"]
    assert active["status"] == "active"
    assert active["revoked_at"] is None
    assert active["revoked_reason"] is None

    already_revoked = rows["already-revoked"]
    assert already_revoked["status"] == "revoked"
    assert already_revoked["revoked_reason"] == "manual"


def test_status_list_query_includes_deleted_owner_index():
    db = SqliteD1()

    sql = (
        "SELECT c.status_list_index FROM credentials c"
        " WHERE c.status_list_index IS NOT NULL"
        " AND (c.status='revoked' OR " + worker._OWNER_DELETED_SQL + ")"
    )

    rows = db.conn.execute(sql).fetchall()
    indexes = {row["status_list_index"] for row in rows}

    assert indexes == {10, 12}


@pytest.mark.asyncio
async def test_public_json_verification_returns_410_for_deleted_owner():
    row = MockRow(
        id="A" * 22,
        credential_jws="placeholder",
        kid="k1",
        status="active",
        issued_at="2026-12-01T00:00:00Z",
        owner_deleted=1,
    )

    env = make_env(db=MockDB([make_stmt(first=row)]))
    env.SENTRY_DSN = ""
    env.CREDENTIAL_ISSUER_URL = "https://learn.example.org"
    env.CREDENTIAL_PUBLIC_JWKS = "[]"

    request = MockRequest(
        method="GET",
        url=f"http://localhost/credentials/{row.id}.json",
        headers={},
    )

    response = await worker.api_get_credential(
        request, env, row.id, ".json"
    )

    assert response.status == 410
