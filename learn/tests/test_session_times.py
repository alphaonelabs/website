"""
Session times: stored in UTC, exported and reminded at the right moment, and
never guessed when a client sends no timezone.

These tests run the real SQL on SQLite, built from the real migrations. The
browser code runs in Node, and those tests are skipped when Node is missing.
"""

import base64
import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers import load_worker, MockRequest, SqliteDB, make_env, json_request

worker = load_worker()

JWT = "test-jwt-secret"
PUBLIC = Path(__file__).parent.parent / "public"
INDIA = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
US_WEST = datetime.timezone(datetime.timedelta(hours=-8))


def _enc(val):
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode("utf-8")).decode("ascii")


def _dec(val):
    return base64.b64decode(val[3:])[12:].decode("utf-8")


def _auth():
    return {"Authorization": "Bearer " + worker.create_token("host-1", "host-1", "member", JWT)}


@pytest.fixture
def db():
    db = SqliteDB()
    for uid in ("host-1", "user-1"):
        db.insert("users", id=uid, username_hash=uid, email_hash=uid, name=_enc(uid), username=_enc(uid),
                  email=_enc(f"{uid}@example.com"), password_hash="", role=_enc("member"))
    db.insert("activities", id="act-1", title="Python", host_id="host-1", slug="python", description="")
    db.insert("enrollments", id="enr-1", activity_id="act-1", user_id="user-1", status="active")
    return db


@pytest.fixture
def emails(monkeypatch):
    sent = []

    async def fake_send(to, subject, html, _env):
        sent.append((to, subject, html))
        return True

    monkeypatch.setattr(worker, "_send_email", fake_send)
    return sent


async def _create(db, **times):
    payload = {"activity_id": "act-1", "title": "Intro", **times}
    return await worker._dispatch(json_request("/api/sessions", payload, headers=_auth()), make_env(db=db))


async def _patch(db, payload):
    req = json_request("/api/sessions/ses-1", payload, headers=_auth(), method="PATCH")
    return await worker._dispatch(req, make_env(db=db))


async def _ics(db):
    req = MockRequest(url="http://localhost/api/activities/python/calendar.ics", headers=_auth())
    return (await worker.api_activity_calendar_ics("python", req, make_env(db=db))).body


def _add_session(db, start="", end="", sid="ses-1"):
    db.insert("sessions", id=sid, activity_id="act-1", title="Intro", start_time=start, end_time=end)


def _times(db):
    return db.rows("SELECT start_time,end_time FROM sessions")


UTC_CASES = [
    ("2027-01-10T12:30Z", "2027-01-10 12:30Z"),
    ("2027-01-10 18:00+05:30", "2027-01-10 12:30Z"),
    ("2027-01-10T04:30:00-08:00", "2027-01-10 12:30Z"),
    ("2027-01-10 03:00+05:30", "2027-01-09 21:30Z"),  # previous day in UTC
    ("2026-12-31 18:00-08:00", "2027-01-01 02:00Z"),  # next year in UTC
]
BAD_TIMES = [
    "tomorrow",
    "2027-01-10",
    "2027-02-30 10:00",
    "2027-01-10 10:00+99:00",
    "0001-01-01 00:00+05:30",  # before year 1 in UTC
    "9999-12-31 23:00-08:00",  # after year 9999 in UTC
    1700000000,
    0,
    False,
    ["2027-01-10 10:00"],
]
BAD_RANGES = [
    ("2027-01-10 12:30Z", "2027-01-10 12:30Z"),
    ("2027-01-10 12:30Z", "2027-01-10 11:30Z"),
    ("2027-01-10 18:00", "2027-01-10 17:00"),
    ("2027-01-10 10:00Z", "2027-01-10 11:00+05:30"),  # looks later, but is earlier
]


class TestCreate:
    @pytest.mark.parametrize("sent,stored", UTC_CASES)
    async def test_time_with_an_offset_is_stored_in_utc(self, db, sent, stored):
        assert (await _create(db, start_time=sent)).status == 200
        assert _times(db) == [(stored, "")]

    @pytest.mark.parametrize("times,stored", [
        ({"start_time": "2027-01-10 18:00", "end_time": "2027-01-10T19:00:30"},
         ("2027-01-10 18:00", "2027-01-10T19:00:30")),
        ({}, ("", "")),
        ({"start_time": "", "end_time": None}, ("", "")),
        ({"end_time": "2027-01-10 12:30Z"}, ("", "2027-01-10 12:30Z")),
    ])
    async def test_times_without_an_offset_and_empty_times_are_kept(self, db, times, stored):
        assert (await _create(db, **times)).status == 200
        assert _times(db) == [stored]

    @pytest.mark.parametrize("field", ["start_time", "end_time"])
    @pytest.mark.parametrize("value", BAD_TIMES)
    async def test_bad_time_writes_nothing(self, db, field, value):
        r = await _create(db, **{field: value})
        assert r.status == 400
        expected = "a valid date and time, like 2030-01-31 18:30" if isinstance(value, str) else "a string"
        assert json.loads(r.body)["error"] == f"{field} must be {expected}"
        assert _times(db) == []

    @pytest.mark.parametrize("start,end", BAD_RANGES)
    async def test_end_not_after_start_writes_nothing(self, db, start, end):
        r = await _create(db, start_time=start, end_time=end)
        assert r.status == 400
        assert json.loads(r.body)["error"] == "end_time must be after start_time"
        assert _times(db) == []


