"""
What happens around a session edit or cancellation: notifications, emails,
reminders, session counts and "classes near me".

These tests run the real SQL on SQLite, built from the real migrations.
"""

import base64
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.helpers import load_worker, MockRequest, SqliteDB, make_env, json_request

worker = load_worker()

JWT = "test-jwt-secret"
SECRET_PLACE = "https://meet.example.com/secret-room"


def _enc(val):
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode("utf-8")).decode("ascii")


def _dec(val):
    return base64.b64decode(val[3:])[12:].decode("utf-8")


def _auth(uid="host-1"):
    return {"Authorization": "Bearer " + worker.create_token(uid, uid, "member", JWT)}


def _add_user(db, uid, email=None, username=None):
    db.insert("users", id=uid, username_hash=uid, email_hash=uid, name=_enc(uid), username=_enc(username or uid),
              email=_enc(email or f"{uid}@example.com"), password_hash="", role=_enc("member"))


def _add_learner(db, uid, status="active", session_notify=None, **user):
    _add_user(db, uid, **user)
    db.insert("enrollments", id=f"enr-{uid}", activity_id="act-1", user_id=uid, status=status)
    if session_notify is not None:
        db.insert("notification_preferences", user_id=uid, session_notify=session_notify)


@pytest.fixture
def db():
    db = SqliteDB()
    _add_user(db, "host-1")
    db.insert("activities", id="act-1", title="Python", host_id="host-1", slug="python", description="")
    db.insert("sessions", id="ses-1", activity_id="act-1", title="Intro", description="",
              start_time="2030-01-01 10:00", end_time="2030-01-01 11:00", location=_enc("Room 1"))
    return db


@pytest.fixture
def emails(monkeypatch):
    """Replace the email sender; collects (address, subject, html)."""
    sent = []

    async def fake_send(to, subject, html, _env):
        sent.append((to, subject, html))
        return True

    monkeypatch.setattr(worker, "_send_email", fake_send)
    return sent


async def _patch(db, payload):
    req = json_request("/api/sessions/ses-1", payload, headers=_auth(), method="PATCH")
    return await worker._dispatch(req, make_env(db=db))


async def _cancel(db, payload=None):
    req = json_request("/api/sessions/ses-1/cancel", payload or {}, headers=_auth())
    return await worker._dispatch(req, make_env(db=db))


def _notes(db):
    """All in-app notifications as (user, type, title, message, related_id)."""
    return [(u, t, _dec(title), _dec(msg), rel) for u, t, title, msg, rel in db.rows(
        "SELECT user_id,type,title,message,related_id FROM notifications ORDER BY user_id")]


