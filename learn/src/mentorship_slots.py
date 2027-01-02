import datetime as dt
import re
import time

from mentorship import LIVE, Bad, many, one, text, integer, approved, require_live, wall, epoch


async def rows(env, uid, role):
    since = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    out = []
    for r in await many(env, "SELECT day,start_min,minutes,tz FROM mentorship_date_slots"
                             " WHERE user_id=? AND role=? AND day>=? ORDER BY day,start_min",
                        uid, role, since):
        local = dt.datetime.combine(dt.date.fromisoformat(r.day),
                                    dt.time(r.start_min // 60, r.start_min % 60))
        ts = epoch(local, r.tz)
        if wall(ts, r.tz) == local:  # skip times lost to a DST jump
            out.append({"day": r.day, "start_min": r.start_min, "minutes": r.minutes,
                        "tz": r.tz, "start_ts": ts})
    return out


async def save(env, uid, body):
    role = body.get("role")
    if role not in ("mentor", "learner"):
        raise Bad("Invalid role")
    if role == "mentor":
        await approved(env, uid)
    tz = text(body, "tz", 64)
    try:
        wall(0, tz)
        day = dt.date.fromisoformat(text(body, "day", 10))
    except Bad:
        raise
    except Exception:
        raise Bad("Invalid date or time zone")
    today = wall(int(time.time()), tz).date()
    if not today <= day <= today + dt.timedelta(days=90):
        raise Bad("Choose a date within the next 90 days")
    slots = body.get("slots")
    if not isinstance(slots, list) or len(slots) > 12 or \
            any(not isinstance(s, dict) for s in slots):
        raise Bad("Add at most 12 slots per day")
    clean, end = [], 0
    for start, minutes in sorted((integer(s, "start_min", 0, 1439),
                                  integer(s, "minutes", 5, 480)) for s in slots):
        if start < end or start + minutes > 1440:
            raise Bad("Slots must not overlap or run past midnight")
        end = start + minutes
        clean.append((start, minutes))
    for start, _ in clean:
        local = dt.datetime.combine(day, dt.time(start // 60, start % 60))
        if wall(epoch(local, tz), tz) != local:
            raise Bad("That time does not exist on this date because the clocks change")
    q = env.DB.prepare
    await env.DB.batch(
        [q("DELETE FROM mentorship_date_slots WHERE user_id=? AND role=? AND day=?")
         .bind(uid, role, day.isoformat())] +
        [q("INSERT INTO mentorship_date_slots (user_id,role,day,start_min,minutes,tz)"
           f" SELECT ?,?,?,?,?,? WHERE {LIVE}")
         .bind(uid, role, day.isoformat(), s, m, tz, uid) for s, m in clean])


async def route(w, req, env, path, method):
    pref = re.fullmatch(r"/api/mentorship/preferences/([\w-]+)", path)
    if path != "/api/mentorship/slots" and not pref:
        return None
    user = w.verify_token(req.headers.get("Authorization"), env.JWT_SECRET)
    if not user:
        raise Bad("Authentication required", 401)
    uid = user["id"]
    await require_live(env, uid)
    if pref and method == "GET":
        if not await one(env, "SELECT 1 AS x FROM mentorship_bookings WHERE mentor_id=?"
                              " AND learner_id=? AND status IN"
                              " ('pending','confirmed','completed')", uid, pref[1]):
            raise Bad("Not your learner", 403)
        return w.ok(await rows(env, pref[1], "learner"))
    if method == "GET":
        role = "learner" if "role=learner" in req.url else "mentor"
        return w.ok(await rows(env, uid, role))
    if method == "PUT":
        body, bad = await w.parse_json_object(req)
        if bad:
            return bad
        await save(env, uid, body)
        return w.ok(msg="Saved")
    raise Bad("Not found", 404)