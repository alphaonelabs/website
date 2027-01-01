ALTER TABLE feature_suggestion_votes
ADD COLUMN value INTEGER NOT NULL DEFAULT 1 CHECK (value IN (1, -1));