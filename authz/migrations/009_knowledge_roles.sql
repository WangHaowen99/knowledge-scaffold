-- Separate the mutable assignment from its immutable published role. Existing document
-- exceptions and v1 viewer/reader rows stay intact, including their original FGA IDs.
CREATE TABLE IF NOT EXISTS knowledge_roles (
    role_id text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    tenant_id text REFERENCES enterprise_tenants,
    name text NOT NULL,
    description text NOT NULL,
    actions jsonb NOT NULL,
    enabled boolean NOT NULL,
    copied_from text,
    PRIMARY KEY (role_id, version)
);
CREATE INDEX IF NOT EXISTS knowledge_role_directory ON knowledge_roles(tenant_id,role_id,version);
INSERT INTO knowledge_roles(role_id,version,name,description,actions,enabled) VALUES
    ('viewer',1,'阅览者','查阅内容、检索和引用','["read"]',TRUE),
    ('reader',1,'下载者','阅读、检索和下载原件','["read","download"]',TRUE),
    ('contributor',1,'协作者','阅读并新增资料','["read","upload"]',TRUE)
ON CONFLICT DO NOTHING;

-- A policy at the empty space key is the organization ceiling. Identifiers cannot be empty.
CREATE TABLE IF NOT EXISTS knowledge_policies (
    tenant_id text NOT NULL REFERENCES enterprise_tenants,
    space_key text NOT NULL,
    settings jsonb NOT NULL,
    PRIMARY KEY (tenant_id,space_key)
);
CREATE TABLE IF NOT EXISTS knowledge_assignments (
    tenant_id text NOT NULL,
    kb_id text NOT NULL CHECK (starts_with(kb_id,'dap_')),
    source text NOT NULL CHECK (source IN ('admin','owner')),
    subject_type text NOT NULL CHECK (subject_type IN ('user','group','all')),
    subject_id text NOT NULL CHECK (subject_type <> 'all' OR subject_id = 'all'),
    role_id text NOT NULL,
    version integer NOT NULL,
    actor_id text NOT NULL,
    actions jsonb NOT NULL,
    PRIMARY KEY (tenant_id,kb_id,source,subject_type,subject_id),
    FOREIGN KEY (tenant_id,kb_id) REFERENCES enterprise_kbs,
    FOREIGN KEY (role_id,version) REFERENCES knowledge_roles
);
CREATE INDEX IF NOT EXISTS knowledge_subject ON knowledge_assignments(tenant_id,subject_type,subject_id);
CREATE INDEX IF NOT EXISTS knowledge_reference ON knowledge_assignments(role_id,version);
