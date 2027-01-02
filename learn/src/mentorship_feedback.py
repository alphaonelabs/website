import re
from urllib.parse import urlparse, parse_qs

from mentorship import LIVE, Bad, one, many, enc, dec, text, integer, approved, require_live


async def public_reviews(w, req, env, mentor_id):
    await approved(env, mentor_id)
    params = parse_qs(urlparse(req.url).query)
    limit = w._query_int(params, "limit", 10, 1, 50)
    offset = w._query_int(params, "offset", 0, 0, 10_000)
    joined = (" FROM mentorship_reviews r JOIN mentorship_bookings b ON b.id=r.booking_id"
              " JOIN users u ON u.id=b.learner_id WHERE b.mentor_id=?")
    dist = {str(n): 0 for n in range(1, 6)}
    for row in await many(env, f"SELECT r.rating, COUNT(*) AS cnt{joined} GROUP BY r.rating",
                          mentor_id):
        dist[str(row.rating)] = row.cnt
    count = sum(dist.values())
    rows = await many(env, "SELECT r.booking_id,r.rating,r.comment,r.created_at,r.updated_at,"
                           f"u.name{joined} ORDER BY r.created_at DESC, r.booking_id DESC"
                           " LIMIT ? OFFSET ?", mentor_id, limit, offset)
    reviews = [{"id": r.booking_id, "reviewer_name": await dec(w, env, r.name),
                "rating": r.rating, "review": await dec(w, env, r.comment),
                "created_at": r.created_at, "edited": bool(r.updated_at)} for r in rows]
    average = round(sum(int(k) * v for k, v in dist.items()) / count, 1) if count else 0
    return w.ok({"summary": {"average": average, "count": count, "distribution": dist},
                 "reviews": reviews, "has_more": offset + len(reviews) < count})


async def my_feedback(w, env, uid):
    rows = await many(env,
        "SELECT b.id,b.mentor_id,b.learner_id,b.start_ts,m.name AS mentor_name,l.name AS learner_name,"
        " r.rating AS r_rating, r.comment AS r_comment,"
        " f.rating AS f_rating, f.comment AS f_comment"
        " FROM mentorship_bookings b JOIN users m ON m.id=b.mentor_id"
        " JOIN users l ON l.id=b.learner_id"
        " LEFT JOIN mentorship_reviews r ON r.booking_id=b.id"
        " LEFT JOIN mentorship_learner_feedback f ON f.booking_id=b.id"
        " WHERE b.status='completed' AND (b.mentor_id=? OR b.learner_id=?)"
        " ORDER BY b.start_ts DESC LIMIT 100", uid, uid)

    async def entry(rating, comment):
        return {"rating": rating, "comment": await dec(w, env, comment)} if rating else None

    out = []
    for r in rows:
        mentor = r.mentor_id == uid
        out.append({"booking_id": r.id, "role": "mentor" if mentor else "learner",
            "other_id": r.learner_id if mentor else r.mentor_id,
            "other_name": await dec(w, env, r.learner_name if mentor else r.mentor_name),
            "start_ts": r.start_ts,
            "review": await entry(r.r_rating, r.r_comment),
            "feedback": await entry(r.f_rating, r.f_comment)})
    return out

