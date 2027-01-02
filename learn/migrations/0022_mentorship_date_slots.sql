
CREATE TABLE IF NOT EXISTS mentorship_date_slots (
      user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      role TEXT NOT NULL CHECK (role IN ('mentor','learner')),
      day TEXT NOT NULL,
      start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1439),
      minutes INTEGER NOT NULL CHECK (minutes BETWEEN 5 AND 480),
      tz TEXT NOT NULL,
      PRIMARY KEY (user_id, role, day, start_min)
    );

CREATE TRIGGER IF NOT EXISTS trg_mentorship_slots_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_date_slots WHERE user_id=NEW.id;
    END;
