import datetime as dt
import re
import time
from urllib.parse import urlparse, parse_qs, quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PERSON = ("u.name, p.avatar_url, (SELECT COUNT(*) FROM mentorship_bookings"
          " WHERE mentor_id=u.id AND status='completed') AS done")
BOOKING = (
    "SELECT b.*, COALESCE(s.meeting_link,'') AS meeting_link,"
    " COALESCE(s.private_notes,'') AS private_notes,"
    " r.booking_id IS NOT NULL AS reviewed, u.name AS other_name"
    " FROM mentorship_bookings b"
    " LEFT JOIN mentorship_sessions s ON s.booking_id=b.id"
    " LEFT JOIN mentorship_reviews r ON r.booking_id=b.id"
    " JOIN users u ON u.id=CASE WHEN b.mentor_id=? THEN b.learner_id ELSE b.mentor_id END")

LIVE = "EXISTS (SELECT 1 FROM users WHERE id=? AND password_hash NOT LIKE 'deleted:%')"
# Confirmed bookings, and pending ones that haven't started, hold their time.
HOLDS = "(x.status='confirmed' OR (x.status='pending' AND x.start_ts>?))"
OVERLAP = ("SELECT 1 FROM mentorship_bookings x WHERE x.start_ts < ? AND x.end_ts > ?")


class Bad(Exception):
    def __init__(self, msg, status=400):
        self.msg, self.status = msg, status


def text(body, key, limit, required=True):
    v = body.get(key, "")
    if not isinstance(v, str):
        raise Bad(f"{key} must be text")
    v = v.strip()
    if (required and not v) or len(v) > limit:
        raise Bad(f"{key} is required (max {limit} characters)" if required
                  else f"{key} is too long")
    return v


def integer(body, key, lo, hi):
    v = body.get(key)
    if type(v) is not int or not lo <= v <= hi:
        raise Bad(f"{key} must be a whole number from {lo} to {hi}")
    return v


def https(value):
    try:
        p = urlparse(value)
    except ValueError:
        raise Bad("Enter a valid https:// link")
    if value and (p.scheme != "https" or not p.netloc):
        raise Bad("Links must start with https://")
    return value

def cross_site(req):
    site = req.headers.get("Sec-Fetch-Site")
    if site:
        return site.lower() not in ("same-origin", "none")
    origin = req.headers.get("Origin")
    if not origin:
        return False
    a, b = urlparse(origin), urlparse(req.url)
    return (a.scheme, a.netloc) != (b.scheme, b.netloc)

async def one(env, sql, *args):
    return await env.DB.prepare(sql).bind(*args).first()


async def many(env, sql, *args):
    return (await env.DB.prepare(sql).bind(*args).all()).results or []


async def run(env, sql, *args):
    await env.DB.prepare(sql).bind(*args).run()

async def require_live(env, uid):
    if not await one(env, f"SELECT 1 AS x WHERE {LIVE}", uid):
        raise Bad("Your session is no longer valid. Please sign in again.", 401)

async def dec(w, env, value):
    return await w.decrypt_aes(value or "", env.ENCRYPTION_KEY)


async def enc(w, env, value):
    return await w.encrypt_aes(value, env.ENCRYPTION_KEY)


async def notify(w, env, user_id, title, message, ref):
    await w._create_notification(env, user_id, "info", title, message,
                                 related_id=ref, category="session")


async def approved(env, mentor_id):
    row = await one(
        env,
        "SELECT mp.* FROM mentor_profiles mp "
        "JOIN users u ON u.id=mp.user_id "
        "WHERE mp.user_id=? AND mp.status='approved' "
        "AND u.password_hash NOT LIKE 'deleted:%'",
        mentor_id,
    )
    if not row:
        raise Bad("Mentor not found", 404)
    return row


