"""Goal and milestone schema: the single source for _DDL, the migration and schema.sql."""
PROGRESS_DDL = [
    """CREATE TABLE IF NOT EXISTS mentorship_goals (
      id TEXT PRIMARY KEY,
      mentor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      learner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed','paused')),
      position INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_mentorship_goal_mentor ON mentorship_goals(mentor_id)",
    "CREATE INDEX IF NOT EXISTS idx_mentorship_goal_learner ON mentorship_goals(learner_id)",
    """CREATE TABLE IF NOT EXISTS mentorship_milestones (
      id TEXT PRIMARY KEY,
      goal_id TEXT NOT NULL REFERENCES mentorship_goals(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed')),
      confirm_requested INTEGER NOT NULL DEFAULT 0,
      note TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_mentorship_milestone_goal ON mentorship_milestones(goal_id)",
    """CREATE TRIGGER IF NOT EXISTS trg_mentorship_progress_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_goals WHERE mentor_id=NEW.id OR learner_id=NEW.id;
    END""",
]

FEEDBACK_DDL = [
    """CREATE TABLE IF NOT EXISTS mentorship_learner_feedback (
      booking_id TEXT PRIMARY KEY REFERENCES mentorship_bookings(id) ON DELETE CASCADE,
      rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
      comment TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT (datetime('now')),
      updated_at TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TRIGGER IF NOT EXISTS trg_mentorship_feedback_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_learner_feedback WHERE booking_id IN
        (SELECT id FROM mentorship_bookings WHERE learner_id=NEW.id);
      UPDATE mentorship_learner_feedback SET comment='' WHERE booking_id IN
        (SELECT id FROM mentorship_bookings WHERE mentor_id=NEW.id);
    END""",
]
SLOT_DDL = [
    """CREATE TABLE IF NOT EXISTS mentorship_date_slots (
      user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      role TEXT NOT NULL CHECK (role IN ('mentor','learner')),
      day TEXT NOT NULL,
      start_min INTEGER NOT NULL CHECK (start_min BETWEEN 0 AND 1439),
      minutes INTEGER NOT NULL CHECK (minutes BETWEEN 5 AND 480),
      tz TEXT NOT NULL,
      PRIMARY KEY (user_id, role, day, start_min)
    )""",
    """CREATE TRIGGER IF NOT EXISTS trg_mentorship_slots_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_date_slots WHERE user_id=NEW.id;
    END""",
]