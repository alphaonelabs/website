"""
Tests for host session edit, reschedule, and cancel flows.
"""

import base64
import json

from unittest.mock import AsyncMock

from tests.helpers import load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, json_request

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _enc(val: str) -> str:
    iv = b"\x00" * 12
    return "v1:" + base64.b64encode(iv + val.encode("utf-8")).decode("ascii")


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="host-1", username="alice", role="host"):
    return worker.create_token(uid, username, role, JWT)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _session_row(**overrides):
    data = dict(
        id="ses-1",
        activity_id="act-1",
        title="Intro",
        description=_enc("Week 1"),
        start_time="2026-10-20 18:00",
        end_time="2026-10-20 19:00",
        location=_enc("Room 1"),
        status="scheduled",
        cancel_reason="",
        cancelled_visible=1,
        last_updated_at=None,
        calendar_sequence=0,
        host_id="host-1",
        activity_title="Python Workshop",
        activity_slug="python-workshop",
    )
    data.update(overrides)
    return MockRow(**data)


def _patch_req(payload, token=None, session_id="ses-1"):
    headers = _auth(token) if token else {}
    return json_request(f"/api/sessions/{session_id}", payload, headers=headers, method="PATCH")


def _cancel_req(payload=None, token=None, session_id="ses-1"):
    headers = _auth(token) if token else {}
    return json_request(
        f"/api/sessions/{session_id}/cancel",
        payload if payload is not None else {},
        headers=headers,
    )


class TestApiUpdateSession:
    async def test_no_auth_returns_401(self):
        r = await worker.api_update_session("ses-1", _patch_req({"title": "New"}), make_env())
        assert r.status == 401

    async def test_missing_fields_returns_400(self):
        tok = _token()
        r = await worker.api_update_session("ses-1", _patch_req({}, token=tok), make_env())
        assert r.status == 400

    async def test_invalid_start_time_returns_400(self):
        tok = _token()
        env = make_env(db=MockDB([make_stmt(first=_session_row())]), enc_key=SECRET, jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1", _patch_req({"start_time": "not-a-date"}, token=tok), env
        )
        assert r.status == 400

    async def test_session_not_found_returns_404(self):
        tok = _token()
        env = make_env(db=MockDB([make_stmt(first=None)]), jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1", _patch_req({"title": "New"}, token=tok), env
        )
        assert r.status == 404

    async def test_non_host_returns_403(self):
        tok = _token(uid="other-host")
        env = make_env(db=MockDB([make_stmt(first=_session_row())]), jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1", _patch_req({"title": "New"}, token=tok), env
        )
        assert r.status == 403

    async def test_cancelled_session_cannot_be_edited(self):
        tok = _token()
        env = make_env(
            db=MockDB([make_stmt(first=_session_row(status="cancelled"))]),
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1", _patch_req({"title": "New"}, token=tok), env
        )
        assert r.status == 409

    async def test_host_can_reschedule_session(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                update_stmt,
                make_stmt(),                 # clear old reminders after time change
                make_stmt(),                 # persist notification job
                make_stmt(),                 # claim job
                make_stmt(all_results=[]),  # no enrollees
                make_stmt(),                 # mark job delivered
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"start_time": "2026-10-21 18:00", "end_time": "2026-10-21 19:00"}, token=tok),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "rescheduled"
        assert data["data"]["calendar_sequence"] == 1
        bound = update_stmt.bind.call_args[0]
        assert bound[2] == "2026-10-21 18:00"
        assert bound[5] == "rescheduled"
        assert bound[6] == 1

    async def test_time_change_notifies_enrolled_learners(self):
        tok = _token()
        notif_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                make_stmt(),  # update
                make_stmt(),  # persist job
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[]),
                make_stmt(first=None),  # delivery row
                make_stmt(first=None),  # existing notification
                notif_stmt,
                make_stmt(),  # upsert delivery
                make_stmt(),  # mark job delivered
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"location": "Room 9"}, token=tok),
            env,
        )
        assert r.status == 200
        assert notif_stmt.bind.return_value.run.called
        assert notif_stmt.bind.call_args[0][1] == "user-2"

    async def test_session_notify_disabled_skips_learner_notice(self):
        tok = _token()
        notif_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                make_stmt(),
                make_stmt(),  # clear reminders after time change
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[MockRow(user_id="user-2", enabled=0)]),
                make_stmt(),  # upsert skipped delivery
                make_stmt(),  # mark job delivered
                notif_stmt,
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"start_time": "2026-10-22 10:00", "end_time": "2026-10-22 11:00"}, token=tok),
            env,
        )
        assert r.status == 200
        assert not notif_stmt.bind.called


