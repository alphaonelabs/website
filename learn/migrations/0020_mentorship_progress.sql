ALTER TABLE mentor_profiles ADD COLUMN verification TEXT NOT NULL DEFAULT 'pending' CHECK (verification IN ('pending','verified','rejected'));

CREATE TABLE IF NOT EXISTS mentorship_goals (
      id TEXT PRIMARY KEY,
      mentor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      learner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed','paused')),
      position INTEGER NOT NULL DEFAULT 0
    );

CREATE INDEX IF NOT EXISTS idx_mentorship_goal_mentor ON mentorship_goals(mentor_id);

CREATE INDEX IF NOT EXISTS idx_mentorship_goal_learner ON mentorship_goals(learner_id);

CREATE TABLE IF NOT EXISTS mentorship_milestones (
      id TEXT PRIMARY KEY,
      goal_id TEXT NOT NULL REFERENCES mentorship_goals(id) ON DELETE CASCADE,
      title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
      target_date TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','in_progress','completed')),
      confirm_requested INTEGER NOT NULL DEFAULT 0,
      note TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0
    );

CREATE INDEX IF NOT EXISTS idx_mentorship_milestone_goal ON mentorship_milestones(goal_id);

CREATE TRIGGER IF NOT EXISTS trg_mentorship_progress_deleted
    AFTER UPDATE OF password_hash ON users
    WHEN NEW.password_hash LIKE 'deleted:%'
    BEGIN
      DELETE FROM mentorship_goals WHERE mentor_id=NEW.id OR learner_id=NEW.id;
    END;