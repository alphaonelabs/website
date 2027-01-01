"""
Tests for keeping queries within Cloudflare D1's limit of 100 bound parameters.

These run the real handlers against an in-memory SQLite database that, like D1,
rejects any statement with more than 100 bound parameters.
"""

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.helpers import MockRequest, MockRow, json_request, load_worker, make_env

worker = load_worker()
JWT = "test-jwt-secret"
ENC = "test-encryption-key"
D1_LIMIT = 100
HOST = "host-1"
ACTIVITY = "act-1"


class _Statement:
    def __init__(self, db, sql, params=()):
        self._db = db
        self._sql = sql
        self._params = params

    def bind(self, *params):
        if len(params) > D1_LIMIT:
            raise RuntimeError("D1_ERROR: too many SQL variables: SQLITE_ERROR")
        return _Statement(self._db, self._sql, params)

    def _execute(self):
        self._db.queries.append((self._sql, self._params))
        if self._db.fail_when(self._sql):
            raise RuntimeError("D1_ERROR: database is overloaded")
        return self._db.conn.execute(self._sql, self._params)

    async def all(self):
        return SimpleNamespace(results=[MockRow(**dict(r)) for r in self._execute().fetchall()])

    async def first(self):
        row = self._execute().fetchone()
        return MockRow(**dict(row)) if row else None

    async def run(self):
        return SimpleNamespace(meta=SimpleNamespace(changes=self._execute().rowcount))