class TestApiCancelSession:
    async def test_no_auth_returns_401(self):
        r = await worker.api_cancel_session("ses-1", _cancel_req(), make_env())
        assert r.status == 401

    async def test_non_host_returns_403(self):
        tok = _token(uid="member-1", role="member")
        env = make_env(db=MockDB([make_stmt(first=_session_row())]), jwt_secret=JWT)
        r = await worker.api_cancel_session("ses-1", _cancel_req(token=tok), env)
        assert r.status == 403

    async def test_already_cancelled_returns_409(self):
        tok = _token()
        env = make_env(
            db=MockDB([make_stmt(first=_session_row(status="cancelled"))]),
            jwt_secret=JWT,
        )
        r = await worker.api_cancel_session("ses-1", _cancel_req(token=tok), env)
        assert r.status == 409

    async def test_host_can_cancel_and_keep_visible_by_default(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                update_stmt,
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[]),
                make_stmt(),
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_cancel_session(
            "ses-1",
            _cancel_req({"reason": "Instructor sick"}, token=tok),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "cancelled"
        assert data["data"]["cancelled_visible"] is True
        bound = update_stmt.bind.call_args[0]
        assert bound[1] == 1
        assert bound[2] == 1

    async def test_host_can_hide_cancelled_session(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                update_stmt,
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[]),
                make_stmt(),
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_cancel_session(
            "ses-1",
            _cancel_req({"cancelled_visible": False}, token=tok),
            env,
        )
        assert r.status == 200
        assert _parse(r)["data"]["cancelled_visible"] is False
        assert update_stmt.bind.call_args[0][1] == 0

    async def test_cancel_notifies_enrolled_learners(self):
        tok = _token()
        notif_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                make_stmt(),
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[]),
                make_stmt(first=None),
                make_stmt(first=None),
                notif_stmt,
                make_stmt(),
                make_stmt(),
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_cancel_session("ses-1", _cancel_req(token=tok), env)
        assert r.status == 200
        assert notif_stmt.bind.return_value.run.called
        assert notif_stmt.bind.call_args[0][1] == "user-2"