async def summary(w, env, uid, role):
    me, other = (("mentor_id", "learner_id") if role == "mentor"
                 else ("learner_id", "mentor_id"))
    table = "mentorship_reviews" if role == "mentor" else "mentorship_learner_feedback"
    counts = await many(env,
        "SELECT CASE WHEN (status='pending' OR (status='confirmed' AND payment_status='unpaid'))"
        " AND start_ts<=CAST(strftime('%s','now') AS INTEGER)"
        " THEN 'expired' ELSE status END AS s, COUNT(*) AS n"
        f" FROM mentorship_bookings WHERE {me}=? GROUP BY s", uid)
    score = await one(env, f"SELECT COUNT(*) AS n, AVG(r.rating) AS a FROM {table} r"
                           f" JOIN mentorship_bookings b ON b.id=r.booking_id WHERE b.{me}=?", uid)
    rows = await many(env,
        "SELECT u.id,u.name,p.avatar_url,mp.expertise,mp.verification,"
        " SUM(b.status='completed') AS shared,"
        " (SELECT COUNT(*) FROM mentorship_bookings x WHERE x.mentor_id=u.id"
        "  AND x.status='completed') AS done,"
        " (SELECT AVG(r.rating) FROM mentorship_reviews r JOIN mentorship_bookings x"
        "  ON x.id=r.booking_id WHERE x.mentor_id=u.id) AS rating"
        f" FROM mentorship_bookings b JOIN users u ON u.id=b.{other}"
        " LEFT JOIN user_profiles p ON p.user_id=u.id"
        " LEFT JOIN mentor_profiles mp ON mp.user_id=u.id"
        f" WHERE b.{me}=? AND b.status IN ('confirmed','completed')"
        " AND u.password_hash NOT LIKE 'deleted:%' GROUP BY u.id", uid)
    people = []
    for r in rows:
        person = {"id": r.id, "name": await dec(w, env, r.name),
                  "avatar_url": r.avatar_url or "", "shared": r.shared}
        if role == "learner":
            person.update(expertise=await dec(w, env, r.expertise),
                          verified=r.verification == "verified", completed=r.done,
                          rating=round(r.rating, 1) if r.rating else 0)
        people.append(person)
    return {"counts": {r.s: r.n for r in counts}, "reviews": score.n,
            "rating": round(score.a, 1) if score.a else 0, "people": people}

async def route(w, req, env, path, method):
    public = re.fullmatch(r"/api/mentors/([\w-]+)/reviews", path)
    if public and method == "GET":
        return await public_reviews(w, req, env, public[1])
    item = re.fullmatch(r"/api/mentorship/bookings/([\w-]+)/(review|feedback)", path)
    # POST review is already handled by mentorship.py
    wanted = item and (method in ("PUT", "DELETE") or (method == "POST" and item[2] == "feedback"))
    overview = re.fullmatch(r"/api/mentorship/summary/(mentor|learner)", path)
    if not wanted and not (method == "GET" and (overview or path == "/api/mentorship/feedback")):
        return None

    user = w.verify_token(req.headers.get("Authorization"), env.JWT_SECRET)
    if not user:
        raise Bad("Authentication required", 401)
    uid = user["id"]
    await require_live(env, uid)
    if overview:
        return w.ok(await summary(w, env, uid, overview[1]))
    if not item:
        return w.ok(await my_feedback(w, env, uid))

    bid, kind = item[1], item[2]
    table, author = (("mentorship_reviews", "learner_id") if kind == "review"
                     else ("mentorship_learner_feedback", "mentor_id"))
    booking = await one(env, "SELECT * FROM mentorship_bookings WHERE id=?"
                             " AND (mentor_id=? OR learner_id=?)", bid, uid, uid)
    if not booking:
        raise Bad("Booking not found", 404)
    if getattr(booking, author) != uid:
        raise Bad("You can only change your own feedback", 403)
    if booking.status != "completed":
        raise Bad("The session is not completed", 409)
    owns = (f"booking_id=? AND EXISTS (SELECT 1 FROM mentorship_bookings WHERE id=?"
            f" AND {author}=?) AND {LIVE}")

    if method == "DELETE":
        row = await one(env, f"DELETE FROM {table} WHERE {owns} RETURNING booking_id",
                        bid, bid, uid, uid)
    else:
        body, bad = await w.parse_json_object(req)
        if bad:
            return bad
        rating = integer(body, "rating", 1, 5)
        comment = await enc(w, env, text(body, "comment", 2000, kind == "feedback"))  # optional on reviews
        if method == "POST":
            row = await one(env,
                f"INSERT INTO {table} (booking_id,rating,comment) SELECT ?,?,?"
                f" WHERE {LIVE} AND {LIVE} ON CONFLICT DO NOTHING RETURNING booking_id",
                bid, rating, comment, uid, booking.learner_id)
            if not row:
                await require_live(env, uid)
                raise Bad("Feedback already exists", 409)
        else:
            row = await one(env, f"UPDATE {table} SET rating=?,comment=?,"
                                 f"updated_at=datetime('now') WHERE {owns} RETURNING booking_id",
                            rating, comment, bid, bid, uid, uid)
    if not row:
        await require_live(env, uid)
        raise Bad("No feedback to change", 404)
    return w.ok(msg="Saved")