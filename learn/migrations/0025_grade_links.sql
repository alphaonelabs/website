-- Migration 0025: Homework and assignment URL submissions with instructor grading
-- Parity milestone for audit.md items 94-97 (grade_links)

CREATE TABLE IF NOT EXISTS grade_links (
    id                 TEXT PRIMARY KEY,
    activity_id        TEXT NOT NULL,
    user_id            TEXT NOT NULL,
    title              TEXT NOT NULL,
    submission_url     TEXT NOT NULL,
    grade              TEXT,
    feedback_encrypted TEXT,
    status             TEXT NOT NULL DEFAULT 'submitted',
    graded_by          TEXT,
    graded_at          TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT,
    FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id)     REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (graded_by)   REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_grade_links_activity ON grade_links(activity_id);
CREATE INDEX IF NOT EXISTS idx_grade_links_user     ON grade_links(user_id);
CREATE INDEX IF NOT EXISTS idx_grade_links_status   ON grade_links(status);