async def profile(w, env, r):
    user = r if hasattr(r, "name") else await one(
        env, f"SELECT {PERSON} FROM users u LEFT JOIN user_profiles p"
             " ON p.user_id=u.id WHERE u.id=?", r.user_id)
    return {"id": r.user_id, "name": await dec(w, env, user.name),
            "avatar_url": getattr(user, "avatar_url", "") or "",
            "bio": await dec(w, env, r.bio), "expertise": await dec(w, env, r.expertise),
            "skills": await dec(w, env, r.skills), "years": r.years,
            "links": (await dec(w, env, r.links)).split(),
            "timezone": r.timezone, "slot_minutes": r.slot_minutes,
            "languages": [x.title() for x in r.languages.split(",") if x],
            "price_cents": r.price_cents,
            "verification": r.verification, "completed_sessions": user.done,}


async def schedule(env, mentor_id):
    rules = await many(env, "SELECT weekday,start_min,end_min FROM mentor_availability"
                            " WHERE mentor_id=?", mentor_id)
    blocked = {r.day for r in await many(
        env, "SELECT day FROM mentor_blocked_dates WHERE mentor_id=?", mentor_id)}
    return rules, blocked

def wall(ts, tz):
    """Local wall-clock time (naive) for a UTC epoch in an IANA zone."""
    try:
        zone = ZoneInfo(tz)
    except ZoneInfoNotFoundError:
        # No Python timezone database (Python Workers): ask the JavaScript runtime.
        import js
        from pyodide.ffi import to_js
        options = to_js({"timeZone": tz}, dict_converter=js.Object.fromEntries)
        return dt.datetime.fromisoformat(
            js.Date.new(ts * 1000).toLocaleString("sv-SE", options))
    return dt.datetime.fromtimestamp(ts, zone).replace(tzinfo=None)


def epoch(local, tz):
    """UTC epoch for a naive local time."""
    as_utc = int(local.replace(tzinfo=dt.timezone.utc).timestamp())

    def offset(ts):
        return int(wall(ts, tz).replace(tzinfo=dt.timezone.utc).timestamp()) - ts

    return as_utc - offset(as_utc - offset(as_utc))


