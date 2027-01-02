"""
Tests for Calendar Sync (.ics Export & iCal Subscription Feed):
  * _escape_ical_text()
  * _parse_iso_datetime()
  * _fold_ical_line()
  * _generate_vcalendar()
  * api_activity_calendar_ics()
  * api_user_calendar_ics()
  * api_get_calendar_feed() / api_reset_calendar_feed()
  * _dispatch routing for calendar endpoints
"""

import base64
import datetime
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from tests.helpers import load_worker, MockRequest, MockRow, MockDB, SqliteDB, make_env, make_stmt

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _enc(val: str) -> str:
    """Compute mock AES ciphertext synchronously using the test stub."""
    iv = b"\x00" * 12
    return "v1:" + base64.b64encode(iv + val.encode("utf-8")).decode("ascii")


def _make_user_token(uid="user-1", username="student_user", role="member"):
    return worker.create_token(uid, username, role, JWT)


def _make_host_token(uid="host-1", username="instructor_alice", role="host"):
    return worker.create_token(uid, username, role, JWT)


# ===========================================================================
# 1. Unit Tests for RFC 5545 Helpers
# ===========================================================================

class TestIcsHelpers:
    def test_escape_ical_text_empty(self):
        assert worker._escape_ical_text("") == ""
        assert worker._escape_ical_text(None) == ""

    def test_escape_ical_text_special_characters(self):
        raw = r"Backslash \ Semicolon ; Comma , and newlines" + "\r\nLine2\nLine3"
        escaped = worker._escape_ical_text(raw)
        assert r"\\" in escaped
        assert r"\;" in escaped
        assert r"\," in escaped
        assert r"\nLine2\nLine3" in escaped
        assert "\r" not in escaped
        assert "\n" not in escaped

    def test_parse_iso_datetime(self):
        # Full ISO with Z
        dt = worker._parse_iso_datetime("2026-10-25T14:30:00Z")
        assert dt is not None
        assert dt.year == 2026 and dt.month == 10 and dt.day == 25
        assert dt.hour == 14 and dt.minute == 30 and dt.second == 0
        assert dt.tzinfo == datetime.timezone.utc

        # SQLite format: space separator
        dt2 = worker._parse_iso_datetime("2026-10-25 14:30:00")
        assert dt2 is not None
        assert dt2.hour == 14 and dt2.minute == 30

        # Date only
        dt3 = worker._parse_iso_datetime("2026-10-25")
        assert dt3 is not None
        assert dt3.year == 2026 and dt3.month == 10 and dt3.day == 25
        assert dt3.hour == 0

        # Empty / None / Invalid
        assert worker._parse_iso_datetime(None) is None
        assert worker._parse_iso_datetime("") is None
        assert worker._parse_iso_datetime("not-a-date") is None

    def test_fold_ical_line_short(self):
        short = "SUMMARY:Short line under 75 octets"
        assert worker._fold_ical_line(short) == short

    def test_fold_ical_line_long(self):
        long_line = "DESCRIPTION:" + ("X" * 120)
        folded = worker._fold_ical_line(long_line)
        lines = folded.split("\r\n")
        assert len(lines) == 2
        assert len(lines[0].encode("utf-8")) <= 75
        assert lines[1].startswith(" ")
        assert len(lines[1].encode("utf-8")) <= 75

    def test_generate_vcalendar_structure(self):
        events = [{
            "uid": "session-123@alphaonelabs.com",
            "summary": "Intro to Python: Session 1",
            "description": "Getting started with syntax",
            "location": "Zoom Room 42",
            "start_time": "2026-10-25T14:00:00Z",
            "end_time": "2026-10-25T15:30:00Z",
            "created_at": "2026-10-01T00:00:00Z",
            "url": "https://alphaonelabs.com/activity/python-101",
        }]
        ics = worker._generate_vcalendar(
            events,
            calendar_name="Python Course",
            calendar_description="Python Sessions",
        )

        assert ics.startswith("BEGIN:VCALENDAR\r\n")
        assert "VERSION:2.0\r\n" in ics
        assert "PRODID:-//Alpha One Labs//Learn Calendar//EN\r\n" in ics
        assert "X-WR-CALNAME:Python Course\r\n" in ics
        assert "X-WR-CALDESC:Python Sessions\r\n" in ics
        assert "BEGIN:VEVENT\r\n" in ics
        assert "UID:session-123@alphaonelabs.com\r\n" in ics
        assert "DTSTART:20261025T140000Z\r\n" in ics
        assert "DTEND:20261025T153000Z\r\n" in ics
        assert "SUMMARY:Intro to Python: Session 1\r\n" in ics
        assert "DESCRIPTION:Getting started with syntax\r\n" in ics
        assert "LOCATION:Zoom Room 42\r\n" in ics
        assert "URL:https://alphaonelabs.com/activity/python-101\r\n" in ics
        assert "STATUS:CONFIRMED\r\n" in ics
        assert "END:VEVENT\r\n" in ics
        assert ics.endswith("END:VCALENDAR\r\n")


