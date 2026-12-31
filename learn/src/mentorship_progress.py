import datetime as dt
import re

from mentorship import LIVE, Bad, one, many, run, enc, dec, text, require_live,cross_site

GOAL = ("not_started", "in_progress", "completed", "paused")
STEP = ("not_started", "in_progress", "completed")


async def clean(w, env, body, statuses, creating):
    """Validated column values for the fields present in the body."""
    out = {}
    for key, limit in (("title", 200), ("description", 2000), ("note", 2000)):
        if key in body or (creating and key == "title"):
            value = text(body, key, limit, key == "title")
            out[key] = await enc(w, env, value)
    if "target_date" in body:
        value = text(body, "target_date", 10, False)
        try:
            out["target_date"] = dt.date.fromisoformat(value).isoformat() if value else ""
        except ValueError:
            raise Bad("target_date must be YYYY-MM-DD")
    if "status" in body:
        if body["status"] not in statuses:
            raise Bad("Invalid status")
        out["status"] = body["status"]
    return out


async def update(env, table, row_id, values):
    if not values:
        raise Bad("Nothing to update")
    sets = ",".join(f"{k}=?" for k in values)  # keys come from our own allow-list
    if not await one(
        env,
        f"UPDATE {table} SET {sets} WHERE id=? RETURNING id",
        *values.values(),
        row_id
    ):
        raise Bad("That item no longer exists", 404)


async def reorder(env, table, column, owner, ids):
    rows = await many(env, f"SELECT id FROM {table} WHERE {column[0]}=? AND {column[1]}=?",
                      *owner)
    if not isinstance(ids, list) or len(ids) != len(rows) or \
            any(not isinstance(i, str) for i in ids) or set(ids) != {r.id for r in rows}:
        raise Bad("ids must list every item once")
    if ids:
        await env.DB.batch([env.DB.prepare(f"UPDATE {table} SET position=? WHERE id=?")
                            .bind(n, i) for n, i in enumerate(ids)])


async def listing(w, env, uid):
    goals = await many(env,
        "SELECT g.*, a.name AS mentor_name, b.name AS learner_name FROM mentorship_goals g"
        " JOIN users a ON a.id=g.mentor_id JOIN users b ON b.id=g.learner_id"
        " WHERE g.mentor_id=? OR g.learner_id=? ORDER BY g.position, g.rowid", uid, uid)
    steps = await many(env,
        "SELECT m.* FROM mentorship_milestones m JOIN mentorship_goals g ON g.id=m.goal_id"
        " WHERE g.mentor_id=? OR g.learner_id=? ORDER BY m.position, m.rowid", uid, uid)
    by_goal = {}
    for m in steps:
        by_goal.setdefault(m.goal_id, []).append({
            "id": m.id, "title": await dec(w, env, m.title),
            "description": await dec(w, env, m.description),
            "note": await dec(w, env, m.note), "target_date": m.target_date,
            "status": m.status, "confirm_requested": bool(m.confirm_requested)})
    out = []
    for g in goals:
        items = by_goal.get(g.id, [])
        done = sum(m["status"] == "completed" for m in items)
        out.append({
            "id": g.id, "role": "mentor" if g.mentor_id == uid else "learner",
            "mentor_id": g.mentor_id, "learner_id": g.learner_id,
            "mentor_name": await dec(w, env, g.mentor_name),
            "learner_name": await dec(w, env, g.learner_name),
            "title": await dec(w, env, g.title),
            "description": await dec(w, env, g.description),
            "target_date": g.target_date, "status": g.status, "milestones": items,
            "completed": done, "total": len(items),
            "percent": round(done * 100 / len(items)) if items else 0})
    return out


