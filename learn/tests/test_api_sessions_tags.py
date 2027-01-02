"""
Tests for api_create_session(), api_update_session(), api_cancel_session(),
api_list_tags(), api_add_activity_tags().
"""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.helpers import (
    load_worker, MockRequest, MockRow, MockDB, RecordingDB, make_env, make_stmt, json_request,
)

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="host-1", username="alice", role="host"):
    return worker.create_token(uid, username, role, JWT)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _enc(val):
    """Mock-AES ciphertext (IV = 12 zero bytes, ct = plaintext)."""
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode("utf-8")).decode("ascii")


def _session_row(**overrides):
    row = {
        "id": "ses-1",
        "sequence": 3,
        "title": "Intro",
        "description": _enc("Welcome"),
        "start_time": "2030-01-01 10:00",
        "end_time": "2030-01-01 11:00",
        "location": _enc("Room 1"),
        "status": "scheduled",
        "host_id": "host-1",
        "activity_id": "act-1",
        "activity_title": "Python 101",
        "activity_slug": "python-101",
    }
    row.update(overrides)
    return MockRow(**row)


REMINDER_RESET = "DELETE FROM notifications WHERE type='session_reminder' AND related_id=? AND changes()=1"


def _session_env(row, changes=1):
    """Return (env, db, update_stmt) for one session lookup followed by one UPDATE."""
    update = make_stmt()
    update.bind.return_value.run.return_value = SimpleNamespace(meta=SimpleNamespace(changes=changes))
    db = RecordingDB([make_stmt(first=row), update])
    return make_env(db=db), db, update


# ---------------------------------------------------------------------------
# api_create_session()
# ---------------------------------------------------------------------------

