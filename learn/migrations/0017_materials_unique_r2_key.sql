-- Migration 0017: Enforce unique R2 object ownership for non-empty file_r2_key in activity_materials.

CREATE UNIQUE INDEX IF NOT EXISTS idx_activity_materials_r2_key
    ON activity_materials(file_r2_key)
    WHERE file_r2_key IS NOT NULL AND file_r2_key != '';