async def route(w, req, env, path, method):
    admin = re.fullmatch(r"/api/admin/mentors/([\w-]+)/verification", path)
    match = re.fullmatch(
        r"/api/mentorship/(goals|milestones)(?:/([\w-]+))?(?:/(order|milestones))?", path)
    if not admin and not match:
        return None
    if admin and not w._is_basic_auth_valid(req, env):
        return w._unauthorized_basic()
    if admin and method != "GET" and cross_site(req):
        raise Bad("Cross-site request blocked", 403)
    body = {}
    if method in ("POST", "PUT", "PATCH"):
        body, bad = await w.parse_json_object(req)
        if bad:
            return bad

    if admin:
        if method != "POST" or body.get("status") not in ("pending", "verified", "rejected"):
            raise Bad("status must be pending, verified or rejected")
        if not await one(env, "UPDATE mentor_profiles SET verification=? WHERE user_id=?"
                              " AND status='approved' RETURNING user_id",
                         body["status"], admin[1]):
            raise Bad("Mentor not found", 404)
        return w.ok(msg="Verification updated")

    user = w.verify_token(req.headers.get("Authorization"), env.JWT_SECRET)
    if not user:
        raise Bad("Authentication required", 401)
    uid = user["id"]
    await require_live(env, uid)
    kind, item, sub = match.groups()

    if kind == "goals" and not item:
        if method == "GET":
            return w.ok(await listing(w, env, uid))
        if method == "POST":
            learner = text(body, "learner_id", 64)
            v = await clean(w, env, body, GOAL, True)
            row = await one(env,
                "INSERT INTO mentorship_goals (id,mentor_id,learner_id,title,description,"
                "target_date,status,position) SELECT ?,?,?,?,?,?,?,"
                "(SELECT COUNT(*) FROM mentorship_goals WHERE mentor_id=? AND learner_id=?)"
                " WHERE EXISTS (SELECT 1 FROM mentorship_bookings WHERE mentor_id=?"
                " AND learner_id=? AND status IN ('confirmed','completed'))"
                f" AND {LIVE} AND {LIVE} RETURNING id",
                w.new_id(), uid, learner, v["title"], v.get("description", ""),
                v.get("target_date", ""), v.get("status", "not_started"),
                uid, learner, uid, learner, uid, learner)
            if not row:
                raise Bad("You can only set goals for your own learners", 403)
            return w.ok({"id": row.id})
    if kind == "goals" and item == "order" and method == "PUT":
        learner = text(body, "learner_id", 64)
        await reorder(env, "mentorship_goals", ("mentor_id", "learner_id"),
                      (uid, learner), body.get("ids"))
        return w.ok(msg="Saved")
    if not item:
        raise Bad("Not found", 404)

    if kind == "goals":
        goal = await one(env, "SELECT * FROM mentorship_goals WHERE id=?"
                              " AND (mentor_id=? OR learner_id=?)", item, uid, uid)
    else:
        goal = await one(env,
            "SELECT g.* FROM mentorship_goals g JOIN mentorship_milestones m"
            " ON m.goal_id=g.id WHERE m.id=? AND (g.mentor_id=? OR g.learner_id=?)",
            item, uid, uid)
    if not goal:
        raise Bad("Not found", 404)
    mentor = goal.mentor_id == uid

    if kind == "milestones" and method == "PATCH" and not mentor:
        if set(body) - {"status", "note", "confirm_requested"}:
            raise Bad("Learners can only update progress", 403)
    elif not mentor:
        raise Bad("Only the mentor can do this", 403)

    if sub == "milestones" and method == "POST":
        v = await clean(w, env, body, STEP, True)
        row = await one(env,
            "INSERT INTO mentorship_milestones (id,goal_id,title,description,target_date,"
            "status,note,position) SELECT ?,id,?,?,?,?,?,"
            "(SELECT COUNT(*) FROM mentorship_milestones WHERE goal_id=?)"
            " FROM mentorship_goals WHERE id=? AND mentor_id=? RETURNING id",
            w.new_id(), v["title"], v.get("description", ""), v.get("target_date", ""),
            v.get("status", "not_started"), v.get("note", ""), item, item, uid)
        if not row:
            raise Bad("Goal not found", 404)
        return w.ok({"id": row.id})
    if sub == "order" and method == "PUT":
        await reorder(env, "mentorship_milestones", ("goal_id", "goal_id"),
                      (item, item), body.get("ids"))
        return w.ok(msg="Saved")
    table = f"mentorship_{kind}"
    if not sub and method == "DELETE":
        await run(env, f"DELETE FROM {table} WHERE id=?", item)
        return w.ok(msg="Deleted")
    if not sub and method == "PATCH":
        v = await clean(w, env, body, GOAL if kind == "goals" else STEP, False)
        if kind == "goals":
            v.pop("note", None)
        else:
            if "confirm_requested" in body:
                v["confirm_requested"] = int(body["confirm_requested"] is True)
            if mentor and "status" in v:
                v["confirm_requested"] = 0
        await update(env, table, item, v)
        return w.ok(msg="Saved")
    raise Bad("Not found", 404)