import base64
import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import load_worker, MockRequest, json_request

worker = load_worker()
ROOT = Path(__file__).resolve().parents[1]
JWT = "test-jwt-secret"

BASE_SCHEMA = """
CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT, password_hash TEXT);
CREATE TABLE user_profiles (user_id TEXT PRIMARY KEY, avatar_url TEXT);
CREATE TABLE notifications (id TEXT PRIMARY KEY, user_id TEXT, type TEXT,
  title TEXT, message TEXT, related_id TEXT);
CREATE TABLE notification_preferences (user_id TEXT PRIMARY KEY,
  enrollment_notify INTEGER, session_notify INTEGER, system_notify INTEGER);
"""


class Stmt:
    def __init__(self, db, sql, args=()):
        self.db, self.sql, self.args = db, sql, args

    def bind(self, *args):
        return Stmt(self.db, self.sql, args)

    def _rows(self):
        cur = self.db.execute(self.sql, self.args)
        names = [c[0] for c in cur.description or []]
        return [SimpleNamespace(**dict(zip(names, row))) for row in cur.fetchall()]

    async def first(self):
        rows = self._rows()
        return rows[0] if rows else None

    async def all(self):
        return SimpleNamespace(results=self._rows())

    async def run(self):
        self._rows()


class SqliteD1:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(BASE_SCHEMA)
        for name in ("0017_mentorship.sql", "0018_mentorship_cleanup.sql",
                     "0019_mentor_pricing.sql", "0020_mentorship_payments.sql", "0020_mentorship_progress.sql",
                     "0021_mentorship_feedback.sql", "0022_mentorship_date_slots.sql"):
            self.db.executescript((ROOT / "migrations" / name).read_text(encoding="utf-8"))
    def prepare(self, sql):
        return Stmt(self.db, sql)

    async def batch(self, stmts):
        self.db.execute("BEGIN")
        try:
            results = [await s.all() for s in stmts]
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return results


def enc(value):
    return "v1:" + base64.b64encode(b"\x00" * 12 + value.encode()).decode()


@pytest.fixture
def env():
    d1 = SqliteD1()
    for uid in ("mentor", "amy", "ben"):
        d1.db.execute("INSERT INTO users VALUES (?,?,?)", (uid, enc(uid.title()), "x"))
    return SimpleNamespace(DB=d1, ENCRYPTION_KEY="k", JWT_SECRET=JWT,
                           ADMIN_BASIC_USER="admin", ADMIN_BASIC_PASS="pw")


async def call(env, method, path, uid=None, body=None, admin=False):
    headers = {}
    if uid:
        headers["Authorization"] = "Bearer " + worker.create_token(uid, uid, "member", JWT)
    if admin:
        headers["Authorization"] = "Basic " + base64.b64encode(b"admin:pw").decode()
    if method == "GET":
        req = MockRequest(method=method, url="http://localhost" + path, headers=headers)
    else:
        req = json_request(path, body or {}, headers=headers, method=method)
    res = await worker._dispatch(req, env)
    try:
        data = json.loads(res.body)
    except (json.JSONDecodeError, TypeError):
        data = res.body
    return res.status, data


APPLICATION = {"bio": "Engineer", "expertise": "Python", "skills": "APIs", "years": 5}
AVAILABILITY = {
    "timezone": "UTC", "slot_minutes": 60,
    "rules": [{"weekday": d, "start_min": 0, "end_min": 1440} for d in range(7)],
}
AV_PATH = "/api/mentors/me/availability"
BOOKINGS = "/api/mentorship/bookings"


async def make_mentor(env):
    await call(env, "POST", "/api/mentors/apply", "mentor", APPLICATION)
    await call(env, "POST", "/api/admin/mentors/mentor/approve", admin=True)
    await call(env, "PUT", AV_PATH, "mentor", AVAILABILITY)
    _, res = await call(env, "GET", "/api/mentors/mentor/slots")
    # skip the first few so no test slot starts while the test is running
    return [s["start_ts"] for s in res["data"][3:]]


async def book(env, uid, start):
    return await call(env, "POST", BOOKINGS, uid, {
        "mentor_id": "mentor", "start_ts": start,
        "topic": "Testing", "objectives": "Learn pytest"})


async def action(env, bid, name, uid, body=None):
    method = "PATCH" if name == "session" else "POST"
    status, _ = await call(env, method, f"{BOOKINGS}/{bid}/{name}", uid, body)
    return status


