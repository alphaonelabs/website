-- Migration 0019: Safely upgrade peer_connections FK to ON DELETE SET NULL
-- and backfill accepted message_requests for DBs that applied an earlier 0017.

PRAGMA foreign_keys=off;

CREATE TABLE IF NOT EXISTS peer_connections_new (
    id            TEXT PRIMARY KEY,
    sender_id     TEXT NOT NULL,
    recipient_id  TEXT NOT NULL,
    activity_id   TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (sender_id)    REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (recipient_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (activity_id)  REFERENCES activities(id) ON DELETE SET NULL
);

INSERT OR IGNORE INTO peer_connections_new (id, sender_id, recipient_id, activity_id, status, created_at, updated_at)
SELECT
    id,
    sender_id,
    recipient_id,
    CASE WHEN activity_id IS NOT NULL AND EXISTS (SELECT 1 FROM activities a WHERE a.id = activity_id) THEN activity_id ELSE NULL END,
    status,
    created_at,
    updated_at
FROM peer_connections;

DROP TABLE peer_connections;
ALTER TABLE peer_connections_new RENAME TO peer_connections;

CREATE UNIQUE INDEX IF NOT EXISTS idx_peer_conn_canonical ON peer_connections(min(sender_id, recipient_id), max(sender_id, recipient_id));
CREATE INDEX IF NOT EXISTS idx_peer_conn_sender    ON peer_connections(sender_id, status);
CREATE INDEX IF NOT EXISTS idx_peer_conn_recipient ON peer_connections(recipient_id, status);
CREATE INDEX IF NOT EXISTS idx_peer_conn_activity  ON peer_connections(activity_id);

PRAGMA foreign_keys=on;

INSERT OR IGNORE INTO peer_connections (id, sender_id, recipient_id, activity_id, status, created_at, updated_at)
SELECT
    'migrated-' || mr.id,
    mr.from_user_id,
    mr.to_user_id,
    CASE WHEN EXISTS (SELECT 1 FROM activities a WHERE a.id = mr.activity_id) THEN mr.activity_id ELSE NULL END,
    'accepted',
    mr.created_at,
    datetime('now')
FROM message_requests mr
WHERE mr.status = 'accepted'
  AND mr.from_user_id != mr.to_user_id
  AND EXISTS (SELECT 1 FROM users u1 WHERE u1.id = mr.from_user_id)
  AND EXISTS (SELECT 1 FROM users u2 WHERE u2.id = mr.to_user_id);