class TestSessionChangeNotifications:
    async def test_time_change_tells_each_learner_once(self, db, emails):
        _add_learner(db, "user-1")
        _add_learner(db, "user-2", session_notify=1)
        r = await _patch(db, {"start_time": "2030-01-02T19:00", "end_time": "2030-01-02T20:00",
                              "location": SECRET_PLACE, "title": "Intro 2"})
        assert r.status == 200
        message = ("The session 'Intro 2' in 'Python' has been updated. New time: 2030-01-02T19:00 to 2030-01-02T20:00."
                   " The location has changed. Open the activity to see it.")
        assert _notes(db) == [
            (uid, "info", "Session Rescheduled: Intro 2", message, "ses-1") for uid in ("user-1", "user-2")
        ]
        assert [(to, subject) for to, subject, _ in emails] == [
            ("user-1@example.com", "Session Rescheduled"), ("user-2@example.com", "Session Rescheduled"),
        ]

    @pytest.mark.parametrize("payload,text", [
        ({"end_time": ""}, "It now starts at 2030-01-01 10:00."),
        ({"start_time": ""}, "It now ends at 2030-01-01 11:00."),
        ({"start_time": "", "end_time": ""}, "It no longer has a set time."),
    ])
    async def test_cleared_times(self, db, emails, payload, text):
        _add_learner(db, "user-1")
        assert (await _patch(db, payload)).status == 200
        assert [n[3] for n in _notes(db)] == [f"The session 'Intro' in 'Python' has been updated. {text}"]

    async def test_location_change_never_reveals_the_location(self, db, emails):
        _add_learner(db, "user-1")
        assert (await _patch(db, {"location": SECRET_PLACE})).status == 200
        assert _notes(db) == [(
            "user-1", "info", "Session Updated: Intro",
            "The session 'Intro' in 'Python' has been updated. The location has changed. Open the activity to see it.",
            "ses-1",
        )]
        assert len(emails) == 1
        assert "http://localhost/activity/python" in emails[0][2]
        assert SECRET_PLACE not in emails[0][2]
        assert "Room 1" not in emails[0][2]

    @pytest.mark.parametrize("hide", [False, True])
    async def test_cancel_tells_each_learner_once_even_when_hidden(self, db, emails, hide):
        _add_learner(db, "user-1")
        assert (await _cancel(db, {"reason": "I am ill", "hide": hide})).status == 200
        assert (await _cancel(db, {"reason": "Again"})).status == 200
        assert _notes(db) == [(
            "user-1", "warning", "Session Cancelled: Intro",
            "The session 'Intro' in 'Python' has been cancelled. Reason: I am ill", "ses-1",
        )]
        assert [(to, subject) for to, subject, _ in emails] == [("user-1@example.com", "Session Cancelled")]
        assert "Room 1" not in emails[0][2]

    async def test_cancel_without_a_reason(self, db, emails):
        _add_learner(db, "user-1")
        assert (await _cancel(db)).status == 200
        assert [n[3] for n in _notes(db)] == ["The session 'Intro' in 'Python' has been cancelled."]

    @pytest.mark.parametrize("payload", [
        {"title": "New title"},
        {"description": "New description"},
        {"location": "Room 1", "start_time": "2030-01-01T10:00"},  # same values
    ])
    async def test_minor_and_unchanged_edits_tell_nobody(self, db, emails, payload):
        _add_learner(db, "user-1")
        assert (await _patch(db, payload)).status == 200
        assert _notes(db) == []
        assert emails == []

    async def test_failed_save_tells_nobody(self, db, emails):
        _add_learner(db, "user-1")
        db.con.execute("CREATE TRIGGER no_edit BEFORE UPDATE ON sessions BEGIN SELECT RAISE(ABORT, 'x'); END")
        assert (await _patch(db, {"location": "Room 2"})).status == 500
        assert (await _cancel(db)).status == 500
        assert _notes(db) == []
        assert emails == []

    async def test_host_muted_and_inactive_learners_are_skipped(self, db, emails):
        db.insert("enrollments", id="enr-host", activity_id="act-1", user_id="host-1")
        _add_learner(db, "active")
        _add_learner(db, "muted", session_notify=0)
        _add_learner(db, "left", status="cancelled")
        _add_learner(db, "done", status="completed")
        assert (await _patch(db, {"location": "Room 2"})).status == 200
        assert (await _cancel(db)).status == 200
        assert [n[0] for n in _notes(db)] == ["active", "active"]
        assert [e[0] for e in emails] == ["active@example.com"] * 2

    async def test_more_than_100_learners_respects_preferences(self, db, emails):
        for i in range(150):
            _add_learner(db, f"user-{i:03}", session_notify=0 if i % 3 == 0 else None)
        assert (await _cancel(db)).status == 200
        expected = [f"user-{i:03}" for i in range(150) if i % 3]
        assert len(expected) == 100
        assert [n[0] for n in _notes(db)] == expected
        assert sorted(e[0] for e in emails) == [f"{uid}@example.com" for uid in expected]


