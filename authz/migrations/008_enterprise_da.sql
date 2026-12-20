-- The deployment replays migrations on every start. Preserve existing space policies.
ALTER TABLE enterprise_spaces ADD COLUMN IF NOT EXISTS name text;
ALTER TABLE enterprise_spaces ADD COLUMN IF NOT EXISTS create_all boolean NOT NULL DEFAULT TRUE;
INSERT INTO enterprise_spaces(tenant_id, space_id, backend_id)
    SELECT tenant_id, 'dap_default', 'dap' FROM enterprise_tenants
    -- After 010 the service creates defaults according to the enabled backends, even on restart.
    WHERE NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='enterprise_spaces'::regclass
                      AND conname='enterprise_spaces_backend')
    ON CONFLICT DO NOTHING;
UPDATE enterprise_spaces SET name=CASE WHEN space_id='dap_default' THEN '默认空间' ELSE space_id END
    WHERE name IS NULL;

CREATE TABLE IF NOT EXISTS enterprise_groups (
    tenant_id text NOT NULL REFERENCES enterprise_tenants,
    group_id text NOT NULL,
    name text NOT NULL,
    PRIMARY KEY (tenant_id, group_id)
);
CREATE TABLE IF NOT EXISTS enterprise_group_users (
    tenant_id text NOT NULL,
    group_id text NOT NULL,
    user_id text NOT NULL,
    PRIMARY KEY (tenant_id, group_id, user_id),
    FOREIGN KEY (tenant_id, group_id) REFERENCES enterprise_groups ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, user_id) REFERENCES enterprise_members
);
CREATE INDEX IF NOT EXISTS enterprise_user_groups ON enterprise_group_users(tenant_id, user_id);
CREATE TABLE IF NOT EXISTS enterprise_group_children (
    tenant_id text NOT NULL,
    group_id text NOT NULL,
    child_id text NOT NULL CHECK (child_id <> group_id),
    PRIMARY KEY (tenant_id, group_id, child_id),
    FOREIGN KEY (tenant_id, group_id) REFERENCES enterprise_groups ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, child_id) REFERENCES enterprise_groups ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS enterprise_group_parents ON enterprise_group_children(tenant_id, child_id);

CREATE TABLE IF NOT EXISTS enterprise_space_users (
    tenant_id text NOT NULL,
    space_id text NOT NULL,
    user_id text NOT NULL,
    PRIMARY KEY (tenant_id, space_id, user_id),
    FOREIGN KEY (tenant_id, space_id) REFERENCES enterprise_spaces,
    FOREIGN KEY (tenant_id, user_id) REFERENCES enterprise_members
);
CREATE TABLE IF NOT EXISTS enterprise_space_groups (
    tenant_id text NOT NULL,
    space_id text NOT NULL,
    group_id text NOT NULL,
    PRIMARY KEY (tenant_id, space_id, group_id),
    FOREIGN KEY (tenant_id, space_id) REFERENCES enterprise_spaces,
    FOREIGN KEY (tenant_id, group_id) REFERENCES enterprise_groups ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS enterprise_documents (
    tenant_id text NOT NULL,
    kb_id text NOT NULL CHECK (starts_with(kb_id, 'dap_')),
    doc_id text NOT NULL UNIQUE CHECK (starts_with(doc_id, 'dap_') AND length(doc_id)>4),
    name text NOT NULL,
    inherit boolean NOT NULL DEFAULT TRUE,
    PRIMARY KEY (tenant_id, kb_id, doc_id),
    FOREIGN KEY (tenant_id, kb_id) REFERENCES enterprise_kbs
);
CREATE INDEX IF NOT EXISTS enterprise_detached_documents ON enterprise_documents(tenant_id, kb_id)
    WHERE NOT inherit;

-- Widen the original viewer-only table in place. Existing assignments keep their FGA IDs.
DO $upgrade$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='enterprise_grants'::regclass
                   AND attname='group_id' AND NOT attisdropped) THEN
        ALTER TABLE enterprise_grants DROP CONSTRAINT enterprise_grants_pkey,
            DROP CONSTRAINT enterprise_grants_role_check;
        ALTER TABLE enterprise_grants ALTER COLUMN user_id DROP NOT NULL,
            ADD COLUMN group_id text, ADD COLUMN doc_id text,
            ADD CHECK (role IN ('viewer', 'reader')),
            ADD CHECK ((user_id IS NULL) <> (group_id IS NULL)),
            ADD FOREIGN KEY (tenant_id, group_id) REFERENCES enterprise_groups ON DELETE CASCADE,
            ADD FOREIGN KEY (tenant_id, kb_id, doc_id) REFERENCES enterprise_documents ON DELETE CASCADE;
    END IF;
END
$upgrade$;
-- An empty identifier is excluded by the wire grammar. One role per subject and target.
CREATE UNIQUE INDEX IF NOT EXISTS enterprise_grant_target
    ON enterprise_grants(tenant_id, kb_id, coalesce(doc_id,''), coalesce(user_id,''), coalesce(group_id,''));
CREATE INDEX IF NOT EXISTS enterprise_grant_documents ON enterprise_grants(tenant_id, kb_id, doc_id)
    WHERE doc_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS enterprise_grant_groups ON enterprise_grants(tenant_id, group_id)
    WHERE group_id IS NOT NULL;
