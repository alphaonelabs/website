"""Text of public activities is stored unencrypted; everything else stays encrypted."""

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.helpers import load_worker

worker = load_worker()


class Stmt:
    def __init__(self, db, sql, args=()):
        self.db, self.sql, self.args = db, sql, args

    def bind(self, *args):
        assert len(args) <= 100  # D1's limit
        return Stmt(self.db, self.sql, args)

    async def all(self):
        cur = self.db.execute(self.sql, self.args)
        names = [c[0] for c in cur.description or []]
        return SimpleNamespace(results=[SimpleNamespace(**dict(zip(names, r))) for r in cur.fetchall()])


class DB:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute(
            "CREATE TABLE activities (id TEXT PRIMARY KEY, description TEXT,"
            " learning_objectives TEXT, prerequisites TEXT, status TEXT)")
        self.batches = 0

    def add(self, act_id, description, objectives=None, status="published"):
        self.db.execute("INSERT INTO activities VALUES (?,?,?,NULL,?)", (act_id, description, objectives, status))

    def text(self, act_id):
        return self.db.execute("SELECT description FROM activities WHERE id=?", (act_id,)).fetchone()[0]

    def prepare(self, sql):
        return Stmt(self.db, sql)

    async def batch(self, stmts):
        self.batches += 1
        return [await s.all() for s in stmts]


@pytest.fixture
def env(monkeypatch):
    async def decrypt(value, _key, _secret):
        return "[decryption error]" if "bad" in value else value.replace("v1:", "text of ")

    monkeypatch.setattr(worker, "_public_text_stored", False)
    monkeypatch.setattr(worker, "_get_aes_crypto_key", AsyncMock())
    monkeypatch.setattr(worker, "decrypt_aes_with_key", decrypt)
    monkeypatch.setattr(worker, "encrypt_aes", AsyncMock(return_value="v1:secret"))
    return SimpleNamespace(DB=DB(), ENCRYPTION_KEY="k")


async def test_marked_text_is_read_without_decrypting():
    assert await worker.decrypt_aes("plain:Hello: you", "k") == "Hello: you"
    assert await worker.decrypt_aes_with_key("plain:Hi", None, "k") == "Hi"
    assert await worker._batch_decrypt_aes(["plain:Hi", ""], "k") == {"plain:Hi": "Hi"}


@pytest.mark.parametrize("status,stored", [
    (None, "plain:Hi"), ("published", "plain:Hi"), ("waitlist", "plain:Hi"),
    ("draft", "v1:secret"), ("archived", "v1:secret"),
])
async def test_only_public_activities_are_stored_unencrypted(env, status, stored):
    assert await worker._activity_text("Hi", status, "k") == stored


async def test_existing_public_activities_are_converted(env):
    env.DB.add("a", "v1:A", "v1:goals")
    env.DB.add("waiting", "v1:W", status="waitlist")
    env.DB.add("draft", "v1:D", status="draft")
    env.DB.add("broken", "v1:bad")
    await worker._store_public_text(env)
    assert env.DB.text("a") == "plain:text of A"
    assert env.DB.text("waiting") == "plain:text of W"
    assert env.DB.text("draft") == "v1:D"
    assert env.DB.text("broken") == "v1:bad"
    assert env.DB.db.execute("SELECT learning_objectives FROM activities WHERE id='a'").fetchone()[0] == "plain:text of goals"


async def test_other_texts_are_converted_without_an_encrypted_description(env):
    env.DB.add("none", "", "v1:goals")
    env.DB.add("edited", "plain:new", "v1:goals")
    await worker._store_public_text(env)
    rows = env.DB.db.execute("SELECT description,learning_objectives FROM activities ORDER BY id").fetchall()
    assert rows == [("plain:new", "plain:text of goals"), ("", "plain:text of goals")]


async def test_restoring_the_backup_brings_the_originals_back(env):
    sql = (Path(__file__).parents[1] / "migrations/0024_public_activity_text.sql").read_text()
    env.DB.add("a", "v1:A", "v1:goals")
    env.DB.db.executescript(sql)
    await worker._store_public_text(env)
    assert env.DB.text("a") == "plain:text of A"
    undo = re.search(r"--   (UPDATE[\s\S]*?;)", sql)[1].replace("\n--", "\n")
    env.DB.db.execute(undo)
    assert env.DB.text("a") == "v1:A"


async def test_conversion_works_in_steps_and_then_stops(env):
    for i in range(worker._PUBLIC_TEXT_BATCH + 5):
        env.DB.add(f"a{i}", f"v1:{i}")
    encrypted = "SELECT COUNT(*) FROM activities WHERE description LIKE 'v1:%'"
    for left in (5, 0, 0):
        await worker._store_public_text(env)
        assert env.DB.db.execute(encrypted).fetchone()[0] == left
    assert env.DB.batches == 2


async def test_a_change_made_meanwhile_is_kept(env, monkeypatch):
    env.DB.add("edited", "v1:old")
    env.DB.add("hidden", "v1:H")
    batch = env.DB.batch

    async def late(stmts):
        env.DB.db.execute("UPDATE activities SET description='plain:new' WHERE id='edited'")
        env.DB.db.execute("UPDATE activities SET status='draft' WHERE id='hidden'")
        return await batch(stmts)

    monkeypatch.setattr(env.DB, "batch", late)
    await worker._store_public_text(env)
    assert env.DB.text("edited") == "plain:new"
    assert env.DB.text("hidden") == "v1:H"


async def test_a_failed_conversion_does_not_break_the_list(env, monkeypatch):
    env.DB.add("a", "v1:A")
    monkeypatch.setattr(env.DB, "batch", AsyncMock(side_effect=RuntimeError("busy")))
    await worker._store_public_text(env)
    assert env.DB.text("a") == "v1:A"
