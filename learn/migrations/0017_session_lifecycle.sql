-- Migration 0017: let hosts edit, reschedule, and cancel sessions.
-- Existing rows keep working through the column defaults.

ALTER TABLE sessions ADD COLUMN status TEXT NOT NULL DEFAULT 'scheduled';
ALTER TABLE sessions ADD COLUMN cancel_reason TEXT;
ALTER TABLE sessions ADD COLUMN cancelled_visible INTEGER NOT NULL DEFAULT 1;
ALTER TABLE sessions ADD COLUMN last_updated_at TEXT;
ALTER TABLE sessions ADD COLUMN calendar_sequence INTEGER NOT NULL DEFAULT 0;
