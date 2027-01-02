"""
Tests for activities API handlers:
  * api_list_activities()
  * api_create_activity()
  * api_get_activity()
"""

import base64
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest
from tests.helpers import (
    load_worker, MockRequest, MockRow, MockDB, RecordingDB, make_env, make_stmt, json_request,
    make_init_db_stmts,
)

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _enc(val: str) -> str:
    """Compute mock-AES ciphertext synchronously (IV = 12 zero bytes, ct = plaintext)."""
    iv = b"\x00" * 12
    return "v1:" + base64.b64encode(iv + val.encode("utf-8")).decode("ascii")


def _make_host_token(uid="host-1", username="alice", role="host"):
    return worker.create_token(uid, username, role, JWT)


def _auth_header(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# api_list_activities()
# ---------------------------------------------------------------------------

class TestApiListActivities:
    def _req(self, query=""):
        url = f"http://localhost/api/activities{('?' + query) if query else ''}"
        return MockRequest(method="GET", url=url)

    def _activity_row(self, aid="act-1", title="Python 101", atype="course",
                      fmt="self_paced", sched="ongoing", tag_names=None):
        return MockRow(
            id=aid,
            title=title,
            description=_enc("A great course"),
            type=atype,
            format=fmt,
            schedule_type=sched,
            created_at="2024-01-01T00:00:00",
            host_name_enc=_enc("Alice"),
            participant_count=5,
            session_count=2,
            tag_names=tag_names,
        )

    async def test_returns_activities_list(self):
        row = self._activity_row(tag_names='["Python"]')
        env = make_env(db=MockDB([
            make_stmt(all_results=[row]),   # single aggregate query
        ]))
        r = await worker.api_list_activities(self._req(), env)
        assert r.status == 200
        data = _parse(r)
        assert "activities" in data
        assert len(data["activities"]) == 1
        assert data["activities"][0]["title"] == "Python 101"
        assert data["activities"][0]["tags"] == ["Python"]
        assert env.DB._idx == 1

    async def test_empty_db_returns_empty_list(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        r = await worker.api_list_activities(self._req(), env)
        assert _parse(r)["activities"] == []

    async def test_type_filter_applied(self):
        row = self._activity_row(atype="meetup")
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req("type=meetup"), env)
        data = _parse(r)
        assert len(data["activities"]) == 1

    async def test_format_filter_applied(self):
        row = self._activity_row(fmt="live")
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req("format=live"), env)
        data = _parse(r)
        assert len(data["activities"]) == 1

    async def test_type_and_format_filter(self):
        row = self._activity_row()
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req("type=course&format=self_paced"), env)
        assert r.status == 200

    async def test_tag_filter_unknown_tag_returns_empty(self):
        # Tag not found → empty activities in 1 query
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        r = await worker.api_list_activities(self._req("tag=NonExistent"), env)
        data = _parse(r)
        assert data["activities"] == []
        assert env.DB._idx == 1

    async def test_tag_filter_known_tag(self):
        act_row = self._activity_row(tag_names='["Python","AI"]')
        env = make_env(db=MockDB([make_stmt(all_results=[act_row])]))
        r = await worker.api_list_activities(self._req("tag=Python"), env)
        data = _parse(r)
        assert len(data["activities"]) == 1
        assert data["activities"][0]["tags"] == ["Python", "AI"]
        assert env.DB._idx == 1

    async def test_search_filter_matches_title(self):
        row = self._activity_row(title="Python for Beginners")
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req("q=python"), env)
        data = _parse(r)
        assert len(data["activities"]) == 1

    async def test_search_filter_no_match(self):
        row = self._activity_row(title="Python for Beginners")
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req("q=javascript"), env)
        # "javascript" not in "Python for Beginners" → filtered out
        data = _parse(r)
        assert data["activities"] == []

    async def test_activity_fields_present(self):
        row = self._activity_row()
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r = await worker.api_list_activities(self._req(), env)
        act = _parse(r)["activities"][0]
        for field in ("id", "title", "description", "type", "format",
                      "schedule_type", "host_name", "participant_count",
                      "session_count", "tags", "created_at"):
            assert field in act, f"Missing field: {field}"

    async def test_missing_table_initializes_schema_and_retries(self):
        row = self._activity_row()

        failing_stmt = make_stmt()
        failing_stmt.all.side_effect = Exception("D1_ERROR: no such table: activities: SQLITE_ERROR")
        init_db_stmts = await make_init_db_stmts(worker)

        env = make_env(db=MockDB(
            [failing_stmt]                           # first list query fails
            + init_db_stmts                          # init_db schema + migration statements
            + [
                make_stmt(all_results=[row]),        # retried single list query succeeds
            ]
        ))

        r = await worker.api_list_activities(self._req(), env)
        assert r.status == 200
        data = _parse(r)
        assert len(data["activities"]) == 1
        assert data["activities"][0]["id"] == row.id

    async def test_non_missing_table_error_is_raised(self):
        failing_stmt = make_stmt()
        failing_stmt.all.side_effect = Exception("DB unavailable")
        env = make_env(db=MockDB([failing_stmt]))

        with pytest.raises(Exception, match="DB unavailable"):
            await worker.api_list_activities(self._req(), env)

    async def test_draft_status_without_auth_returns_empty(self):
        # Nonempty fixture: if the auth gate is removed, this row would leak.
        row = self._activity_row()
        row.status = "draft"
        env = make_env(db=MockDB([
            make_stmt(all_results=[row]),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_list_activities(self._req("status=draft"), env)
        assert r.status == 200
        data = _parse(r)
        assert data["activities"] == []

    async def test_archived_status_without_auth_returns_empty(self):
        row = self._activity_row()
        row.status = "archived"
        env = make_env(db=MockDB([
            make_stmt(all_results=[row]),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_list_activities(self._req("status=archived"), env)
        assert r.status == 200
        assert _parse(r)["activities"] == []

    async def test_all_status_without_auth_returns_empty(self):
        row = self._activity_row()
        row.status = "archived"
        env = make_env(db=MockDB([
            make_stmt(all_results=[row]),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_list_activities(self._req("status=all"), env)
        assert r.status == 200
        assert _parse(r)["activities"] == []

    async def test_draft_status_scopes_to_authenticated_host(self):
        token = _make_host_token(uid="host-1")
        row = self._activity_row()
        list_stmt = make_stmt(all_results=[row])
        tags_stmt = make_stmt(all_results=[])
        stmts = iter([list_stmt, tags_stmt])
        db = MagicMock()
        db.prepare = MagicMock(side_effect=lambda _sql: next(stmts))
        env = make_env(db=db)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities?status=draft",
            headers=_auth_header(token),
        )
        r = await worker.api_list_activities(req, env)
        assert r.status == 200
        assert len(_parse(r)["activities"]) == 1
        list_sql = db.prepare.call_args_list[0][0][0]
        assert "a.host_id=?" in list_sql
        assert "a.status=?" in list_sql
        assert list_stmt.bind.call_args[0] == ("host-1", "draft")


# ---------------------------------------------------------------------------
# api_create_activity()
# ---------------------------------------------------------------------------

class TestApiCreateActivity:
    def _req(self, payload, token=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return json_request("/api/activities", payload, headers=headers)

    async def test_no_auth_returns_401(self):
        env = make_env()
        r = await worker.api_create_activity(self._req({"title": "My Course"}), env)
        assert r.status == 401

    async def test_missing_title_returns_400(self):
        token = _make_host_token()
        env = make_env()
        r = await worker.api_create_activity(self._req({"description": "no title"}, token), env)
        assert r.status == 400

    async def test_successful_creation(self):
        token = _make_host_token()
        env = make_env(db=MockDB([make_stmt()]))  # INSERT run()
        r = await worker.api_create_activity(
            self._req({"title": "New Course", "description": "Awesome"}, token), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        assert data["data"]["title"] == "New Course"
        assert "id" in data["data"]

    async def test_invalid_type_defaults_to_course(self):
        token = _make_host_token()
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_create_activity(
            self._req({"title": "T", "type": "invalid_type"}, token), env
        )
        assert r.status == 200

    async def test_invalid_format_defaults_to_self_paced(self):
        token = _make_host_token()
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_create_activity(
            self._req({"title": "T", "format": "invalid"}, token), env
        )
        assert r.status == 200

    async def test_tags_are_created(self):
        token = _make_host_token()
        # Stmts: slug lookup, INSERT activity, tag lookup (not found), INSERT tag, INSERT activity_tag
        tag_stmt = make_stmt(first=None)  # tag not found
        env = make_env(db=MockDB([
            make_stmt(),   # slug lookup
            make_stmt(),   # INSERT activity
            tag_stmt,      # SELECT tag WHERE name=?
            make_stmt(),   # INSERT tag
            make_stmt(),   # INSERT activity_tags
        ]))
        r = await worker.api_create_activity(
            self._req({"title": "T", "tags": ["Python"]}, token), env
        )
        assert r.status == 200

    async def test_existing_tags_reused(self):
        token = _make_host_token()
        existing_tag = MockRow(id="tag-existing")
        env = make_env(db=MockDB([
            make_stmt(),                    # slug lookup
            make_stmt(),                    # INSERT activity
            make_stmt(first=existing_tag),  # SELECT tag WHERE name=? → found
            make_stmt(),                    # INSERT activity_tags
        ]))
        r = await worker.api_create_activity(
            self._req({"title": "T", "tags": ["Python"]}, token), env
        )
        assert r.status == 200

    async def test_db_error_returns_500(self):
        token = _make_host_token()
        stmt = make_stmt()
        stmt.bind.return_value.run.side_effect = Exception("DB error")
        env = make_env(db=MockDB([
            make_stmt(),  # slug lookup
            stmt,         # INSERT activities fails
        ]))
        r = await worker.api_create_activity(
            self._req({"title": "Course"}, token), env
        )
        assert r.status == 500

    async def test_slug_db_error_returns_500(self):
        token = _make_host_token()
        stmt = make_stmt()
        stmt.bind.return_value.first.side_effect = Exception("DB error during slug lookup")
        env = make_env(db=MockDB([stmt]))
        r = await worker.api_create_activity(
            self._req({"title": "Course"}, token), env
        )
        assert r.status == 500

    async def test_invalid_json_returns_400(self):
        token = _make_host_token()
        req = MockRequest(method="POST", url="http://localhost/api/activities",
                          headers={"Authorization": f"Bearer {token}"},
                          body="not-json")
        r = await worker.api_create_activity(req, make_env())
        assert r.status == 400


# ---------------------------------------------------------------------------
# api_get_activity()
# ---------------------------------------------------------------------------

class TestApiGetActivity:
    def _req(self, act_id="act-1", token=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return MockRequest(method="GET",
                           url=f"http://localhost/api/activities/{act_id}",
                           headers=headers)

    def _activity_row(self, host_uid="host-1", status="published"):
        return MockRow(
            id="act-1",
            title="Python 101",
            description=_enc("Great course"),
            type="course",
            format="self_paced",
            schedule_type="ongoing",
            status=status,
            created_at="2024-01-01",
            host_name_enc=_enc("Alice"),
            host_uid=host_uid,
        )

    def _count_row(self, cnt=3):
        return MockRow(cnt=cnt)

    async def test_not_found_returns_404(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_get_activity("bad-id", self._req("bad-id"), env)
        assert r.status == 404

    async def test_unauthenticated_access_returns_activity(self):
        act = self._activity_row()
        sessions_row = MockRow(
            id="ses-1", title="Intro", description=_enc("desc"),
            start_time="2024-01-01", end_time="2024-01-01", location=_enc("online"),
        )
        count = self._count_row()
        env = make_env(db=MockDB([
            make_stmt(first=act),           # SELECT activity
            make_stmt(all_results=[sessions_row]),  # SELECT sessions
            make_stmt(all_results=[]),      # SELECT tags
            make_stmt(first=count),         # COUNT enrollments
        ]))
        r = await worker.api_get_activity("act-1", self._req(), env)
        assert r.status == 200
        data = _parse(r)
        assert "activity" in data
        assert data["is_enrolled"] is False
        assert data["is_host"] is False

    async def test_authenticated_non_enrolled_user(self):
        token = _make_host_token(uid="other-user", role="member")
        act = self._activity_row(host_uid="host-1")
        count = self._count_row()
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=None),          # enrollment lookup → not enrolled
            make_stmt(all_results=[]),      # sessions
            make_stmt(all_results=[]),      # tags
            make_stmt(first=count),
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert data["is_enrolled"] is False
        assert data["is_host"] is False

    async def test_host_sees_is_host_true(self):
        token = _make_host_token(uid="host-1", role="host")
        act = self._activity_row(host_uid="host-1")
        count = self._count_row()
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=None),          # enrollment lookup
            make_stmt(all_results=[]),      # sessions
            make_stmt(all_results=[]),      # tags
            make_stmt(first=count),
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        data = _parse(r)
        assert data["is_host"] is True

    async def test_enrolled_user_sees_is_enrolled_true(self):
        token = _make_host_token(uid="member-1", role="member")
        act = self._activity_row(host_uid="host-1")
        enrollment = MockRow(id="enr-1", role="participant", status="active")
        count = self._count_row()
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=enrollment),    # enrolled
            make_stmt(all_results=[]),      # sessions
            make_stmt(all_results=[]),      # tags
            make_stmt(first=count),
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        data = _parse(r)
        assert data["is_enrolled"] is True
        assert data["enrollment"]["role"] == "participant"

    async def test_cancelled_enrollment_is_not_enrolled_and_locks_sessions(self):
        token = _make_host_token(uid="member-1", role="member")
        act = self._activity_row(host_uid="host-1")
        enrollment = MockRow(id="enr-1", role="participant", status="cancelled")
        session_row = MockRow(
            id="ses-1",
            title="Intro",
            description=_enc("secret-desc"),
            start_time="2024-01-01",
            end_time="2024-01-01",
            location=_enc("secret-link"),
        )
        count = self._count_row(cnt=0)
        interest_count = MockRow(cnt=0)
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=enrollment),
            make_stmt(first=None),                 # activity_completions
            make_stmt(first=None),                 # activity_interest
            make_stmt(all_results=[session_row]),  # sessions
            make_stmt(all_results=[]),             # tags
            make_stmt(first=count),                # COUNT enrollments
            make_stmt(first=interest_count),       # COUNT interested
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert data["is_enrolled"] is False
        assert data["enrollment"]["status"] == "cancelled"
        assert data["sessions"][0]["description"] is None
        assert data["sessions"][0]["location"] is None

    @pytest.mark.parametrize("status", ["active", "completed"])
    async def test_entitled_enrollment_decrypts_session_details(self, status):
        token = _make_host_token(uid="member-1", role="member")
        act = self._activity_row(host_uid="host-1")
        enrollment = MockRow(id="enr-1", role="participant", status=status)
        session_row = MockRow(
            id="ses-1",
            title="Intro",
            description=_enc("secret-desc"),
            start_time="2024-01-01",
            end_time="2024-01-01",
            location=_enc("secret-link"),
        )
        count = self._count_row(cnt=1)
        interest_count = MockRow(cnt=0)
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=enrollment),
            make_stmt(first=None),
            make_stmt(first=None),
            make_stmt(all_results=[session_row]),
            make_stmt(all_results=[]),
            make_stmt(first=count),
            make_stmt(first=interest_count),
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert data["is_enrolled"] is True
        assert data["enrollment"]["status"] == status
        assert data["sessions"][0]["description"] == "secret-desc"
        assert data["sessions"][0]["location"] == "secret-link"

    async def test_missing_enrollment_is_not_enrolled(self):
        token = _make_host_token(uid="member-2", role="member")
        act = self._activity_row(host_uid="host-1")
        count = self._count_row(cnt=0)
        interest_count = MockRow(cnt=0)
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=None),
            make_stmt(first=None),
            make_stmt(first=None),
            make_stmt(all_results=[]),
            make_stmt(all_results=[]),
            make_stmt(first=count),
            make_stmt(first=interest_count),
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert data["is_enrolled"] is False
        assert data["enrollment"] is None

    async def test_activity_fields_complete(self):
        act = self._activity_row()
        count = self._count_row(cnt=7)
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(all_results=[]),
            make_stmt(all_results=[]),
            make_stmt(first=count),
            make_stmt(first=self._count_row(0)),
        ]))
        r = await worker.api_get_activity("act-1", self._req(), env)
        activity = _parse(r)["activity"]
        for field in ("id", "title", "description", "type", "format",
                      "schedule_type", "host_name", "participant_count", "tags", "created_at"):
            assert field in activity
        assert activity["participant_count"] == 7

    def _changed_sessions(self):
        base = {"description": _enc("desc"), "start_time": "2030-01-01 10:00",
                "end_time": "2030-01-01 11:00", "location": _enc("online")}
        return [
            MockRow(id="ses-old", title="Row without the new columns", **base),
            MockRow(id="ses-cancelled", title="Cancelled", status="cancelled",
                    cancel_reason=_enc("I am ill"), hidden=0, **base),
            MockRow(id="ses-hidden", title="Hidden", status="cancelled",
                    cancel_reason=_enc("Private"), hidden=1, **base),
        ]

    async def _get_sessions(self, uid=None, enrollment=None):
        stmts = [make_stmt(first=self._activity_row(host_uid="host-1"))]
        if uid:
            stmts += [make_stmt(first=enrollment), make_stmt(first=None), make_stmt(first=None)]
        stmts += [make_stmt(all_results=self._changed_sessions()), make_stmt(all_results=[]),
                  make_stmt(first=self._count_row())]
        db = RecordingDB(stmts)
        token = _make_host_token(uid=uid) if uid else None
        r = await worker.api_get_activity("act-1", self._req(token=token), make_env(db=db))
        assert r.status == 200
        sql = next(q for q in db.sql if "FROM sessions" in q)
        assert "status,cancel_reason,hidden" in sql
        return r, {s["id"]: s for s in _parse(r)["sessions"]}

    async def test_host_sees_hidden_sessions_and_reasons(self):
        _, sessions = await self._get_sessions(uid="host-1")
        assert list(sessions) == ["ses-old", "ses-cancelled", "ses-hidden"]
        assert sessions["ses-old"]["status"] == "scheduled"
        assert sessions["ses-old"]["cancel_reason"] == ""
        assert sessions["ses-cancelled"]["status"] == "cancelled"
        assert sessions["ses-cancelled"]["cancel_reason"] == "I am ill"
        assert sessions["ses-hidden"]["cancel_reason"] == "Private"
        assert [s["hidden"] for s in sessions.values()] == [False, False, True]

    async def test_learner_sees_reason_but_not_hidden_sessions(self):
        enrollment = MockRow(id="enr-1", role="participant", status="active")
        _, sessions = await self._get_sessions(uid="member-1", enrollment=enrollment)
        assert list(sessions) == ["ses-old", "ses-cancelled"]
        assert sessions["ses-cancelled"]["status"] == "cancelled"
        assert sessions["ses-cancelled"]["cancel_reason"] == "I am ill"
        assert all("hidden" not in s for s in sessions.values())

    @pytest.mark.parametrize("uid", [None, "outsider"])
    async def test_outsider_never_gets_reason_or_hidden_sessions(self, uid):
        r, sessions = await self._get_sessions(uid=uid)
        assert list(sessions) == ["ses-old", "ses-cancelled"]
        assert sessions["ses-cancelled"]["status"] == "cancelled"
        assert sessions["ses-cancelled"]["cancel_reason"] is None
        assert "I am ill" not in r.body
        assert _enc("I am ill") not in r.body
        assert all("hidden" not in s for s in sessions.values())

    async def test_public_page_payload_has_status_but_no_reason_or_hidden_sessions(self):
        db = RecordingDB([
            make_stmt(first=self._activity_row()),
            make_stmt(all_results=self._changed_sessions()),
            make_stmt(all_results=[]),
            make_stmt(first=self._count_row()),
        ])
        payload = await worker._server_activity_detail_payload(make_env(db=db), "act-1")
        assert [(s["id"], s["status"], s["cancel_reason"]) for s in payload["sessions"]] == [
            ("ses-old", "scheduled", None),
            ("ses-cancelled", "cancelled", None),
        ]
        sql = next(q for q in db.sql if "FROM sessions" in q)
        assert "status,hidden" in sql
        assert "cancel_reason" not in sql

    async def test_archived_activity_hidden_from_non_host(self):
        act = self._activity_row(status="archived")
        env = make_env(db=MockDB([make_stmt(first=act)]))
        r = await worker.api_get_activity("act-1", self._req(), env)
        assert r.status == 404

    async def test_draft_activity_hidden_from_non_host(self):
        token = _make_host_token(uid="other-user", role="member")
        act = self._activity_row(host_uid="host-1", status="draft")
        env = make_env(db=MockDB([make_stmt(first=act)]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 404

    async def test_archived_activity_visible_to_host(self):
        token = _make_host_token(uid="host-1", role="host")
        act = self._activity_row(host_uid="host-1", status="archived")
        count = self._count_row()
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(first=None),          # enrollment
            make_stmt(first=None),          # completion
            make_stmt(first=None),          # interest
            make_stmt(all_results=[]),      # sessions
            make_stmt(all_results=[]),      # tags
            make_stmt(first=count),         # enrollment count
            make_stmt(first=self._count_row(0)),  # interest count
        ]))
        r = await worker.api_get_activity("act-1", self._req(token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert data["is_host"] is True
        assert data["activity"]["status"] == "archived"


class TestActivityVisibilityGates:
    """Calendar ICS + SSR detail gates (independent of api_get_activity)."""

    def _activity_row(self, host_uid="host-1", status="published"):
        return MockRow(
            id="act-1",
            title="Python 101",
            description=_enc("Great course"),
            type="course",
            format="self_paced",
            schedule_type="ongoing",
            status=status,
            slug="python-101",
            created_at="2024-01-01",
            host_name_enc=_enc("Alice"),
            host_uid=host_uid,
        )

    async def test_draft_calendar_hidden_from_non_host(self):
        token = _make_host_token(uid="other-user", role="member")
        act = self._activity_row(host_uid="host-1", status="draft")
        env = make_env(db=MockDB([make_stmt(first=act)]))
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities/act-1/calendar.ics",
            headers={"Authorization": f"Bearer {token}"},
        )
        r = await worker.api_activity_calendar_ics("act-1", req, env)
        assert r.status == 404

    async def test_draft_calendar_visible_to_host(self):
        token = _make_host_token(uid="host-1", role="host")
        act = self._activity_row(host_uid="host-1", status="draft")
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(all_results=[]),
        ]))
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities/act-1/calendar.ics",
            headers={"Authorization": f"Bearer {token}"},
        )
        r = await worker.api_activity_calendar_ics("act-1", req, env)
        assert r.status == 200

    async def test_server_detail_payload_hides_archived(self):
        act = self._activity_row(status="archived")
        env = make_env(db=MockDB([make_stmt(first=act)]))
        payload = await worker._server_activity_detail_payload(env, "act-1")
        assert payload is None