class TestSessionChangeEmails:
    @pytest.mark.parametrize("cancel", [False, True])
    async def test_retry_after_recipient_lookup_failure(self, db, emails, monkeypatch, cancel):
        _add_learner(db, "learner")
        prepare = db.prepare

        def unavailable(sql):
            if "SELECT u.id AS user_id,u.email,u.username" in sql:
                raise RuntimeError("temporary failure")
            return prepare(sql)

        with monkeypatch.context() as patch:
            patch.setattr(db, "prepare", unavailable)
            response = await _cancel(db) if cancel else await _patch(db, {"location": "Room 3"})
            assert response.status == 200
        assert not emails and not _notes(db)
        assert len(db.rows("SELECT id FROM session_notification_jobs")) == 1
        db.con.execute("UPDATE session_notification_jobs SET available_at=datetime('now')")
        await worker._retry_session_jobs(make_env(db=db))
        await worker._retry_session_jobs(make_env(db=db))
        assert len(emails) == len(_notes(db)) == 1
        assert not db.rows("SELECT id FROM session_notification_jobs")

    @pytest.mark.parametrize("cancel", [False, True])
    async def test_late_retry_never_announces_an_old_schedule(self, db, emails, monkeypatch, cancel):
        _add_learner(db, "learner")
        with monkeypatch.context() as patch:
            patch.setattr(worker, "_deliver_session_job", AsyncMock())  # the first delivery fails
            assert (await _patch(db, {"start_time": "2031-03-04 10:00", "end_time": "2031-03-04 11:00"})).status == 200
        if cancel:
            await _cancel(db)
        else:
            db.con.execute("UPDATE sessions SET start_time='2032-05-06 10:00', end_time='2032-05-06 11:00'")
        emails.clear()
        await worker._retry_session_jobs(make_env(db=db))
        assert len(emails) == (0 if cancel else 1)
        assert "2031" not in str(emails)
        assert cancel or "2032" in str(emails)
        assert not db.rows("SELECT id FROM session_notification_jobs")

    async def test_user_text_is_escaped(self, db, emails):
        _add_learner(db, "user-1", username="<b>bob</b>")
        db.con.execute("UPDATE activities SET title='<script>a</script>'")
        db.con.execute("UPDATE sessions SET title='<img src=x>'")
        assert (await _cancel(db, {"reason": "<a href=\"evil\">click</a>"})).status == 200
        html = emails[0][2]
        for raw in ("<b>bob", "<script>", "<img src=x>", "<a href=\"evil\">"):
            assert raw not in html
        assert "&lt;b&gt;bob&lt;/b&gt;" in html
        assert "&lt;a href=&quot;evil&quot;&gt;click&lt;/a&gt;" in html

    async def test_one_failure_does_not_stop_the_rest(self, db, monkeypatch, capsys):
        for i in range(25):
            _add_learner(db, f"user-{i:02}")
        tried = []

        async def flaky(to, _subject, _html, _env):
            tried.append(to)
            if to == "user-03@example.com":
                raise RuntimeError(f"cannot send to {to}")
            return True

        monkeypatch.setattr(worker, "_send_email", flaky)
        r = await _patch(db, {"location": "Room 2"})
        assert r.status == 200
        assert json.loads(r.body)["data"]["changed"] == ["location"]
        assert len(tried) == 25
        assert len(_notes(db)) == 25
        out = capsys.readouterr().out
        assert "RuntimeError" in out
        assert "@example.com" not in out
        db.con.execute("UPDATE session_notification_jobs SET available_at=datetime('now')")
        await worker._retry_session_jobs(make_env(db=db))
        assert tried[25:] == ["user-03@example.com"]
        assert len(_notes(db)) == 25

    async def test_invalid_addresses_are_skipped(self, db, emails):
        _add_learner(db, "bad", email="not-an-address")
        _add_learner(db, "broken")
        db.con.execute("UPDATE users SET email='v1:%%%' WHERE id='broken'")
        _add_learner(db, "good")
        assert (await _cancel(db)).status == 200
        assert [e[0] for e in emails] == ["good@example.com"]
        assert [n[0] for n in _notes(db)] == ["bad", "broken", "good"]

    async def test_emails_go_out_in_groups_of_ten(self, db, monkeypatch):
        for i in range(25):
            _add_learner(db, f"user-{i:02}")
        running = peak = 0

        async def slow(*_args):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await worker.asyncio.sleep(0)
            running -= 1
            return True

        monkeypatch.setattr(worker, "_send_email", slow)
        assert (await _cancel(db)).status == 200
        assert peak == 10