class TestSessionVisibilityAndCalendar:
    async def test_hidden_cancelled_session_omitted_for_learners(self):
        act = MockRow(
            id="act-1",
            title="Python 101",
            description=_enc("Great course"),
            type="course",
            format="self_paced",
            schedule_type="ongoing",
            created_at="2024-01-01",
            host_name_enc=_enc("Alice"),
            host_uid="host-1",
        )
        hidden = MockRow(
            id="ses-hidden",
            title="Cancelled lab",
            description=_enc("desc"),
            start_time="2026-10-20 18:00",
            end_time="2026-10-20 19:00",
            location=_enc("Room 1"),
            status="cancelled",
            cancelled_visible=0,
            cancel_reason=_enc("Moved online"),
        )
        visible = MockRow(
            id="ses-visible",
            title="Intro",
            description=_enc("desc"),
            start_time="2026-10-21 18:00",
            end_time="2026-10-21 19:00",
            location=_enc("Room 1"),
            status="rescheduled",
            cancelled_visible=1,
        )
        env = make_env(db=MockDB([
            make_stmt(first=act),
            make_stmt(all_results=[hidden, visible]),
            make_stmt(all_results=[]),
            make_stmt(first=MockRow(cnt=1)),
        ]), enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/act-1")
        r = await worker.api_get_activity("act-1", req, env)
        sessions = _parse(r)["sessions"]
        assert [s["id"] for s in sessions] == ["ses-visible"]
        assert sessions[0]["status"] == "rescheduled"

    async def test_activity_calendar_uses_sequence_and_cancelled_status(self):
        act_row = MockRow(
            id="act-1",
            slug="python-workshop",
            title="Python Workshop",
            description=_enc("Learn Python fast"),
            host_id="host-1",
            host_name_enc=_enc("Alice"),
            host_uid="host-1",
            created_at="2026-10-01 10:00:00",
        )
        ses_row = MockRow(
            id="ses-1",
            activity_id="act-1",
            title="Session 1",
            description=_enc("Notes"),
            start_time="2026-10-20 18:00:00",
            end_time="2026-10-20 19:30:00",
            location=_enc("Room 1"),
            created_at="2026-10-02 10:00:00",
            status="cancelled",
            cancelled_visible=0,
            last_updated_at="2026-10-10 09:00:00",
            calendar_sequence=3,
        )
        env = make_env(db=MockDB([
            make_stmt(first=act_row),
            make_stmt(all_results=[ses_row]),
        ]), enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/python-workshop/calendar.ics")
        resp = await worker.api_activity_calendar_ics("python-workshop", req, env)
        assert resp.status == 200
        assert "STATUS:CANCELLED\r\n" in resp.body
        assert "SEQUENCE:3\r\n" in resp.body
        assert "UID:session-ses-1@alphaonelabs.com" in resp.body
        assert "SUMMARY:Cancelled session" in resp.body
        assert "Session 1" not in resp.body
        assert "Room 1" not in resp.body

    def test_generate_vcalendar_honors_sequence(self):
        ics = worker._generate_vcalendar([{
            "uid": "session-123@alphaonelabs.com",
            "summary": "Updated session",
            "start_time": "2026-10-25T14:00:00Z",
            "end_time": "2026-10-25T15:30:00Z",
            "status": "CONFIRMED",
            "sequence": 4,
        }])
        assert "SEQUENCE:4\r\n" in ics
        assert "STATUS:CONFIRMED\r\n" in ics


class TestSessionReminders:
    def _row(self, **overrides):
        data = dict(
            session_id="ses-1",
            session_title="Intro",
            start_time="2026-10-20 18:00",
            session_status="scheduled",
            activity_id="act-1",
            activity_slug="python-workshop",
            activity_title="Python Workshop",
            user_id="user-2",
            email=_enc("learner@example.com"),
            username=_enc("learner"),
        )
        data.update(overrides)
        return MockRow(**data)

    async def test_cancelled_session_does_not_send_reminder(self):
        env = make_env(
            db=MockDB([make_stmt(all_results=[self._row(session_status="cancelled")])]),
            enc_key=SECRET,
        )
        result = await worker.run_scheduled_reminders(env)
        assert result["sent"] == 0

    async def test_existing_legacy_reminder_is_not_resent(self):
        env = make_env(
            db=MockDB([
                make_stmt(all_results=[self._row()]),
                make_stmt(first=MockRow(status="scheduled", start_time="2026-10-20 18:00", calendar_sequence=0)),
                make_stmt(first=None),  # new related_id key
                make_stmt(first=MockRow(id="notif-1")),  # legacy session_id key
            ]),
            enc_key=SECRET,
        )
        result = await worker.run_scheduled_reminders(env)
        assert result["sent"] == 0

    async def test_rescheduled_session_can_send_fresh_reminder(self):
        pref_stmt = make_stmt(first=None)
        insert_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(all_results=[self._row(
                    session_status="rescheduled",
                    start_time="2026-10-22 18:00",
                    session_sequence=2,
                )]),
                make_stmt(first=MockRow(
                    status="rescheduled",
                    start_time="2026-10-22 18:00",
                    calendar_sequence=2,
                )),
                make_stmt(first=None),  # new related_id key
                pref_stmt,              # _create_notification preference lookup
                insert_stmt,            # notification insert
                make_stmt(first=None),  # session_notify preference
            ]),
            enc_key=SECRET,
        )
        result = await worker.run_scheduled_reminders(env)
        assert result["sent"] == 1
        assert insert_stmt.bind.return_value.run.called
        assert insert_stmt.bind.call_args[0][5] == "ses-1:2026-10-22 18:00"


class TestSessionLifecycleDispatcher:
    async def test_patch_session_routed(self):
        req = json_request("/api/sessions/ses-1", {"title": "New"}, method="PATCH")
        r = await worker._dispatch(req, make_env())
        assert r.status == 401

    async def test_cancel_session_routed(self):
        req = json_request("/api/sessions/ses-1/cancel", {})
        r = await worker._dispatch(req, make_env())
        assert r.status == 401


