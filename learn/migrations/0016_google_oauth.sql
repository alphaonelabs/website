-- Store only a blind index for Google identity lookup; encrypt the provider subject.
ALTER TABLE users ADD COLUMN google_sub_hash TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub_hash_unique ON users(google_sub_hash);
ALTER TABLE users ADD COLUMN google_sub TEXT;
