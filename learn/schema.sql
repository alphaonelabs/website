-- Education Platform Database Schema (Activities Model)
-- Run with: wrangler d1 execute education_db --file=schema.sql

-- USERS
-- ALL PII (username, email, name, role) is stored encrypted.
-- username_hash and email_hash are HMAC-SHA256 blind indexes used for O(1)
-- lookups so no plaintext ever needs to be stored in an indexed column.
CREATE TABLE IF NOT EXISTS users (
    id                TEXT PRIMARY KEY,
    username_hash     TEXT NOT NULL UNIQUE,   -- HMAC(username) for lookups
    email_hash        TEXT NOT NULL UNIQUE,   -- HMAC(email)    for lookups
    name              TEXT NOT NULL,          -- encrypt(display_name)
    username          TEXT NOT NULL,          -- encrypt(login_username)
    email             TEXT NOT NULL,          -- encrypt(email)
    password_hash     TEXT NOT NULL,          -- PBKDF2-SHA256, per-user salt
    role              TEXT NOT NULL,          -- encrypt('host' | 'member')
    email_verified    INTEGER NOT NULL DEFAULT 0,
    google_sub_hash   TEXT UNIQUE,             -- HMAC of Google OIDC subject
    google_sub        TEXT,                    -- encrypt(Google OIDC subject)
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ACTIVITIES (courses, meetups, workshops, seminars, etc.)
-- description is encrypted at rest.
CREATE TABLE IF NOT EXISTS activities (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    description   TEXT,                   -- encrypted
    type          TEXT NOT NULL DEFAULT 'course',      -- course | meetup | workshop | seminar | other
    format        TEXT NOT NULL DEFAULT 'self_paced',  -- live | self_paced | hybrid
    schedule_type TEXT NOT NULL DEFAULT 'ongoing',     -- one_time | multi_session | recurring | ongoing
    host_id       TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (host_id) REFERENCES users(id)
);

-- SESSIONS (optional scheduled instances of an activity)
-- description and location are encrypted at rest.
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    activity_id TEXT NOT NULL,
    title       TEXT,
    description TEXT,                     -- encrypted
    start_time  TEXT,
    end_time    TEXT,
    location    TEXT,                     -- encrypted
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (activity_id) REFERENCES activities(id)
);