class SQLiteD1:
    """In-memory SQLite behind the D1 interface, recording every executed query."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")  # D1 enforces foreign keys
        self.queries = []
        self.fail_when = lambda _sql: False

    def prepare(self, sql):
        return _Statement(self, sql)

    def batches(self, table):
        """Parameters of each executed ``IN (...)`` query on *table*."""
        return [params for sql, params in self.queries if f"FROM {table} " in sql and " IN (" in sql]


@pytest.fixture
def reported(monkeypatch):
    """Record the errors the worker reports."""
    mock = AsyncMock()
    monkeypatch.setattr(worker, "capture_exception", mock)
    return mock


async def _add_user(db, uid):
    db.conn.execute(
        "INSERT INTO users (id, username_hash, email_hash, name, username, email, password_hash, role)"
        " VALUES (?, ?, ?, ?, ?, '', '', 'member')",
        (uid, f"u-{uid}", f"e-{uid}", await worker.encrypt_aes(f"Name {uid}", ENC),
         await worker.encrypt_aes(uid, ENC)),
    )


async def _make_db(people):
    """Return (env, db, ids): a host with one activity, plus *people* other users."""
    db = SQLiteD1()
    env = make_env(db=db, enc_key=ENC, jwt_secret=JWT)
    await worker.init_db(env)
    ids = [f"user-{i:03d}" for i in range(people)]
    for uid in [HOST, *ids]:
        await _add_user(db, uid)
    db.conn.execute("INSERT INTO activities (id, title, host_id) VALUES (?, 'Activity', ?)", (ACTIVITY, HOST))
    db.queries.clear()
    return env, db, ids


async def _make_activity(learners):
    """Like _make_db, with every user actively enrolled in the activity."""
    env, db, ids = await _make_db(learners)
    db.conn.executemany(
        "INSERT INTO enrollments (id, activity_id, user_id) VALUES (?, ?, ?)",
        [(f"enr-{uid}", ACTIVITY, uid) for uid in ids],
    )
    return env, db, ids


def _set_prefs(db, uid, session=1, system=1):
    db.conn.execute(
        "INSERT INTO notification_preferences (user_id, session_notify, system_notify) VALUES (?, ?, ?)",
        (uid, session, system),
    )


def _headers():
    return {"Authorization": f"Bearer {worker.create_token(HOST, 'host', 'host', JWT)}"}


def _get(path):
    return MockRequest(url=f"http://localhost{path}", headers=_headers())


def _data(resp):
    assert resp.status == 200
    return json.loads(resp.body)["data"]


async def _create_session(env):
    resp = await worker.api_create_session(
        json_request("/api/sessions", {"activity_id": ACTIVITY, "title": "Session 1"}, headers=_headers()), env
    )
    assert resp.status == 200


async def _add_tags(env):
    resp = await worker.api_add_activity_tags(
        json_request("/api/activity-tags", {"activity_id": ACTIVITY, "tags": ["python"]}, headers=_headers()), env
    )
    assert resp.status == 200


def _notified(db):
    """Sorted recipients, one entry per notification, so duplicates show up."""
    return [r["user_id"] for r in db.conn.execute("SELECT user_id FROM notifications ORDER BY user_id")]


class TestSelectIn:
    PREFIX = "SELECT id FROM users WHERE id"

    @pytest.mark.parametrize("count, batch_sizes", [
        (0, []),
        (1, [1]),
        (100, [100]),
        (101, [100, 1]),
        (250, [100, 100, 50]),
    ])
    async def test_batches(self, count, batch_sizes):
        env, db, ids = await _make_db(count)
        rows = await worker._d1_select_in(env, self.PREFIX, ids)
        assert sorted(r.id for r in rows) == ids
        assert [len(params) for _sql, params in db.queries] == batch_sizes

    async def test_duplicates_are_removed_in_order(self):
        env, db, ids = await _make_db(101)
        values = ids[::-1]
        rows = await worker._d1_select_in(env, self.PREFIX, values + ids)
        assert sorted(r.id for r in rows) == ids
        assert [list(params) for _sql, params in db.queries] == [values[:100], values[100:]]


class TestNotificationOptOut:
    @pytest.mark.parametrize("learners", [100, 101, 250])
    async def test_create_session(self, learners, reported):
        env, db, ids = await _make_activity(learners)
        opted_out = {ids[0], ids[-1]}
        for uid in opted_out:
            _set_prefs(db, uid, session=0)
        _set_prefs(db, ids[1])            # explicitly opted in
        _set_prefs(db, ids[2], system=0)  # opted out of another category only

        await _create_session(env)

        assert _notified(db) == [uid for uid in ids if uid not in opted_out]
        assert ids[-1] in db.batches("notification_preferences")[-1]
        reported.assert_not_called()

    async def test_add_tags(self, reported):
        env, db, ids = await _make_activity(101)
        opted_out = {ids[0], ids[-1]}
        for uid in opted_out:
            _set_prefs(db, uid, system=0)
        _set_prefs(db, ids[1], session=0)  # opted out of another category only

        await _add_tags(env)

        assert _notified(db) == [uid for uid in ids if uid not in opted_out]
        reported.assert_not_called()

    @pytest.mark.parametrize("trigger", [_create_session, _add_tags])
    async def test_failed_lookup_is_reported_and_opt_out_respected(self, trigger, reported):
        env, db, ids = await _make_activity(3)
        _set_prefs(db, ids[1], session=0, system=0)
        db.fail_when = lambda sql: "FROM notification_preferences " in sql and " IN (" in sql

        await trigger(env)

        assert _notified(db) == [ids[0], ids[2]]
        reported.assert_awaited_once()
        assert "overloaded" in str(reported.await_args.args[0])
        assert reported.await_args.kwargs == {"_env": env, "where": "_get_pref_map"}

    @pytest.mark.parametrize("trigger", [_create_session, _add_tags])
    async def test_batch_and_individual_lookup_failures_notify_all_and_report_once(self, trigger, reported):
        env, db, ids = await _make_activity(3)
        _set_prefs(db, ids[1], session=0, system=0)
        db.fail_when = lambda sql: "FROM notification_preferences " in sql

        await trigger(env)

        lookups = [params for sql, params in db.queries if db.fail_when(sql) and " IN (" not in sql]
        assert sorted(lookups) == [(uid,) for uid in ids]
        # Individual failures default to enabled, even for the opted-out learner.
        assert _notified(db) == ids
        reported.assert_awaited_once()
        assert "overloaded" in str(reported.await_args.args[0])
        assert reported.await_args.kwargs == {"_env": env, "where": "_get_pref_map"}

    @pytest.mark.parametrize("trigger", [_create_session, _add_tags])
    async def test_missing_preferences_table_still_notifies(self, trigger, reported):
        env, db, ids = await _make_activity(3)
        db.conn.execute("DROP TABLE notification_preferences")

        await trigger(env)

        assert _notified(db) == ids
        reported.assert_not_called()


class TestNameLookups:
    @pytest.mark.parametrize("people", [101, 250])
    async def test_contacts(self, people):
        env, _db, ids = await _make_activity(people)
        resp = await worker.api_activity_contacts(_get(f"/api/activities/{ACTIVITY}/contacts"), env, ACTIVITY)
        contacts = _data(resp)["contacts"]
        assert sorted((c["user_id"], c["display_name"]) for c in contacts) == [(uid, f"Name {uid}") for uid in ids]

    async def test_message_requests(self):
        env, db, ids = await _make_db(101)
        db.conn.executemany(
            "INSERT INTO message_requests (id, from_user_id, to_user_id) VALUES (?, ?, ?)",
            [(f"req-{uid}", uid, HOST) for uid in ids],
        )
        requests = _data(await worker.api_list_message_requests(_get("/api/messages/requests"), env))["requests"]
        assert sorted((r["from_user_id"], r["from_user_name"]) for r in requests) == [
            (uid, f"Name {uid}") for uid in ids
        ]

    async def test_message_threads(self):
        env, db, ids = await _make_db(101)
        # Alternate who started the thread, so both directions are covered.
        pairs = [(uid, HOST) if i % 2 else (HOST, uid) for i, uid in enumerate(ids)]
        db.conn.executemany(
            "INSERT INTO message_requests (id, from_user_id, to_user_id, status) VALUES (?, ?, ?, 'accepted')",
            [(f"req-{i}", sender, recipient) for i, (sender, recipient) in enumerate(pairs)],
        )
        threads = _data(await worker.api_list_message_threads(_get("/api/messages/threads"), env))["threads"]
        assert sorted((t["other_user_id"], t["other_user_name"]) for t in threads) == [
            (uid, f"Name {uid}") for uid in ids
        ]
