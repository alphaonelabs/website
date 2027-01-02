CREATE TABLE IF NOT EXISTS mentor_profiles (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  bio TEXT NOT NULL, expertise TEXT NOT NULL, skills TEXT NOT NULL,
  years INTEGER NOT NULL CHECK (years BETWEEN 0 AND 60),
  links TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
  timezone TEXT NOT NULL DEFAULT 'UTC',
  slot_minutes INTEGER NOT NULL DEFAULT 60 CHECK (slot_minutes IN (30,60)),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mentor_status ON mentor_profiles(status);

CREATE TABLE IF NOT EXISTS mentor_availability (
  mentor_id TEXT NOT NULL REFERENCES mentor_profiles(user_id) ON DELETE CASCADE,
  weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  start_min INTEGER NOT NULL, end_min INTEGER NOT NULL,
  CHECK (start_min >= 0 AND end_min <= 1440 AND start_min < end_min),
  PRIMARY KEY (mentor_id, weekday, start_min)
);

CREATE TABLE IF NOT EXISTS mentor_blocked_dates (
  mentor_id TEXT NOT NULL REFERENCES mentor_profiles(user_id) ON DELETE CASCADE,
  day TEXT NOT NULL,
  PRIMARY KEY (mentor_id, day)
);

CREATE TABLE IF NOT EXISTS mentorship_bookings (
  id TEXT PRIMARY KEY,
  mentor_id TEXT NOT NULL REFERENCES users(id),
  learner_id TEXT NOT NULL REFERENCES users(id),
  start_ts INTEGER NOT NULL, end_ts INTEGER NOT NULL,
  topic TEXT NOT NULL, objectives TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','confirmed','rejected','cancelled','completed')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  CHECK (end_ts > start_ts AND mentor_id <> learner_id)
);
CREATE INDEX IF NOT EXISTS idx_booking_mentor ON mentorship_bookings(mentor_id, start_ts);
CREATE INDEX IF NOT EXISTS idx_booking_learner ON mentorship_bookings(learner_id, start_ts);

CREATE TABLE IF NOT EXISTS mentorship_sessions (
  booking_id TEXT PRIMARY KEY REFERENCES mentorship_bookings(id) ON DELETE CASCADE,
  meeting_link TEXT NOT NULL DEFAULT '',
  private_notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mentorship_reviews (
  booking_id TEXT PRIMARY KEY REFERENCES mentorship_bookings(id) ON DELETE CASCADE,
  rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  comment TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);