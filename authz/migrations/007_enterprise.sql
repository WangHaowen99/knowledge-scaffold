-- An existing store belongs to the personal deployment. Never reinterpret its tuples.
ALTER TABLE engine_state ADD COLUMN IF NOT EXISTS enterprise boolean NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS enterprise_tenants (
    tenant_id text PRIMARY KEY CHECK (tenant_id <> '' AND tenant_id <> '__none__'),
    group_id text NOT NULL UNIQUE CHECK (group_id = tenant_id)
);

CREATE TABLE IF NOT EXISTS enterprise_members (
    tenant_id text NOT NULL REFERENCES enterprise_tenants,
    user_id text NOT NULL,
    removed boolean NOT NULL DEFAULT FALSE,
    PRIMARY KEY (tenant_id, user_id)
);

-- A disabled account must also be blocked in organizations it has not visited yet.
CREATE TABLE IF NOT EXISTS enterprise_disabled_users (user_id text PRIMARY KEY);

-- Replayed on upgrade. Directory changes must never undo an administrator's explicit removal.
ALTER TABLE enterprise_members ADD COLUMN IF NOT EXISTS directory_active boolean NOT NULL DEFAULT TRUE;

CREATE OR REPLACE VIEW enterprise_active_members AS
    SELECT tenant_id, user_id FROM enterprise_members m
    WHERE m.directory_active AND NOT m.removed AND NOT EXISTS (
        SELECT FROM enterprise_disabled_users d WHERE d.user_id = m.user_id
    );

CREATE TABLE IF NOT EXISTS enterprise_spaces (
    tenant_id text NOT NULL REFERENCES enterprise_tenants,
    space_id text NOT NULL,
    backend_id text NOT NULL CHECK (backend_id IN ('dap', 'ojw')),
    PRIMARY KEY (tenant_id, space_id),
    UNIQUE (tenant_id, space_id, backend_id)
);

CREATE TABLE IF NOT EXISTS enterprise_kbs (
    tenant_id text NOT NULL,
    kb_id text NOT NULL,
    backend_id text NOT NULL,
    space_id text NOT NULL,
    name text NOT NULL,
    owner text NOT NULL,
    removed boolean NOT NULL DEFAULT FALSE,
    PRIMARY KEY (tenant_id, kb_id),
    UNIQUE (backend_id, kb_id),
    CHECK (starts_with(kb_id, backend_id || '_') AND length(kb_id) > length(backend_id) + 1),
    FOREIGN KEY (tenant_id, space_id, backend_id) REFERENCES enterprise_spaces (tenant_id, space_id, backend_id),
    FOREIGN KEY (tenant_id, owner) REFERENCES enterprise_members
);

CREATE TABLE IF NOT EXISTS enterprise_grants (
    tenant_id text NOT NULL,
    kb_id text NOT NULL CHECK (starts_with(kb_id, 'dap_')),
    user_id text NOT NULL,
    role text NOT NULL CHECK (role = 'viewer'),
    PRIMARY KEY (tenant_id, kb_id, user_id),
    FOREIGN KEY (tenant_id, kb_id) REFERENCES enterprise_kbs,
    FOREIGN KEY (tenant_id, user_id) REFERENCES enterprise_members
);

CREATE TABLE IF NOT EXISTS enterprise_scopes (
    tenant_id text NOT NULL,
    user_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('tenant', 'space')),
    space_id text,
    CHECK ((role = 'space') = (space_id IS NOT NULL)),
    UNIQUE (tenant_id, user_id, space_id),
    FOREIGN KEY (tenant_id, user_id) REFERENCES enterprise_members,
    FOREIGN KEY (tenant_id, space_id) REFERENCES enterprise_spaces
);
CREATE UNIQUE INDEX IF NOT EXISTS enterprise_tenant_admin
    ON enterprise_scopes (tenant_id, user_id) WHERE role = 'tenant';
CREATE INDEX IF NOT EXISTS enterprise_scope_actor ON enterprise_scopes (user_id, tenant_id);

ALTER TABLE access_log ADD COLUMN IF NOT EXISTS tenant_id text;
ALTER TABLE access_log ADD COLUMN IF NOT EXISTS group_id text;
CREATE INDEX IF NOT EXISTS access_log_tenant_time ON access_log (tenant_id, created_at DESC, id DESC)
    WHERE tenant_id IS NOT NULL;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS tenant_id text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS group_id text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS space_id text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS kb_id text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS request_id text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS trace text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS result text;
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS status_code integer;
CREATE INDEX IF NOT EXISTS audit_log_tenant_time ON audit_log (tenant_id, created_at DESC, id DESC)
    WHERE tenant_id IS NOT NULL;
