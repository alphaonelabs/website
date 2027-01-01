-- Migration 0018: Add study buddy request preferences table (idempotent, opt-in defaults to 0).

CREATE TABLE IF NOT EXISTS user_peer_preferences (
    user_id                    TEXT PRIMARY KEY,
    allow_buddy_requests       INTEGER NOT NULL DEFAULT 0,
    allow_email_buddy_requests INTEGER NOT NULL DEFAULT 0,
    updated_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