def day_slots(day, rules, blocked, tz, minutes):
    """UTC epoch starts for one mentor-local date (weekday 0 = Monday)."""
    out = set()
    if day.isoformat() in blocked:
        return out
    for r in rules:
        if r.weekday != day.weekday():
            continue
        for m in range(r.start_min, r.end_min - minutes + 1, minutes):
            local = dt.datetime.combine(day, dt.time(m // 60, m % 60))
            ts = epoch(local, tz)
            # skip wall-clock times that do not exist because of a DST jump
            window_end = dt.datetime.combine(day, dt.time()) + dt.timedelta(minutes=r.end_min)
            # skip missing wall-clock times and sessions that run past the window
            if wall(ts, tz) == local and wall(ts + minutes * 60, tz) <= window_end:
                out.add(ts)
    return out

async def offered(env, mentor):
    """{start_ts: minutes}. Calendar slots override weekly hours at the same start."""
    from mentorship_slots import rows
    rules, blocked = await schedule(env, mentor.user_id)
    today = wall(int(time.time()), mentor.timezone).date()
    out = {}
    for i in range(14):
        for s in day_slots(today + dt.timedelta(days=i), rules, blocked,
                           mentor.timezone, mentor.slot_minutes):
            out[s] = mentor.slot_minutes
    for s in await rows(env, mentor.user_id, "mentor"):
        start = s["start_ts"]
        first = wall(start, mentor.timezone).date()
        last = wall(start + s["minutes"] * 60 - 1, mentor.timezone).date()
        touched = {(first + dt.timedelta(days=i)).isoformat()
                   for i in range((last - first).days + 1)}
        if not touched & blocked:
            out[start] = s["minutes"]
    return out


async def available(env, mentor, start, end):
    minutes = (await offered(env, mentor)).get(start)
    return start > time.time() and minutes is not None and start + minutes * 60 == end

async def slots(env, mentor_id):
    mentor = await approved(env, mentor_id)
    now = int(time.time())

    busy = await many(
        env,
        "SELECT x.start_ts,x.end_ts FROM mentorship_bookings x"
        f" WHERE x.mentor_id=? AND {HOLDS} AND x.end_ts>?",
        mentor_id,
        now,
        now,
    )

    offers = await offered(env, mentor)
    return [
        {"start_ts": s, "end_ts": s + m * 60}
        for s, m in sorted(offers.items())
        if s > now and not any(
            s < b.end_ts and s + m * 60 > b.start_ts
            for b in busy
        )
    ]

async def fields(w, env, body):
    links = body.get("links", [])
    if not isinstance(links, list) or len(links) > 3 or \
            any(not isinstance(x, str) or len(x) > 300 or re.search(r"\s", x) for x in links):
        raise Bad("links must be a list of up to 3 URLs")
    values = [await enc(w, env, text(body, k, n)) for k, n in
              (("bio", 3000), ("expertise", 500), ("skills", 500))]
    years = integer(body, "years", 0, 60)
    joined = "\n".join(https(x) for x in links if x)
    return [*values, years, await enc(w, env, joined)]


def languages(body):
    v = body.get("languages")
    if not isinstance(v, list) or len(v) > 10 or any(
            not isinstance(x, str) or not x.strip() or len(x) > 30 or "," in x for x in v):
        raise Bad("languages must be a list of up to 10 names")
    names = sorted({x.strip().lower() for x in v})
    return f",{','.join(names)}," if names else ""


async def apply(w, env, uid, body):
    values = await fields(w, env, body)
    tz = text(body, "timezone", 64, False) or "UTC"
    try:
        wall(0, tz)
    except Exception:
        raise Bad("Unknown timezone")
    row = await one(env,
        "INSERT INTO mentor_profiles (user_id,bio,expertise,skills,years,links,timezone)"
        f" SELECT ?,?,?,?,?,?,? WHERE {LIVE}"
        " ON CONFLICT(user_id) DO UPDATE SET bio=excluded.bio,"
        " expertise=excluded.expertise,skills=excluded.skills,years=excluded.years,"
        " links=excluded.links,timezone=excluded.timezone,status='pending'"
        " WHERE mentor_profiles.status='rejected' RETURNING user_id",
        uid, *values, tz, uid)
    if not row:
        await require_live(env, uid)
        raise Bad("You already have an application", 409)

async def update_profile(w, env, uid, body):
    await approved(env, uid)
    values = await fields(w, env, body)
    if 0 < integer(body, "price_cents", 0, 100000) < 50:
        raise Bad("Paid sessions must cost at least $0.50")
    await run(env, "UPDATE mentor_profiles SET bio=?,expertise=?,skills=?,years=?,links=?,"
                   "languages=?,price_cents=? WHERE user_id=?",
              *values, languages(body), integer(body, "price_cents", 0, 100000), uid)

async def set_availability(env, uid, body):
    await approved(env, uid)
    tz = text(body, "timezone", 64)
    try:
        wall(0, tz)
    except Exception:
        raise Bad("Unknown timezone")
    minutes = integer(body, "slot_minutes", 30, 60)
    if minutes not in (30, 60):
        raise Bad("slot_minutes must be 30 or 60")
    rules, days = body.get("rules"), body.get("blocked_dates", [])
    if not isinstance(rules, list) or len(rules) > 21 or \
            not isinstance(days, list) or len(days) > 100:
        raise Bad("Invalid rules or blocked_dates")
    q = env.DB.prepare
    stmts = [q("UPDATE mentor_profiles SET timezone=?,slot_minutes=? WHERE user_id=?")
             .bind(tz, minutes, uid),
             q("DELETE FROM mentor_availability WHERE mentor_id=?").bind(uid),
             q("DELETE FROM mentor_blocked_dates WHERE mentor_id=?").bind(uid)]
    seen = []
    for r in rules:
        if not isinstance(r, dict):
            raise Bad("Invalid rule")
        day = integer(r, "weekday", 0, 6)
        a, b = integer(r, "start_min", 0, 1439), integer(r, "end_min", 1, 1440)
        if a >= b or any(d == day and a < y and b > x for d, x, y in seen):
            raise Bad("Rules must have start before end and must not overlap")
        seen.append((day, a, b))
        stmts.append(q("INSERT INTO mentor_availability VALUES (?,?,?,?)").bind(uid, day, a, b))
    try:
        days = {dt.date.fromisoformat(d).isoformat() for d in days}
    except (TypeError, ValueError):
        raise Bad("Dates must be YYYY-MM-DD")
    stmts += [q("INSERT INTO mentor_blocked_dates VALUES (?,?)").bind(uid, d) for d in days]
    await env.DB.batch(stmts)

async def book(w, env, uid, body):
    from mentorship_payouts import mentor_share  # avoids a circular import
    mentor = await approved(env, text(body, "mentor_id", 64))
    if mentor.user_id == uid:
        raise Bad("You cannot book yourself")

    start = integer(body, "start_ts", 0, 4102444800)
    topic, goals = text(body, "topic", 200), text(body, "objectives", 2000)

    minutes = (await offered(env, mentor)).get(start)
    if not minutes or start <= time.time():
        raise Bad("That time is not available", 409)

    end, bid = start + minutes * 60, w.new_id()
    price = mentor.price_cents

    if "end_ts" in body and body["end_ts"] != end:
        raise Bad("The session length changed. Reload the page and try again.", 409)
    if "price_cents" in body and body["price_cents"] != price:
        raise Bad("The price changed. Reload the page and try again.", 409)

    # One statement, so the slot and both accounts are checked at write time.
    row = await one(
        env,
        "INSERT INTO mentorship_bookings"
        " (id,mentor_id,learner_id,start_ts,end_ts,topic,objectives,price_cents,payment_status,"
        "payout_cents)"
        f" SELECT ?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS ({OVERLAP} AND {HOLDS}"
        " AND (x.mentor_id IN (?,?) OR x.learner_id IN (?,?)))"
        f" AND {LIVE} AND {LIVE}"
        " AND ?>CAST(strftime('%s','now') AS INTEGER) RETURNING id",
        bid, mentor.user_id, uid, start, end, await enc(w, env, topic),
        await enc(w, env, goals), price, "unpaid" if price else "none",
        mentor_share(env, price) if price else 0, end, start, int(time.time()),
        mentor.user_id, uid, mentor.user_id, uid, uid, mentor.user_id, start
    )

    if not row:
        await require_live(env, uid)
        await approved(env, mentor.user_id)
        raise Bad("That time is no longer available. Reload and try again.", 409)

    await notify(
        w, env, mentor.user_id, "New booking request",
        "A learner requested a mentorship session.", bid
    )
    return {"id": bid}

async def view(w, env, b, uid):
    mentor = uid == b.mentor_id
    status = b.status
    if status == "pending" and b.start_ts <= time.time():
        status = "expired"
    if status == "confirmed" and b.payment_status == "unpaid" and b.start_ts <= time.time():
        status = "expired"
    out = {"id": b.id, "role": "mentor" if mentor else "learner",
           "other_id": b.learner_id if mentor else b.mentor_id,
           "other_name": await dec(w, env, b.other_name), "status": status,
           "start_ts": b.start_ts, "end_ts": b.end_ts, "reviewed": bool(b.reviewed),
           "price_cents": b.price_cents, "payment_status": b.payment_status,
           "topic": await dec(w, env, b.topic),
           "objectives": await dec(w, env, b.objectives), "meeting_link": ""}
    # Learners get the meeting link once they have paid.
    if b.status in ("confirmed", "completed") and (mentor or b.payment_status != "unpaid"):
        out["meeting_link"] = await dec(w, env, b.meeting_link)
    if mentor:
        out["private_notes"] = await dec(w, env, b.private_notes)
        if b.payment_status == "paid":
            from mentorship_payouts import booked_share
            out["payout_cents"], out["payout_status"] = booked_share(env, b), b.payout_status
    return out



async def pay(w, req, env, uid, b):
    """Return a Stripe checkout for an accepted booking, reusing one that is still open."""
    if uid != b.learner_id:
        raise Bad("Only the learner can pay", 403)
    if b.payment_status != "unpaid" or b.status != "confirmed" or b.start_ts <= time.time():
        raise Bad("There is nothing to pay for this booking now", 409)
    try:
        if b.stripe_session_id:
            old = await stripe_session(w, env, b.stripe_session_id)
            if old.get("payment_status") == "paid":
                await settle(w, env, old)
                return {"paid": True}
            if old.get("status") == "open":
                return {"checkout_url": old["url"]}
        url = urlparse(req.url)
        page = f"{url.scheme}://{url.netloc}/mentorship"
        new = await w._stripe_form_request(env, "/checkout/sessions", {
            "mode": "payment",
            # Cards settle at once, so a booking is never left waiting on a slow payment.
            "payment_method_types[0]": "card",
            "expires_at": int(time.time()) + 31 * 60,  # Stripe's minimum is 30 minutes
            "success_url": f"{page}?paid={b.id}",
            "cancel_url": page,
            "client_reference_id": uid,
            "metadata[kind]": "mentorship",
            "metadata[booking_id]": b.id,
            "line_items[0][quantity]": 1,
            "line_items[0][price_data][currency]": "usd",
            "line_items[0][price_data][unit_amount]": b.price_cents,
            "line_items[0][price_data][product_data][name]": "Mentorship session",
        })
        # Only the recorded checkout is ever shown, so two clicks cannot pay twice.
        if await one(env, "UPDATE mentorship_bookings SET stripe_session_id=? WHERE id=?"
                          " AND stripe_session_id=? AND status='confirmed'"
                          " AND payment_status='unpaid' RETURNING id",
                     new["id"], b.id, b.stripe_session_id):
            return {"checkout_url": new["url"]}
    except Exception as exc:
        await w.capture_exception(exc, req, env, "mentorship.pay")
        raise Bad("Could not open the payment page. Please try again.", 502)
    raise Bad("The booking changed, please refresh", 409)


async def stripe_session(w, env, session_id):
    return await w._stripe_get_request(env, "/checkout/sessions/" + quote(session_id, safe=""))


async def settle(w, env, session):
    """Record a paid checkout. Safe to repeat; called by the success page and the webhook."""
    if session.get("payment_status") != "paid":
        return
    bid = session["metadata"]["booking_id"]
    row = await one(env, "UPDATE mentorship_bookings SET payment_status='paid',payment_intent=?"
                         " WHERE id=? AND stripe_session_id=? AND payment_status='unpaid' RETURNING *",
                    session["payment_intent"], bid, session["id"])
    if row and row.status == "confirmed":
        from mentorship_payouts import account
        setup = "" if await account(env, row.mentor_id) else \
            " Set up payouts on your mentor dashboard to receive your share."
        await notify(w, env, row.mentor_id, "Session paid",
                     f"A learner paid for their mentorship session.{setup}", bid)
    b = row or await one(env, "SELECT * FROM mentorship_bookings WHERE id=?", bid)
    if not b or b.stripe_session_id != session["id"]:
        raise RuntimeError("Paid mentorship checkout does not match its booking")
    if b.status == "cancelled" and b.payment_status == "paid":
        await refund(w, env, b)  # cancelled while the learner was paying


async def refund(w, env, b):
    try:
        await w._stripe_form_request(env, "/refunds", {"payment_intent": b.payment_intent})
    except RuntimeError as exc:
        if "already been refunded" not in str(exc):
            raise
    if await one(env, "UPDATE mentorship_bookings SET payment_status='refunded'"
                      " WHERE id=? AND payment_status='paid' RETURNING id", b.id):
        await notify(w, env, b.learner_id, "Session refunded",
                     "Your payment for a cancelled mentorship session was refunded.", b.id)


async def unwind(w, env, b):
    """Give back the money for a cancelled booking, or stop an open checkout."""
    if b.payment_status == "paid":
        await refund(w, env, b)
    elif b.payment_status == "unpaid" and b.stripe_session_id:
        try:
            await w._stripe_form_request(
                env, f"/checkout/sessions/{quote(b.stripe_session_id, safe='')}/expire", {})
        except RuntimeError:  # already paid or already expired
            await settle(w, env, await stripe_session(w, env, b.stripe_session_id))


async def release(w, req, env, uid):
    """Cancel a departing user's bookings and refund sessions that have not started."""
    now = int(time.time())
    rows = await many(env, "UPDATE mentorship_bookings SET status="
                           "CASE WHEN payment_status='paid' AND start_ts<=? THEN 'completed' ELSE 'cancelled' END,"
                           "completed_at=CASE WHEN payment_status='paid' AND start_ts<=? THEN ? ELSE 0 END"
                           " WHERE (mentor_id=? OR learner_id=?)"
                           " AND status IN ('pending','confirmed') RETURNING *",
                      now, now, now, uid, uid)
    for b in rows:
        if b.status == "cancelled":
            try:
                await unwind(w, env, b)
            except Exception as exc:
                await w.capture_exception(exc, req, env, "mentorship.release")


async def act(w, req, env, uid, b, action, body):
    mentor, now = uid == b.mentor_id, int(time.time())
    if action in ("accept", "reject", "complete", "session") and not mentor:
        raise Bad("Only the mentor can do this", 403)

    if action == "session":
        if b.status not in ("confirmed", "completed"):
            raise Bad("Booking is not confirmed", 409)
        new = {}
        if "meeting_link" in body:
            new["meeting_link"] = await enc(
                w, env, https(text(body, "meeting_link", 500, False)))
        if "private_notes" in body:
            new["private_notes"] = await enc(w, env, text(body, "private_notes", 5000, False))
        if not new:
            raise Bad("Nothing to update")
        updates = ",".join(f"{k}=excluded.{k}" for k in new)  # fixed column names only
        row = await one(env,
            "INSERT INTO mentorship_sessions (booking_id,meeting_link,private_notes)"
            " SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM mentorship_bookings WHERE id=?"
            f" AND status IN ('confirmed','completed')) AND {LIVE}"
            f" ON CONFLICT(booking_id) DO UPDATE SET {updates} RETURNING booking_id",
            b.id, new.get("meeting_link", ""), new.get("private_notes", ""), b.id, uid)
        if not row:
            await require_live(env, uid)
            raise Bad("The booking changed, please refresh", 409)
        return

    if action == "review":
        if mentor:
            raise Bad("Only the learner can review", 403)
        if b.status != "completed":
            raise Bad("The session is not completed", 409)
        rating = integer(body, "rating", 1, 5)
        comment = await enc(w, env, text(body, "comment", 2000, False))
        row = await one(env,
            "INSERT INTO mentorship_reviews (booking_id,rating,comment)"
            " SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM mentorship_bookings"
            f" WHERE id=? AND status='completed') AND {LIVE}"
            " ON CONFLICT DO NOTHING RETURNING booking_id",
            b.id, rating, comment, b.id, uid)
        if not row:
            await require_live(env, uid)
            raise Bad("Already reviewed", 409)
        return

    if action == "verify":
        if b.payment_status == "unpaid" and b.stripe_session_id:
            await settle(w, env, await stripe_session(w, env, b.stripe_session_id))
        return

    if action == "refund":  # retry after a failed refund
        if b.status != "cancelled" or b.payment_status != "paid":
            raise Bad("There is nothing to refund", 409)
        return await give_back(w, req, env, b)

    if action == "complete" and b.payment_status == "unpaid":
        raise Bad("The learner has not paid for this session", 409)

    # action: (allowed current statuses, new status)
    rules = {"accept": (("pending",), "confirmed"), "reject": (("pending",), "rejected"),
             "cancel": (("confirmed",) if mentor else ("pending", "confirmed"), "cancelled"),
             "complete": (("confirmed",), "completed")}
    allowed, new = rules[action]
    started = b.start_ts <= now
    if b.status not in allowed or (action == "complete") != started:
        raise Bad(f"Cannot {action} this booking now", 409)
    sql, args = "UPDATE mentorship_bookings SET status=?,completed_at=? WHERE id=? AND status=?", \
        [new, now if action == "complete" else 0, b.id, b.status]
    if action == "accept":
        profile_row = await approved(env, uid)
        if not await available(env, profile_row, b.start_ts, b.end_ts):
            raise Bad("That time is no longer available", 409)
                # Check the start time with the database clock, at the moment of writing.
        sql += (" AND start_ts>CAST(strftime('%s','now') AS INTEGER)"
                f" AND NOT EXISTS ({OVERLAP} AND x.status='confirmed' AND x.id<>?"
                " AND (x.mentor_id IN (?,?) OR x.learner_id IN (?,?)))")
        args += [b.end_ts, b.start_ts, b.id, b.mentor_id, b.learner_id,
                 b.mentor_id, b.learner_id]
    row = await one(env, sql + " RETURNING *", *args)
    if not row:
        raise Bad("The booking changed, please refresh", 409)
    pay_note = " Pay on your mentorship page to get the meeting link." \
        if action == "accept" and row.payment_status == "unpaid" else ""
    if action == "complete" and row.payment_status == "paid":
        from mentorship_payouts import HOLD_DAYS
        pay_note = (f" Your mentor is paid in about {HOLD_DAYS} days. If the session did not go ahead,"
                    " tell us on the Feedback page right away.")
    await notify(w, env, b.learner_id if mentor else b.mentor_id, f"Booking {new}",
                 f"Your mentorship booking is now {new}.{pay_note}", b.id)
    if action == "cancel":
        await give_back(w, req, env, row)


async def give_back(w, req, env, b):
    try:
        await unwind(w, env, b)
    except Exception as exc:
        await w.capture_exception(exc, req, env, "mentorship.refund")
        if b.payment_status != "paid":
            return  # no money taken yet; the webhook refunds a late payment
        raise Bad("The booking is cancelled, but the refund did not go through."
                  " Use Retry refund on the booking.", 502)


async def route(w, req, env, path, method):
    body = {}

    if method in ("POST", "PUT", "PATCH") and re.search(
            r"(apply|availability|bookings|session|review|me)$", path):
        body, bad = await w.parse_json_object(req)
        if bad:
            return bad

    if path.startswith("/api/admin/mentors"):
        if not w._is_basic_auth_valid(req, env):
            return w._unauthorized_basic()
        if method != "GET" and cross_site(req):
            raise Bad("Cross-site request blocked", 403)

        if path == "/api/admin/mentors" and method == "GET":
            status = (parse_qs(urlparse(req.url).query).get("status") or ["pending"])[0]
            if status not in ("pending", "approved", "rejected"):
                raise Bad("Unknown status")

            rows = await many(
                env,
                "SELECT * FROM mentor_profiles WHERE status=?",
                status
            )
            return w.ok([
                {**await profile(w, env, r), "status": r.status}
                for r in rows
            ])

        m = re.fullmatch(
            r"/api/admin/mentors/([\w-]+)/(approve|reject)",
            path
        )
        if m and method == "POST":
            new = "approved" if m[2] == "approve" else "rejected"

            if not await one(
                env,
                "UPDATE mentor_profiles SET status=? WHERE user_id=?"
                " AND status='pending' RETURNING user_id",
                new, m[1]
            ):
                raise Bad("No pending application", 409)

            return w.ok(msg=f"Application {new}")

        raise Bad("Not found", 404)

    m = re.fullmatch(r"/api/mentors(?:/([\w-]+))?(/slots)?", path)

    if m and method == "GET" and m[1] != "me":
        if m[2]:
            return w.ok(await slots(env, m[1]))

        if m[1]:
            data = await profile(w, env, await approved(env, m[1]))

            rows = await many(
                env,
                "SELECT r.rating,r.comment,r.created_at FROM mentorship_reviews r"
                " JOIN mentorship_bookings b ON b.id=r.booking_id"
                " WHERE b.mentor_id=? ORDER BY r.created_at DESC LIMIT 50",
                m[1]
            )

            data["reviews"] = [
                {
                    "rating": r.rating,
                    "comment": await dec(w, env, r.comment),
                    "created_at": r.created_at
                }
                for r in rows
            ]
            return w.ok(data)

        params = parse_qs(urlparse(req.url).query)

        def get(name):
            return (params.get(name) or [""])[0].strip().lower()

        where = [
            "mp.status='approved'",
            "u.password_hash NOT LIKE 'deleted:%'"
        ]
        args = []

        for name, clause in (
            ("min_years", "mp.years>=?"),
            ("max_price", "mp.price_cents<=?")
        ):
            if get(name):
                if not re.fullmatch(r"[0-9]{1,7}", get(name)):
                    raise Bad(f"{name} must be a whole number")
                where.append(clause)
                args.append(int(get(name)))

        if get("price") in ("free", "paid"):
            where.append(
                "mp.price_cents=0"
                if get("price") == "free"
                else "mp.price_cents>0"
            )

        if get("language"):
            where.append("instr(mp.languages,?)>0")
            args.append(f",{get('language')},")

        rows = await many(
            env,
            f"SELECT mp.*, {PERSON} FROM mentor_profiles mp"
            " JOIN users u ON u.id=mp.user_id"
            " LEFT JOIN user_profiles p ON p.user_id=u.id"
            f" WHERE {' AND '.join(where)}",
            *args
        )

        people = [await profile(w, env, r) for r in rows]

        # Encrypted fields can only be matched after decryption.
        return w.ok([
            p for p in people
            if get("expertise") in p["expertise"].lower()
            and get("skill") in p["skills"].lower()
            and get("q") in (
                f"{p['name']} {p['expertise']} {p['skills']}"
            ).lower()
        ])

    user = w.verify_token(
        req.headers.get("Authorization"),
        env.JWT_SECRET
    )
    if not user:
        raise Bad("Authentication required", 401)

    uid = user["id"]

    # A token can outlive its user (deleted account, or a different database).
    if not await one(
        env,
        "SELECT id FROM users WHERE id=?"
        " AND password_hash NOT LIKE 'deleted:%'",
        uid
    ):
        raise Bad(
            "Your session is no longer valid. Please sign in again.",
            401
        )

    if path == "/api/mentors/apply" and method == "POST":
        await apply(w, env, uid, body)
        return w.ok(msg="Application submitted")

    if path == "/api/mentors/me" and method == "PUT":
        await update_profile(w, env, uid, body)
        return w.ok(msg="Profile saved")

    if path == "/api/mentors/me" and method == "GET":
        r = await one(
            env,
            "SELECT * FROM mentor_profiles WHERE user_id=?",
            uid
        )
        return w.ok(
            {"status": r.status, **await profile(w, env, r)}
            if r else {"status": "none"}
        )

    if path == "/api/mentors/me/availability":
        if method == "PUT":
            await set_availability(env, uid, body)
            return w.ok(msg="Availability saved")

        if method == "GET":
            await approved(env, uid)
            rules, blocked = await schedule(env, uid)

            return w.ok({
                "rules": [
                    {
                        "weekday": r.weekday,
                        "start_min": r.start_min,
                        "end_min": r.end_min
                    }
                    for r in rules
                ],
                "blocked_dates": sorted(blocked)
            })

    if path == "/api/mentorship/bookings":
        if method == "POST":
            return w.ok(
                await book(w, env, uid, body),
                "Request sent"
            )

        if method == "GET":
            rows = await many(
                env,
                BOOKING + " WHERE b.mentor_id=? OR b.learner_id=?"
                " ORDER BY b.start_ts DESC LIMIT 100",
                uid, uid, uid
            )
            return w.ok([
                await view(w, env, b, uid)
                for b in rows
            ])

    m = re.fullmatch(
        r"/api/mentorship/bookings/([\w-]+)"
        r"(?:/(accept|reject|cancel|complete|session|review|pay|verify|refund))?",
        path
    )

    if m:
        b = await one(
            env,
            "SELECT * FROM mentorship_bookings WHERE id=?"
            " AND (mentor_id=? OR learner_id=?)",
            m[1], uid, uid
        )

        if not b:
            raise Bad("Booking not found", 404)

        if not m[2] and method == "GET":
            full = await one(
                env,
                BOOKING + " WHERE b.id=?",
                uid, b.id
            )
            return w.ok(await view(w, env, full, uid))

        if m[2] and method == (
            "PATCH" if m[2] == "session" else "POST"
        ):
            if m[2] == "pay":
                return w.ok(await pay(w, req, env, uid, b))
            await act(w, req, env, uid, b, m[2], body)
            return w.ok(msg="Saved")

    raise Bad("Not found", 404)

async def handle(w, req, env, path, method):
    try:
        import mentorship_feedback, mentorship_payouts, mentorship_progress, mentorship_slots  # avoids a circular import
        for module in (mentorship_progress, mentorship_feedback, mentorship_slots, mentorship_payouts):
            res = await module.route(w, req, env, path, method)
            if res is not None:
                return res
        return await route(w, req, env, path, method)
    except Bad as e:
        return w.err(e.msg, e.status)