class TestApiCertificates:
    def _req(self, method="GET", path="/api/certificates", token=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return MockRequest(method=method, url=f"http://localhost{path}", headers=headers)

    async def test_generate_certificate_requires_auth(self):
        env = make_env()
        req = self._req(method="POST", path="/api/certificates/generate/enr-1")
        r = await worker.api_generate_certificate(req, env, "enr-1")
        assert r.status == 401

    async def test_generate_certificate_not_found(self):
        token = _make_host_token(uid="user-1")
        env = make_env(db=MockDB([make_stmt(first=None), make_stmt(first=None)]))
        req = self._req(method="POST", path="/api/certificates/generate/enr-1", token=token)
        r = await worker.api_generate_certificate(req, env, "enr-1")
        assert r.status == 404

    
    async def test_generate_certificate_success(self):
        token = _make_host_token(uid="user-1")
        enr = MockRow(
            id="enr-1",
            user_id="user-1",
            host_id="host-1",
            status="completed",
            activity_id="act-1",
        )

        insert = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=enr),                  # fetch enrollment
            make_stmt(first=None),                 # existing certificate
            make_stmt(first=enr),                  # eligibility enrollment
            make_stmt(first=MockRow(id="c")),       # eligibility completion
            make_stmt(all_results=[]),              # eligibility assessments
            insert,                                 # insert certificate
            make_stmt(),                            # notification, if DB-backed
        ]))
        req = self._req(
            method="POST",
            path="/api/certificates/generate/enr-1",
            token=token,
        )
        r = await worker.api_generate_certificate(req, env, "enr-1")

        assert r.status == 200
        data = _parse(r)
        insert.bind.assert_called_once_with(data["data"]["uuid"], "enr-1")
        insert.bind.return_value.run.assert_awaited_once()
        assert "/certificate.html?uuid=" in data["data"]["url"]

    async def test_generate_certificate_by_activity_id_fallback(self):
        token = _make_host_token(uid="user-1")
        enr = MockRow(
            id="enr-1",
            user_id="user-1",
            host_id="host-1",
            status="completed",
            activity_id="act-1",
        )
        insert = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=None),                  # enrollment ID lookup
            make_stmt(first=enr),                   # activity ID fallback
            make_stmt(first=None),                  # existing certificate
            make_stmt(first=enr),                   # eligibility enrollment
            make_stmt(first=MockRow(id="c")),       # eligibility completion
            make_stmt(all_results=[]),              # eligibility assessments
            insert,                                 # insert certificate
            make_stmt(),                            # notification, if DB-backed
        ]))

        req = self._req(
            method="POST",
            path="/api/certificates/generate/act-1",
            token=token,
        )
        r = await worker.api_generate_certificate(req, env, "act-1")

        assert r.status == 200
        data = _parse(r)
        insert.bind.assert_called_once_with(data["data"]["uuid"], "enr-1")
        insert.bind.return_value.run.assert_awaited_once()

    async def test_get_certificate_not_found(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        req = self._req(method="GET", path="/api/certificates/cert-uuid")
        r = await worker.api_get_certificate(req, env, "cert-uuid")
        assert r.status == 404


# ---------------------------------------------------------------------------
# N+1 Query Elimination & Batch Decryption (SQLite-backed query counter)
# ---------------------------------------------------------------------------

class _SqliteBoundStmt:
    def __init__(self, conn, sql, params):
        self._conn = conn
        self._sql = sql
        self._params = params

    async def all(self):
        cur = self._conn.execute(self._sql, self._params)
        return SimpleNamespace(results=[MockRow(**dict(r)) for r in cur.fetchall()])

    async def first(self):
        cur = self._conn.execute(self._sql, self._params)
        row = cur.fetchone()
        return MockRow(**dict(row)) if row is not None else None

    async def run(self):
        cur = self._conn.execute(self._sql, self._params)
        self._conn.commit()
        return SimpleNamespace(meta={"changes": cur.rowcount})


class _SqliteStmt(_SqliteBoundStmt):
    def __init__(self, conn, sql):
        super().__init__(conn, sql, ())

    def bind(self, *params):
        return _SqliteBoundStmt(self._conn, self._sql, params)


class _CountingSqliteDB:
    """In-memory SQLite D1 adapter that tracks exact SQL query count."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.queries = []

    def prepare(self, sql):
        self.queries.append(sql)
        return _SqliteStmt(self.conn, sql)

    def reset_counts(self):
        self.queries.clear()


async def _setup_populated_sqlite_env():
    db = _CountingSqliteDB()
    env = make_env(db=db)
    await worker.init_db(env)

    # Seed 5 hosts
    for h in range(5):
        db.conn.execute(
            "INSERT INTO users (id, username_hash, email_hash, name, username, email, password_hash, role)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"host-{h}",
                f"uh-{h}",
                f"eh-{h}",
                _enc(f"Host {h}"),
                _enc(f"host_{h}"),
                _enc(f"host{h}@example.com"),
                "pw",
                _enc("host"),
            ),
        )

    # Seed member user for dashboard joined activities
    db.conn.execute(
        "INSERT INTO users (id, username_hash, email_hash, name, username, email, password_hash, role)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "member-1", "uh-m1", "eh-m1",
            _enc("Member One"), _enc("member1"), _enc("m1@example.com"),
            "pw", _enc("member"),
        ),
    )

    # Seed tags (including one containing a comma)
    tag_names = ["Python", "AI", "Web, Frontend", "Systems"]
    for idx, tname in enumerate(tag_names):
        db.conn.execute("INSERT INTO tags (id, name) VALUES (?, ?)", (f"tag-{idx}", tname))

    # Seed 50 activities across 5 hosts with tags, enrollments, and sessions
    for i in range(50):
        aid = f"act-{i:02d}"
        host_id = f"host-{i % 5}"
        db.conn.execute(
            "INSERT INTO activities (id, title, description, type, format, schedule_type, host_id, status, slug)"
            " VALUES (?, ?, ?, 'course', 'self_paced', 'ongoing', ?, 'published', ?)",
            (aid, f"Activity {i}", _enc(f"Description {i}"), host_id, aid),
        )
        # Attach 2 tags to most activities, 0 tags to every 10th activity
        if i % 10 != 0:
            db.conn.execute(
                "INSERT INTO activity_tags (activity_id, tag_id) VALUES (?, ?)",
                (aid, "tag-0"),
            )
            db.conn.execute(
                "INSERT INTO activity_tags (activity_id, tag_id) VALUES (?, ?)",
                (aid, f"tag-{(i % 3) + 1}"),
            )
        # Enroll member-1 in 10 activities hosted by others
        if i < 10:
            db.conn.execute(
                "INSERT INTO enrollments (id, activity_id, user_id, role, status)"
                " VALUES (?, ?, ?, 'participant', 'active')",
                (f"enr-{i}", aid, "member-1"),
            )

    db.conn.commit()
    db.reset_counts()
    return db, env


class TestQueryCountAndBatchDecrypt:
    async def test_list_50_activities_executes_exactly_one_sql_query(self):
        db, env = await _setup_populated_sqlite_env()
        try:
            req = MockRequest(method="GET", url="http://localhost/api/activities")
            r = await worker.api_list_activities(req, env)
            assert r.status == 200
            data = _parse(r)
            assert len(data["activities"]) == 50
            assert len(db.queries) == 1

            by_id = {a["id"]: a for a in data["activities"]}
            assert by_id["act-00"]["tags"] == []
            assert by_id["act-00"]["host_name"] == "Host 0"
            assert by_id["act-00"]["description"] == "Description 0"
            assert by_id["act-01"]["tags"] == ["Python", "Web, Frontend"]
            assert by_id["act-02"]["tags"] == ["Python", "Systems"]
            assert by_id["act-02"]["host_name"] == "Host 2"
            assert by_id["act-02"]["participant_count"] == 1
        finally:
            db.conn.close()

    async def test_list_activities_with_tag_filter_executes_exactly_one_sql_query(self):
        db, env = await _setup_populated_sqlite_env()
        try:
            req = MockRequest(method="GET", url="http://localhost/api/activities?tag=AI")
            r = await worker.api_list_activities(req, env)
            assert r.status == 200
            data = _parse(r)
            assert len(db.queries) == 1
            assert len(data["activities"]) > 0
            for act in data["activities"]:
                assert "AI" in act["tags"]
                assert "Python" in act["tags"]
        finally:
            db.conn.close()

    async def test_server_list_activities_executes_exactly_one_sql_query(self):
        db, env = await _setup_populated_sqlite_env()
        try:
            payload = await worker._server_list_activities(env, limit=50)
            assert len(db.queries) == 1
            assert len(payload["activities"]) == 50
        finally:
            db.conn.close()

    async def test_batch_decrypt_deduplicates_host_names_in_single_pass(self):
        db, env = await _setup_populated_sqlite_env()
        try:
            orig = worker.decrypt_aes_with_key
            decrypt_calls = []

            async def _spy(ciphertext, crypto_key, secret):
                decrypt_calls.append(ciphertext)
                return await orig(ciphertext, crypto_key, secret)

            with patch.object(worker, "decrypt_aes_with_key", side_effect=_spy):
                req = MockRequest(method="GET", url="http://localhost/api/activities")
                r = await worker.api_list_activities(req, env)

            assert r.status == 200
            assert len(db.queries) == 1
            # 50 unique descriptions + 5 unique host names = 55 decryptions (not 100)
            assert len(decrypt_calls) == 55
        finally:
            db.conn.close()

    async def test_dashboard_eliminates_n_plus_one_tag_queries(self):
        db, env = await _setup_populated_sqlite_env()
        try:
            # host-0 hosts 10 activities; enroll host-0 in 5 activities hosted by host-1..4
            for i in range(1, 6):
                db.conn.execute(
                    "INSERT INTO enrollments (id, activity_id, user_id, role, status)"
                    " VALUES (?, ?, ?, 'participant', 'active')",
                    (f"enr-h0-{i}", f"act-{i:02d}", "host-0"),
                )
            db.conn.commit()
            db.reset_counts()

            tok = _make_host_token(uid="host-0", username="host_0", role="host")
            req = MockRequest(method="GET", url="http://localhost/api/dashboard", headers=_auth_header(tok))
            r = await worker.api_dashboard(req, env)
            assert r.status == 200
            data = _parse(r)

            # Exactly 2 SQL queries (hosted + joined), never 2 + N_hosted + N_joined
            assert len(db.queries) == 2
            assert len(data["hosted_activities"]) == 10
            assert len(data["joined_activities"]) == 5
            hosted_by_id = {a["id"]: a for a in data["hosted_activities"]}
            assert hosted_by_id["act-05"]["tags"] == ["Python", "Systems"]
            joined_by_id = {a["id"]: a for a in data["joined_activities"]}
            assert joined_by_id["act-01"]["host_name"] == "Host 1"
            assert joined_by_id["act-01"]["tags"] == ["Python", "Web, Frontend"]
        finally:
            db.conn.close()
