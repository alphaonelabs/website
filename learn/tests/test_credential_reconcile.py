from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()

SCHEMA = """
CREATE TABLE users (id TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
CREATE TABLE credentials (
    id TEXT PRIMARY KEY, user_id TEXT, status TEXT NOT NULL,
    status_list_index INTEGER, revoked_at TEXT, revoked_reason TEXT
);
INSERT INTO users VALUES ('deleted-user', 'deleted:anonymized'), ('active-user', 'normal-hash');
INSERT INTO credentials VALUES
    ('deleted-credential', 'deleted-user', 'active', 10, NULL, NULL),
    ('active-credential', 'active-user', 'active', 11, NULL, NULL),
    ('already-revoked', 'active-user', 'revoked', 12, '2026-12-01', 'manual'),
    ('revoked-deleted-owner', 'deleted-user', 'revoked', 13, '2026-12-02', 'learner_request');
"""


class SqliteStatement:
    def __init__(self, conn: sqlite3.Connection, sql: str) -> None:
        self.conn = conn
        self.sql = sql
        self.params: tuple[Any, ...] = ()

    def bind(self, *params: Any) -> "SqliteStatement":
        self.params = params
        return self

    async def first(self) -> SimpleNamespace | None:
        row = self.conn.execute(self.sql, self.params).fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    async def all(self) -> SimpleNamespace:
        rows = self.conn.execute(self.sql, self.params).fetchall()
        return SimpleNamespace(results=[SimpleNamespace(**dict(r)) for r in rows])

    async def run(self) -> SimpleNamespace:
        cursor = self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return SimpleNamespace(meta=SimpleNamespace(changes=cursor.rowcount))


class SqliteD1:
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def prepare(self, sql: str) -> SqliteStatement:
        return SqliteStatement(self.conn, sql)


def _rows(db: SqliteD1) -> dict[str, dict[str, Any]]:
    return {r["id"]: dict(r) for r in db.conn.execute("SELECT * FROM credentials")}


@pytest.mark.asyncio
async def test_reconcile_revokes_only_active_credentials_of_deleted_owners() -> None:
    db = SqliteD1()
    changed = await worker.reconcile_deleted_owner_credentials(SimpleNamespace(DB=db))
    assert changed == 1

    rows = _rows(db)
    assert rows["deleted-credential"]["status"] == "revoked"
    assert rows["deleted-credential"]["revoked_reason"] == "account_deleted"
    assert rows["deleted-credential"]["revoked_at"] is not None

    assert rows["active-credential"]["status"] == "active"
    assert rows["active-credential"]["revoked_at"] is None

    assert rows["already-revoked"]["revoked_reason"] == "manual"

    # Already revoked, owned by a deleted user: must keep its original reason and time.
    kept = rows["revoked-deleted-owner"]
    assert kept["revoked_reason"] == "learner_request"
    assert kept["revoked_at"] == "2026-12-02"


@pytest.mark.asyncio
async def test_status_list_query_includes_deleted_owners_and_revoked_credentials() -> None:
    db = SqliteD1()
    res = await db.prepare(worker._REVOKED_STATUS_INDEXES_SQL).all()
    # 10 is still 'active' but its owner is deleted, so this fails if that condition is removed.
    assert {r.status_list_index for r in res.results} == {10, 12, 13}


@pytest.mark.asyncio
async def test_public_json_verification_returns_410_for_deleted_owner() -> None:
    row = MockRow(
        id="A" * 22, credential_jws="placeholder", kid="k1", status="active",
        issued_at="2026-12-01T00:00:00Z", owner_deleted=1,
    )
    env = make_env(db=MockDB([make_stmt(first=row)]))
    env.SENTRY_DSN = ""
    env.CREDENTIAL_ISSUER_URL = "https://learn.example.org"
    env.CREDENTIAL_PUBLIC_JWKS = "[]"
    request = MockRequest(method="GET", url=f"http://localhost/credentials/{row.id}.json", headers={})

    response = await worker.api_get_credential(request, env, row.id, ".json")
    assert response.status == 410