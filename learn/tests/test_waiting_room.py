"""Activity waiting rooms through the worker router and SQLite."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from tests.helpers import MockRequest, load_worker, make_env

worker = load_worker()


class Statement:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.args = ()

    def bind(self, *args):
        if len(args) > 100:
            raise ValueError("D1 parameter limit")
        self.args = args
        return self

    async def run(self):
        changes = self.db.execute(self.sql, self.args).rowcount
        meta = {"changes": changes}
        return SimpleNamespace(meta=SimpleNamespace(**meta) if self.db.object_meta else meta)

    async def first(self):
        row = self.db.execute(self.sql, self.args).fetchone()
        return SimpleNamespace(**row) if row else None

    async def all(self):
        rows = self.db.execute(self.sql, self.args)
        return SimpleNamespace(results=[SimpleNamespace(**row) for row in rows])


class Database(sqlite3.Connection):
    object_meta = False

    async def batch(self, statements):
        self.commit()
        with self:
            return [await stmt.all() if stmt.sql.startswith("SELECT") else await stmt.run()
                    for stmt in statements]

    def prepare(self, sql):
        return Statement(self, sql)


async def add_user(env, uid):
    name = await worker.encrypt_aes(f"<{uid}>", env.ENCRYPTION_KEY)
    email = await worker.encrypt_aes(f"{uid}@example.org", env.ENCRYPTION_KEY)
    env.DB.execute(
        "INSERT INTO users(id,username_hash,email_hash,name,username,email,password_hash,role)"
        " VALUES (?,?,?,?,?,?,'','member')",
        (uid, uid, uid, name, name, email),
    )


async def wait(env, uid, status="interested"):
    if uid != "host":
        await add_user(env, uid)
    message = await worker.encrypt_aes("Learn <html>", env.ENCRYPTION_KEY)
    env.DB.execute(
        "INSERT INTO activity_interest(id,activity_id,user_id,message,status) VALUES (?,'a1',?,?,?)",
        (uid, uid, message, status),
    )


@pytest.fixture
async def env(monkeypatch):
    db = sqlite3.connect(":memory:", factory=Database)
    db.row_factory = sqlite3.Row
    env = make_env(db=db)
    env.FRONTEND_URL = "https://example.org"
    await worker.init_db(env)
    await add_user(env, "host")
    db.execute(
        "INSERT INTO activities(id,slug,title,host_id,status)"
        " VALUES ('a1','web','<Web> & CSS','host','waitlist')"
    )
    env.sent = {}
    env.failed = None
    env.active = env.peak = 0

    async def send(address, subject, html, bindings):
        env.active += 1
        env.peak = max(env.peak, env.active)
        await asyncio.sleep(0)
        env.active -= 1
        if address == env.failed:
            raise RuntimeError(address)
        env.sent.setdefault(address, []).append(html)
        return True

    monkeypatch.setattr(worker, "_send_email", send)
    yield env
    db.close()


async def request(env, method, path, uid="host", status=200):
    headers = {}
    if uid:
        token = worker.create_token(uid, uid, "member", env.JWT_SECRET)
        headers["Authorization"] = f"Bearer {token}"
    req = MockRequest(method, f"http://localhost/api/activities/{path}", headers, "{}")
    response = await worker._dispatch(req, env)
    assert response.status == status, response.body
    body = json.loads(response.body)
    return body.get("data", body)


def notified(env):
    return sorted(row[0] for row in env.DB.execute("SELECT user_id FROM notifications"))


@pytest.mark.parametrize("method,action", [("GET", "waitlist"), ("POST", "open")])
async def test_host_only(env, method, action):
    await wait(env, "other")
    await request(env, method, f"web/{action}", None, 401)
    await request(env, method, f"a1/{action}", "other", 403)
    await request(env, method, f"missing/{action}", status=404)
    assert not notified(env) and not env.sent


@pytest.mark.parametrize("ref", ["web", "a1"])
async def test_list(env, ref):
    assert await request(env, "GET", f"{ref}/waitlist") == {"total": 0, "learners": []}
    await wait(env, "host")
    await wait(env, "inactive", "withdrawn")
    for n in range(201):
        await wait(env, f"user{n:03}")
    # Force timestamps to tie and UUIDs to sort in reverse insertion order.
    for n in range(200):
        env.DB.execute(
            "UPDATE activity_interest SET id=?, created_at='2025-01-01 00:00:00' WHERE user_id=?",
            (f"00000000-0000-4000-8000-{200 - n:012d}", f"user{n:03}"),
        )
    env.DB.execute("UPDATE activity_interest SET created_at='2020-01-01' WHERE user_id='user200'")
    data = await request(env, "GET", f"{ref}/waitlist")
    assert set(data) == {"total", "learners"}
    assert data["total"] == 201
    rows = data["learners"]
    assert len(rows) == 200
    assert rows[0] == {"name": "<user200>", "message": "Learn <html>", "joined_at": "2020-01-01"}
    assert all(set(row) == {"name", "message", "joined_at"} for row in rows)
    assert [row["name"] for row in rows[1:]] == [f"<user{n:03}>" for n in range(199)]
    assert "@example.org" not in json.dumps(data)


async def test_bad_ciphertext(env):
    await wait(env, "bad")
    env.DB.execute("UPDATE users SET name='bad' WHERE id='bad'")
    env.DB.execute("UPDATE activity_interest SET message='bad'")
    row = (await request(env, "GET", "web/waitlist"))["learners"][0]
    assert row["name"] == "Learner" and row["message"] == ""


@pytest.mark.parametrize("ref,count", [("web", 0), ("a1", 1), ("web", 150)])
async def test_open_once(env, ref, count):
    env.DB.object_meta = ref == "a1"
    users = [f"user{i}" for i in range(count)]
    for uid in users:
        await wait(env, uid)
    data = await request(env, "POST", f"{ref}/open")
    assert data == {"id": "a1", "status": "published"}
    assert env.DB.execute("SELECT status FROM activities").fetchone()[0] == "published"
    await request(env, "POST", f"{ref}/open", status=409)
    assert notified(env) == sorted(users)
    assert set(env.sent) == {f"{uid}@example.org" for uid in users}
    assert env.peak == min(count, 10)
    for uid in users:
        (html,) = env.sent[f"{uid}@example.org"]
        assert f"&lt;{uid}&gt;" in html and f"<{uid}>" not in html
        assert "&lt;Web&gt; &amp; CSS" in html and "<Web>" not in html
        assert "https://example.org/activity/web" in html
    assert not env.DB.execute("SELECT * FROM enrollments").fetchall()


async def test_published(env):
    await wait(env, "waiting")
    env.DB.execute("UPDATE activities SET status='published'")
    await request(env, "POST", "web/open", status=409)
    assert not notified(env) and not env.sent


async def test_exclusions(env):
    for uid in ("host", "off", "enrolled", "left", "waiting"):
        await wait(env, uid)
    await wait(env, "inactive", "withdrawn")
    env.DB.execute("INSERT INTO notification_preferences(user_id,enrollment_notify) VALUES ('off',0)")
    env.DB.execute("INSERT INTO enrollments(id,activity_id,user_id,role) VALUES ('e','a1','enrolled','participant')")
    await request(env, "DELETE", "web/interest", "left")
    await request(env, "POST", "web/open")
    assert notified(env) == ["waiting"]
    assert list(env.sent) == ["waiting@example.org"]


async def test_failed_email(env, capsys):
    for n in range(12):
        await wait(env, str(n))
    env.failed = "1@example.org"
    await request(env, "POST", "web/open")
    assert len(notified(env)) == 12
    assert len(env.sent) == 11 and env.failed not in env.sent
    logs = capsys.readouterr()
    assert "RuntimeError" in logs.out
    assert "@example.org" not in logs.out + logs.err


async def test_leave_and_rejoin(env):
    await wait(env, "one")
    await wait(env, "two")
    await request(env, "DELETE", "web/interest", None, 401)
    await request(env, "DELETE", "missing/interest", "one", 404)
    for ref in ("web", "a1"):
        assert await request(env, "DELETE", f"{ref}/interest", "one") == {"interest_count": 1}
    assert not (await request(env, "GET", "web", "one"))["user_interested"]
    assert (await request(env, "GET", "web", "two"))["user_interested"]
    assert (await request(env, "POST", "web/interest", "one"))["interest_count"] == 2
    assert (await request(env, "GET", "web", "one"))["user_interested"]


@pytest.mark.parametrize("failure", ["query", "key"])
async def test_open_retries_after_preparation_failure(env, monkeypatch, failure):
    await wait(env, "one")

    async def fail(*args):
        raise RuntimeError("unavailable")

    with monkeypatch.context() as patch:
        if failure == "query":
            patch.setattr(Statement, "all", fail)
        else:
            patch.setattr(worker, "_get_aes_crypto_key", fail)
        await request(env, "POST", "web/open", status=503)
    assert env.DB.execute("SELECT status FROM activities").fetchone()[0] == "waitlist"
    assert not notified(env) and not env.sent
    await request(env, "POST", "web/open")
    assert notified(env) == ["one"]
    assert len(env.sent["one@example.org"]) == 1


async def test_host_excluded_from_interest_counts(env):
    await request(env, "POST", "web/interest", status=403)
    await wait(env, "host")
    await add_user(env, "one")
    assert (await request(env, "POST", "web/interest", "one"))["interest_count"] == 1
    assert (await request(env, "GET", "web"))["activity"]["interest_count"] == 1
    assert (await request(env, "GET", "web/waitlist"))["total"] == 1
    assert (await request(env, "DELETE", "web/interest", "one"))["interest_count"] == 0


async def test_eligibility_at_publication(env, monkeypatch):
    for uid in ("left", "off", "waiting"):
        await wait(env, uid)
    batch = env.DB.batch

    async def before_publication(statements):
        env.DB.execute("DELETE FROM activity_interest WHERE user_id='left'")
        env.DB.execute("INSERT INTO notification_preferences(user_id,enrollment_notify) VALUES ('off',0)")
        return await batch(statements)

    monkeypatch.setattr(env.DB, "batch", before_publication)
    await request(env, "POST", "web/open")
    assert notified(env) == ["waiting"]
    assert list(env.sent) == ["waiting@example.org"]
