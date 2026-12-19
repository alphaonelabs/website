"""
Tests for two activity actions that had no tests:
- POST /api/activities/:ref/complete   (api_complete_activity)
- POST /api/activities/:ref/interest   (api_express_activity_interest)

They check login, the activity lookup (by slug or id), who may mark an activity complete,
the "watched" / "completed" kind, the upsert statements, how the interest message is cleaned
and stored encrypted, the interest count, the event sent to the host, and the routes.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, json_request, load_worker, make_env, make_stmt

worker = load_worker()

JWT = "test-jwt-secret"
ENC_KEY = "test-encryption-key"


def _parse(resp):
    return json.loads(resp.body)


def _headers(uid="user-1", role="student"):
    return {"Authorization": "Bearer " + worker.create_token(uid, "alice", role, JWT)}


def _post(path, payload=None, headers=None):
    return json_request(path, payload if payload is not None else {}, headers=headers)


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        self.prepared.append((" ".join(sql.split()), stmt))
        return stmt

    def ran(self, prefix):
        return any(sql.startswith(prefix) for sql, _ in self.prepared)

    def sql_of(self, prefix):
        for sql, _ in self.prepared:
            if sql.startswith(prefix):
                return sql
        raise AssertionError("no statement starting with " + prefix)

    def args_of(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)

    def executed(self, prefix):
        """True if the statement was prepared and its run() was awaited once."""
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                stmt.bind.return_value.run.assert_awaited_once()
                return True
        raise AssertionError("no statement starting with " + prefix)


def _activity(**overrides):
    values = dict(id="act-1", title="Intro to Python", type="workshop", host_id="host-1")
    values.update(overrides)
    return MockRow(**values)


class TestCompleteActivity:
    async def test_login_is_required_and_nothing_is_read_or_written(self):
        db = RecordingDB()
        r = await worker.api_complete_activity("act-1", _post("/x"), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []

    async def test_a_missing_activity_gives_404_and_writes_nothing(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_complete_activity("nope", _post("/x", headers=_headers()), make_env(db=db))
        assert r.status == 404
        assert not db.ran("INSERT")

    async def test_the_activity_is_found_by_slug_or_id(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_complete_activity("my-slug", _post("/x", headers=_headers()), make_env(db=db))
        assert "WHERE slug=? OR id=?" in db.sql_of("SELECT id,title,type,host_id")
        assert db.args_of("SELECT id,title,type,host_id") == ("my-slug", "my-slug")

    async def test_someone_who_has_not_joined_gets_403_and_nothing_is_saved(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(first=None)])
        r = await worker.api_complete_activity("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert r.status == 403
        assert "Join this activity" in _parse(r)["error"]
        assert not db.ran("INSERT")

    async def test_the_enrollment_check_uses_the_activity_and_the_logged_in_user(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(first=None)])
        await worker.api_complete_activity("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert db.args_of("SELECT id FROM enrollments") == ("act-1", "user-9")

    async def test_an_enrolled_user_marks_it_completed(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(first=MockRow(id="e-1")), make_stmt()])
        r = await worker.api_complete_activity("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert r.status == 200
        body = _parse(r)
        assert body["message"] == "Activity marked completed"
        assert body["data"] == {"activity_id": "act-1", "kind": "completed"}
        assert db.executed("INSERT INTO activity_completions")
        _, activity_id, user_id, kind = db.args_of("INSERT INTO activity_completions")
        assert (activity_id, user_id, kind) == ("act-1", "user-9", "completed")

    async def test_a_video_is_marked_watched(self):
        video = _activity(type="video")
        db = RecordingDB([make_stmt(first=video), make_stmt(first=MockRow(id="e-1")), make_stmt()])
        r = await worker.api_complete_activity("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert _parse(r)["data"]["kind"] == "watched"
        assert _parse(r)["message"] == "Activity marked watched"
        assert db.args_of("INSERT INTO activity_completions")[3] == "watched"

    async def test_the_host_does_not_need_to_be_enrolled(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt()])
        r = await worker.api_complete_activity("act-1", _post("/x", headers=_headers("host-1")), make_env(db=db))
        assert r.status == 200
        assert not db.ran("SELECT id FROM enrollments")
        assert db.executed("INSERT INTO activity_completions")

    async def test_completing_twice_updates_the_same_row(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(first=MockRow(id="e-1")), make_stmt()])
        await worker.api_complete_activity("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        sql = db.sql_of("INSERT INTO activity_completions")
        assert "ON CONFLICT(activity_id,user_id,kind) DO UPDATE SET completed_at=datetime('now')" in sql


class TestExpressInterest:
    def _db(self, activity=None, count=3):
        return RecordingDB([
            make_stmt(first=activity if activity is not None else _activity()),
            make_stmt(),
            make_stmt(first=MockRow(cnt=count) if count is not None else None),
        ])

    async def test_login_is_required_and_nothing_is_read_or_written(self):
        db = RecordingDB()
        r = await worker.api_express_activity_interest("act-1", _post("/x"), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []

    async def test_a_body_that_is_not_json_gives_400_and_writes_nothing(self):
        db = RecordingDB()
        req = MockRequest(method="POST", url="http://localhost/x", headers=_headers(), body="not json")
        r = await worker.api_express_activity_interest("act-1", req, make_env(db=db))
        assert r.status == 400
        assert db.prepared == []

    async def test_a_body_that_is_not_an_object_gives_400(self):
        db = RecordingDB()
        req = MockRequest(method="POST", url="http://localhost/x", headers=_headers(), body="[1, 2]")
        r = await worker.api_express_activity_interest("act-1", req, make_env(db=db))
        assert r.status == 400
        assert db.prepared == []

    async def test_a_missing_activity_gives_404_and_writes_nothing(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_express_activity_interest("nope", _post("/x", headers=_headers()), make_env(db=db))
        assert r.status == 404
        assert not db.ran("INSERT")

    async def test_the_activity_is_found_by_slug_or_id(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_express_activity_interest("my-slug", _post("/x", headers=_headers()), make_env(db=db))
        assert "WHERE slug=? OR id=?" in db.sql_of("SELECT id,title,host_id")
        assert db.args_of("SELECT id,title,host_id") == ("my-slug", "my-slug")

    async def test_interest_is_saved_for_the_logged_in_user_and_the_count_is_returned(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db(count=3)
        r = await worker.api_express_activity_interest("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert r.status == 200
        body = _parse(r)
        assert body["message"] == "Interest recorded"
        assert body["data"] == {"activity_id": "act-1", "interest_count": 3}
        assert db.executed("INSERT INTO activity_interest")
        _, activity_id, user_id, message, status = db.args_of("INSERT INTO activity_interest")
        assert (activity_id, user_id, message, status) == ("act-1", "user-9", "", "interested")

    async def test_the_count_only_includes_people_who_are_interested(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db()
        await worker.api_express_activity_interest("act-1", _post("/x", headers=_headers()), make_env(db=db))
        sql = db.sql_of("SELECT COUNT(*) AS cnt FROM activity_interest")
        assert "WHERE activity_id=? AND status='interested'" in sql
        assert db.args_of("SELECT COUNT(*) AS cnt FROM activity_interest") == ("act-1",)

    async def test_without_a_count_row_the_count_is_one(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db(count=None)
        r = await worker.api_express_activity_interest("act-1", _post("/x", headers=_headers()), make_env(db=db))
        assert _parse(r)["data"]["interest_count"] == 1

    async def test_the_message_is_trimmed_cut_to_500_and_stored_encrypted(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db()
        payload = {"message": "   " + "x" * 600 + "   "}
        await worker.api_express_activity_interest("act-1", _post("/x", payload, _headers()), make_env(db=db))
        stored = db.args_of("INSERT INTO activity_interest")[3]
        assert stored != "x" * 500
        assert await worker.decrypt_aes(stored, ENC_KEY) == "x" * 500

    async def test_a_blank_message_is_stored_as_an_empty_string(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db()
        await worker.api_express_activity_interest(
            "act-1", _post("/x", {"message": "   "}, _headers()), make_env(db=db)
        )
        assert db.args_of("INSERT INTO activity_interest")[3] == ""

    async def test_interest_twice_updates_the_same_row(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = self._db()
        await worker.api_express_activity_interest("act-1", _post("/x", headers=_headers()), make_env(db=db))
        sql = db.sql_of("INSERT INTO activity_interest")
        assert "ON CONFLICT(activity_id,user_id) DO UPDATE SET" in sql
        assert "message=excluded.message,status='interested'" in sql

    async def test_the_host_is_told_through_an_event(self, monkeypatch):
        events = []

        async def fake_emit(env, event, payload):
            events.append((event, payload))

        monkeypatch.setattr(worker, "emit_event", fake_emit)
        db = self._db()
        await worker.api_express_activity_interest("act-1", _post("/x", headers=_headers("user-9")), make_env(db=db))
        assert events == [
            (
                "ACTIVITY_INTEREST_EXPRESSED",
                {
                    "user_id": "user-9",
                    "activity_id": "act-1",
                    "activity_title": "Intro to Python",
                    "recipient_ids": ["host-1"],
                },
            )
        ]

    async def test_no_event_is_sent_when_the_activity_is_missing(self, monkeypatch):
        events = []

        async def fake_emit(env, event, payload):
            events.append(event)

        monkeypatch.setattr(worker, "emit_event", fake_emit)
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_express_activity_interest("nope", _post("/x", headers=_headers()), make_env(db=db))
        assert events == []


class TestRoutes:
    async def test_post_complete_reaches_the_complete_handler(self):
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(first=MockRow(id="e-1")), make_stmt()])
        r = await worker._dispatch(_post("/api/activities/act-1_a/complete", headers=_headers("user-9")), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "Activity marked completed"
        assert db.args_of("SELECT id,title,type,host_id") == ("act-1_a", "act-1_a")

    async def test_post_interest_reaches_the_interest_handler(self, monkeypatch):
        async def no_event(env, event, payload):
            pass

        monkeypatch.setattr(worker, "emit_event", no_event)
        db = RecordingDB([make_stmt(first=_activity()), make_stmt(), make_stmt(first=MockRow(cnt=1))])
        r = await worker._dispatch(_post("/api/activities/act-1_a/interest", headers=_headers()), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "Interest recorded"
        assert db.args_of("SELECT id,title,host_id") == ("act-1_a", "act-1_a")

    async def test_unauthenticated_posts_are_rejected_through_the_router(self):
        for suffix in ("complete", "interest"):
            db = RecordingDB()
            r = await worker._dispatch(_post("/api/activities/act-1/" + suffix), make_env(db=db))
            assert r.status == 401, suffix
            assert db.prepared == []
