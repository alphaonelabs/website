-- Files whose row is gone but that are still in storage. The triggers fill this table in
-- the same transaction that removes the row, also when the row goes through a cascade.
CREATE TABLE IF NOT EXISTS pending_file_deletions (
    r2_key     TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TRIGGER IF NOT EXISTS trg_assessment_resource_file_deleted
    AFTER DELETE ON assessment_resources
    BEGIN
      INSERT OR IGNORE INTO pending_file_deletions (r2_key) VALUES (OLD.r2_key);
    END;

CREATE TRIGGER IF NOT EXISTS trg_assessment_submission_file_deleted
    AFTER DELETE ON assessment_submissions
    WHEN OLD.r2_key IS NOT NULL
    BEGIN
      INSERT OR IGNORE INTO pending_file_deletions (r2_key) VALUES (OLD.r2_key);
    END;
