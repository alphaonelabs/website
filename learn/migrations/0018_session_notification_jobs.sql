-- Migration 0018: durable, retryable learner notices for session edits and cancellations.

CREATE TABLE IF NOT EXISTS session_notification_jobs (
    id                 TEXT PRIMARY KEY,
    session_id         TEXT NOT NULL,
    activity_id        TEXT NOT NULL,
    host_id            TEXT NOT NULL,
    kind               TEXT NOT NULL,
    calendar_sequence  INTEGER NOT NULL DEFAULT 0,
    title              TEXT NOT NULL,
    activity_title     TEXT NOT NULL,
    activity_slug      TEXT,
    start_time         TEXT,
    location           TEXT,
    reason             TEXT,
    status             TEXT NOT NULL DEFAULT 'pending',
    attempts           INTEGER NOT NULL DEFAULT 0,
    last_error         TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT,
    UNIQUE (session_id, calendar_sequence, kind)
);

CREATE INDEX IF NOT EXISTS idx_session_notification_jobs_status
    ON session_notification_jobs(status, created_at);

CREATE TABLE IF NOT EXISTS session_notification_deliveries (
    job_id     TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    in_app     INTEGER NOT NULL DEFAULT 0,
    email      INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (job_id, user_id)
);
