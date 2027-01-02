-- Migration 0024: text of public activities is no longer encrypted
-- The app converts existing rows a few at a time, because only it has the key. This keeps the
-- encrypted originals. Drop the table once the change won't be undone.
--
-- Older code can't read the converted text. To go back to it, first put the originals back:
--   UPDATE activities SET (description, learning_objectives, prerequisites) =
--       (SELECT b.description, b.learning_objectives, b.prerequisites
--        FROM activity_text_backup b WHERE b.id = activities.id)
--   WHERE id IN (SELECT id FROM activity_text_backup);
-- Text written after this migration is not in the backup. It is stored after the mark "plain:".

CREATE TABLE IF NOT EXISTS activity_text_backup AS
    SELECT id, description, learning_objectives, prerequisites FROM activities;
