"""Pays mentors their share of paid sessions through Stripe Connect.

The learner's payment lands in the Alpha One Labs Stripe account. A few days after the mentor
marks a session completed, the daily job transfers the mentor's share to their Stripe account.
"""
import datetime as dt
import time
from urllib.parse import quote, urlparse

from mentorship import Bad, approved, many, notify, one, require_live, run

# Time between a session being marked completed and the payout, so a learner can report a
# problem first. A payment refunded in Stripe by then is not paid out.
HOLD_DAYS = 3


def cut_percent(env):
    """The share of each paid session Alpha One Labs keeps (wrangler.toml)."""
    value = str(getattr(env, "MENTOR_CUT_PERCENT", "") or "20")
    if not value.isdecimal() or int(value) > 100:
        raise RuntimeError("MENTOR_CUT_PERCENT must be a whole number from 0 to 100")
    return int(value)


def mentor_share(env, price_cents):
    return price_cents * (100 - cut_percent(env)) // 100


def booked_share(env, b):
    """The share fixed when the session was booked. Bookings from before payouts have none."""
    return b.payout_cents or mentor_share(env, b.price_cents)


async def account(env, uid):
    row = await one(env, "SELECT stripe_account_id FROM mentor_payout_accounts WHERE user_id=?", uid)
    return row.stripe_account_id if row else ""


async def ready(w, env, acct):
    """Whether Stripe lets us send money to this account yet."""
    data = await w._stripe_get_request(env, "/accounts/" + quote(acct, safe=""))
    return (data.get("capabilities") or {}).get("transfers") == "active"


async def open_stripe(w, req, env, uid):
    """Link to Stripe's setup form, or to the mentor's own Stripe page once setup is done."""
    acct = await account(env, uid)
    if not acct:
        new = await w._stripe_form_request(env, "/accounts", {
            "type": "express",
            "capabilities[transfers][requested]": "true",
            "business_profile[product_description]": "Mentorship sessions on Alpha One Labs",
        })
        await run(env, "INSERT INTO mentor_payout_accounts (user_id,stripe_account_id) VALUES (?,?)"
                       " ON CONFLICT(user_id) DO NOTHING", uid, new["id"])
        acct = await account(env, uid)  # a second click may have stored its account first
    elif await ready(w, env, acct):
        return (await w._stripe_form_request(
            env, f"/accounts/{quote(acct, safe='')}/login_links", {}))["url"]
    url = urlparse(req.url)
    page = f"{url.scheme}://{url.netloc}/mentorship?view=mentor#payouts"
    return (await w._stripe_form_request(env, "/account_links", {
        "account": acct, "type": "account_onboarding",
        "return_url": page, "refresh_url": page}))["url"]


async def send(w, env, b):
    """Transfer one mentor's share. Returns whether money was sent."""
    charges = (await w._stripe_get_request(
        env, "/charges?payment_intent=" + quote(b.payment_intent, safe="")))["data"]
    charge = next((c for c in charges if c["status"] == "succeeded"), None)
    if not charge:
        raise RuntimeError("Paid mentorship booking has no successful charge")

    if charge["amount_refunded"] >= charge["amount"]:  # refunded by hand in Stripe
        await run(env, "UPDATE mentorship_bookings SET payment_status='refunded'"
                       " WHERE id=? AND payout_status=''", b.id)
        return False
    if charge["disputed"]:
        disputes = (await w._stripe_get_request(
            env, "/disputes?charge=" + quote(charge["id"], safe="")))["data"]
        states = {d["status"] for d in disputes}
        if "lost" in states:
            await run(env, "UPDATE mentorship_bookings SET payout_status='held'"
                           " WHERE id=? AND payout_status=''", b.id)
        if not states or states - {"won", "warning_closed"}:
            return False  # still open, so look again tomorrow

    # Stripe gives a charge a transfer group with its first transfer. Finding that transfer
    # means an earlier run sent the money but stopped before recording it.
    transfer = None
    if charge.get("transfer_group"):
        found = await w._stripe_get_request(
            env, "/transfers?transfer_group=" + quote(charge["transfer_group"], safe=""))
        transfer = next(iter(found["data"]), None)
    if not transfer:
        # After a partial refund the mentor gets their share of what is left.
        amount = booked_share(env, b) * (charge["amount"] - charge["amount_refunded"]) // charge["amount"]
        if amount < 1:
            return False
        transfer = await w._stripe_form_request(env, "/transfers", {
            "amount": amount, "currency": "usd", "destination": b.stripe_account_id,
            "source_transaction": charge["id"], "metadata[booking_id]": b.id,
        # Stops two runs on one day from paying twice. Stripe also replays errors for a
        # repeated key, so the date lets tomorrow's run really try again.
        }, f"mentor-payout-{b.id}-{dt.date.today().isoformat()}")

    if not await one(env, "UPDATE mentorship_bookings SET payout_status='sent',payout_cents=?,"
                          "transfer_id=? WHERE id=? AND payout_status='' RETURNING id",
                     transfer["amount"], transfer["id"], b.id):
        return False
    await notify(w, env, b.mentor_id, "Payout sent",
                 f"${transfer['amount'] / 100:.2f} for a mentorship session is on its way"
                 " to your Stripe account.", b.id)
    return True


async def pay_due(w, env):
    """Daily job: pay every mentor whose sessions are past the hold. Safe to repeat."""
    # Random order, so bookings that keep failing cannot block the rest for good.
    rows = await many(
        env, "SELECT b.*,a.stripe_account_id FROM mentorship_bookings b"
             " JOIN mentor_payout_accounts a ON a.user_id=b.mentor_id"
             " WHERE b.status='completed' AND b.payment_status='paid' AND b.payout_status=''"
             " AND MAX(b.end_ts,b.completed_at)<=? ORDER BY RANDOM() LIMIT 50",
        int(time.time()) - HOLD_DAYS * 86400)
    can_receive, sent = {}, 0
    for b in rows:
        try:
            acct = b.stripe_account_id
            if acct not in can_receive:
                can_receive[acct] = await ready(w, env, acct)
            if can_receive[acct]:
                sent += await send(w, env, b)
        except Exception as exc:
            await w.capture_exception(exc, None, env, "mentorship.payout")
    return {"due": len(rows), "sent": sent}


async def route(w, req, env, path, method):
    if path != "/api/mentors/me/payouts":
        return None
    user = w.verify_token(req.headers.get("Authorization"), env.JWT_SECRET)
    if not user:
        raise Bad("Authentication required", 401)
    uid = user["id"]
    await require_live(env, uid)
    await approved(env, uid)
    try:
        if method == "POST":
            return w.ok({"url": await open_stripe(w, req, env, uid)})
        if method == "GET":
            acct = await account(env, uid)
            return w.ok({"cut_percent": cut_percent(env), "hold_days": HOLD_DAYS,
                         "started": bool(acct), "ready": bool(acct) and await ready(w, env, acct)})
    except Exception as exc:
        await w.capture_exception(exc, req, env, "mentorship.payouts")
        raise Bad("Could not reach Stripe. Please try again later.", 502)
    raise Bad("Not found", 404)