class TestSessionChangeReminders:
    async def test_stale_edit_preserves_reminder(self, db, emails, monkeypatch):
        await self._setup(db)
        batch = db.batch

        async def concurrent_edit(stmts):
            db.con.execute("UPDATE sessions SET sequence=sequence+1")
            return await batch(stmts)

        monkeypatch.setattr(db, "batch", concurrent_edit)
        assert (await _patch(db, {"start_time": self._soon(db, "+5 hours")})).status == 409
        assert await self._remind(db) == 0

    @pytest.mark.parametrize("cancel", [True, False])
    async def test_schedule_changed_after_scan(self, db, emails, monkeypatch, cancel):
        await self._setup(db)
        prepare = db.prepare
        moved = self._soon(db, "+4 hours")

        def change_before_claim(sql):
            if "INSERT INTO notifications" in sql:
                db.con.execute("DELETE FROM notifications WHERE related_id='ses-1'")
                if cancel:
                    db.con.execute("UPDATE sessions SET status='cancelled'")
                else:
                    db.con.execute("UPDATE sessions SET start_time=?", (moved,))
            return prepare(sql)

        with monkeypatch.context() as patch:
            patch.setattr(db, "prepare", change_before_claim)
            assert await self._remind(db) == 0
        assert await self._remind(db) == (0 if cancel else 1)

    async def test_equivalent_utc_times_keep_reminders(self, db, emails):
        await self._setup(db)
        start = db.rows("SELECT start_time FROM sessions")[0][0]
        assert (await _patch(db, {"start_time": start.replace(" ", "T") + "Z"})).status == 200
        assert db.rows("SELECT sequence FROM sessions")[0][0] == 0
        assert await self._remind(db) == 0

    def _soon(self, db, offset):
        return db.rows("SELECT strftime('%Y-%m-%d %H:%M', 'now', ?)", offset)[0][0]

    async def _remind(self, db):
        return (await worker.run_scheduled_reminders(make_env(db=db)))["sent"]

    async def _setup(self, db):
        _add_learner(db, "user-1")
        db.con.execute("UPDATE sessions SET start_time=?, end_time=''", (self._soon(db, "+2 hours"),))
        # Things a reset must leave alone: another session's reminder, another type for this session.
        db.insert("notifications", id="n-other", user_id="user-1", type="session_reminder", title="", message="",
                  related_id="ses-2")
        db.insert("notifications", id="n-info", user_id="user-1", type="info", title="", message="",
                  related_id="ses-1")
        assert await self._remind(db) == 1
        assert await self._remind(db) == 0

    def _kept(self, db):
        return {row[0] for row in db.rows("SELECT id FROM notifications WHERE id LIKE 'n-%'")}

    async def test_moved_session_is_reminded_again(self, db, emails):
        await self._setup(db)
        assert (await _patch(db, {"start_time": self._soon(db, "+5 hours")})).status == 200
        assert self._kept(db) == {"n-other", "n-info"}
        assert await self._remind(db) == 1
        assert await self._remind(db) == 0

    async def test_moved_session_between_daily_runs(self, db, emails):
        from types import SimpleNamespace

        await self._setup(db)
        assert (await _patch(db, {"start_time": self._soon(db, "+1 hour")})).status == 200
        before = len(emails)
        for _ in range(2):
            await worker.on_scheduled(SimpleNamespace(cron="2-59/5 * * * *"), make_env(db=db), None)
        assert len(emails) == before + 1
        assert await self._remind(db) == 0

    async def test_unmoved_session_is_not_reminded_again(self, db, emails):
        await self._setup(db)
        assert (await _patch(db, {"location": "Room 2", "title": "New"})).status == 200
        assert await self._remind(db) == 0

    async def test_cancelled_session_is_never_reminded(self, db, emails):
        await self._setup(db)
        assert (await _cancel(db)).status == 200
        assert self._kept(db) == {"n-other", "n-info"}
        assert await self._remind(db) == 0
        assert db.rows("SELECT id FROM notifications WHERE type='session_reminder' AND related_id='ses-1'") == []

    async def test_reset_and_update_are_one_transaction(self, db, emails):
        await self._setup(db)
        before = db.rows("SELECT start_time,sequence FROM sessions")
        db.con.execute("CREATE TRIGGER keep BEFORE DELETE ON notifications BEGIN SELECT RAISE(ABORT, 'x'); END")
        assert (await _patch(db, {"start_time": self._soon(db, "+5 hours")})).status == 500
        assert db.rows("SELECT start_time,sequence FROM sessions") == before


class TestCancelledSessionsAreNotCounted:
    @pytest.fixture(autouse=True)
    def _sessions(self, db):
        db.insert("sessions", id="ses-2", activity_id="act-1", title="Off", status="cancelled",
                  location=_enc("Boston 02101"))
        db.con.execute("UPDATE sessions SET location=? WHERE id='ses-1'", (_enc("New York 10001"),))

    async def test_activity_list_and_dashboard(self, db):
        env = make_env(db=db)
        r = await worker.api_list_activities(MockRequest(url="http://localhost/api/activities"), env)
        assert [a["session_count"] for a in json.loads(r.body)["activities"]] == [1]
        r = await worker.api_dashboard(MockRequest(url="http://localhost/api/dashboard", headers=_auth()), env)
        assert [a["session_count"] for a in json.loads(r.body)["hosted_activities"]] == [1]

    async def test_server_rendered_list(self, db):
        payload = await worker._server_list_activities(make_env(db=db))
        assert [a["session_count"] for a in payload["activities"]] == [1]

    async def test_classes_near_me(self, db):
        async def near(code):
            req = MockRequest(url=f"http://localhost/api/classes-near-me?zip={code}")
            return json.loads((await worker.api_classes_near_me(req, make_env(db=db))).body)["classes"]

        assert [(c["session_count"], c["zip_codes"]) for c in await near("10001")] == [(1, ["10001"])]
        assert await near("02101") == []


