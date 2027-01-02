import time

import pytest

from tests import test_api_mentorship as base
from tests.test_api_mentorship import action, call, env, notices, paid_booking, seen  # noqa: F401

worker = base.worker
PAYOUTS = "/api/mentors/me/payouts"
DAY = 86400


class ConnectStripe(base.FakeStripe):
    """FakeStripe plus the Connect calls that payouts use."""

    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.active, self.transfers, self.keys, self.disputes = True, [], [], []
        self.transfer_error = None
        self.charge = {"id": "ch_1", "status": "succeeded", "amount": 2500, "amount_refunded": 0,
                       "disputed": False, "transfer_group": None}

    async def post(self, env, path, fields, idempotency_key=""):
        if path == "/accounts":
            return {"id": "acct_1"}
        if path == "/account_links":
            return {"url": "https://stripe.test/setup/" + fields["account"]}
        if path.endswith("/login_links"):
            return {"url": "https://stripe.test/login"}
        if path == "/transfers":
            if self.transfer_error:
                raise RuntimeError(self.transfer_error)
            self.keys.append(idempotency_key)
            self.transfers.append({**fields, "id": f"tr_{len(self.transfers) + 1}"})
            self.charge["transfer_group"] = "group_pi_1"
            return self.transfers[-1]
        return await super().post(env, path, fields)

    async def get(self, env, path):
        if path.startswith("/accounts/"):
            return {"capabilities": {"transfers": "active" if self.active else "pending"}}
        if path.startswith("/charges?"):
            return {"data": [{"id": "ch_0", "status": "failed"}, self.charge]}
        if path.startswith("/disputes?"):
            return {"data": self.disputes}
        if path.startswith("/transfers?"):
            return {"data": self.transfers}
        return await super().get(env, path)


@pytest.fixture
def stripe(monkeypatch):
    return ConnectStripe(monkeypatch)


async def pay_due(env):
    import mentorship_payouts
    return (await mentorship_payouts.pay_due(worker, env))["sent"]


def age(env, days):
    """Move the session and its completion into the past."""
    then = int(time.time()) - int(days * DAY)
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=?,end_ts=?,completed_at=?",
                      (then - 3600, then, then))


async def completed(env, stripe, connect=True, days=4):
    bid = await paid_booking(env)
    if connect:
        await call(env, "POST", PAYOUTS, "mentor")
    await action(env, bid, "pay", "amy")
    stripe.pay()
    await action(env, bid, "verify", "amy")
    env.DB.db.execute("UPDATE mentorship_bookings SET start_ts=1,end_ts=3601")
    assert await action(env, bid, "complete", "mentor") == 200
    if days is not None:
        age(env, days)
    return bid


async def test_mentor_is_paid_once_after_the_hold(env, stripe):
    bid = await completed(env, stripe, days=None)
    assert await pay_due(env) == 0  # an old session marked completed just now still waits
    age(env, 2.9)
    assert await pay_due(env) == 0
    age(env, 3.1)
    before = notices(env, "mentor")
    assert await pay_due(env) == 1
    assert await pay_due(env) == 0
    [sent] = stripe.transfers
    assert (sent["amount"], sent["destination"], sent["source_transaction"]) == (2000, "acct_1", "ch_1")
    assert bid in stripe.keys[0]
    assert notices(env, "mentor") == before + 1
    mine = await seen(env, bid, "mentor")
    assert (mine["payout_cents"], mine["payout_status"]) == (2000, "sent")
    assert "payout_cents" not in await seen(env, bid)  # the learner does not see the split


async def test_share_is_fixed_when_booking(env, stripe):
    env.MENTOR_CUT_PERCENT = "30"
    bid = await completed(env, stripe)
    env.MENTOR_CUT_PERCENT = "50"
    await pay_due(env)
    assert stripe.transfers[0]["amount"] == 1750


async def test_booking_from_before_payouts_uses_the_current_cut(env, stripe):
    await completed(env, stripe)
    env.DB.db.execute("UPDATE mentorship_bookings SET payout_cents=0")
    await pay_due(env)
    assert stripe.transfers[0]["amount"] == 2000


