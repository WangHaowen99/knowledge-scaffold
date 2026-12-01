ALTER TABLE access_log DROP CONSTRAINT IF EXISTS access_log_endpoint_check;
ALTER TABLE access_log ADD CONSTRAINT access_log_endpoint_check CHECK (endpoint IN ('evaluation', 'evaluations', 'search', 'unauthenticated'));
