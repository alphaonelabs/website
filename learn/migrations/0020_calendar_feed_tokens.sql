-- Migration 0020: Calendar feed tokens (one read-only iCal feed token per user)

CREATE TABLE IF NOT EXISTS calendar_feed_tokens (
    user_id    TEXT PRIMARY KEY,
    token_enc  TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
