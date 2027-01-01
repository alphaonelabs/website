import asyncio, importlib.util, json, sqlite3, sys
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


class Resp:
    def __init__(self, body="", status=200, headers=None, **_):
        self.body, self.status, self.headers = body, status, headers or {}


def _load_worker():
    """Load worker.py with fake Cloudflare modules, then restore sys.modules."""
    workers = ModuleType("workers")
    workers.Response, workers.DurableObject = Resp, object
    ffi = ModuleType("pyodide.ffi")
    ffi.to_js = lambda value, **_: value
    fakes = {"js": MagicMock(), "workers": workers, "pyodide": ModuleType("pyodide"), "pyodide.ffi": ffi}
    with patch.dict(sys.modules, fakes):
        spec = importlib.util.spec_from_file_location("worker_fs", ROOT / "src" / "worker.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


w = _load_worker()

class Stmt:
    def __init__(self, con, sql, args=()):
        self.con, self.sql, self.args = con, sql, args

    def bind(self, *args):
        return Stmt(self.con, self.sql, args)

    async def all(self):
        return NS(results=[NS(**dict(r)) for r in self.con.execute(self.sql, self.args)])

    async def first(self):
        rows = (await self.all()).results
        return rows[0] if rows else None

    async def run(self):
        self.con.execute(self.sql, self.args)


class DB:
    def __init__(self, con):
        self.con = con

    def prepare(self, sql):
        return Stmt(self.con, sql)

    async def batch(self, stmts):
        self.con.execute("SAVEPOINT batch")
        try:
            for s in stmts:
                await s.run()
        except Exception:
            self.con.execute("ROLLBACK TO batch")
            raise
        finally:
            self.con.execute("RELEASE batch")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(w, "Response", Resp)
    w._AUTH_RATE_LIMIT_STATE.clear()
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("CREATE TABLE users (id TEXT PRIMARY KEY, role TEXT, is_staff INTEGER, password_hash TEXT)")
    con.executemany("INSERT INTO users VALUES (?,?,?,'x')", [("a", "", 0), ("b", "", 0), ("adm", "", 1)])
    for path in sorted((ROOT / "migrations").glob("*_feature_suggestion*.sql")):
        con.executescript(path.read_text())
    return NS(DB=DB(con), JWT_SECRET="s", ENCRYPTION_KEY="k")


def call(fn, env, *extra, user=None, method="GET", body=None, query=""):
    headers = {"CF-Connecting-IP": "1.1.1.1"}
    if user:
        headers["Authorization"] = "Bearer " + w.create_token(user, user, "member", "s")

    async def text():
        return json.dumps(body or {})

    req = NS(headers=headers, method=method, url="https://x/api" + query, text=text)
    res = asyncio.run(fn(req, env, *extra))
    return res.status, json.loads(res.body)


GOOD = {"title": "Dark calendar", "description": "Make the calendar darker", "category": "platform"}


def make(env, user="a"):
    return call(w.api_create_feature_suggestion, env, user=user, method="POST", body=GOOD)[1]["data"]["id"]


def listing(env, user=None, query=""):
    return call(w.api_list_feature_suggestions, env, user=user, query=query)[1]["suggestions"]


def test_auth_and_validation(env):
    create = w.api_create_feature_suggestion
    assert call(create, env, method="POST", body=GOOD)[0] == 401
    assert call(create, env, user="a", method="POST", body={**GOOD, "title": " "})[0] == 400
    assert call(w.api_feature_suggestion_vote, env, "x", method="POST")[0] == 401


def test_listing_and_filters(env):
    make(env)
    assert listing(env)[0]["title"] == GOOD["title"]
    assert listing(env, query="?status=planned") == []
    assert call(w.api_list_feature_suggestions, env, query="?category=bad")[0] == 400

def test_yes_no_vote_switch_and_remove(env):
    fid = make(env)
    vote = w.api_feature_suggestion_vote

    def cast(value):
        return call(vote, env, fid, user="b", method="POST", body={"vote": value})

    assert cast(1)[1]["data"]["yes_count"] == 1
    data = cast(-1)[1]["data"]
    assert (data["yes_count"], data["no_count"]) == (0, 1)
    assert cast(5)[0] == 400
    assert listing(env, "b")[0]["my_vote"] == -1
    assert listing(env, "a")[0]["my_vote"] == 0
    assert call(vote, env, fid, user="b", method="DELETE")[1]["data"]["no_count"] == 0

def test_ownership_and_moderation(env):
    fid = make(env)
    item = w.api_feature_suggestion_item
    assert call(item, env, fid, user="b", method="DELETE")[0] == 403
    assert call(item, env, fid, user="a", method="PATCH", body={"status": "planned"})[0] == 403
    assert call(item, env, fid, user="a", method="PATCH", body={"title": "New title"})[0] == 200
    assert call(item, env, fid, user="adm", method="PATCH", body={"status": "planned"})[0] == 200
    assert call(item, env, fid, user="a", method="DELETE")[0] == 403
    assert call(item, env, fid, user="adm", method="DELETE")[0] == 200
    assert listing(env) == []


def test_legacy_features_endpoint_still_works(env):
    env.DB.con.execute(
        "CREATE TABLE legacy_records (legacy_model, legacy_pk, payload, user_id, created_at, updated_at)"
    )
    status, data = call(w.api_features, env, query="?models=web.FeatureVote")
    assert status == 200 and data["records"] == []

def test_boolean_vote_and_deleted_account_rejected(env):
    fid = make(env)
    vote = w.api_feature_suggestion_vote
    assert call(vote, env, fid, user="b", method="POST", body={"vote": True})[0] == 400
    env.DB.con.execute("UPDATE users SET password_hash='deleted:abc' WHERE id='b'")
    assert call(vote, env, fid, user="b", method="POST", body={"vote": 1})[0] == 401


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_status_change_during_owner_write(env, monkeypatch, method):
    fid = make(env)
    call(w.api_feature_suggestion_vote, env, fid, user="b", method="POST", body={"vote": 1})

    async def moderate_meanwhile(*_):
        env.DB.con.execute("UPDATE feature_suggestions SET status='planned'")
        return False

    monkeypatch.setattr(w, "_is_feature_admin", moderate_meanwhile)
    status = call(w.api_feature_suggestion_item, env, fid, user="a", method=method, body={"title": "Changed"})[0]
    assert status == 409
    item = listing(env)[0]
    assert (item["title"], item["status"], item["yes_count"]) == (GOOD["title"], "planned", 1)


def test_status_patch_keeps_newer_content(env, monkeypatch):
    fid = make(env)

    async def edit_meanwhile(*_):
        env.DB.con.execute("UPDATE feature_suggestions SET title='Newer title'")
        return True

    monkeypatch.setattr(w, "_is_feature_admin", edit_meanwhile)
    call(w.api_feature_suggestion_item, env, fid, user="adm", method="PATCH", body={"status": "planned"})
    assert listing(env)[0]["title"] == "Newer title"

def test_account_deletion_fails_if_vote_cleanup_fails(env, monkeypatch):
    async def fake_encrypt(value, _key):
        return value

    monkeypatch.setattr(w, "encrypt_aes", fake_encrypt)
    con = env.DB.con
    for column in ("username_hash", "email_hash", "name", "username", "email", "email_verified"):
        con.execute(f"ALTER TABLE users ADD COLUMN {column}")
    con.execute("CREATE TABLE activity_carts (id TEXT, user_id TEXT)")
    con.execute("CREATE TABLE activity_cart_items (cart_id TEXT)")
    con.execute("INSERT INTO activity_carts VALUES ('c1', 'a')")
    con.execute("INSERT INTO activity_cart_items VALUES ('c1')")
    con.execute("DROP TABLE feature_suggestion_votes")
    status = call(w.api_delete_account, env, user="a", method="DELETE", body={"confirmation": "DELETE"})[0]
    assert status == 500
    assert con.execute("SELECT password_hash FROM users WHERE id='a'").fetchone()[0] == "x"
    assert con.execute("SELECT COUNT(*) FROM activity_cart_items").fetchone()[0] == 1


def test_vote_returns_404_if_suggestion_deleted_before_insert(env, monkeypatch):
    fid = make(env)
    original_prepare = env.DB.prepare
    deleted = False

    def prepare(sql):
        nonlocal deleted

        if sql.startswith("INSERT INTO feature_suggestion_votes") and not deleted:
            deleted = True
            env.DB.con.execute(
                "DELETE FROM feature_suggestions WHERE id=?", (fid,)
            )

        return original_prepare(sql)

    monkeypatch.setattr(env.DB, "prepare", prepare)

    status, _ = call(
        w.api_feature_suggestion_vote,
        env,
        fid,
        user="b",
        method="POST",
        body={"vote": 1},
    )

    assert status == 404
    assert deleted


def test_vote_propagates_insert_error_if_suggestion_exists(env, monkeypatch):
    fid = make(env)
    original_prepare = env.DB.prepare

    def prepare(sql):
        if sql.startswith("INSERT INTO feature_suggestion_votes"):
            raise sqlite3.OperationalError("simulated database failure")

        return original_prepare(sql)

    monkeypatch.setattr(env.DB, "prepare", prepare)

    with pytest.raises(
        sqlite3.OperationalError,
        match="simulated database failure",
    ):
        call(
            w.api_feature_suggestion_vote,
            env,
            fid,
            user="b",
            method="POST",
            body={"vote": 1},
        )

def test_vote_not_saved_if_account_deleted_before_insert(env, monkeypatch):
    fid = make(env)
    original_prepare = env.DB.prepare

    def prepare(sql):
        if sql.startswith("INSERT INTO feature_suggestion_votes"):
            env.DB.con.execute("UPDATE users SET password_hash='deleted:abc' WHERE id='b'")
        return original_prepare(sql)

    monkeypatch.setattr(env.DB, "prepare", prepare)
    status = call(w.api_feature_suggestion_vote, env, fid, user="b", method="POST", body={"vote": 1})[0]
    assert status == 401
    assert env.DB.con.execute("SELECT COUNT(*) FROM feature_suggestion_votes").fetchone()[0] == 0


def test_account_deletion_anonymises_once(env, monkeypatch):
    async def fake_encrypt(value, _key):
        return value

    monkeypatch.setattr(w, "encrypt_aes", fake_encrypt)
    con = env.DB.con
    for column in ("username_hash", "email_hash", "name", "username", "email", "email_verified"):
        con.execute(f"ALTER TABLE users ADD COLUMN {column}")
    con.execute("CREATE TABLE activity_carts (id TEXT, user_id TEXT)")
    con.execute("CREATE TABLE activity_cart_items (cart_id TEXT)")

    executed = []
    original_run = Stmt.run

    async def run(stmt):
        executed.append(stmt.sql)
        await original_run(stmt)

    monkeypatch.setattr(Stmt, "run", run)
    status = call(w.api_delete_account, env, user="a", method="DELETE", body={"confirmation": "DELETE"})[0]
    assert status == 200
    assert sum(sql.startswith("UPDATE users") for sql in executed) == 1
    stored = con.execute("SELECT password_hash FROM users WHERE id='a'").fetchone()[0]
    assert stored.startswith("deleted:")