async def test_waits_until_the_mentor_finishes_setup(env, stripe):
    await completed(env, stripe, connect=False)
    assert await pay_due(env) == 0
    await call(env, "POST", PAYOUTS, "mentor")
    stripe.active = False
    assert await pay_due(env) == 0
    stripe.active = True
    assert await pay_due(env) == 1


async def test_refunds_made_in_stripe_lower_or_stop_the_payout(env, stripe):
    bid = await completed(env, stripe)
    stripe.charge["amount_refunded"] = 2500
    assert await pay_due(env) == 0
    assert (await seen(env, bid))["payment_status"] == "refunded"
    env.DB.db.execute("UPDATE mentorship_bookings SET payment_status='paid'")
    stripe.charge["amount_refunded"] = 1250
    assert await pay_due(env) == 1
    assert stripe.transfers[0]["amount"] == 1000


async def test_disputed_payment_waits_for_the_outcome(env, stripe):
    await completed(env, stripe)
    stripe.charge["disputed"] = True
    stripe.disputes = [{"status": "needs_response"}]
    assert await pay_due(env) == 0
    stripe.disputes = [{"status": "won"}]
    assert await pay_due(env) == 1


async def test_lost_dispute_is_never_paid(env, stripe):
    bid = await completed(env, stripe)
    stripe.charge["disputed"] = True
    stripe.disputes = [{"status": "lost"}]
    assert await pay_due(env) == 0
    assert (await seen(env, bid, "mentor"))["payout_status"] == "held"


async def test_failed_transfer_is_retried(env, stripe):
    await completed(env, stripe)
    stripe.transfer_error = "Stripe is down"
    assert await pay_due(env) == 0
    stripe.transfer_error = None
    assert await pay_due(env) == 1


async def test_transfer_that_was_not_recorded_is_not_sent_again(env, stripe):
    await completed(env, stripe)
    await pay_due(env)
    env.DB.db.execute("UPDATE mentorship_bookings SET payout_status='',transfer_id=''")
    assert await pay_due(env) == 1  # records the transfer it finds
    assert len(stripe.transfers) == 1


async def test_free_and_cancelled_sessions_are_not_paid(env, stripe):
    await completed(env, stripe)
    env.DB.db.execute("UPDATE mentorship_bookings SET payment_status='none'")
    assert await pay_due(env) == 0
    env.DB.db.execute("UPDATE mentorship_bookings SET payment_status='paid',status='cancelled'")
    assert await pay_due(env) == 0


async def test_mentor_who_deletes_their_account_is_still_paid(env, stripe):
    await completed(env, stripe)
    env.DB.db.execute("UPDATE users SET password_hash='deleted:x' WHERE id='mentor'")
    assert await pay_due(env) == 1


async def test_setup_page(env, stripe):
    assert (await call(env, "GET", PAYOUTS))[0] == 401
    assert (await call(env, "POST", PAYOUTS, "amy"))[0] == 404  # not a mentor
    await base.make_mentor(env)
    _, res = await call(env, "GET", PAYOUTS, "mentor")
    assert res["data"] == {"cut_percent": 20, "hold_days": 3, "started": False, "ready": False}
    stripe.active = False
    _, res = await call(env, "POST", PAYOUTS, "mentor")
    assert res["data"]["url"] == "https://stripe.test/setup/acct_1"
    stripe.active = True
    _, res = await call(env, "GET", PAYOUTS, "mentor")
    assert res["data"]["ready"] is True
    _, res = await call(env, "POST", PAYOUTS, "mentor")
    assert res["data"]["url"] == "https://stripe.test/login"


@pytest.mark.parametrize("value", ["abc", "101", "-5"])
async def test_invalid_cut_is_refused(env, stripe, value):
    await base.make_mentor(env)
    env.MENTOR_CUT_PERCENT = value
    assert (await call(env, "GET", PAYOUTS, "mentor"))[0] == 502


async def test_payouts_run_even_if_reminders_fail(env, stripe, monkeypatch):
    await completed(env, stripe)

    async def broken(_env):
        raise RuntimeError("no")

    monkeypatch.setattr(worker, "run_scheduled_reminders", broken)
    await worker.on_scheduled(None, env, None)
    assert len(stripe.transfers) == 1
