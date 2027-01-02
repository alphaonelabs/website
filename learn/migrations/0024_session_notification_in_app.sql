CREATE TABLE IF NOT EXISTS session_notification_in_app (
    job_id TEXT NOT NULL REFERENCES session_notification_jobs(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    PRIMARY KEY (job_id, user_id)
);
