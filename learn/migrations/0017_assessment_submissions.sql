CREATE TABLE IF NOT EXISTS assessment_submissions (
    id            TEXT PRIMARY KEY,
    assessment_id TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    attempt_no    INTEGER NOT NULL,
    file_name     TEXT,
    content_type  TEXT,
    size_bytes    INTEGER NOT NULL DEFAULT 0,
    r2_key        TEXT,
    answers       TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    is_late       INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted','graded')),
    score         INTEGER,
    max_score     INTEGER NOT NULL DEFAULT 100,
    percent       REAL,
    feedback      TEXT NOT NULL DEFAULT '',
    graded_by     TEXT,
    graded_at     TEXT,
    submitted_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (assessment_id, user_id, attempt_no),
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id)       REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_submissions_assessment ON assessment_submissions(assessment_id, status);
CREATE INDEX IF NOT EXISTS idx_submissions_user ON assessment_submissions(user_id);