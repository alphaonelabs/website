CREATE TABLE IF NOT EXISTS assessments (
    id                 TEXT PRIMARY KEY,
    activity_id        TEXT NOT NULL,
    kind               TEXT NOT NULL CHECK (kind IN ('quiz','assignment')),
    quiz_id            TEXT,
    title              TEXT NOT NULL,
    description        TEXT NOT NULL DEFAULT '',
    is_mandatory       INTEGER NOT NULL DEFAULT 1,
    pass_mark          INTEGER NOT NULL DEFAULT 70,
    max_score          INTEGER NOT NULL DEFAULT 100,
    max_attempts       INTEGER NOT NULL DEFAULT 1,
    due_at             TEXT,
    allow_late INTEGER NOT NULL DEFAULT 0,
    allowed_file_types TEXT NOT NULL DEFAULT 'pdf',
    status             TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published')),
    display_order      INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT,
    FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE,
    FOREIGN KEY (quiz_id)     REFERENCES quizzes(id)
);
CREATE INDEX IF NOT EXISTS idx_assessments_activity ON assessments(activity_id, display_order);
CREATE UNIQUE INDEX IF NOT EXISTS idx_assessments_quiz ON assessments(quiz_id) WHERE quiz_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS assessment_resources (
    id            TEXT PRIMARY KEY,
    assessment_id TEXT NOT NULL,
    file_name     TEXT NOT NULL,
    content_type  TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL DEFAULT 0,
    r2_key        TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_assessment_resources_assessment ON assessment_resources(assessment_id);