def notices(env, uid):
    return env.DB.db.execute(
        "SELECT COUNT(*) FROM notifications WHERE user_id=?", (uid,)).fetchone()[0]


async def test_application_and_approval(env):
    apply = ("POST", "/api/mentors/apply", "mentor", APPLICATION)
    assert (await call(env, *apply))[0] == 200
    assert (await call(env, *apply))[0] == 409
    assert (await call(env, "GET", "/api/mentors"))[1]["data"] == []
    assert (await call(env, "GET", "/api/mentors/mentor"))[0] == 404
    approve = "/api/admin/mentors/mentor/approve"
    assert (await call(env, "POST", approve, "amy"))[0] == 401
    assert (await call(env, "POST", approve, admin=True))[0] == 200
    found = (await call(env, "GET", "/api/mentors?q=python"))[1]["data"]
    assert [m["id"] for m in found] == ["mentor"]
    assert (await call(env, "GET", "/api/mentors/mentor"))[0] == 200


async def test_rejected_applicant_can_reapply(env):
    await call(env, "POST", "/api/mentors/apply", "mentor", APPLICATION)
    await call(env, "POST", "/api/admin/mentors/mentor/reject", admin=True)
    assert (await call(env, "GET", "/api/mentors/me", "mentor"))[1]["data"]["status"] == "rejected"
    assert (await call(env, "POST", "/api/mentors/apply", "mentor", APPLICATION))[0] == 200


async def test_availability_validation(env):
    await make_mentor(env)
    bad = {**AVAILABILITY, "rules": [{"weekday": 0, "start_min": 600, "end_min": 500}]}
    assert (await call(env, "PUT", AV_PATH, "mentor", bad))[0] == 400
    assert (await call(env, "PUT", AV_PATH, "amy", AVAILABILITY))[0] == 404
    bad = {**AVAILABILITY, "timezone": "Nowhere/City"}
    assert (await call(env, "PUT", AV_PATH, "mentor", bad))[0] == 400


async def test_double_and_overlapping_bookings(env):
    start = (await make_mentor(env))[0]
    assert (await book(env, "amy", start))[0] == 200
    assert notices(env, "mentor") == 1
    assert (await book(env, "ben", start))[0] == 409
    await call(env, "PUT", AV_PATH, "mentor", {**AVAILABILITY, "slot_minutes": 30})
    assert (await book(env, "ben", start + 1800))[0] == 409


