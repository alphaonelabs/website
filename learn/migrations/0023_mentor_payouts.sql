-- The mentor's share of a paid session, fixed when it is booked.
ALTER TABLE mentorship_bookings ADD COLUMN payout_cents INTEGER NOT NULL DEFAULT 0;
-- '' means not paid out yet; 'held' means the learner won a payment dispute.
ALTER TABLE mentorship_bookings ADD COLUMN payout_status TEXT NOT NULL DEFAULT ''
  CHECK (payout_status IN ('','sent','held'));
ALTER TABLE mentorship_bookings ADD COLUMN transfer_id TEXT NOT NULL DEFAULT '';
ALTER TABLE mentorship_bookings ADD COLUMN completed_at INTEGER NOT NULL DEFAULT 0;

-- Kept when a mentor deletes their account, so money they already earned still reaches them.
CREATE TABLE IF NOT EXISTS mentor_payout_accounts (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  stripe_account_id TEXT NOT NULL
);
