-- Run once:  psql -U postgres -d gesl -f database/reports_moderation.sql
-- User reports start as 'pending' and only affect routes after the team approves them.
ALTER TABLE hazards ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'approved'
    CHECK (status IN ('pending', 'approved', 'rejected'));
ALTER TABLE hazards ADD COLUMN IF NOT EXISTS road_name text;
CREATE INDEX IF NOT EXISTS hazards_status_idx ON hazards (status);
