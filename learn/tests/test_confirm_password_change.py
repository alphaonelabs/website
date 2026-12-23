"""
Tests for POST /api/confirm-password-change (api_confirm_password_change).

The user clicks the emailed link, and this endpoint applies the pending password change.
They check the rate limit, the request body, that the token is only looked up by its hash and
only while it has not expired, that the stored new hash is applied to the right user and the
request is used up, and that database errors give a generic 500 without details.
"""

import hashlib
import json

import pytest

from tests.helpers import MockDB, MockRequest, MockRow, json_request, load_worker, make_env, make_stmt

worker = load_worker()


@pytest.fixture(autouse=True)
def clear_auth_rate_limit_state():
    worker._AUTH_RATE_LIMIT_STATE.clear()
    yield
    worker._AUTH_RATE_LIMIT_STATE.clear()


def _parse(resp):
    return json.loads(resp.body)


def _confirm(payload):
    return json_request("/api/confirm-password-change", payload)


def _pending(**overrides):
    values = dict(id="req-1", user_id="user-7", new_password_hash="pbkdf2$new-hash")
    values.update(overrides)
    return MockRow(**values)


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


def _failing(exc):
    stmt = make_stmt()
    stmt.bind.return_value.first.side_effect = exc
    stmt.bind.return_value.run.side_effect = exc
    return stmt


@pytest.fixture
def captured(monkeypatch):
    calls = []

    async def fake_capture(exc, *args, **kwargs):
        calls.append((args[2] if len(args) > 2 else kwargs.get("where"), str(exc)))

    monkeypatch.setattr(worker, "capture_exception", fake_capture)
    return calls


class TestRateLimit:
    async def test_too_many_attempts_from_one_ip_are_refused(self):
        db = RecordingDB([make_stmt(first=None) for _ in range(5)])
        env = make_env(db=db)
        for _ in range(5):
            r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), env)
            assert r.status == 400
        before = len(db.prepared)
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), env)
        assert r.status == 429
        assert len(db.prepared) == before

    async def test_a_request_without_a_client_ip_is_refused(self):
        db = RecordingDB()
        req = MockRequest(method="POST", url="http://localhost/api/confirm-password-change", body='{"token": "abc"}')
        req.headers.pop("CF-Connecting-IP", None)
        r = await worker.api_confirm_password_change(req, make_env(db=db))
        assert r.status == 429
        assert db.prepared == []


class TestRequestBody:
    async def test_a_body_that_is_not_json_gives_400_and_reads_nothing(self):
        db = RecordingDB()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/confirm-password-change",
            headers={"CF-Connecting-IP": "127.0.0.1"},
            body="not json",
        )
        r = await worker.api_confirm_password_change(req, make_env(db=db))
        assert r.status == 400
        assert db.prepared == []

    async def test_a_body_that_is_not_an_object_gives_400(self):
        db = RecordingDB()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/confirm-password-change",
            headers={"CF-Connecting-IP": "127.0.0.1"},
            body='["abc"]',
        )
        r = await worker.api_confirm_password_change(req, make_env(db=db))
        assert r.status == 400
        assert db.prepared == []

    @pytest.mark.parametrize("payload", [{}, {"token": ""}, {"token": "   "}, {"token": None}])
    async def test_a_missing_or_blank_token_gives_400_and_reads_nothing(self, payload):
        db = RecordingDB()
        r = await worker.api_confirm_password_change(_confirm(payload), make_env(db=db))
        assert r.status == 400
        assert _parse(r)["error"] == "Confirmation token is required"
        assert db.prepared == []


class TestTheToken:
    async def test_the_token_is_looked_up_by_its_hash_never_in_plain_text(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_confirm_password_change(_confirm({"token": "secret-token"}), make_env(db=db))
        args = db.args_of("SELECT id, user_id, new_password_hash FROM password_change_requests")
        assert args == (hashlib.sha256(b"secret-token").hexdigest(),)
        assert "secret-token" not in str(args)

    async def test_spaces_around_the_token_are_ignored(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_confirm_password_change(_confirm({"token": "  secret-token  "}), make_env(db=db))
        args = db.args_of("SELECT id, user_id, new_password_hash FROM password_change_requests")
        assert args == (hashlib.sha256(b"secret-token").hexdigest(),)

    async def test_only_requests_that_have_not_expired_are_found(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        sql = db.sql_of("SELECT id, user_id, new_password_hash FROM password_change_requests")
        assert "WHERE token_hash=? AND expires_at > datetime('now')" in sql

    async def test_an_unknown_or_expired_token_gives_400_and_changes_nothing(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert r.status == 400
        assert _parse(r)["error"] == "This confirmation link is invalid or has expired."
        assert not db.ran("UPDATE")
        assert not db.ran("DELETE")


class TestApplyingTheChange:
    async def test_the_stored_hash_is_set_for_the_right_user(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "Your password has been changed. You can now sign in with your new password."
        assert db.executed("UPDATE users SET password_hash=? WHERE id=?")
        assert db.args_of("UPDATE users SET password_hash=? WHERE id=?") == ("pbkdf2$new-hash", "user-7")

    async def test_the_request_is_used_up(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert db.executed("DELETE FROM password_change_requests WHERE id=?")
        assert db.args_of("DELETE FROM password_change_requests WHERE id=?") == ("req-1",)

    async def test_the_password_is_changed_before_the_request_is_deleted(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        writes = [sql for sql, _ in db.prepared if sql.startswith(("UPDATE", "DELETE"))]
        assert writes == [
            "UPDATE users SET password_hash=? WHERE id=?",
            "DELETE FROM password_change_requests WHERE id=?",
        ]

    async def test_the_response_does_not_contain_the_hash(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert "pbkdf2$new-hash" not in r.body


class TestDatabaseErrors:
    async def test_a_failing_lookup_gives_a_generic_500_without_details(self, captured):
        db = RecordingDB([_failing(Exception("D1_ERROR: secret internal detail"))])
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert r.status == 500
        assert _parse(r)["error"] == "Could not confirm the password change — please try again"
        assert "secret internal detail" not in r.body
        assert captured == [("api_confirm_password_change.lookup", "D1_ERROR: secret internal detail")]
        assert not db.ran("UPDATE")

    async def test_a_failing_update_gives_a_generic_500_and_keeps_the_request(self, captured):
        failing = make_stmt()
        failing.bind.return_value.run.side_effect = Exception("D1_ERROR: secret internal detail")
        db = RecordingDB([make_stmt(first=_pending()), failing, make_stmt()])
        r = await worker.api_confirm_password_change(_confirm({"token": "abc"}), make_env(db=db))
        assert r.status == 500
        assert "secret internal detail" not in r.body
        assert captured == [("api_confirm_password_change.update", "D1_ERROR: secret internal detail")]
        assert not db.ran("DELETE")


class TestRoute:
    async def test_post_reaches_the_handler(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        r = await worker._dispatch(_confirm({"token": "abc"}), make_env(db=db))
        assert r.status == 200
        assert db.executed("UPDATE users SET password_hash=? WHERE id=?")

    async def test_get_does_not_change_a_password(self):
        db = RecordingDB([make_stmt(first=_pending()), make_stmt(), make_stmt()])
        req = MockRequest(
            method="GET",
            url="http://localhost/api/confirm-password-change",
            headers={"CF-Connecting-IP": "127.0.0.1"},
        )
        await worker._dispatch(req, make_env(db=db))
        assert not db.ran("UPDATE")
        assert not db.ran("DELETE")
