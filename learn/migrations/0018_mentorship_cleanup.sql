CREATE TRIGGER IF NOT EXISTS trg_mentorship_account_deleted
AFTER UPDATE OF password_hash ON users
WHEN NEW.password_hash LIKE 'deleted:%'
BEGIN
  UPDATE mentorship_bookings SET status='cancelled'
    WHERE (mentor_id=NEW.id OR learner_id=NEW.id) AND status IN ('pending','confirmed');
  UPDATE mentorship_reviews SET comment='' WHERE booking_id IN
    (SELECT id FROM mentorship_bookings WHERE learner_id=NEW.id);
  UPDATE mentorship_bookings SET topic='', objectives='' WHERE learner_id=NEW.id;
  UPDATE mentorship_sessions SET meeting_link='', private_notes='' WHERE booking_id IN
    (SELECT id FROM mentorship_bookings WHERE mentor_id=NEW.id);
  DELETE FROM mentor_profiles WHERE user_id=NEW.id;
END;