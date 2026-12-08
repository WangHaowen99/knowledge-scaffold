CREATE TABLE IF NOT EXISTS access_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    caller text NOT NULL,
    subject_type text NOT NULL,
    subject_id text NOT NULL,
    actor_type text,
    actor_id text,
    action text NOT NULL,
    endpoint text NOT NULL CHECK (endpoint IN ('evaluation', 'evaluations', 'search')),
    resource_type text NOT NULL,
    resource_id text,
    decision boolean,
    result_count integer,
    result_ids text[],
    request_id text,
    operation text,
    mode text,
    client text
);

CREATE INDEX IF NOT EXISTS access_log_time_idx ON access_log (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS access_log_subject_idx ON access_log (subject_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS access_log_resource_idx ON access_log (resource_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS access_log_results_idx ON access_log USING gin (result_ids);
CREATE INDEX IF NOT EXISTS access_log_request_idx ON access_log (request_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS audit_log_time_idx ON audit_log (created_at DESC, id DESC);
