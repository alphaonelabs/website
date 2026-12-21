-- Migration 0017: Add study buddy request preference columns to user_profiles
-- Defaults to 0 (opt-in).

ALTER TABLE user_profiles ADD COLUMN allow_buddy_requests INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_profiles ADD COLUMN allow_email_buddy_requests INTEGER NOT NULL DEFAULT 0;
