CREATE TABLE IF NOT EXISTS payment_exceptions (
    id                TEXT PRIMARY KEY,
    stripe_session_id TEXT NOT NULL UNIQUE,
    amount_total      INTEGER NOT NULL DEFAULT 0,
    currency          TEXT NOT NULL DEFAULT 'USD',
    reason            TEXT NOT NULL,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at       TEXT,
    resolution        TEXT
);