-- ENROLLMENTS (people joining activities)
CREATE TABLE IF NOT EXISTS enrollments (
    id          TEXT PRIMARY KEY,
    activity_id TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'participant', -- participant | instructor | organizer
    status      TEXT NOT NULL DEFAULT 'active',     -- active | cancelled | completed
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (activity_id, user_id),
    FOREIGN KEY (activity_id) REFERENCES activities(id),
    FOREIGN KEY (user_id)     REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS certificates (
    id            TEXT PRIMARY KEY,
    enrollment_id TEXT NOT NULL UNIQUE,
    issued_at     TEXT NOT NULL DEFAULT (datetime('now')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (enrollment_id) REFERENCES enrollments(id) ON DELETE CASCADE
);

-- SESSION ATTENDANCE (optional per-session tracking)
CREATE TABLE IF NOT EXISTS session_attendance (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'registered', -- registered | attended | missed
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (session_id, user_id),
    FOREIGN KEY (session_id) REFERENCES sessions(id),
    FOREIGN KEY (user_id)    REFERENCES users(id)
);

-- TAGS (flexible categorisation)
CREATE TABLE IF NOT EXISTS tags (
    id   TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL
);

-- ACTIVITY TAGS (many-to-many)
CREATE TABLE IF NOT EXISTS activity_tags (
    activity_id TEXT NOT NULL,
    tag_id      TEXT NOT NULL,
    PRIMARY KEY (activity_id, tag_id),
    FOREIGN KEY (activity_id) REFERENCES activities(id),
    FOREIGN KEY (tag_id)      REFERENCES tags(id)
);

-- Indexes for performance
CREATE INDEX IF NOT EXISTS idx_activities_host      ON activities(host_id);
CREATE INDEX IF NOT EXISTS idx_enrollments_activity ON enrollments(activity_id);
CREATE INDEX IF NOT EXISTS idx_enrollments_user     ON enrollments(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_activity    ON sessions(activity_id);
CREATE INDEX IF NOT EXISTS idx_sa_session           ON session_attendance(session_id);
CREATE INDEX IF NOT EXISTS idx_sa_user              ON session_attendance(user_id);
CREATE INDEX IF NOT EXISTS idx_at_activity          ON activity_tags(activity_id);

-- NOTIFICATIONS
CREATE TABLE IF NOT EXISTS notifications (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    type       TEXT NOT NULL,
    title      TEXT NOT NULL,
    message    TEXT NOT NULL,
    is_read    INTEGER NOT NULL DEFAULT 0,
    related_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notif_user   ON notifications(user_id);
CREATE INDEX IF NOT EXISTS idx_notif_unread  ON notifications(user_id, is_read);
CREATE INDEX IF NOT EXISTS idx_notif_created ON notifications(user_id, created_at DESC);

-- NOTIFICATION PREFERENCES
CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id           TEXT PRIMARY KEY,
    enrollment_notify INTEGER NOT NULL DEFAULT 1,
    session_notify    INTEGER NOT NULL DEFAULT 1,
    system_notify     INTEGER NOT NULL DEFAULT 1,
    updated_at        TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- EMAIL VERIFICATION TOKENS
-- token_hash is SHA-256(plaintext_token) — never store plaintext tokens.
-- expires_at is UTC datetime string 'YYYY-MM-DD HH:MM:SS'.
CREATE TABLE IF NOT EXISTS email_verification_tokens (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_evtoken_user ON email_verification_tokens(user_id);

-- PASSWORD RESET TOKENS
-- token_hash is SHA-256(plaintext_token) — never store plaintext tokens.
-- expires_at is UTC datetime string 'YYYY-MM-DD HH:MM:SS'.
CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_prtoken_user ON password_reset_tokens(user_id);

-- Messaging: privacy-first direct message requests
CREATE TABLE IF NOT EXISTS message_requests (
    id TEXT PRIMARY KEY,
    from_user_id TEXT NOT NULL,
    to_user_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',   
    source TEXT NOT NULL DEFAULT 'email',     
    activity_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (from_user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (to_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_message_requests_to_user ON message_requests(to_user_id, status);
CREATE INDEX IF NOT EXISTS idx_message_requests_from_user ON message_requests(from_user_id);
CREATE INDEX IF NOT EXISTS idx_message_requests_activity ON message_requests(activity_id);

-- QUIZZES & QUIZ QUESTIONS
CREATE TABLE IF NOT EXISTS quizzes (
    id                 TEXT PRIMARY KEY,
    activity_id        TEXT NOT NULL,
    title              TEXT NOT NULL,
    description        TEXT,
    time_limit_minutes INTEGER DEFAULT 0,
    passing_score      INTEGER DEFAULT 70,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT,
    FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_quizzes_activity ON quizzes(activity_id);

CREATE TABLE IF NOT EXISTS quiz_questions (
    id                       TEXT PRIMARY KEY,
    quiz_id                  TEXT NOT NULL,
    prompt                   TEXT NOT NULL,
    question_type            TEXT NOT NULL DEFAULT 'multiple_choice',
    options_json             TEXT,
    correct_answer_encrypted TEXT,
    display_order            INTEGER NOT NULL DEFAULT 0,
    created_at               TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (quiz_id) REFERENCES quizzes(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_quiz_questions_quiz ON quiz_questions(quiz_id);

-- QUIZ ATTEMPTS (one append-only record per learner start)
CREATE TABLE IF NOT EXISTS quiz_attempts (
    id          TEXT PRIMARY KEY,
    quiz_id     TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'in_progress',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (quiz_id) REFERENCES quizzes(id) ON DELETE CASCADE,
    FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_quiz_attempts_user ON quiz_attempts(user_id);
CREATE INDEX IF NOT EXISTS idx_quiz_attempts_quiz ON quiz_attempts(quiz_id);

-- QUIZ ANSWERS (learner answers for in-progress attempts)
CREATE TABLE IF NOT EXISTS quiz_answers (
    id          TEXT PRIMARY KEY,
    attempt_id  TEXT NOT NULL,
    question_id TEXT NOT NULL,
    answer_json TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (attempt_id, question_id),
    FOREIGN KEY (attempt_id) REFERENCES quiz_attempts(id) ON DELETE CASCADE,
    FOREIGN KEY (question_id) REFERENCES quiz_questions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_quiz_answers_attempt ON quiz_answers(attempt_id);
CREATE INDEX IF NOT EXISTS idx_quiz_answers_question ON quiz_answers(question_id);

-- CLASSROOM TRANSCRIPTS & BREAKOUTS
CREATE TABLE IF NOT EXISTS classroom_transcripts (
    id             TEXT PRIMARY KEY,
    room_id        TEXT NOT NULL,
    session_id     TEXT,
    participant_id TEXT NOT NULL,
    display_name   TEXT NOT NULL,
    text           TEXT NOT NULL,
    timestamp      TEXT NOT NULL DEFAULT (datetime('now')),
    source         TEXT NOT NULL DEFAULT 'live'
);

CREATE INDEX IF NOT EXISTS idx_transcripts_room ON classroom_transcripts (room_id);
CREATE INDEX IF NOT EXISTS idx_transcripts_time ON classroom_transcripts (timestamp);

CREATE TABLE IF NOT EXISTS classroom_breakouts (
    id               TEXT PRIMARY KEY,
    parent_room_id   TEXT NOT NULL,
    breakout_room_id TEXT NOT NULL,
    title            TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_breakouts_parent ON classroom_breakouts (parent_room_id);

-- CALENDAR FEED TOKENS (one read-only iCal feed token per user)
CREATE TABLE IF NOT EXISTS calendar_feed_tokens (
    user_id    TEXT PRIMARY KEY,
    token_enc  TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- Mentorship (keep identical to _MENTORSHIP_DDL in src/worker.py)
CREATE TABLE IF NOT EXISTS mentor_profiles (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  bio TEXT NOT NULL, expertise TEXT NOT NULL, skills TEXT NOT NULL,
  years INTEGER NOT NULL CHECK (years BETWEEN 0 AND 60),
  links TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
  timezone TEXT NOT NULL DEFAULT 'UTC',
  slot_minutes INTEGER NOT NULL DEFAULT 60 CHECK (slot_minutes IN (30,60)),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  languages TEXT NOT NULL DEFAULT '',
  price_cents INTEGER NOT NULL DEFAULT 0 CHECK (price_cents BETWEEN 0 AND 100000),
  verification TEXT NOT NULL DEFAULT 'pending'
    CHECK (verification IN ('pending','verified','rejected'))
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
  price_cents INTEGER NOT NULL DEFAULT 0,
  payment_status TEXT NOT NULL DEFAULT 'none'
    CHECK (payment_status IN ('none','unpaid','paid','refunded')),
  stripe_session_id TEXT NOT NULL DEFAULT '',
  payment_intent TEXT NOT NULL DEFAULT '',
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
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT ''
);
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
CREATE TABLE IF NOT EXISTS mentorship_goals (
      id TEXT PRIMARY KEY,
      mentor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      learner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed','paused')),
      position INTEGER NOT NULL DEFAULT 0
    );

CREATE INDEX IF NOT EXISTS idx_mentorship_goal_mentor ON mentorship_goals(mentor_id);

CREATE INDEX IF NOT EXISTS idx_mentorship_goal_learner ON mentorship_goals(learner_id);

CREATE TABLE IF NOT EXISTS mentorship_milestones (
      id TEXT PRIMARY KEY,
      goal_id TEXT NOT NULL REFERENCES mentorship_goals(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed')),
      confirm_requested INTEGER NOT NULL DEFAULT 0,
      note TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0
    );

CREATE INDEX IF NOT EXISTS idx_mentorship_milestone_goal ON mentorship_milestones(goal_id);

CREATE TRIGGER IF NOT EXISTS trg_mentorship_progress_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_goals WHERE mentor_id=NEW.id OR learner_id=NEW.id;
    END;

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

-- Encrypted session changes survive a failed recipient lookup or delivery.
CREATE TABLE IF NOT EXISTS session_notification_jobs (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    available_at TEXT NOT NULL DEFAULT (datetime('now')),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS session_notification_deliveries (
    job_id TEXT NOT NULL REFERENCES session_notification_jobs(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    PRIMARY KEY (job_id, user_id)
);
CREATE TABLE IF NOT EXISTS session_notification_in_app (
    job_id TEXT NOT NULL REFERENCES session_notification_jobs(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    PRIMARY KEY (job_id, user_id)
);