class TestSessionLifecycleReviewFixes:
    async def test_malformed_timestamp_is_rejected(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([make_stmt(first=_session_row()), update_stmt]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"start_time": "2027-01-20T99:99"}, token=tok),
            env,
        )
        assert r.status == 400
        assert not update_stmt.bind.called

    async def test_invalid_timezone_offset_is_rejected(self):
        tok = _token()
        env = make_env(db=MockDB([make_stmt(first=_session_row())]), enc_key=SECRET, jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"start_time": "2027-01-20T18:00:00+99:00"}, token=tok),
            env,
        )
        assert r.status == 400

    async def test_title_only_update_keeps_offset_timestamp(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row(
                    start_time="2027-01-20T18:00:00-05:00",
                    end_time="2027-01-20T19:00:00-05:00",
                )),
                update_stmt,
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[]),
                make_stmt(),
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"title": "Renamed"}, token=tok),
            env,
        )
        assert r.status == 200
        assert _parse(r)["data"]["status"] == "scheduled"
        bound = update_stmt.bind.call_args[0]
        assert bound[2] == "2027-01-20T18:00:00-05:00"
        assert bound[3] == "2027-01-20T19:00:00-05:00"
        assert bound[5] == "scheduled"

    async def test_equivalent_offset_timestamp_is_not_a_reschedule(self):
        tok = _token()
        update_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row(
                    start_time="2027-01-20T18:00:00-05:00",
                    end_time="2027-01-20T19:00:00-05:00",
                )),
                update_stmt,
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({
                "start_time": "2027-01-20T23:00:00Z",
                "end_time": "2027-01-21T00:00:00Z",
            }, token=tok),
            env,
        )
        assert r.status == 200
        assert _parse(r)["message"] == "Session unchanged"
        assert not update_stmt.bind.called

    async def test_stale_update_returns_conflict(self):
        tok = _token()
        update_stmt = make_stmt()
        persist_stmt = make_stmt()
        update_stmt.bind.return_value.run = AsyncMock(
            return_value=type("R", (), {"meta": {"changes": 0}})()
        )
        env = make_env(
            db=MockDB([make_stmt(first=_session_row()), update_stmt, persist_stmt]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"title": "Nope"}, token=tok),
            env,
        )
        assert r.status == 409
        assert not persist_stmt.bind.called

    async def test_stale_cancel_returns_conflict(self):
        tok = _token()
        update_stmt = make_stmt()
        persist_stmt = make_stmt()
        update_stmt.bind.return_value.run = AsyncMock(
            return_value=type("R", (), {"meta": {"changes": 0}})()
        )
        env = make_env(
            db=MockDB([make_stmt(first=_session_row()), update_stmt, persist_stmt]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_cancel_session("ses-1", _cancel_req(token=tok), env)
        assert r.status == 409
        assert not persist_stmt.bind.called

    async def test_notification_failure_still_saves_and_can_retry(self):
        tok = _token()
        enrollee_stmt = make_stmt()
        enrollee_stmt.bind.return_value.all = AsyncMock(side_effect=Exception("enrollee lookup failed"))
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row()),
                make_stmt(),
                make_stmt(),
                make_stmt(),  # claim job
                enrollee_stmt,
                make_stmt(),  # mark pending
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"location": "Room 9"}, token=tok),
            env,
        )
        assert r.status == 200

        notif_stmt = make_stmt()
        retry_env = make_env(
            db=MockDB([
                make_stmt(all_results=[MockRow(
                    id="job-1",
                    session_id="ses-1",
                    activity_id="act-1",
                    host_id="host-1",
                    kind="updated",
                    calendar_sequence=1,
                    title="Intro",
                    activity_title="Python Workshop",
                    activity_slug="python-workshop",
                    start_time="2026-10-20 18:00",
                    location=_enc("Room 9"),
                    reason="",
                )]),
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[]),
                make_stmt(first=None),
                make_stmt(first=None),
                notif_stmt,
                make_stmt(),
                make_stmt(),
            ]),
            enc_key=SECRET,
        )
        result = await worker.process_pending_session_notification_jobs(retry_env)
        assert result["delivered"] == 1
        assert notif_stmt.bind.return_value.run.called

    async def test_retry_does_not_duplicate_existing_notification(self):
        notif_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(all_results=[MockRow(
                    id="job-1",
                    session_id="ses-1",
                    activity_id="act-1",
                    host_id="host-1",
                    kind="cancelled",
                    calendar_sequence=1,
                    title="Intro",
                    activity_title="Python Workshop",
                    activity_slug="python-workshop",
                    start_time="2026-10-20 18:00",
                    location="",
                    reason="",
                )]),
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[]),
                make_stmt(first=MockRow(in_app=0, email=0)),
                make_stmt(first=MockRow(id="notif-existing")),
                make_stmt(),
                make_stmt(),
                notif_stmt,
            ]),
            enc_key=SECRET,
        )
        result = await worker.process_pending_session_notification_jobs(env)
        assert result["delivered"] == 1
        assert not notif_stmt.bind.called

    async def test_email_heading_escapes_html_session_title(self, monkeypatch):
        captured = {}

        async def fake_send(to_email, subject, html, env):
            captured["subject"] = subject
            captured["html"] = html
            return True

        monkeypatch.setattr(worker, "_send_email", fake_send)
        tok = _token()
        env = make_env(
            db=MockDB([
                make_stmt(first=_session_row(title='<a href="https://evil.example">Confirm</a>')),
                make_stmt(),
                make_stmt(),
                make_stmt(),  # claim job
                make_stmt(all_results=[MockRow(user_id="user-2")]),
                make_stmt(all_results=[]),
                make_stmt(first=None),
                make_stmt(first=None),
                make_stmt(),
                make_stmt(first=MockRow(email=_enc("learner@example.com"), username=_enc("learner"))),
                make_stmt(),
                make_stmt(),
            ]),
            enc_key=SECRET,
            jwt_secret=JWT,
        )
        env.SENDGRID_API_KEY = "sg-test"
        env.MAILGUN_SENDING_KEY = ""
        env.MAILGUN_API_KEY = ""
        env.MAILGUN_DOMAIN = ""
        r = await worker.api_cancel_session("ses-1", _cancel_req(token=tok), env)
        assert r.status == 200
        assert "<a href=" in captured["subject"]
        assert "<h1" in captured["html"]
        assert '<a href="https://evil.example">' not in captured["html"]
        assert "&lt;a href=&quot;https://evil.example&quot;&gt;Confirm&lt;/a&gt;" in captured["html"]

    def test_strict_parser_accepts_valid_values_and_rejects_suffixes(self):
        assert worker._parse_session_timestamp_strict("2027-01-20") is not None
        assert worker._parse_session_timestamp_strict("2027-01-20 18:00") is not None
        assert worker._parse_session_timestamp_strict("2027-01-20T18:00:00Z") is not None
        assert worker._parse_session_timestamp_strict("2027-01-20T18:00:00-05:00") is not None
        assert worker._parse_session_timestamp_strict("2027-01-20T99:99") is None
        assert worker._parse_session_timestamp_strict("2027-01-20foo") is None
        assert worker._parse_session_timestamp_strict("2027-01-20T18:00:00+99:00") is None


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.sql = []

    def prepare(self, sql):
        self.sql.append(sql)
        return super().prepare(sql)


