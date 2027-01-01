"""
Tests for notification triggers on register/join/create_session, and session reminders.
"""

import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from tests.helpers import load_worker, MockRow, MockDB, RecordingDB, make_env, make_stmt, json_request

worker = load_worker()
JWT = "test-jwt-secret"


def _auth_header(uid="uid-1", username="alice", role="member"):
    token = worker.create_token(uid, username, role, JWT)
    return {"Authorization": f"Bearer {token}"}


class TestNotificationTriggers:
    async def test_join_creates_notifications(self):
        act = MockRow(id="act-1", title="Activity", host_id="host-1")
        stmt_act = make_stmt(first=act)
        stmt_insert = make_stmt()
        stmt_insert.bind.return_value.run = AsyncMock(
            return_value=MagicMock(meta=MagicMock(changes=1))
        )
        stmt_name = make_stmt(first=MockRow(name="v1:Bob"))
        stmt_pref_select_1 = make_stmt(first=None)
        stmt_notif_insert_1 = make_stmt()
        stmt_pref_select_2 = make_stmt(first=None)
        stmt_notif_insert_2 = make_stmt()
        env = make_env(
            db=MockDB([
                stmt_act,
                stmt_insert,
                stmt_name,
                stmt_pref_select_1,
                stmt_notif_insert_1,
                stmt_pref_select_2,
                stmt_notif_insert_2,
            ]),
            jwt_secret=JWT,
        )
        req = json_request(
            "/api/join",
            {"activity_id": "act-1", "role": "participant"},
            headers=_auth_header(uid="user-1", username="bob"),
        )
        resp = await worker.api_join(req, env)
        assert resp.status == 200
        assert stmt_notif_insert_1.bind.return_value.run.called
        assert stmt_notif_insert_2.bind.return_value.run.called
        assert stmt_notif_insert_1.bind.call_args[0][1] == "user-1"
        assert stmt_notif_insert_2.bind.call_args[0][1] == "host-1"

    async def test_create_session_creates_notifications(self):
        owned = MockRow(id="act-1")
        act_row = MockRow(title="Activity")
        enrollee_rows = [MockRow(user_id="user-2")]
        stmt_owned = make_stmt(first=owned)
        stmt_insert_session = make_stmt()
        stmt_act_title = make_stmt(first=act_row)
        stmt_enrollees = make_stmt(all_results=enrollee_rows)
        stmt_pref_batch = make_stmt(all_results=[])
        stmt_notif_insert = make_stmt()
        env = make_env(
            db=MockDB([
                stmt_owned,
                stmt_insert_session,
                stmt_act_title,
                stmt_enrollees,
                stmt_pref_batch,
                stmt_notif_insert,
            ]),
            jwt_secret=JWT,
        )
        req = json_request(
            "/api/sessions",
            {
                "activity_id": "act-1",
                "title": "Session 1",
                "description": "desc",
                "start_time": "2026-05-30 10:00",
                "end_time": "2026-05-30 11:00",
                "location": "Room",
            },
            headers=_auth_header(uid="host-1", username="host"),
        )
        resp = await worker.api_create_session(req, env)
        assert resp.status == 200
        assert stmt_notif_insert.bind.return_value.run.called
        assert stmt_notif_insert.bind.call_args[0][1] == "user-2"


class TestScheduledReminders:
    async def test_query_excludes_cancelled_sessions(self):
        db = RecordingDB([make_stmt(all_results=[])])
        assert await worker.run_scheduled_reminders(make_env(db=db)) == {"sent": 0}
        assert "s.status<>'cancelled'" in db.sql[0]

        # Run the real query against a database upgraded by the real migration.
        migration = Path(__file__).parent.parent / "migrations" / "0021_session_changes.sql"
        con = sqlite3.connect(":memory:")
        con.executescript("""
            CREATE TABLE users (id TEXT, email TEXT, username TEXT);
            CREATE TABLE activities (id TEXT, slug TEXT, title TEXT);
            CREATE TABLE enrollments (activity_id TEXT, user_id TEXT, status TEXT);
            CREATE TABLE sessions (id TEXT, activity_id TEXT, title TEXT, start_time TEXT, end_time TEXT);
            INSERT INTO users VALUES ('user-1', '', '');
            INSERT INTO activities VALUES ('act-1', 'act', 'Activity');
            INSERT INTO enrollments VALUES ('act-1', 'user-1', 'active');
            INSERT INTO sessions SELECT value, 'act-1', value, datetime('now', '+2 hours'), NULL
              FROM (SELECT 'scheduled' AS value UNION SELECT 'rescheduled' UNION SELECT 'cancelled');
        """)
        con.executescript(migration.read_text(encoding="utf-8"))
        con.execute("UPDATE sessions SET status=id WHERE id<>'scheduled'")
        found = {row[0] for row in con.execute(db.sql[0])}
        con.close()
        assert found == {"scheduled", "rescheduled"}
