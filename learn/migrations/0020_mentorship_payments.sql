-- 'none' means no payment is due: free sessions, and bookings made before payment existed.
ALTER TABLE mentorship_bookings ADD COLUMN payment_status TEXT NOT NULL DEFAULT 'none'
  CHECK (payment_status IN ('none','unpaid','paid','refunded'));
ALTER TABLE mentorship_bookings ADD COLUMN stripe_session_id TEXT NOT NULL DEFAULT '';
ALTER TABLE mentorship_bookings ADD COLUMN payment_intent TEXT NOT NULL DEFAULT '';
