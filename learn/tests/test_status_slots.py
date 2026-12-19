import sqlite3
from types import SimpleNamespace

import pytest

import open_badges as ob

SCHEMA = """
CREATE TABLE credentials (id TEXT PRIMARY KEY, status_list_index INTEGER);
CREATE TABLE status_list_slots (
    idx INTEGER PRIMARY KEY AUTOINCREMENT,
    credential_id TEXT NOT NULL UNIQUE,
    reserved_at TEXT NOT NULL DEFAULT (datetime('now')));
"""


class _Bound:
    def __init__(self, conn, sql, args): self.conn, self.sql, self.args = conn, sql, args

    def _row(self):
        cur = self.conn.execute(self.sql, self.args)
        row = cur.fetchone()
        self.conn.commit()
        return SimpleNamespace(**dict(row)) if row else None

    async def first(self): return self._row()
    async def run(self): self._row()


class _Stmt:
    def __init__(self, conn, sql): self.conn, self.sql = conn, sql
    def bind(self, *args): return _Bound(self.conn, self.sql, args)


class SqlD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def prepare(self, sql): return _Stmt(self.conn, sql)


async def test_first_slot_is_zero_and_indexes_increase():
    db = SqlD1()
    assert [await ob._allocate_status_index(db, t) for t in ("a", "b", "c")] == [0, 1, 2]


async def test_every_bit_is_usable_then_full(monkeypatch):
    monkeypatch.setattr(ob, "STATUS_LIST_SIZE", 3)
    db = SqlD1()
    assert [await ob._allocate_status_index(db, t) for t in "abc"] == [0, 1, 2]
    with pytest.raises(ValueError):
        await ob._allocate_status_index(db, "d")
    assert db.conn.execute("SELECT COUNT(*) FROM status_list_slots").fetchone()[0] == 3


async def test_released_slot_is_reused():
    db = SqlD1()
    assert await ob._allocate_status_index(db, "a") == 0
    await ob._release_status_slot(db, 0, "a")
    assert await ob._allocate_status_index(db, "b") == 0
    assert db.conn.execute("SELECT COUNT(*) FROM status_list_slots").fetchone()[0] == 1


async def test_in_flight_reservation_is_not_stolen():
    db = SqlD1()
    assert await ob._allocate_status_index(db, "a") == 0
    assert await ob._allocate_status_index(db, "b") == 1


async def test_slot_used_by_a_credential_is_never_reclaimed():
    db = SqlD1()
    assert await ob._allocate_status_index(db, "a") == 0
    db.conn.execute("INSERT INTO credentials VALUES ('a', 0)")
    await ob._release_status_slot(db, 0, "a")          # must not make it reclaimable
    assert await ob._allocate_status_index(db, "b") == 1