class TestSessionLifecycleFinalReviewFixes:
    async def test_time_change_clears_prior_reminders(self):
        tok = _token()
        db = RecordingDB([
            make_stmt(first=_session_row()),
            make_stmt(),
            make_stmt(),  # clear reminders
            make_stmt(),  # persist job
            make_stmt(),  # claim job
            make_stmt(all_results=[]),
            make_stmt(),
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"start_time": "2026-10-21 18:00", "end_time": "2026-10-21 19:00"}, token=tok),
            env,
        )
        assert r.status == 200
        assert any("DELETE FROM notifications" in sql and "session_reminder" in sql for sql in db.sql)

    async def test_title_only_update_does_not_clear_reminders(self):
        tok = _token()
        db = RecordingDB([
            make_stmt(first=_session_row()),
            make_stmt(),
            make_stmt(),  # persist job
            make_stmt(),  # claim job
            make_stmt(all_results=[]),
            make_stmt(),
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        r = await worker.api_update_session(
            "ses-1",
            _patch_req({"title": "Renamed"}, token=tok),
            env,
        )
        assert r.status == 200
        assert not any("DELETE FROM notifications" in sql for sql in db.sql)

    async def test_unclaimed_job_is_not_delivered_twice(self):
        claim_stmt = make_stmt()
        claim_stmt.bind.return_value.run = AsyncMock(
            return_value=type("R", (), {"meta": {"changes": 0}})()
        )
        notif_stmt = make_stmt()
        env = make_env(
            db=MockDB([
                make_stmt(all_results=[MockRow(
                    id="job-1",
                    session_id="ses-1",
                    activity_id="act-1",
                    host_id="host-1",
                    kind="updated",
                    calendar_sequence=1,
                    title="Intro",
                    activity_title="Python Workshop",
                    activity_slug="python-workshop",
                    start_time="2026-10-20 18:00",
                    location="",
                    reason="",
                )]),
                claim_stmt,
                notif_stmt,
            ]),
            enc_key=SECRET,
        )
        result = await worker.process_pending_session_notification_jobs(env)
        assert result["processed"] == 1
        assert result["delivered"] == 0
        assert not notif_stmt.bind.called

    async def test_host_calendar_keeps_hidden_cancelled_details(self):
        tok = _token()
        act_row = MockRow(
            id="act-1",
            slug="python-workshop",
            title="Python Workshop",
            description=_enc("Learn Python fast"),
            host_id="host-1",
            host_name_enc=_enc("Alice"),
            host_uid="host-1",
            created_at="2026-10-01 10:00:00",
        )
        ses_row = MockRow(
            id="ses-1",
            activity_id="act-1",
            title="Session 1",
            description=_enc("Notes"),
            start_time="2026-10-20 18:00:00",
            end_time="2026-10-20 19:30:00",
            location=_enc("Room 1"),
            created_at="2026-10-02 10:00:00",
            status="cancelled",
            cancelled_visible=0,
            last_updated_at="2026-10-10 09:00:00",
            calendar_sequence=3,
        )
        env = make_env(db=MockDB([
            make_stmt(first=act_row),
            make_stmt(all_results=[ses_row]),
        ]), enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(
            method="GET",
            url=f"http://localhost/api/activities/python-workshop/calendar.ics?token={tok}",
        )
        resp = await worker.api_activity_calendar_ics("python-workshop", req, env)
        assert resp.status == 200
        assert "SUMMARY:Cancelled: Python Workshop: Session 1" in resp.body
        assert "Room 1" in resp.body
        assert resp.headers["Cache-Control"].startswith("private")

    async def test_user_calendar_hides_cancelled_details_for_learners(self):
        tok = _token(uid="user-2", username="learner", role="member")
        rows = [
            MockRow(
                session_id="ses-1",
                session_title="Secret Lab",
                session_desc=_enc("Hidden notes"),
                start_time="2026-10-22 17:00:00",
                end_time="2026-10-22 18:30:00",
                session_loc=_enc("Room 101"),
                session_created="2026-10-01 12:00:00",
                session_status="cancelled",
                session_visible=0,
                session_updated="2026-10-10 09:00:00",
                session_sequence=2,
                activity_id="act-1",
                activity_slug="python-workshop",
                activity_title="Python Workshop",
                activity_desc=_enc("Full stack"),
                user_role="participant",
            ),
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]), enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url=f"http://localhost/api/calendar/user.ics?token={tok}")
        resp = await worker.api_user_calendar_ics(req, env)
        assert resp.status == 200
        assert "SUMMARY:Cancelled session" in resp.body
        assert "UID:session-ses-1@alphaonelabs.com" in resp.body
        assert "STATUS:CANCELLED\r\n" in resp.body
        assert "SEQUENCE:2\r\n" in resp.body
        assert "Secret Lab" not in resp.body
        assert "Room 101" not in resp.body
        assert "Hidden notes" not in resp.body

    async def test_reminder_skips_session_changed_after_selection(self):
        env = make_env(
            db=MockDB([
                make_stmt(all_results=[TestSessionReminders()._row()]),
                make_stmt(first=MockRow(
                    status="scheduled",
                    start_time="2026-10-21 18:00",
                    calendar_sequence=1,
                )),
            ]),
            enc_key=SECRET,
        )
        result = await worker.run_scheduled_reminders(env)
        assert result["sent"] == 0