class TestUpdate:
    @pytest.mark.parametrize("sent,stored", UTC_CASES)
    async def test_time_with_an_offset_is_stored_in_utc(self, db, sent, stored):
        _add_session(db)
        assert (await _patch(db, {"start_time": sent})).status == 200
        assert _times(db) == [(stored, "")]

    async def test_times_without_an_offset_and_empty_times_are_kept(self, db):
        _add_session(db, "2027-01-10 12:30Z", "2027-01-10 13:30Z")
        assert (await _patch(db, {"start_time": "2027-01-11T18:00", "end_time": ""})).status == 200
        assert _times(db) == [("2027-01-11T18:00", "")]

    @pytest.mark.parametrize("field", ["start_time", "end_time"])
    @pytest.mark.parametrize("value", BAD_TIMES)
    async def test_bad_time_writes_nothing(self, db, field, value):
        _add_session(db)
        assert (await _patch(db, {field: value})).status == 400
        assert _times(db) == [("", "")]

    @pytest.mark.parametrize("start,end", BAD_RANGES)
    async def test_end_not_after_start_writes_nothing(self, db, start, end):
        _add_session(db)
        assert (await _patch(db, {"start_time": start, "end_time": end})).status == 400
        assert _times(db) == [("", "")]

    async def test_same_moment_in_another_offset_is_not_a_change(self, db):
        _add_session(db, "2027-01-10 12:30Z")
        r = await _patch(db, {"start_time": "2027-01-10T18:00+05:30"})
        assert json.loads(r.body)["data"]["changed"] == []

    async def test_giving_a_legacy_time_a_timezone_is_a_change(self, db):
        _add_session(db, "2027-01-10 12:30")
        r = await _patch(db, {"start_time": "2027-01-10 12:30Z"})
        assert json.loads(r.body)["data"]["changed"] == ["start_time"]
        assert _times(db) == [("2027-01-10 12:30Z", "")]


class TestCalendarAndOrder:
    @pytest.mark.parametrize("start,dtstart", [
        ("2027-01-10T18:00+05:30", "DTSTART:20270110T123000Z"),
        ("2027-01-10T18:00-08:00", "DTSTART:20270111T020000Z"),
    ])
    async def test_export_uses_the_right_moment(self, db, start, dtstart):
        assert (await _create(db, start_time=start)).status == 200
        assert dtstart in (await _ics(db)).split("\r\n")

    async def test_utc_and_legacy_rows_sort_by_stored_value(self, db):
        ordered = ["2027-01-10 09:00", "2027-01-10 12:30", "2027-01-10 12:30Z", "2027-01-10 18:00", "2027-01-11 01:00Z"]
        for i, start in enumerate(reversed(ordered)):
            _add_session(db, start, sid=f"ses-{i}")
        req = MockRequest(url="http://localhost/api/activities/python", headers=_auth())
        r = await worker.api_get_activity("python", req, make_env(db=db))
        assert [s["start_time"] for s in json.loads(r.body)["sessions"]] == ordered


@pytest.mark.parametrize("tz", [INDIA, US_WEST], ids=["india", "us"])
class TestReminders:
    async def _sent(self, db, tz, hours):
        start = datetime.datetime.now(tz) + datetime.timedelta(hours=hours)
        assert (await _create(db, start_time=start.isoformat(timespec="minutes"))).status == 200
        return [(await worker.run_scheduled_reminders(make_env(db=db)))["sent"] for _ in range(2)]

    async def test_started_session_gets_none(self, db, emails, tz):
        assert await self._sent(db, tz, -2.5) == [0, 0]
        assert db.rows("SELECT id FROM notifications WHERE type='session_reminder'") == []

    async def test_upcoming_session_gets_exactly_one(self, db, emails, tz):
        assert await self._sent(db, tz, 5) == [1, 0]
        assert db.rows("SELECT user_id FROM notifications WHERE type='session_reminder'") == [("user-1",)]
        assert [e[0] for e in emails] == ["user-1@example.com"]


