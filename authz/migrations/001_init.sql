CREATE TABLE IF NOT EXISTS sources (
    id text PRIMARY KEY,
    token_env text,
    principal_prefix text,
    resource_prefix text
);
CREATE TABLE IF NOT EXISTS callers (
    name text PRIMARY KEY,
    source text REFERENCES sources(id),
    capabilities text[] NOT NULL
);
CREATE TABLE IF NOT EXISTS principals (
    type text NOT NULL CHECK (type IN ('user','agent')),
    id text NOT NULL,
    source text NOT NULL REFERENCES sources(id),
    email text,
    enabled boolean NOT NULL,
    display_name text,
    username text,
    PRIMARY KEY (type,id)
);
CREATE INDEX IF NOT EXISTS principals_email ON principals (email, source) WHERE type='user';
CREATE TABLE IF NOT EXISTS groups (
    id text PRIMARY KEY,
    source text NOT NULL REFERENCES sources(id),
    display_name text
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id text NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    type text NOT NULL CHECK (type IN ('user','agent','group')),
    member_id text NOT NULL,
    PRIMARY KEY (group_id,type,member_id)
);
CREATE TABLE IF NOT EXISTS resources (
    type text NOT NULL CHECK (type IN ('space','kb')),
    id text NOT NULL,
    parent text,
    source text NOT NULL REFERENCES sources(id),
    PRIMARY KEY (type,id),
    CHECK ((type='kb') = (parent IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS roles (
    id text PRIMARY KEY,
    name text NOT NULL,
    resource_type text,
    permissions text[] NOT NULL,
    source text REFERENCES sources(id),
    preset boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS grants (
    id text PRIMARY KEY,
    subject_type text NOT NULL,
    subject_id text NOT NULL,
    role text NOT NULL REFERENCES roles(id),
    resource_type text NOT NULL,
    resource_id text NOT NULL,
    source text NOT NULL REFERENCES sources(id),
    external_key text,
    expires_at timestamptz CHECK (expires_at IS NULL OR subject_type='agent'),
    note text,
    UNIQUE (source,external_key)
);
CREATE INDEX IF NOT EXISTS grants_subject ON grants (subject_type,subject_id);
CREATE INDEX IF NOT EXISTS grants_resource ON grants (resource_type,resource_id);
CREATE INDEX IF NOT EXISTS grants_role ON grants (role);
CREATE TABLE IF NOT EXISTS user_links (
    id text PRIMARY KEY,
    platform_user text NOT NULL,
    external_user text NOT NULL,
    method text NOT NULL CHECK (method IN ('email_auto','manual')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (platform_user,external_user,method)
);
CREATE INDEX IF NOT EXISTS user_links_user ON user_links (platform_user);
CREATE TABLE IF NOT EXISTS audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    caller text NOT NULL,
    operation text NOT NULL,
    object text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS engine_state (
    singleton boolean PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    store_id text NOT NULL,
    model_id text NOT NULL,
    model_hash text NOT NULL,
    pending_delete jsonb NOT NULL DEFAULT '[]',
    pending_write jsonb NOT NULL DEFAULT '[]'
);