async def test_accept_revalidates_availability(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    await call(env, "PUT", AV_PATH, "mentor", {**AVAILABILITY, "rules": []})
    assert await action(env, bid, "accept", "mentor") == 409


async def test_reject_cancel_and_permissions(env):
    slots = await make_mentor(env)
    bid = (await book(env, "amy", slots[0]))[1]["data"]["id"]
    assert await action(env, bid, "accept", "amy") == 403
    assert await action(env, bid, "cancel", "ben") == 404
    assert await action(env, bid, "reject", "mentor") == 200
    assert await action(env, bid, "accept", "mentor") == 409
    bid = (await book(env, "amy", slots[0]))[1]["data"]["id"]
    assert await action(env, bid, "cancel", "amy") == 200
    assert notices(env, "amy") == 1
    assert notices(env, "mentor") == 3


async def test_session_and_review(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    review = {"rating": 5, "comment": "Great"}
    assert await action(env, bid, "accept", "mentor") == 200
    assert await action(env, bid, "complete", "mentor") == 409
    assert await action(env, bid, "review", "amy", review) == 409
    assert await action(env, bid, "session", "mentor", {
        "meeting_link": "https://meet.example.com/a", "private_notes": "secret"}) == 200
    seen = (await call(env, "GET", f"{BOOKINGS}/{bid}", "amy"))[1]["data"]
    assert seen["meeting_link"] == "https://meet.example.com/a"
    assert "private_notes" not in seen
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    assert await action(env, bid, "complete", "mentor") == 200
    assert await action(env, bid, "review", "mentor", review) == 403
    assert await action(env, bid, "review", "ben", review) == 404
    assert await action(env, bid, "review", "amy", review) == 200
    assert await action(env, bid, "review", "amy", review) == 409
    assert notices(env, "amy") == 2

@pytest.mark.parametrize("gone", ["mentor", "amy"])
async def test_account_deletion_cleans_up(env, gone):
    slots = await make_mentor(env)
    done = (await book(env, "amy", slots[0]))[1]["data"]["id"]
    await action(env, done, "accept", "mentor")
    await action(env, done, "session", "mentor", {
        "meeting_link": "https://meet.example.com/a", "private_notes": "secret"})
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    await action(env, done, "complete", "mentor")
    await action(env, done, "review", "amy", {"rating": 5, "comment": "Great"})
    waiting = (await book(env, "amy", slots[1]))[1]["data"]["id"]
    env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id=?", (gone,))

    def row(sql, *args):
        return env.DB.db.execute(sql, args).fetchone()

    assert row("SELECT status FROM mentorship_bookings WHERE id=?", waiting)[0] == "cancelled"
    if gone == "mentor":
        assert row("SELECT meeting_link, private_notes FROM mentorship_sessions") == ("", "")
        assert row("SELECT COUNT(*) FROM mentor_profiles")[0] == 0
        assert (await call(env, "GET", "/api/mentors"))[1]["data"] == []
    else:
        assert row("SELECT comment FROM mentorship_reviews")[0] == ""
        assert row("SELECT topic, objectives FROM mentorship_bookings WHERE id=?",
                   done) == ("", "")


async def test_malformed_link_is_400(env):
    body = {**APPLICATION, "links": ["https://["]}
    assert (await call(env, "POST", "/api/mentors/apply", "mentor", body))[0] == 400


def test_dst_session_stays_inside_window():
    import datetime as dt
    import mentorship
    rules = [SimpleNamespace(weekday=6, start_min=90, end_min=180)]

    def count(day):
        return len(mentorship.day_slots(day, rules, set(), "America/New_York", 60))

    assert count(dt.date(2027, 3, 7)) == 1
    assert count(dt.date(2027, 3, 14)) == 0


async def test_partial_session_update_keeps_other_field(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    await action(env, bid, "accept", "mentor")
    await action(env, bid, "session", "mentor", {"meeting_link": "https://meet.example.com/a"})
    await action(env, bid, "session", "mentor", {"private_notes": "secret"})
    seen = (await call(env, "GET", f"{BOOKINGS}/{bid}", "mentor"))[1]["data"]
    assert seen["meeting_link"] == "https://meet.example.com/a"
    assert seen["private_notes"] == "secret"


@pytest.mark.parametrize("path,body", [
    (BOOKINGS, "booking"), ("/api/mentors/apply", APPLICATION)])
async def test_stale_session_is_401_not_500(env, path, body):
    """A signed token for a user missing from this database must not hit a FK error."""
    start = (await make_mentor(env))[0]
    if body == "booking":
        body = {"mentor_id": "mentor", "start_ts": start, "topic": "t", "objectives": "o"}
    assert (await call(env, "POST", path, "ghost", body))[0] == 401


async def test_admin_status_filter(env):
    await make_mentor(env)
    get = lambda q: call(env, "GET", "/api/admin/mentors" + q, admin=True)
    assert (await get(""))[1]["data"] == []
    assert [m["status"] for m in (await get("?status=approved"))[1]["data"]] == ["approved"]
    assert (await get("?status=bogus"))[0] == 400

async def test_slots_without_python_tzdata(env, monkeypatch):
    """Python Workers have no timezone database, so the JavaScript fallback is used."""
    import datetime as dt
    import sys
    import zoneinfo
    import mentorship

    real = zoneinfo.ZoneInfo

    def missing(name):
        raise zoneinfo.ZoneInfoNotFoundError(name)

    class FakeDate:
        @staticmethod
        def new(ms):
            def text(_locale, options):
                zone = real(options["timeZone"])
                return dt.datetime.fromtimestamp(ms / 1000, zone).strftime("%Y-%m-%d %H:%M:%S")
            return SimpleNamespace(toLocaleString=text)

    monkeypatch.setattr(mentorship, "ZoneInfo", missing)
    monkeypatch.setattr(sys.modules["js"], "Date", FakeDate, raising=False)
    start = (await make_mentor(env))[0]
    assert (await book(env, "amy", start))[0] == 200

EDIT = {**APPLICATION, "bio": "New", "languages": ["Tamil", "English"], "price_cents": 2500}


async def test_profile_edit_rules(env):
    assert (await call(env, "PUT", "/api/mentors/me", "amy", EDIT))[0] == 404
    await make_mentor(env)
    bad = {**EDIT, "price_cents": -1}
    assert (await call(env, "PUT", "/api/mentors/me", "mentor", bad))[0] == 400
    assert (await call(env, "PUT", "/api/mentors/me", "mentor", EDIT))[0] == 200
    assert (await call(env, "GET", "/api/mentors/mentor"))[1]["data"]["bio"] == "New"


async def test_combined_filters(env):
    await make_mentor(env)
    await call(env, "PUT", "/api/mentors/me", "mentor", EDIT)
    hit = "?language=tamil&price=paid&max_price=3000&min_years=5&skill=api"
    assert len((await call(env, "GET", "/api/mentors" + hit))[1]["data"]) == 1
    assert (await call(env, "GET", "/api/mentors?price=free"))[1]["data"] == []


async def test_booking_keeps_its_price(env):
    start = (await make_mentor(env))[0]
    await call(env, "PUT", "/api/mentors/me", "mentor", EDIT)
    await book(env, "amy", start)
    await call(env, "PUT", "/api/mentors/me", "mentor", {**EDIT, "price_cents": 9000})
    mine = (await call(env, "GET", BOOKINGS, "amy"))[1]["data"]
    assert mine[0]["price_cents"] == 2500

def statements(sql):
    out, buf = [], ""
    for line in sql.splitlines():
        if not line.strip().startswith("--"):
            buf += line + "\n"
            if sqlite3.complete_statement(buf):
                out.append(buf.strip())
                buf = ""
    return out


def norm(sql):
    return " ".join(sql.split()).rstrip(";").strip()


def mentorship_schema():
    text = (ROOT / "schema.sql").read_text(encoding="utf-8")
    return [s for s in statements(text) if "mentor" in s]


def shape(db):
    tables = ("mentor_profiles", "mentor_availability", "mentor_blocked_dates",
              "mentorship_bookings", "mentorship_sessions", "mentorship_reviews")
    out = {t: (sorted(map(repr, (r[1:] for r in db.execute(f"PRAGMA table_info({t})")))),
               sorted(map(repr, (r[2:] for r in db.execute(f"PRAGMA foreign_key_list({t})")))))
           for t in tables}
    out["indexes_triggers"] = sorted(
        (name, norm(sql)) for name, sql in db.execute(
            "SELECT name, sql FROM sqlite_master"
            " WHERE type IN ('index','trigger') AND sql IS NOT NULL"))
    return out


def test_schema_sql_matches_ddl():
    assert {norm(s) for s in mentorship_schema()} == {
        norm(s) for s in worker._MENTORSHIP_DDL}


def test_schema_sql_matches_migrations():
    fresh = sqlite3.connect(":memory:")
    fresh.executescript(BASE_SCHEMA)
    for statement in mentorship_schema():
        fresh.execute(statement)
    assert shape(fresh) == shape(SqliteD1().db)


def delete_during_encrypt(env, monkeypatch, uid):
    import mentorship
    real = mentorship.enc

    async def hooked(w, e, value):
        env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id=?", (uid,))
        return await real(w, e, value)

    monkeypatch.setattr(mentorship, "enc", hooked)


def count(env, table):
    return env.DB.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


async def finished_booking(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    await action(env, bid, "accept", "mentor")
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    await action(env, bid, "complete", "mentor")
    return bid


async def test_deletion_during_apply(env, monkeypatch):
    delete_during_encrypt(env, monkeypatch, "mentor")
    status, _ = await call(env, "POST", "/api/mentors/apply", "mentor", APPLICATION)
    assert status == 401 and count(env, "mentor_profiles") == 0


async def test_deletion_during_booking(env, monkeypatch):
    start = (await make_mentor(env))[0]
    delete_during_encrypt(env, monkeypatch, "amy")
    assert (await book(env, "amy", start))[0] == 401
    assert count(env, "mentorship_bookings") == 0


async def test_deletion_during_session_update(env, monkeypatch):
    bid = await finished_booking(env)
    delete_during_encrypt(env, monkeypatch, "mentor")
    body = {"private_notes": "secret"}
    assert await action(env, bid, "session", "mentor", body) == 401
    assert count(env, "mentorship_sessions") == 0


async def test_deletion_during_review(env, monkeypatch):
    bid = await finished_booking(env)
    delete_during_encrypt(env, monkeypatch, "amy")
    assert await action(env, bid, "review", "amy", {"rating": 5, "comment": "x"}) == 401
    assert count(env, "mentorship_reviews") == 0


async def test_expired_request_frees_its_time(env):
    import time
    start = (await make_mentor(env))[0]
    await book(env, "amy", start)
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=?, end_ts=?",
                      (int(time.time()) - 900, start + 3600))
    assert (await book(env, "ben", start))[0] == 200

async def test_accept_fails_if_start_passes_before_write(env, monkeypatch):
    import mentorship
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]

    async def starts_during_check(*args):
        env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1 WHERE id=?", (bid,))
        return True

    monkeypatch.setattr(mentorship, "available", starts_during_check)
    assert await action(env, bid, "accept", "mentor") == 409
    status = env.DB.db.execute(
        "SELECT status FROM mentorship_bookings WHERE id=?", (bid,)).fetchone()[0]
    assert status == "pending"


class FakeStripe:
    """Keeps checkouts and refunds in memory behind the worker's two Stripe helpers."""

    def __init__(self, monkeypatch):
        self.sessions, self.refunds, self.refund_error = {}, [], None
        monkeypatch.setattr(worker, "_stripe_form_request", self.post)
        monkeypatch.setattr(worker, "_stripe_get_request", self.get)

    async def post(self, _env, path, fields):
        if path == "/refunds":
            if self.refund_error:
                raise RuntimeError(self.refund_error)
            self.refunds.append(fields["payment_intent"])
            return {"id": "re_1"}
        if path.endswith("/expire"):
            session = self.sessions[path.split("/")[-2]]
            if session["status"] != "open":
                raise RuntimeError("Only open sessions can be expired")
            session["status"] = "expired"
            return session
        sid = f"cs_test_{len(self.sessions) + 1}"
        self.sessions[sid] = {
            "id": sid, "url": "https://stripe.test/" + sid, "status": "open", "payment_status": "unpaid",
            "payment_intent": None, "amount": fields["line_items[0][price_data][unit_amount]"],
            "metadata": {"kind": fields["metadata[kind]"], "booking_id": fields["metadata[booking_id]"]}}
        return self.sessions[sid]

    async def get(self, _env, path):
        return dict(self.sessions[path.split("/")[-1]])

    def pay(self, sid="cs_test_1"):
        self.sessions[sid].update(status="complete", payment_status="paid", payment_intent="pi_" + sid)


@pytest.fixture
def stripe(monkeypatch):
    return FakeStripe(monkeypatch)


async def paid_booking(env, accept=True):
    start = (await make_mentor(env))[0]
    await call(env, "PUT", "/api/mentors/me", "mentor", EDIT)
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    if accept:
        await action(env, bid, "accept", "mentor")
    return bid


async def seen(env, bid, uid="amy"):
    return (await call(env, "GET", f"{BOOKINGS}/{bid}", uid))[1]["data"]


async def webhook(env, session):
    payload = json.dumps({"type": "checkout.session.completed", "data": {"object": session}})
    stamp = str(int(time.time()))
    env.STRIPE_WEBHOOK_SECRET = "whsec_test"
    signature = hmac.new(b"whsec_test", f"{stamp}.{payload}".encode(), hashlib.sha256).hexdigest()
    req = MockRequest(method="POST", url="http://localhost/api/stripe/webhook", body=payload,
                      headers={"Stripe-Signature": f"t={stamp},v1={signature}"})
    return (await worker._dispatch(req, env)).status


async def test_learner_pays_after_acceptance_and_gets_the_link(env, stripe):
    bid = await paid_booking(env, accept=False)
    assert await action(env, bid, "pay", "amy") == 409  # not accepted yet
    await action(env, bid, "accept", "mentor")
    await action(env, bid, "session", "mentor", {"meeting_link": "https://meet.example.com/a"})
    assert (await seen(env, bid))["meeting_link"] == ""
    assert (await seen(env, bid, "mentor"))["meeting_link"] == "https://meet.example.com/a"
    assert await action(env, bid, "pay", "mentor") == 403
    _, first = await call(env, "POST", f"{BOOKINGS}/{bid}/pay", "amy")
    _, again = await call(env, "POST", f"{BOOKINGS}/{bid}/pay", "amy")
    assert first["data"] == again["data"] == {"checkout_url": "https://stripe.test/cs_test_1"}
    assert stripe.sessions["cs_test_1"]["amount"] == 2500
    await action(env, bid, "verify", "amy")
    assert (await seen(env, bid))["payment_status"] == "unpaid"  # opening the page is not paying
    stripe.pay()
    assert await action(env, bid, "verify", "amy") == 200
    after = await seen(env, bid)
    assert (after["payment_status"], after["meeting_link"]) == ("paid", "https://meet.example.com/a")
    assert await action(env, bid, "pay", "amy") == 409


async def test_webhook_records_payment_once(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.pay()
    before = notices(env, "mentor")
    assert [await webhook(env, stripe.sessions["cs_test_1"]) for _ in range(2)] == [200, 200]
    assert (await seen(env, bid))["payment_status"] == "paid"
    assert notices(env, "mentor") == before + 1


async def test_expired_checkout_is_replaced(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.sessions["cs_test_1"]["status"] = "expired"
    _, res = await call(env, "POST", f"{BOOKINGS}/{bid}/pay", "amy")
    assert res["data"]["checkout_url"].endswith("cs_test_2")


@pytest.mark.parametrize("who", ["mentor", "amy"])
async def test_cancelling_refunds_a_paid_booking(env, stripe, who):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.pay()
    await action(env, bid, "verify", "amy")
    assert await action(env, bid, "cancel", who) == 200
    assert stripe.refunds == ["pi_cs_test_1"]
    assert (await seen(env, bid))["payment_status"] == "refunded"


async def test_failed_refund_can_be_retried(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.pay()
    await action(env, bid, "verify", "amy")
    stripe.refund_error = "Insufficient funds"
    assert await action(env, bid, "cancel", "amy") == 502
    now = await seen(env, bid)
    assert (now["status"], now["payment_status"]) == ("cancelled", "paid")
    stripe.refund_error = "Charge ch_1 has already been refunded."
    assert await action(env, bid, "refund", "amy") == 200
    assert (await seen(env, bid))["payment_status"] == "refunded"
    assert await action(env, bid, "refund", "amy") == 409


async def test_cancelling_closes_an_open_checkout(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    assert await action(env, bid, "cancel", "mentor") == 200
    assert stripe.sessions["cs_test_1"]["status"] == "expired"
    assert stripe.refunds == []


async def test_payment_that_lands_during_cancellation_is_refunded(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.pay()  # paid, but not recorded yet
    assert await action(env, bid, "cancel", "mentor") == 200
    assert stripe.refunds == ["pi_cs_test_1"]
    assert await webhook(env, stripe.sessions["cs_test_1"]) == 200
    assert stripe.refunds == ["pi_cs_test_1"]


async def test_unpaid_session_cannot_be_completed(env, stripe):
    bid = await paid_booking(env)
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    assert await action(env, bid, "complete", "mentor") == 409
    assert await action(env, bid, "pay", "amy") == 409
    assert (await seen(env, bid))["status"] == "expired"


async def test_account_deletion_refunds_upcoming_sessions_only(env, stripe):
    bid = await paid_booking(env)
    await action(env, bid, "pay", "amy")
    stripe.pay()
    await action(env, bid, "verify", "amy")
    env.DB.db.execute("INSERT INTO mentorship_bookings (id,mentor_id,learner_id,start_ts,end_ts,topic,objectives,"
                      "status,price_cents,payment_status,payment_intent)"
                      " VALUES ('past','mentor','amy',1,3601,'','','confirmed',2500,'paid','pi_past')")
    # the parts of the real schema that deleting an account needs
    for column in ("username_hash", "email_hash", "username", "email", "role", "email_verified",
                   "google_sub_hash", "google_sub"):
        env.DB.db.execute(f"ALTER TABLE users ADD COLUMN {column}")
    env.DB.db.executescript(
        "CREATE TABLE activity_carts (id TEXT, user_id TEXT);"
        "CREATE TABLE credentials (user_id TEXT, certificate_id TEXT);"
        "CREATE TABLE enrollments (user_id TEXT);"
        "CREATE TABLE activity_reviews (user_id TEXT);"
        "CREATE TABLE calendar_feed_tokens (user_id TEXT);")
    status, _ = await call(env, "DELETE", "/api/profile", "mentor", {"confirmation": "DELETE"})
    assert status == 200
    assert env.DB.db.execute("SELECT password_hash FROM users WHERE id='mentor'").fetchone()[0].startswith("deleted:")
    assert stripe.refunds == ["pi_cs_test_1"]
    assert dict(env.DB.db.execute("SELECT id,status FROM mentorship_bookings")) == {bid: "cancelled", "past": "completed"}


async def test_free_and_earlier_bookings_need_no_payment(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    await action(env, bid, "accept", "mentor")
    assert (await seen(env, bid))["payment_status"] == "none"
    assert await action(env, bid, "pay", "amy") == 409


async def test_price_below_stripe_minimum_is_refused(env):
    await make_mentor(env)
    assert (await call(env, "PUT", "/api/mentors/me", "mentor", {**EDIT, "price_cents": 49}))[0] == 400


async def test_goals_progress_ownership_and_deletion(env):
    start = (await make_mentor(env))[0]
    goals = "/api/mentorship/goals"
    new = {"learner_id": "amy", "title": "Learn SQL"}
    assert (await call(env, "POST", goals, "mentor", new))[0] == 403
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    await action(env, bid, "accept", "mentor")
    gid = (await call(env, "POST", goals, "mentor", new))[1]["data"]["id"]
    step = (await call(env, "POST", f"{goals}/{gid}/milestones", "mentor",
                       {"title": "Joins"}))[1]["data"]["id"]
    one_step = f"/api/mentorship/milestones/{step}"
    assert (await call(env, "PATCH", one_step, "amy", {"title": "x"}))[0] == 403
    assert (await call(env, "PATCH", one_step, "ben", {"status": "completed"}))[0] == 404
    assert (await call(env, "PATCH", one_step, "amy", {"status": "completed"}))[0] == 200
    assert (await call(env, "GET", goals, "amy"))[1]["data"][0]["percent"] == 100
    env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id='amy'")
    assert env.DB.db.execute("SELECT COUNT(*) FROM mentorship_milestones").fetchone()[0] == 0


async def test_verification_is_admin_only(env):
    await make_mentor(env)
    path = "/api/admin/mentors/mentor/verification"
    body = {"status": "verified"}
    assert (await call(env, "POST", path, "mentor", body))[0] == 401
    assert (await call(env, "POST", path, body=body, admin=True))[0] == 200
    seen = (await call(env, "GET", "/api/mentors/mentor"))[1]["data"]
    assert (seen["verification"], seen["completed_sessions"]) == ("verified", 0)


async def test_dashboard_summary(env):
    await finished_booking(env)

    data = (
        await call(env, "GET", "/api/mentorship/summary/learner", "amy")
    )[1]["data"]

    assert data["counts"] == {"completed": 1}
    assert data["people"][0]["completed"] == 1

    other = (
        await call(env, "GET", "/api/mentorship/summary/mentor", "ben")
    )[1]["data"]

    assert other["people"] == []

async def test_calendar_slot_with_custom_length(env):
    import datetime as dt

    await make_mentor(env)
    day = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    body = {
        "role": "mentor",
        "day": day,
        "tz": "UTC",
        "slots": [{"start_min": 600, "minutes": 45}],
    }

    path = "/api/mentorship/slots"
    bad = {**body, "slots": [{"start_min": 600, "minutes": 0}]}

    assert (await call(env, "PUT", path, "mentor", bad))[0] == 400
    assert (await call(env, "PUT", path, "mentor", body))[0] == 200

    start = (await call(env, "GET", path + "?role=mentor", "mentor"))[1]["data"][0]["start_ts"]

    assert (await book(env, "amy", start))[0] == 200

    row = env.DB.db.execute(
        "SELECT end_ts-start_ts FROM mentorship_bookings"
    ).fetchone()

    assert row[0] == 2700


async def test_booking_is_refused_when_the_length_changed(env):
    start = (await make_mentor(env))[0]
    body = {"mentor_id": "mentor", "start_ts": start, "topic": "t", "objectives": "o"}
    assert (await call(env, "POST", BOOKINGS, "amy", {**body, "end_ts": start + 60}))[0] == 409
    assert count(env, "mentorship_bookings") == 0
    slots = (await call(env, "GET", "/api/mentors/mentor/slots"))[1]["data"]
    end = next(s["end_ts"] for s in slots if s["start_ts"] == start)
    assert (await call(env, "POST", BOOKINGS, "amy", {**body, "end_ts": end}))[0] == 200


async def test_feedback_permissions(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    path = f"{BOOKINGS}/{bid}/feedback"
    good = {"rating": 4, "comment": "Good"}
    assert (await call(env, "POST", path, "mentor", good))[0] == 409
    await action(env, bid, "accept", "mentor")
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    await action(env, bid, "complete", "mentor")
    assert (await call(env, "POST", path, "mentor", good))[0] == 200
    for method in ("POST", "PUT", "DELETE"):
        assert (await call(env, method, path, "ben", good))[0] == 404
    for method in ("PUT", "DELETE"):
        assert (await call(env, method, path, "amy", good))[0] == 403
    seen = (await call(env, "GET", "/api/mentorship/feedback", "amy"))[1]["data"]
    assert seen[0]["feedback"]["comment"] == "Good"
    public = (await call(env, "GET", "/api/mentors/mentor/reviews"))[1]["data"]
    assert public["reviews"] == []
    env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id='mentor'")
    row = env.DB.db.execute("SELECT comment FROM mentorship_learner_feedback").fetchone()
    assert row[0] == ""


async def test_cross_site_admin_post_is_blocked(env):
    await call(env, "POST", "/api/mentors/apply", "mentor", APPLICATION)
    req = MockRequest(
        method="POST", url="http://localhost/api/admin/mentors/mentor/approve",
        headers={"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode(),
                 "Sec-Fetch-Site": "cross-site"})
    assert (await worker._dispatch(req, env)).status == 403


async def test_nonexistent_local_time_is_rejected(env, monkeypatch):
    import mentorship_slots
    await make_mentor(env)
    monkeypatch.setattr(mentorship_slots, "time",
                        SimpleNamespace(time=lambda: 1798761600))  # 1 Jan 2027
    body = {"role": "mentor", "day": "2027-03-14", "tz": "America/New_York",
            "slots": [{"start_min": 150, "minutes": 30}]}
    assert (await call(env, "PUT", "/api/mentorship/slots", "mentor", body))[0] == 400

def test_origin_fallback_compares_scheme():
    import mentorship

    def req(origin):
        return SimpleNamespace(url="https://example.com/x", headers={"Origin": origin})

    assert mentorship.cross_site(req("http://example.com"))
    assert mentorship.cross_site(req("https://other.com"))
    assert not mentorship.cross_site(req("https://example.com"))


async def test_review_edit_and_delete_permissions(env):
    start = (await make_mentor(env))[0]
    bid = (await book(env, "amy", start))[1]["data"]["id"]
    base = f"{BOOKINGS}/{bid}"
    good = {"rating": 4, "comment": "Good"}
    assert (await call(env, "PUT", f"{base}/review", "amy", good))[0] == 409
    await action(env, bid, "accept", "mentor")
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1, end_ts=3601")
    await action(env, bid, "complete", "mentor")
    assert (await call(env, "POST", f"{base}/review", "amy", good))[0] == 200
    assert (await call(env, "POST", f"{base}/feedback", "mentor", good))[0] == 200
    for method in ("PUT", "DELETE"):
        assert (await call(env, method, f"{base}/review", "ben", good))[0] == 404
        assert (await call(env, method, f"{base}/review", "mentor", good))[0] == 403
    changed = {"rating": 2, "comment": "Changed"}
    assert (await call(env, "PUT", f"{base}/review", "amy", changed))[0] == 200
    review = (await call(env, "GET", "/api/mentors/mentor/reviews"))[1]["data"]["reviews"][0]
    assert (review["rating"], review["review"], review["edited"]) == (2, "Changed", True)
    assert (await call(env, "PUT", f"{base}/review", "amy", {"rating": 3, "comment": ""}))[0] == 200
    assert (await call(env, "PUT", f"{base}/feedback", "mentor", {"rating": 3, "comment": ""}))[0] == 400
    assert (await call(env, "DELETE", f"{base}/review", "amy"))[0] == 200
    assert (await call(env, "DELETE", f"{base}/review", "amy"))[0] == 404
    env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id='amy'")
    assert env.DB.db.execute(
        "SELECT COUNT(*) FROM mentorship_learner_feedback").fetchone()[0] == 0

async def test_booking_fails_if_start_passes_before_insert(env, monkeypatch):
    import mentorship
    await make_mentor(env)

    async def stale_offer(*args):
        return {1000: 60}  # already in the past for the database clock

    monkeypatch.setattr(mentorship, "offered", stale_offer)
    monkeypatch.setattr(mentorship, "time", SimpleNamespace(time=lambda: 0))
    status, res = await book(env, "amy", 1000)
    assert status == 409
    assert res["error"] == "That time is no longer available. Reload and try again."
    assert count(env, "mentorship_bookings") == 0
