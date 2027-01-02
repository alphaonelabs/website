-- Migration 0021: let hosts edit, reschedule and cancel sessions
-- status is one of: scheduled, rescheduled, cancelled. cancel_reason is encrypted.

ALTER TABLE sessions ADD COLUMN status TEXT NOT NULL DEFAULT 'scheduled';
ALTER TABLE sessions ADD COLUMN cancel_reason TEXT;
ALTER TABLE sessions ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN sequence INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN updated_at TEXT;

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
