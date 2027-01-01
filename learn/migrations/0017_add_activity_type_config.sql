-- Per-type activity settings, stored as encrypted JSON.
ALTER TABLE activities ADD COLUMN type_config TEXT;