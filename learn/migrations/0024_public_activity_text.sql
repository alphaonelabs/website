-- Migration 0024: text of public activities is no longer encrypted
-- The app converts existing rows a few at a time, because only it has the key. This keeps the
-- encrypted originals so the change can be undone. Drop the table once that is not needed.

CREATE TABLE IF NOT EXISTS activity_text_backup AS
    SELECT id, description, learning_objectives, prerequisites FROM activities;
