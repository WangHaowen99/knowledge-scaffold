ALTER TABLE access_log ADD COLUMN IF NOT EXISTS trace text;
ALTER TABLE access_log ADD COLUMN IF NOT EXISTS participant text;
CREATE INDEX IF NOT EXISTS access_log_trace_idx ON access_log (trace, created_at DESC, id DESC) WHERE trace IS NOT NULL;
