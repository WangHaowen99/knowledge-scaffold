ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS actor text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS detail jsonb;
CREATE INDEX IF NOT EXISTS audit_log_actor_idx ON audit_log (actor, created_at DESC, id DESC) WHERE actor IS NOT NULL;