class TestApiCreateSession:
    def _req(self, payload, token=None):
        headers = _auth(token) if token else {}
        return json_request("/api/sessions", payload, headers=headers)

    async def test_no_auth_returns_401(self):
        r = await worker.api_create_session(self._req({}), make_env())
        assert r.status == 401

    async def test_missing_activity_id_returns_400(self):
        tok = _token()
        r = await worker.api_create_session(self._req({"title": "Intro"}, token=tok), make_env())
        assert r.status == 400

    async def test_missing_title_returns_400(self):
        tok = _token()
        r = await worker.api_create_session(
            self._req({"activity_id": "act-1"}, token=tok), make_env()
        )
        assert r.status == 400

    async def test_activity_not_owned_returns_404(self):
        tok = _token(uid="host-1")
        # SELECT activity WHERE id=? AND host_id=? → not found
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_create_session(
            self._req({"activity_id": "act-1", "title": "Intro"}, token=tok), env
        )
        assert r.status == 404

    async def test_successful_session_creation(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        env = make_env(db=MockDB([
            make_stmt(first=owned),  # ownership check
            make_stmt(),             # INSERT session
        ]))
        r = await worker.api_create_session(
            self._req({"activity_id": "act-1", "title": "Intro"}, token=tok), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        assert "id" in data["data"]

    async def test_full_session_payload(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        env = make_env(db=MockDB([
            make_stmt(first=owned),
            make_stmt(),
        ]))
        r = await worker.api_create_session(
            self._req({
                "activity_id": "act-1",
                "title": "Session 1",
                "description": "Intro to Python",
                "start_time": "2024-06-01 10:00",
                "end_time": "2024-06-01 12:00",
                "location": "Online",
            }, token=tok), env
        )
        assert r.status == 200

    async def test_db_error_returns_500(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        insert_stmt = make_stmt()
        insert_stmt.bind.return_value.run.side_effect = Exception("DB error")
        env = make_env(db=MockDB([
            make_stmt(first=owned),
            insert_stmt,
        ]))
        r = await worker.api_create_session(
            self._req({"activity_id": "act-1", "title": "Intro"}, token=tok), env
        )
        assert r.status == 500

    async def test_invalid_json_returns_400(self):
        tok = _token()
        req = MockRequest(method="POST", url="http://localhost/api/sessions",
                          headers=_auth(tok), body="not-json")
        r = await worker.api_create_session(req, make_env())
        assert r.status == 400


# ---------------------------------------------------------------------------
# api_update_session()
# ---------------------------------------------------------------------------

class TestApiUpdateSession:
    def _req(self, payload, uid="host-1"):
        headers = _auth(_token(uid=uid)) if uid else {}
        return json_request("/api/sessions/ses-1", payload, headers=headers, method="PATCH")

    async def _patch(self, payload, env, uid="host-1"):
        return await worker.api_update_session("ses-1", self._req(payload, uid), env)

    async def test_no_auth_returns_401(self):
        env, db, _ = _session_env(_session_row())
        r = await self._patch({"title": "New"}, env, uid=None)
        assert r.status == 401
        assert db.sql == []

    async def test_unknown_session_returns_404(self):
        env, db, _ = _session_env(None)
        r = await self._patch({"title": "New"}, env)
        assert r.status == 404
        assert len(db.sql) == 1

    async def test_other_user_returns_403(self):
        env, db, _ = _session_env(_session_row())
        r = await self._patch({"title": "New"}, env, uid="someone-else")
        assert r.status == 403
        assert len(db.sql) == 1

    async def test_cancelled_session_returns_409(self):
        env, db, _ = _session_env(_session_row(status="cancelled"))
        r = await self._patch({"title": "New"}, env)
        assert r.status == 409
        assert len(db.sql) == 1

    async def test_session_cancelled_during_the_edit_returns_409(self):
        env, _, _ = _session_env(_session_row(), changes=0)
        r = await self._patch({"title": "New"}, env)
        assert r.status == 409

    @pytest.mark.parametrize("raw", ["not-json", "[]"])
    async def test_bad_json_body_returns_400(self, raw):
        req = MockRequest(method="PATCH", url="http://localhost/api/sessions/ses-1",
                          headers=_auth(_token()), body=raw)
        r = await worker.api_update_session("ses-1", req, make_env())
        assert r.status == 400

    @pytest.mark.parametrize("payload", [
        {},
        {"status": "cancelled"},
        {"title": 5},
        {"title": None},
        {"description": ["x"]},
        {"location": {}},
        {"start_time": 1700000000},
        {"end_time": None},
        {"title": ""},
        {"title": "   "},
        {"title": "x" * 201},
        {"description": "x" * 5001},
        {"location": "x" * 501},
    ])
    async def test_invalid_fields_return_400(self, payload):
        env, db, _ = _session_env(_session_row())
        r = await self._patch(payload, env)
        assert r.status == 400
        assert not any("UPDATE" in sql for sql in db.sql)

    @pytest.mark.parametrize("value", [
        "tomorrow",
        "2030-01-01",
        "2030-01-01 10:00 junk",
        "2030-01-01junk",
        "2030-02-30 10:00",
        "2030-13-01 10:00",
        "2030-01-01 24:00",
        "2030-01-01 10:60",
        "2030-01-01 10",
        "2030-01-01X10:00",
        "2030-01-01 10:00+99:00",
        "0000-01-01 10:00",
    ])
    @pytest.mark.parametrize("field", ["start_time", "end_time"])
    async def test_invalid_time_returns_400(self, field, value):
        env, db, _ = _session_env(_session_row(start_time="", end_time=""))
        r = await self._patch({field: value}, env)
        assert r.status == 400
        assert not any("UPDATE" in sql for sql in db.sql)

    @pytest.mark.parametrize("value,stored", [
        ("2030-01-01 09:00", "2030-01-01 09:00"),
        ("2030-01-01T09:00", "2030-01-01T09:00"),
        ("2030-01-01 09:00:30", "2030-01-01 09:00:30"),
        ("2030-01-01T09:00Z", "2030-01-01 09:00Z"),
        ("2030-01-01T09:00:00+05:30", "2030-01-01 03:30Z"),
    ])
    async def test_accepted_time_formats(self, value, stored):
        env, _, update = _session_env(_session_row())
        r = await self._patch({"start_time": value}, env)
        assert r.status == 200
        assert update.bind.call_args[0] == (stored, "ses-1", 3)

    @pytest.mark.parametrize("payload", [
        {"end_time": "2030-01-01 09:00"},                                    # before the stored start
        {"end_time": "2030-01-01 10:00"},                                    # equal to the stored start
        {"start_time": "2030-01-01 12:00"},                                  # after the stored end
        {"start_time": "2030-01-02 10:00", "end_time": "2030-01-02 09:00"},
        {"start_time": "2030-01-02T10:00+00:00", "end_time": "2030-01-02T11:00+05:30"},
    ])
    async def test_end_not_after_start_returns_400(self, payload):
        env, db, _ = _session_env(_session_row())
        r = await self._patch(payload, env)
        assert r.status == 400
        assert len(db.sql) == 1

    async def test_moving_both_times_past_the_old_end_is_allowed(self):
        env, _, update = _session_env(_session_row())
        r = await self._patch({"start_time": "2030-01-02 10:00", "end_time": "2030-01-02 11:00"}, env)
        assert r.status == 200
        assert update.bind.call_args[0] == ("2030-01-02 10:00", "2030-01-02 11:00", "ses-1", 3)

    async def test_empty_string_clears_a_time(self):
        env, db, update = _session_env(_session_row())
        r = await self._patch({"end_time": ""}, env)
        assert r.status == 200
        assert _parse(r)["data"] == {"id": "ses-1", "status": "rescheduled", "changed": ["end_time"]}
        assert "end_time=?" in db.sql[1]
        assert update.bind.call_args[0] == ("", "ses-1", 3)

    @pytest.mark.parametrize("payload", [
        {"title": "Intro", "description": "Welcome", "location": "Room 1",
         "start_time": "2030-01-01 10:00", "end_time": "2030-01-01 11:00"},
        {"start_time": "2030-01-01T10:00:00"},  # same time, written differently
    ])
    async def test_nothing_changed_does_not_write(self, payload):
        env, db, _ = _session_env(_session_row())
        r = await self._patch(payload, env)
        assert r.status == 200
        assert _parse(r)["data"] == {"id": "ses-1", "status": "scheduled", "changed": []}
        assert len(db.sql) == 1

    async def test_null_columns_count_as_empty(self):
        env, db, _ = _session_env(_session_row(description=None, location=None, start_time=None))
        r = await self._patch({"description": "", "location": "", "start_time": ""}, env)
        assert r.status == 200
        assert len(db.sql) == 1

    @pytest.mark.parametrize("status", ["scheduled", "rescheduled"])
    async def test_location_only_keeps_status_and_is_encrypted(self, status):
        env, db, update = _session_env(_session_row(status=status))
        r = await self._patch({"title": "Intro", "location": "Room 2"}, env)
        assert r.status == 200
        assert _parse(r)["data"] == {"id": "ses-1", "status": status, "changed": ["location"]}
        assert db.sql[1] == (
            "UPDATE sessions SET location=?, sequence=sequence+1, updated_at=datetime('now')"
            " WHERE id=? AND status<>'cancelled' AND sequence=?"
        )
        assert update.bind.call_args[0] == (_enc("Room 2"), "ses-1", 3)
        update.bind.return_value.run.assert_awaited_once()
        assert sum("UPDATE sessions" in sql for sql in db.sql) == 1
        assert REMINDER_RESET not in db.sql

    async def test_description_is_encrypted(self):
        env, db, update = _session_env(_session_row())
        r = await self._patch({"description": "Bring a laptop"}, env)
        assert r.status == 200
        assert "description=?" in db.sql[1]
        assert update.bind.call_args[0] == (_enc("Bring a laptop"), "ses-1", 3)

    async def test_time_change_sets_rescheduled(self):
        env, db, update = _session_env(_session_row())
        r = await self._patch({"title": "Intro 2", "start_time": "2030-01-01 10:30"}, env)
        assert r.status == 200
        assert _parse(r)["data"] == {
            "id": "ses-1", "status": "rescheduled", "changed": ["title", "start_time"],
        }
        assert db.sql[1] == (
            "UPDATE sessions SET title=?, start_time=?, status='rescheduled',"
            " sequence=sequence+1, updated_at=datetime('now')"
            " WHERE id=? AND status<>'cancelled' AND sequence=?"
        )
        assert update.bind.call_args[0] == ("Intro 2", "2030-01-01 10:30", "ses-1", 3)
        assert sum("UPDATE sessions" in sql for sql in db.sql) == 1
        assert db.sql[3] == REMINDER_RESET

    @pytest.mark.parametrize("failing", ["lookup", "update"])
    async def test_db_error_returns_generic_500(self, failing, monkeypatch):
        capture = AsyncMock()
        monkeypatch.setattr(worker, "capture_exception", capture)
        lookup, update = make_stmt(first=_session_row()), make_stmt()
        if failing == "lookup":
            lookup.bind.return_value.first.side_effect = Exception("secret db detail")
        else:
            update.bind.return_value.run.side_effect = Exception("secret db detail")
        r = await self._patch({"title": "New"}, make_env(db=MockDB([lookup, update])))
        assert r.status == 500
        assert "secret db detail" not in r.body
        capture.assert_awaited_once()

    async def test_routed_through_dispatch(self):
        env, db, update = _session_env(_session_row())
        r = await worker._dispatch(self._req({"title": "New"}), env)
        assert r.status == 200
        assert db.sql[1].startswith("UPDATE sessions SET title=?")
        assert update.bind.call_args[0] == ("New", "ses-1", 3)

    @pytest.mark.parametrize("method,path", [
        ("PATCH", "/api/sessions/ses-1/other"),
        ("PATCH", "/api/sessions/ses-1/cancel"),
        ("POST", "/api/sessions/ses-1"),
        ("POST", "/api/sessions/ses-1/cancel/other"),
    ])
    async def test_other_session_paths_are_not_captured(self, method, path):
        env, db, _ = _session_env(_session_row())
        r = await worker._dispatch(json_request(path, {"title": "New"}, headers=_auth(_token()), method=method), env)
        assert r.status == 404
        assert db.sql == []


# ---------------------------------------------------------------------------
# api_cancel_session()
# ---------------------------------------------------------------------------

class TestApiCancelSession:
    def _req(self, payload, uid="host-1"):
        headers = _auth(_token(uid=uid)) if uid else {}
        return json_request("/api/sessions/ses-1/cancel", payload, headers=headers)

    async def _cancel(self, payload, env, uid="host-1"):
        return await worker.api_cancel_session("ses-1", self._req(payload, uid), env)

    async def test_no_auth_returns_401(self):
        env, db, _ = _session_env(_session_row())
        r = await self._cancel({}, env, uid=None)
        assert r.status == 401
        assert db.sql == []

    async def test_unknown_session_returns_404(self):
        env, db, _ = _session_env(None)
        r = await self._cancel({}, env)
        assert r.status == 404
        assert len(db.sql) == 1

    async def test_other_user_returns_403(self):
        env, db, _ = _session_env(_session_row())
        r = await self._cancel({}, env, uid="someone-else")
        assert r.status == 403
        assert len(db.sql) == 1

    @pytest.mark.parametrize("payload,binds", [
        ({}, ("", 0, "ses-1")),
        ({"reason": "I am ill"}, (_enc("I am ill"), 0, "ses-1")),
        ({"reason": "I am ill", "hide": False}, (_enc("I am ill"), 0, "ses-1")),
        ({"hide": True}, ("", 1, "ses-1")),
        ({"reason": "x" * 500, "hide": True}, (_enc("x" * 500), 1, "ses-1")),
    ])
    async def test_cancel_saves_reason_and_hidden(self, payload, binds):
        env, db, update = _session_env(_session_row(status="rescheduled"))
        r = await self._cancel(payload, env)
        assert r.status == 200
        assert _parse(r)["data"] == {"id": "ses-1", "status": "cancelled"}
        assert db.sql[1] == (
            "UPDATE sessions SET status='cancelled', cancel_reason=?, hidden=?,"
            " sequence=sequence+1, updated_at=datetime('now')"
            " WHERE id=? AND status<>'cancelled'"
        )
        assert update.bind.call_args[0] == binds
        update.bind.return_value.run.assert_awaited_once()
        assert sum("UPDATE sessions" in sql for sql in db.sql) == 1
        assert db.sql[3] == REMINDER_RESET

    @pytest.mark.parametrize("payload", [
        {"reason": 5},
        {"reason": None},
        {"reason": ["ill"]},
        {"reason": "x" * 501},
        {"hide": "true"},
        {"hide": 1},
        {"hide": None},
    ])
    async def test_invalid_fields_return_400(self, payload):
        env, db, _ = _session_env(_session_row())
        r = await self._cancel(payload, env)
        assert r.status == 400
        assert not any("UPDATE" in sql for sql in db.sql)

    async def test_invalid_json_returns_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/sessions/ses-1/cancel",
                          headers=_auth(_token()), body="not-json")
        r = await worker.api_cancel_session("ses-1", req, make_env())
        assert r.status == 400

    async def test_already_cancelled_does_not_write(self):
        env, db, _ = _session_env(_session_row(status="cancelled"))
        r = await self._cancel({"reason": "Another reason", "hide": True}, env)
        assert r.status == 200
        assert _parse(r)["data"] == {"id": "ses-1", "status": "cancelled"}
        assert len(db.sql) == 1

    async def test_cancelled_by_another_request_first_returns_200(self):
        env, _, _ = _session_env(_session_row(), changes=0)
        r = await self._cancel({}, env)
        assert r.status == 200
        assert _parse(r)["message"] == "Session is already cancelled"

    @pytest.mark.parametrize("failing", ["lookup", "update"])
    async def test_db_error_returns_generic_500(self, failing, monkeypatch):
        capture = AsyncMock()
        monkeypatch.setattr(worker, "capture_exception", capture)
        lookup, update = make_stmt(first=_session_row()), make_stmt()
        if failing == "lookup":
            lookup.bind.return_value.first.side_effect = Exception("secret db detail")
        else:
            update.bind.return_value.run.side_effect = Exception("secret db detail")
        r = await self._cancel({}, make_env(db=MockDB([lookup, update])))
        assert r.status == 500
        assert "secret db detail" not in r.body
        capture.assert_awaited_once()

    async def test_routed_through_dispatch(self):
        env, db, update = _session_env(_session_row())
        r = await worker._dispatch(self._req({"hide": True}), env)
        assert r.status == 200
        assert db.sql[1].startswith("UPDATE sessions SET status='cancelled'")
        assert update.bind.call_args[0] == ("", 1, "ses-1")


# ---------------------------------------------------------------------------
# api_list_tags()
# ---------------------------------------------------------------------------

class TestApiListTags:
    def _req(self):
        return MockRequest(method="GET", url="http://localhost/api/tags")

    async def test_returns_empty_list_when_no_tags(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        r = await worker.api_list_tags(self._req(), env)
        assert r.status == 200
        data = _parse(r)
        assert data["tags"] == []

    async def test_returns_tags_list(self):
        tags = [MockRow(id="t-1", name="Python"), MockRow(id="t-2", name="JavaScript")]
        env = make_env(db=MockDB([make_stmt(all_results=tags)]))
        r = await worker.api_list_tags(self._req(), env)
        data = _parse(r)
        assert len(data["tags"]) == 2
        names = [t["name"] for t in data["tags"]]
        assert "Python" in names
        assert "JavaScript" in names

    async def test_each_tag_has_id_and_name(self):
        tags = [MockRow(id="t-1", name="Python")]
        env = make_env(db=MockDB([make_stmt(all_results=tags)]))
        r = await worker.api_list_tags(self._req(), env)
        tag = _parse(r)["tags"][0]
        assert "id" in tag
        assert "name" in tag


# ---------------------------------------------------------------------------
# api_add_activity_tags()
# ---------------------------------------------------------------------------

class TestApiAddActivityTags:
    def _req(self, payload, token=None):
        headers = _auth(token) if token else {}
        return json_request("/api/activity-tags", payload, headers=headers)

    async def test_no_auth_returns_401(self):
        r = await worker.api_add_activity_tags(self._req({}), make_env())
        assert r.status == 401

    async def test_missing_activity_id_returns_400(self):
        tok = _token()
        r = await worker.api_add_activity_tags(self._req({"tags": ["Python"]}, token=tok), make_env())
        assert r.status == 400

    async def test_activity_not_owned_returns_404(self):
        tok = _token(uid="host-1")
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_add_activity_tags(
            self._req({"activity_id": "act-1", "tags": ["Python"]}, token=tok), env
        )
        assert r.status == 404

    async def test_add_new_tag_to_activity(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        env = make_env(db=MockDB([
            make_stmt(first=owned),     # ownership check
            make_stmt(first=None),      # tag not found
            make_stmt(),                # INSERT tag
            make_stmt(),                # INSERT activity_tags
        ]))
        r = await worker.api_add_activity_tags(
            self._req({"activity_id": "act-1", "tags": ["Python"]}, token=tok), env
        )
        assert r.status == 200

    async def test_add_existing_tag_to_activity(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        existing_tag = MockRow(id="tag-python")
        env = make_env(db=MockDB([
            make_stmt(first=owned),
            make_stmt(first=existing_tag),  # tag found
            make_stmt(),                     # INSERT activity_tags
        ]))
        r = await worker.api_add_activity_tags(
            self._req({"activity_id": "act-1", "tags": ["Python"]}, token=tok), env
        )
        assert r.status == 200

    async def test_empty_tags_list_succeeds(self):
        tok = _token(uid="host-1")
        owned = MockRow(id="act-1")
        env = make_env(db=MockDB([make_stmt(first=owned)]))
        r = await worker.api_add_activity_tags(
            self._req({"activity_id": "act-1", "tags": []}, token=tok), env
        )
        assert r.status == 200

    async def test_invalid_json_returns_400(self):
        tok = _token()
        req = MockRequest(method="POST", url="http://localhost/api/activity-tags",
                          headers=_auth(tok), body="not-json")
        r = await worker.api_add_activity_tags(req, make_env())
        assert r.status == 400
