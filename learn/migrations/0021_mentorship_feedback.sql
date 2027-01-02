ALTER TABLE mentorship_reviews ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS mentorship_learner_feedback (
      booking_id TEXT PRIMARY KEY REFERENCES mentorship_bookings(id) ON DELETE CASCADE,
      rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
      comment TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT (datetime('now')),
      updated_at TEXT NOT NULL DEFAULT ''
    );

CREATE TRIGGER IF NOT EXISTS trg_mentorship_feedback_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_learner_feedback WHERE booking_id IN
        (SELECT id FROM mentorship_bookings WHERE learner_id=NEW.id);
      UPDATE mentorship_learner_feedback SET comment='' WHERE booking_id IN
        (SELECT id FROM mentorship_bookings WHERE mentor_id=NEW.id);
    END;