# ===========================================================================
# 2. Activity Calendar .ics Export Tests
# ===========================================================================

class TestActivityCalendarIcs:
    async def test_not_found(self):
        db = MockDB([
            make_stmt(first=None),  # by slug
            make_stmt(first=None),  # by id
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/missing/calendar.ics")
        resp = await worker.api_activity_calendar_ics("missing", req, env)
        assert resp.status == 404
        assert "Activity not found" in resp.body

    async def test_activity_with_sessions_anonymous(self):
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
            description=_enc("Private curriculum notes"),
            start_time="2026-10-20 18:00:00",
            end_time="2026-10-20 19:30:00",
            location=_enc("https://meet.google.com/abc-defg-hij"),
            created_at="2026-10-02 10:00:00",
        )
        db = MockDB([
            make_stmt(first=act_row),  # find by slug
            make_stmt(all_results=[ses_row]),  # find sessions
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/python-workshop/calendar.ics")
        resp = await worker.api_activity_calendar_ics("python-workshop", req, env)

        assert resp.status == 200
        assert "text/calendar" in resp.headers["Content-Type"]
        assert 'filename="activity-python-workshop.ics"' in resp.headers["Content-Disposition"]
        assert resp.headers["Cache-Control"] == "public, max-age=60"
        assert "BEGIN:VCALENDAR" in resp.body
        assert "SUMMARY:Python Workshop: Session 1" in resp.body
        # Non-enrolled anonymous user: meeting link must be locked
        assert "Join activity to unlock meeting location/link" in resp.body
        assert "https://meet.google.com/abc-defg-hij" not in resp.body

    async def test_draft_activity_calendar_is_private_no_store_for_host(self):
        host_tok = _make_user_token(uid="host-1")
        act_row = MockRow(
            id="act-1",
            slug="draft-workshop",
            title="Draft Workshop",
            description=_enc("Not public yet"),
            status="draft",
            host_id="host-1",
            host_name_enc=_enc("Alice"),
            host_uid="host-1",
            created_at="2026-10-01 10:00:00",
        )
        env = make_env(db=MockDB([
            make_stmt(first=act_row),
            make_stmt(all_results=[]),
        ]), enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities/draft-workshop/calendar.ics",
            headers={"Authorization": f"Bearer {host_tok}"},
        )
        resp = await worker.api_activity_calendar_ics("draft-workshop", req, env)
        assert resp.status == 200
        assert resp.headers["Cache-Control"] == "private, no-store"

    async def test_activity_with_sessions_enrolled_user(self):
        user_tok = _make_user_token(uid="user-1")
        act_row = MockRow(
            id="act-1",
            slug="python-workshop",
            title="Python Workshop",
            description=_enc("Learn Python fast"),
            host_id="host-99",
            host_name_enc=_enc("Instructor Bob"),
            host_uid="host-99",
            created_at="2026-10-01 10:00:00",
        )
        enrollment_row = MockRow(id="enr-1")
        ses_row = MockRow(
            id="ses-1",
            activity_id="act-1",
            title="Session 1",
            description=_enc("Private curriculum notes"),
            start_time="2026-10-20 18:00:00",
            end_time="2026-10-20 19:30:00",
            location=_enc("https://meet.google.com/private-link"),
            created_at="2026-10-02 10:00:00",
        )
        db = MockDB([
            make_stmt(first=act_row),       # find by slug
            make_stmt(first=enrollment_row), # verify enrollment
            make_stmt(all_results=[ses_row]),  # sessions
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities/python-workshop/calendar.ics",
            headers={"Authorization": f"Bearer {user_tok}"},
        )
        resp = await worker.api_activity_calendar_ics("python-workshop", req, env)

        assert resp.status == 200
        # Enrolled member gets decrypted location and notes
        assert "https://meet.google.com/private-link" in resp.body
        assert "Private curriculum notes" in resp.body

    async def test_activity_without_sessions_generates_activity_event(self):
        act_row = MockRow(
            id="act-self-paced",
            slug="self-paced-ai",
            title="Self-Paced AI Course",
            description=_enc("Learn AI at your own pace"),
            host_id="host-1",
            host_name_enc=_enc("Alice"),
            host_uid="host-1",
            created_at="2026-10-01 10:00:00",
        )
        db = MockDB([
            make_stmt(first=act_row),  # find by slug
            make_stmt(all_results=[]),    # 0 sessions
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/self-paced-ai/calendar.ics")
        resp = await worker.api_activity_calendar_ics("self-paced-ai", req, env)

        assert resp.status == 200
        assert "BEGIN:VEVENT" in resp.body
        assert "SUMMARY:Self-Paced AI Course" in resp.body
        assert "UID:activity-act-self-paced@alphaonelabs.com" in resp.body


# ===========================================================================
# 3. User Schedule iCal Subscription Feed Tests
# ===========================================================================

class TestUserCalendarFeed:
    async def test_unauthorized_without_token(self):
        env = make_env(enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/calendar/user.ics")
        resp = await worker.api_user_calendar_ics(req, env)
        assert resp.status == 401
        assert "Authentication required" in resp.body

    async def test_unauthorized_with_invalid_token(self):
        env = make_env(enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/calendar/user.ics?token=bad.sig.token")
        resp = await worker.api_user_calendar_ics(req, env)
        assert resp.status == 401

    async def test_authorized_enrolled_schedule_query_param(self):
        rows = [
            MockRow(
                session_id="ses-1",
                session_title="Week 1 Live Lab",
                session_desc=_enc("Lab assignments walkthrough"),
                start_time="2026-10-22 17:00:00",
                end_time="2026-10-22 18:30:00",
                session_loc=_enc("Room 101 / Zoom"),
                session_created="2026-10-01 12:00:00",
                activity_id="act-web",
                activity_slug="web-dev-101",
                activity_title="Web Development 101",
                activity_desc=_enc("Full stack web development"),
                user_role="participant",
            ),
            MockRow(
                session_id="ses-2",
                session_title="Office Hours",
                session_desc=_enc("Ask the instructor anything"),
                start_time="2026-10-24 15:00:00",
                end_time="2026-10-24 16:00:00",
                session_loc=_enc("Discord Stage"),
                session_created="2026-10-01 12:00:00",
                activity_id="act-adv",
                activity_slug="adv-python",
                activity_title="Advanced Python",
                activity_desc=_enc("Deep dive into Python"),
                user_role="host",
            ),
        ]
        db = MockDB([
            make_stmt(first=MockRow(user_id="student-42")),  # feed token lookup
            make_stmt(all_results=rows),
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/calendar/user.ics?token=feed-token")
        resp = await worker.api_user_calendar_ics(req, env)

        assert resp.status == 200
        assert "text/calendar" in resp.headers["Content-Type"]
        assert 'filename="my_schedule.ics"' in resp.headers["Content-Disposition"]
        assert "X-WR-CALNAME:My Alpha One Labs Schedule" in resp.body
        # Enrolled session
        assert "SUMMARY:Web Development 101: Week 1 Live Lab" in resp.body
        assert "LOCATION:Room 101 / Zoom" in resp.body
        # Hosted session
        assert "SUMMARY:[Teaching] Advanced Python: Office Hours" in resp.body
        assert "LOCATION:Discord Stage" in resp.body
        assert resp.headers["Cache-Control"] == "private, no-store"
        assert resp.headers["Vary"] == "Authorization"

    async def test_authorized_via_bearer_header(self):
        user_tok = _make_user_token(uid="student-42")
        db = MockDB([make_stmt(all_results=[])])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/calendar/user.ics",
            headers={"Authorization": f"Bearer {user_tok}"},
        )
        resp = await worker.api_user_calendar_ics(req, env)
        assert resp.status == 200
        assert "BEGIN:VCALENDAR" in resp.body
        assert resp.headers["Cache-Control"] == "private, no-store"
        assert resp.headers["Vary"] == "Authorization"


# ===========================================================================
# 4. Dispatcher Integration Tests
# ===========================================================================

class TestCalendarDispatcherRouting:
    async def test_route_activity_calendar_ics(self):
        act_row = MockRow(
            id="act-1",
            slug="react-bootcamp",
            title="React Bootcamp",
            description="",
            host_id="h1",
            host_name_enc="",
            host_uid="h1",
            created_at="2026-10-01 10:00:00",
        )
        db = MockDB([
            make_stmt(first=act_row),
            make_stmt(all_results=[]),
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/activities/react-bootcamp/calendar.ics")
        resp = await worker._dispatch(req, env)
        assert resp.status == 200
        assert "text/calendar" in resp.headers.get("Content-Type", "")
        assert "BEGIN:VCALENDAR" in resp.body

    async def test_route_user_calendar_ics(self):
        db = MockDB([
            make_stmt(first=MockRow(user_id="user-1")),  # feed token lookup
            make_stmt(all_results=[]),
        ])
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="GET", url="http://localhost/api/calendar/user.ics?token=feed-token")
        resp = await worker._dispatch(req, env)
        assert resp.status == 200
        assert "text/calendar" in resp.headers.get("Content-Type", "")

    async def test_calendar_options_preflight(self):
        env = make_env(enc_key=SECRET, jwt_secret=JWT)
        req = MockRequest(method="OPTIONS", url="http://localhost/api/activities/react-bootcamp/calendar.ics")
        resp = await worker._dispatch(req, env)
        assert resp.status == 204
        assert "Access-Control-Allow-Origin" in resp.headers


# ===========================================================================
# 5. Edited, cancelled and hidden sessions (real SQL on SQLite)
# ===========================================================================

def _events(ics):
    """Return {uid: {property: value}} for every VEVENT."""
    events = {}
    for block in ics.replace("\r\n ", "").split("BEGIN:VEVENT\r\n")[1:]:
        props = dict(line.split(":", 1) for line in block.split("END:VEVENT")[0].strip().split("\r\n"))
        events[props["UID"]] = props
    return events


class TestChangedSessionsInCalendars:
    def _db(self, *sessions):
        db = SqliteDB()
        for uid in ("host-1", "user-1"):
            db.insert("users", id=uid, username_hash=uid, email_hash=uid, name="", username="", email="",
                      password_hash="", role="")
        db.insert("activities", id="act-1", title="Python", host_id="host-1", slug="python",
                  created_at="2029-01-01 00:00:00")
        db.insert("enrollments", id="enr-1", activity_id="act-1", user_id="user-1")
        for ses in sessions:
            db.insert("sessions", activity_id="act-1", start_time="2030-01-01 10:00", end_time="2030-01-01 11:00",
                      created_at="2029-02-01 00:00:00", **ses)
        return db

    async def _both(self, db, uid):
        """Events seen by one user in (activity calendar, personal feed)."""
        env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
        token = _make_user_token(uid=uid)
        activity = await worker.api_activity_calendar_ics("python", MockRequest(
            url="http://localhost/api/activities/python/calendar.ics", headers={"Authorization": f"Bearer {token}"}), env)
        feed = await worker.api_user_calendar_ics(MockRequest(
            url="http://localhost/api/calendar/user.ics", headers={"Authorization": f"Bearer {token}"}), env)
        assert (activity.status, feed.status) == (200, 200)
        return _events(activity.body), _events(feed.body)

    async def test_status_sequence_and_last_modified(self):
        db = self._db(
            {"id": "normal", "title": "A"},
            {"id": "moved", "title": "B", "status": "rescheduled", "sequence": 2, "updated_at": "2029-03-01 08:00:00"},
            {"id": "off", "title": "C", "status": "cancelled", "sequence": 3, "updated_at": "2029-03-02 09:00:00"},
        )
        for events in await self._both(db, "user-1"):
            assert list(events) == [f"session-{i}@alphaonelabs.com" for i in ("normal", "moved", "off")]
            normal, moved, off = events.values()
            assert (normal["STATUS"], normal["SEQUENCE"], normal["DTSTAMP"]) == ("CONFIRMED", "0", "20290201T000000Z")
            assert "LAST-MODIFIED" not in normal
            assert (moved["STATUS"], moved["SEQUENCE"]) == ("CONFIRMED", "2")
            assert moved["DTSTAMP"] == moved["LAST-MODIFIED"] == "20290301T080000Z"
            assert (off["STATUS"], off["SEQUENCE"]) == ("CANCELLED", "3")
            assert off["DTSTAMP"] == off["LAST-MODIFIED"] == "20290302T090000Z"

    async def test_hidden_session_is_only_in_the_hosts_calendars(self):
        db = self._db(
            {"id": "normal", "title": "A"},
            {"id": "secret", "title": "B", "status": "cancelled", "hidden": 1, "sequence": 1},
        )
        for events in await self._both(db, "user-1"):
            assert list(events) == ["session-normal@alphaonelabs.com"]
        for events in await self._both(db, "host-1"):
            assert events["session-secret@alphaonelabs.com"]["STATUS"] == "CANCELLED"

    async def test_all_sessions_hidden_gives_no_fake_activity_event(self):
        db = self._db({"id": "secret", "title": "B", "status": "cancelled", "hidden": 1})
        assert await self._both(db, "user-1") == ({}, {})

    async def test_activity_with_no_sessions_keeps_its_fallback_event(self):
        for events in await self._both(self._db(), "user-1"):
            assert list(events) == ["activity-act-1@alphaonelabs.com"]

    def test_normal_event_output_is_unchanged(self):
        ics = worker._generate_vcalendar([{
            "uid": "session-1@alphaonelabs.com", "summary": "Intro", "description": "Notes", "location": "Room 1",
            "start_time": "2030-01-01 10:00", "end_time": "2030-01-01 11:00", "created_at": "2029-01-01 00:00:00",
            "updated_at": None, "status": "scheduled", "sequence": 0, "url": "https://example.com/a",
        }], calendar_name="Cal")
        assert ics == "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Alpha One Labs//Learn Calendar//EN", "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH", "X-WR-CALNAME:Cal", "X-WR-TIMEZONE:UTC",
            "BEGIN:VEVENT", "UID:session-1@alphaonelabs.com", "DTSTAMP:20290101T000000Z",
            "DTSTART:20300101T100000Z", "DTEND:20300101T110000Z", "SUMMARY:Intro", "DESCRIPTION:Notes",
            "LOCATION:Room 1", "URL:https://example.com/a", "STATUS:CONFIRMED", "SEQUENCE:0", "END:VEVENT",
            "END:VCALENDAR", "",
        ])


# ===========================================================================
# 6. Calendar Feed Token Tests (real SQL on in-memory SQLite)
# ===========================================================================

FEED = "/api/calendar/feed"
RESET = "/api/calendar/feed/reset"
USER_ICS = "/api/calendar/user.ics"
ACTIVITY_ICS = "/api/activities/python-101/calendar.ics"
MIGRATIONS = Path(__file__).parent.parent / "migrations"


class SqliteStatement:
    """D1 prepared statement backed by sqlite3."""

    def __init__(self, conn, sql, params=()):
        self._conn = conn
        self._sql = sql
        self._params = params

    def bind(self, *params):
        return SqliteStatement(self._conn, self._sql, params)

    def _rows(self):
        cur = self._conn.execute(self._sql, self._params)
        names = [col[0] for col in cur.description or []]
        return [MockRow(**dict(zip(names, row))) for row in cur.fetchall()]

    async def run(self):
        self._rows()

    async def first(self):
        rows = self._rows()
        return rows[0] if rows else None

    async def all(self):
        return SimpleNamespace(results=self._rows())


class SqliteD1:
    """Small D1 adapter: unlike MockDB it runs the SQL, with foreign keys on as in D1."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys = ON")

    def prepare(self, sql):
        return SqliteStatement(self.conn, sql)


@pytest.fixture
async def feed_env():
    """Env with two students, each enrolled in one activity that has one session."""
    db = SqliteD1()
    env = make_env(db=db, enc_key=SECRET, jwt_secret=JWT)
    await worker.init_db(env)
    for uid in ("host-1", "user-a", "user-b"):
        db.conn.execute(
            "INSERT INTO users (id, username_hash, email_hash, name, username, email, password_hash, role)"
            " VALUES (?, ?, ?, ?, ?, ?, 'x', ?)",
            (uid, f"u-{uid}", f"e-{uid}", _enc(uid), _enc(uid), _enc(uid), _enc("member")),
        )
    for uid, slug, title in (("user-a", "python-101", "Alpha Session"), ("user-b", "rust-101", "Bravo Session")):
        db.conn.execute(
            "INSERT INTO activities (id, title, host_id, slug) VALUES (?, ?, 'host-1', ?)",
            (f"act-{uid}", slug, slug),
        )
        db.conn.execute(
            "INSERT INTO sessions (id, activity_id, title, start_time, end_time, location)"
            " VALUES (?, ?, ?, '2026-10-20 18:00:00', '2026-10-20 19:00:00', ?)",
            (f"ses-{uid}", f"act-{uid}", title, _enc(f"Room {uid}")),
        )
        db.conn.execute(
            "INSERT INTO enrollments (id, activity_id, user_id) VALUES (?, ?, ?)",
            (f"enr-{uid}", f"act-{uid}", uid),
        )
    return env


async def _call(env, method, url, bearer=None, body=None):
    """Send a request through _dispatch; url may be a path or an absolute feed URL."""
    if url.startswith("/"):
        url = f"http://localhost{url}"
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    return await worker._dispatch(MockRequest(method=method, url=url, headers=headers, body=body), env)


async def _feed_url(env, uid, method="GET", path=FEED):
    resp = await _call(env, method, path, bearer=_make_user_token(uid=uid))
    assert resp.status == 200
    return resp.json()["feed_url"]


def _token_of(feed_url):
    return parse_qs(urlparse(feed_url).query)["token"][0]


def _token_rows(env):
    return env.DB.conn.execute("SELECT * FROM calendar_feed_tokens ORDER BY user_id").fetchall()


class TestCalendarFeedToken:
    async def test_get_creates_token_once(self, feed_env):
        assert _token_rows(feed_env) == []
        first = await _feed_url(feed_env, "user-a")
        assert first.startswith("http://localhost/api/calendar/user.ics?token=")
        assert await _feed_url(feed_env, "user-a") == first
        assert len(_token_rows(feed_env)) == 1

    async def test_token_is_not_stored_in_plaintext(self, feed_env):
        token = _token_of(await _feed_url(feed_env, "user-a"))
        dump = "\n".join(feed_env.DB.conn.iterdump())
        assert worker.hash_token(token) in dump
        assert token not in dump

    async def test_feed_url_returns_sessions(self, feed_env):
        resp = await _call(feed_env, "GET", await _feed_url(feed_env, "user-a"))
        assert resp.status == 200
        assert "text/calendar" in resp.headers["Content-Type"]
        assert "Alpha Session" in resp.body
        assert "LOCATION:Room user-a" in resp.body

    async def test_feed_url_outlives_login_jwt(self, feed_env, monkeypatch):
        login = _make_user_token(uid="user-a")
        feed_url = await _feed_url(feed_env, "user-a")
        later = worker.time.time() + worker.DEFAULT_JWT_TTL_SECONDS + 3600
        monkeypatch.setattr(worker.time, "time", lambda: later)
        assert (await _call(feed_env, "GET", USER_ICS, bearer=login)).status == 401
        resp = await _call(feed_env, "GET", feed_url)
        assert resp.status == 200
        assert "Alpha Session" in resp.body

    async def test_login_jwt_in_query_is_rejected(self, feed_env):
        login = _make_user_token(uid="user-a")
        assert (await _call(feed_env, "GET", USER_ICS, bearer=login)).status == 200
        assert (await _call(feed_env, "GET", f"{USER_ICS}?token={login}")).status == 401

    @pytest.mark.parametrize("bad", ["wrong", ""])
    async def test_invalid_query_token_does_not_fall_back_to_header(self, feed_env, bad):
        login = _make_user_token(uid="user-a")
        resp = await _call(feed_env, "GET", f"{USER_ICS}?token={bad}", bearer=login)
        assert resp.status == 401

    async def test_feed_token_is_not_a_login(self, feed_env):
        token = _token_of(await _feed_url(feed_env, "user-a"))
        before = _token_rows(feed_env)
        body = json.dumps({"confirmation": "DELETE"})
        for method, path in (("GET", "/api/profile"), ("DELETE", "/api/profile"), ("GET", FEED), ("POST", RESET)):
            resp = await _call(feed_env, method, path, bearer=token, body=body)
            assert resp.status == 401, (method, path)
        assert _token_rows(feed_env) == before

    async def test_reset_revokes_old_url(self, feed_env):
        old = await _feed_url(feed_env, "user-a")
        new = await _feed_url(feed_env, "user-a", method="POST", path=RESET)
        assert new != old
        assert (await _call(feed_env, "GET", old)).status == 401
        assert (await _call(feed_env, "GET", new)).status == 200
        assert await _feed_url(feed_env, "user-a") == new

    async def test_reset_without_existing_token(self, feed_env):
        new = await _feed_url(feed_env, "user-a", method="POST", path=RESET)
        assert (await _call(feed_env, "GET", new)).status == 200

    async def test_feeds_are_isolated_between_users(self, feed_env):
        url_a = await _feed_url(feed_env, "user-a")
        url_b = await _feed_url(feed_env, "user-b")
        body_a = (await _call(feed_env, "GET", url_a)).body
        body_b = (await _call(feed_env, "GET", url_b)).body
        assert "Alpha Session" in body_a and "Bravo Session" not in body_a
        assert "Bravo Session" in body_b and "Alpha Session" not in body_b

    async def test_losing_a_create_race_returns_the_stored_token(self, feed_env, monkeypatch):
        original = worker._new_calendar_feed_token
        raced = []

        async def other_request_wins(enc):
            mine = await original(enc)
            if not raced:
                raced.append(await original(enc))
                feed_env.DB.conn.execute(
                    "INSERT INTO calendar_feed_tokens (user_id, token_enc, token_hash) VALUES ('user-a', ?, ?)",
                    raced[0][1:],
                )
            return mine

        monkeypatch.setattr(worker, "_new_calendar_feed_token", other_request_wins)
        assert _token_of(await _feed_url(feed_env, "user-a")) == raced[0][0]

    @pytest.mark.parametrize("broken", ["v1:!!!", "v1:" + base64.b64encode(b"\xff" * 20).decode()])
    async def test_unreadable_token_is_replaced(self, feed_env, broken):
        old = await _feed_url(feed_env, "user-a")
        feed_env.DB.conn.execute("UPDATE calendar_feed_tokens SET token_enc=?", (broken,))
        new = await _feed_url(feed_env, "user-a")
        assert new != old
        assert (await _call(feed_env, "GET", old)).status == 401
        assert (await _call(feed_env, "GET", new)).status == 200
        assert await _feed_url(feed_env, "user-a") == new

    @pytest.mark.parametrize("method,path", [("GET", FEED), ("POST", RESET)])
    async def test_routes_require_login_and_are_not_cached(self, feed_env, method, path):
        denied = await _call(feed_env, method, path)
        assert denied.status == 401
        assert denied.headers["Cache-Control"] == "no-store"
        allowed = await _call(feed_env, method, path, bearer=_make_user_token(uid="user-a"))
        assert allowed.status == 200
        assert allowed.headers["Cache-Control"] == "no-store"
        assert "Access-Control-Allow-Origin" in allowed.headers

    @pytest.mark.parametrize("method,path", [("GET", FEED), ("POST", RESET)])
    async def test_missing_table_is_created(self, feed_env, method, path):
        feed_env.DB.conn.execute("DROP TABLE calendar_feed_tokens")
        assert (await _call(feed_env, "GET", f"{USER_ICS}?token=anything")).status == 401
        url = await _feed_url(feed_env, "user-a", method=method, path=path)
        assert (await _call(feed_env, "GET", url)).status == 200

    @pytest.mark.parametrize("method,path", [("GET", FEED), ("POST", RESET)])
    async def test_other_failures_return_generic_500(self, feed_env, monkeypatch, method, path):
        async def broken(_enc_key):
            raise RuntimeError("internal detail")

        monkeypatch.setattr(worker, "_new_calendar_feed_token", broken)
        resp = await _call(feed_env, method, path, bearer=_make_user_token(uid="user-a"))
        assert resp.status == 500
        assert "internal detail" not in resp.body
        assert resp.headers["Cache-Control"] == "no-store"

    @pytest.mark.parametrize("method,path", [("GET", FEED), ("POST", RESET)])
    async def test_inactive_account_cannot_get_feed(self, feed_env, method, path):
        url = await _feed_url(feed_env, "user-a")
        feed_env.DB.conn.execute("UPDATE users SET role='deleted' WHERE id='user-a'")
        for uid in ("user-a", "missing"):
            resp = await _call(feed_env, method, path, bearer=_make_user_token(uid=uid))
            assert resp.status == 401
        assert (await _call(feed_env, "GET", url)).status == 401

    async def test_revocation_failure_stops_deletion(self, feed_env):
        url = await _feed_url(feed_env, "user-a")
        feed_env.DB.conn.execute(
            "CREATE TRIGGER fail_revoke BEFORE DELETE ON calendar_feed_tokens "
            "BEGIN SELECT RAISE(ABORT, 'failed'); END"
        )
        resp = await _call(
            feed_env, "DELETE", "/api/profile",
            bearer=_make_user_token(uid="user-a"), body=json.dumps({"confirmation": "DELETE"}),
        )
        assert resp.status == 500
        assert (await _call(feed_env, "GET", url)).status == 200

    async def test_account_deletion_revokes_feed(self, feed_env):
        url = await _feed_url(feed_env, "user-a")
        await _feed_url(feed_env, "user-b")
        resp = await _call(
            feed_env, "DELETE", "/api/profile",
            bearer=_make_user_token(uid="user-a"), body=json.dumps({"confirmation": "DELETE"}),
        )
        assert resp.status == 200
        assert [row[0] for row in _token_rows(feed_env)] == ["user-b"]
        assert (await _call(feed_env, "GET", url)).status == 401


class TestActivityCalendarAuth:
    async def test_query_token_is_ignored(self, feed_env):
        login = _make_user_token(uid="user-a")
        resp = await _call(feed_env, "GET", f"{ACTIVITY_ICS}?token={login}")
        assert resp.status == 200
        assert "Join activity to unlock meeting location/link" in resp.body
        assert "Room user-a" not in resp.body
        assert resp.headers["Cache-Control"] == "public, max-age=60"
        assert resp.headers["Vary"] == "Authorization"

    async def test_header_unlocks_and_is_not_shared(self, feed_env):
        resp = await _call(feed_env, "GET", ACTIVITY_ICS, bearer=_make_user_token(uid="user-a"))
        assert resp.status == 200
        assert "LOCATION:Room user-a" in resp.body
        assert resp.headers["Cache-Control"] == "private, no-store"
        assert resp.headers["Vary"] == "Authorization"


def test_calendar_feed_migration_runs_twice():
    sql = next(MIGRATIONS.glob("*_calendar_feed_tokens.sql")).read_text()
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    conn.executescript(sql)
    conn.executescript(sql)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_feed_tokens)")]
    assert columns == ["user_id", "token_enc", "token_hash", "created_at"]
