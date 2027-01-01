-- Migration 0017: let hosts edit, reschedule and cancel sessions
-- status is one of: scheduled, rescheduled, cancelled. cancel_reason is encrypted.

ALTER TABLE sessions ADD COLUMN status TEXT NOT NULL DEFAULT 'scheduled';
ALTER TABLE sessions ADD COLUMN cancel_reason TEXT;
ALTER TABLE sessions ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN sequence INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN updated_at TEXT;