class TestMessages:
    @pytest.mark.parametrize("payload,text", [
        ({"start_time": "2027-01-10 18:00+05:30", "end_time": "2027-01-10 19:00+05:30"},
         "New time: 10 Jan 2027, 12:30 UTC to 10 Jan 2027, 13:30 UTC."),
        ({"start_time": "2027-01-05 12:30Z"}, "It now starts at 5 Jan 2027, 12:30 UTC."),
        ({"end_time": "2027-01-10 18:00"}, "It now ends at 2027-01-10 18:00."),
    ])
    async def test_update_shows_readable_utc_and_leaves_legacy_alone(self, db, emails, payload, text):
        _add_session(db)
        assert (await _patch(db, payload)).status == 200
        [(message,)] = db.rows("SELECT message FROM notifications WHERE type='info'")
        assert _dec(message).endswith(text)
        assert text in emails[0][2]


# ---------------------------------------------------------------------------
# Browser code
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["teach.html", "activity-detail.html", "activity.html"])
def test_page_loads_the_script_before_using_it(name):
    page = (PUBLIC / name).read_text(encoding="utf-8")
    assert -1 < page.find('<script src="/js/session-time.js"></script>') < page.find("SessionTime.")


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")


def _js(expression, tz, setup=""):
    """Evaluate a JavaScript expression with session-time.js loaded, in the given timezone."""
    code = (PUBLIC / "js" / "session-time.js").read_text(encoding="utf-8")
    code += f"\n{setup}\nconsole.log(JSON.stringify({expression}));"
    out = subprocess.run(["node", "-"], input=code, env={**os.environ, "TZ": tz, "LC_ALL": "en_US.UTF-8"},
                         capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return json.loads(out)


def _plain(text):
    """Intl uses narrow and thin spaces."""
    return text.replace("\u202f", " ").replace("\u2009", " ")


@needs_node
class TestBrowserTimes:
    @pytest.mark.parametrize("tz,local,utc", [
        ("Asia/Kolkata", "2027-01-10T18:00", "2027-01-10 12:30Z"),
        ("Asia/Kolkata", "2027-01-10T03:00", "2027-01-09 21:30Z"),
        ("America/New_York", "2027-01-10T07:30", "2027-01-10 12:30Z"),
        ("America/New_York", "2027-07-10T07:30", "2027-07-10 11:30Z"),
        ("UTC", "2027-01-10T12:30", "2027-01-10 12:30Z"),
    ])
    def test_round_trip(self, tz, local, utc):
        assert _js(f"[SessionTime.toUtc('{local}'), SessionTime.toLocalInput('{utc}')]", tz) == [utc, local]

    @pytest.mark.parametrize("tz", ["Asia/Kolkata", "America/New_York", "UTC"])
    def test_zone_name(self, tz):
        assert _js("SessionTime.zoneName()", tz) == tz

    def test_empty_invalid_and_legacy_values(self):
        values = json.dumps(["", None, "soon", "2027-13-45 10:00Z", "2027-01-10 18:00", "2027-01-10 12:30Z"])
        result = _js(f"{values}.map(v => [SessionTime.isLegacy(v), SessionTime.toLocalInput(v),"
                     " SessionTime.format(v, ''), SessionTime.toUtc(v)])", "UTC")
        assert [r[0] for r in result] == [False, False, True, False, True, False]
        assert [r[1] for r in result] == ["", "", "", "", "2027-01-10T18:00", "2027-01-10T12:30"]
        assert result[4][2] == "2027-01-10 18:00 (time zone not set)"
        assert [r[3] for r in result[:3]] == ["", "", "soon"]
        assert "Invalid" not in json.dumps(result)

    def test_display_in_the_viewers_timezone(self):
        shown = _js("[SessionTime.format('2027-01-10 12:30Z', '2027-01-10 13:30Z'),"
                    " SessionTime.format('2027-01-10 18:00', '2027-01-10 19:00')]", "America/New_York")
        assert _plain(shown[0]) == "Jan 10, 2027, 7:30 – 8:30 AM EST"
        assert shown[1] == "2027-01-10 18:00 – 2027-01-10 19:00 (time zone not set)"

    async def test_india_host_form_to_calendar(self, db):
        """The bug from #1422, from the Teach form to the .ics file."""
        page = (PUBLIC / "teach.html").read_text(encoding="utf-8")
        handler = page.split("getElementById('form-session').addEventListener('submit', ", 1)[1].split("\n});", 1)[0]
        setup = """
            const values = { 's-activity': 'act-1', 's-title': 'Intro', 's-start': '2027-01-10T18:00', 's-end': '2027-01-10T19:00' };
            const document = { getElementById: id => ({ value: values[id] || '', classList: { add() {} } }) };
            const API = '', token = '', showMsg = () => {}, loadHostedActivities = () => {};
            const event = { preventDefault() {}, target: { querySelector: () => ({}) } };
            let sent;
            const fetch = async (_url, options) => { sent = JSON.parse(options.body); return { ok: true, json: async () => ({}) }; };
            (%s})(event);
        """ % handler
        sent = _js("sent", "Asia/Kolkata", setup)
        r = await worker._dispatch(json_request("/api/sessions", sent, headers=_auth()), make_env(db=db))
        assert r.status == 200
        ics = (await _ics(db)).split("\r\n")
        assert "DTSTART:20270110T123000Z" in ics
        assert "DTEND:20270110T133000Z" in ics


@needs_node
class TestEditDialogFields:
    """Which fields the edit dialog sends, for a host in India."""

    UTC = {"title": "Intro", "start_time": "2027-01-10 12:30Z", "end_time": "2027-01-10 13:30Z"}
    LEGACY = {"title": "Intro", "start_time": "2027-01-10 18:00", "end_time": "2027-01-10 19:00"}

    @pytest.mark.parametrize("stored,edits,sent", [
        (UTC, {"title": "New"}, {"title": "New"}),
        (LEGACY, {"title": "New"}, {"title": "New"}),
        (UTC, {"end_time": "2027-01-10T20:00"},
         {"start_time": "2027-01-10 12:30Z", "end_time": "2027-01-10 14:30Z"}),
        (LEGACY, {"end_time": "2027-01-10T20:00"},
         {"start_time": "2027-01-10 12:30Z", "end_time": "2027-01-10 14:30Z"}),
        (UTC, {"end_time": ""}, {"start_time": "2027-01-10 12:30Z", "end_time": ""}),
        ({**UTC, "start_time": "2027-01-10T18:00:00+05:30"}, {"end_time": "2027-01-10T20:00"},
         {"start_time": "2027-01-10T18:00:00+05:30", "end_time": "2027-01-10 14:30Z"}),
        ({**UTC, "start_time": "soon"}, {"end_time": "2027-01-10T20:00"}, {"end_time": "2027-01-10 14:30Z"}),
    ])
    def test_fields_sent(self, stored, edits, sent):
        page = (PUBLIC / "activity-detail.html").read_text(encoding="utf-8")
        function = "function editedSessionFields() {" + page.split("function editedSessionFields() {", 1)[1]
        setup = f"""
            const dialogSession = {json.dumps(stored)}, edits = {json.dumps(edits)};
            const editInitial = {{ title: dialogSession.title }}, editForm = {{ elements: {{}} }};
            ['start_time', 'end_time'].forEach(n => {{ editInitial[n] = SessionTime.toLocalInput(dialogSession[n]); }});
            Object.keys(editInitial).forEach(n => {{ editForm.elements[n] = {{ value: n in edits ? edits[n] : editInitial[n] }}; }});
        """ + function.split("\n  }\n", 1)[0] + "\n}"
        assert _js("editedSessionFields()", "Asia/Kolkata", setup) == sent


@needs_node
def test_dst_transitions():
    tz = "America/New_York"
    assert _js("SessionTime.toUtc('2027-03-14T02:30')", tz) is None
    assert _js("SessionTime.toUtc('2027-03-14T03:30')", tz) == "2027-03-14 07:30Z"
    shown = _js("SessionTime.format('2027-11-07 05:30Z', '2027-11-07 06:30Z')", tz)
    assert "EDT" in shown and "EST" in shown


@needs_node
def test_google_calendar_legacy_times():
    page = (PUBLIC / "activity-detail.html").read_text(encoding="utf-8")
    start = page.index("function formatGoogleCalendarUrl")
    setup = page[start:page.index("function activeSessions", start)] + """
        const dates = (start, end) => new URL(formatGoogleCalendarUrl('', start, end)).searchParams.get('dates');
    """
    assert _js("""[dates('2027-01-10 18:00', ''), dates('2027-01-10 18:00', '2027-01-10 20:00'),
                   dates('2027-13-45 11:00', ''), dates('2027-11-07 05:30Z', '')]""",
               "America/New_York", setup) == [
        "20270110T180000Z/20270110T190000Z", "20270110T180000Z/20270110T200000Z",
        None, "20271107T053000Z/20271107T063000Z",
    ]