def test_failed_save_reopens_a_dialog_closed_with_escape():
    """The browser can close the dialog mid-save, so a failure must reopen it before showing the error."""
    page = (Path(__file__).parent.parent / "public" / "activity-detail.html").read_text(encoding="utf-8")
    save = page.split("async function saveSession(", 1)[1].split("} finally {", 1)[0]
    on_error = save.split("} catch (err) {", 1)[1]
    assert "if (!dialog.open) dialog.showModal();" in on_error.split("showDialogError(", 1)[0]


async def test_retry_schedule_is_separate_from_daily_work(db, monkeypatch):
    from types import SimpleNamespace

    env = make_env(db=db)
    retry = AsyncMock()
    reminders = AsyncMock(return_value={"sent": 0})
    cleanup = AsyncMock()
    monkeypatch.setattr(worker, "_retry_session_jobs", retry)
    monkeypatch.setattr(worker, "run_scheduled_reminders", reminders)
    monkeypatch.setattr(worker, "_delete_pending_files", cleanup)
    await worker.on_scheduled(SimpleNamespace(cron="*/5 * * * *"), env, None)
    retry.assert_awaited_once_with(env)
    reminders.assert_not_awaited()
    cleanup.assert_not_awaited()
    await worker.on_scheduled(SimpleNamespace(cron="0 13 * * *"), env, None)
    retry.assert_awaited_once_with(env)
    reminders.assert_awaited_once_with(env)
    cleanup.assert_awaited_once_with(env, 200)


async def test_old_backlog_gets_an_attempt_before_expiry(db, emails, monkeypatch):
    _add_learner(db, "learner")
    with monkeypatch.context() as patch:
        patch.setattr(worker, "_deliver_session_job", AsyncMock())
        assert (await _cancel(db)).status == 200
    payload = db.con.execute("SELECT payload FROM session_notification_jobs").fetchone()[0]
    for i in range(20):
        db.insert("session_notification_jobs", id=str(i), payload=payload)
    db.con.execute("UPDATE session_notification_jobs SET created_at=datetime('now','-8 days')")
    env = make_env(db=db)
    await worker._retry_session_jobs(env)
    assert len(emails) == 20
    await worker._retry_session_jobs(env)
    assert len(emails) == 21


async def test_large_activity_batches_notifications_and_delivery_records(db, emails, monkeypatch):
    for i in range(53):
        _add_learner(db, f"user-{i}")
    batch = AsyncMock(wraps=db.batch)
    monkeypatch.setattr(db, "batch", batch)
    assert (await _cancel(db)).status == 200
    assert len(emails) == len(_notes(db)) == 53
    # Skip the initial transaction that cancels the session and queues the job.
    assert [len(call.args[0]) for call in batch.await_args_list[1:]] == [50, 50, 6, 10, 10, 10, 10, 10, 3]


async def test_expired_job_is_removed_after_failed_final_retry(db, monkeypatch):
    _add_learner(db, "learner")
    send = AsyncMock(return_value=False)
    monkeypatch.setattr(worker, "_send_email", send)
    assert (await _cancel(db)).status == 200
    send.assert_awaited_once()
    db.con.execute(
        "UPDATE session_notification_jobs SET created_at=datetime('now','-8 days'), available_at=datetime('now')"
    )
    await worker._retry_session_jobs(make_env(db=db))
    assert send.await_count == 2
    assert db.con.execute("SELECT count(*) FROM session_notification_jobs").fetchone()[0] == 0


async def test_email_retry_preserves_deleted_notification(db, monkeypatch):
    _add_learner(db, "learner")
    send = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(worker, "_send_email", send)
    assert (await _cancel(db)).status == 200
    assert len(_notes(db)) == 1
    db.con.execute("DELETE FROM notifications")
    db.con.execute("UPDATE session_notification_jobs SET available_at=datetime('now')")
    await worker._retry_session_jobs(make_env(db=db))
    assert send.await_count == 2
    assert not _notes(db)


def test_unscheduled_session_has_no_calendar_slot():
    event = {"uid": "session-ses-1@alphaonelabs.com", "start_time": "", "end_time": "2030-01-01 11:00"}
    assert "BEGIN:VEVENT" not in worker._generate_vcalendar([event])
