-- Replace only the original backend checks. Leave subject, role and foreign key constraints intact.
-- Store.start replays this file, so skip validated constraints on subsequent starts.
DO $$
DECLARE
    old_check record;
BEGIN
    FOR old_check IN
        SELECT conrelid::regclass AS relation, conname
        FROM pg_constraint
        WHERE contype = 'c' AND (conrelid, conname) IN (
            ('enterprise_spaces'::regclass, 'enterprise_spaces_backend_id_check'),
            ('enterprise_kbs'::regclass, 'enterprise_kbs_check'),
            ('enterprise_documents'::regclass, 'enterprise_documents_kb_id_check'),
            ('enterprise_documents'::regclass, 'enterprise_documents_doc_id_check'),
            ('enterprise_grants'::regclass, 'enterprise_grants_kb_id_check'),
            ('knowledge_assignments'::regclass, 'knowledge_assignments_kb_id_check')
        )
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', old_check.relation, old_check.conname);
    END LOOP;

    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='enterprise_spaces'::regclass
                   AND conname='enterprise_spaces_backend') THEN
        ALTER TABLE enterprise_spaces ADD CONSTRAINT enterprise_spaces_backend
            CHECK (backend_id IN ('dap', 'weknora', 'ojw'));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='enterprise_kbs'::regclass
                   AND conname='enterprise_kbs_backend_prefix') THEN
        ALTER TABLE enterprise_kbs ADD CONSTRAINT enterprise_kbs_backend_prefix
            CHECK ((backend_id='dap' AND starts_with(kb_id, 'dap_') AND length(kb_id)>4)
                OR (backend_id='weknora' AND starts_with(kb_id, 'wk_') AND length(kb_id)>3)
                OR (backend_id='ojw' AND starts_with(kb_id, 'ojw_') AND length(kb_id)>4));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='enterprise_documents'::regclass
                   AND conname='enterprise_documents_backend_prefix') THEN
        ALTER TABLE enterprise_documents ADD CONSTRAINT enterprise_documents_backend_prefix
            CHECK ((starts_with(kb_id, 'dap_') AND starts_with(doc_id, 'dap_') AND length(doc_id)>4)
                OR (starts_with(kb_id, 'wk_') AND starts_with(doc_id, 'wk_') AND length(doc_id)>3));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='enterprise_grants'::regclass
                   AND conname='enterprise_grants_managed_kb') THEN
        ALTER TABLE enterprise_grants ADD CONSTRAINT enterprise_grants_managed_kb
            CHECK (starts_with(kb_id, 'dap_') OR starts_with(kb_id, 'wk_'));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='knowledge_assignments'::regclass
                   AND conname='knowledge_assignments_managed_kb') THEN
        ALTER TABLE knowledge_assignments ADD CONSTRAINT knowledge_assignments_managed_kb
            CHECK (starts_with(kb_id, 'dap_') OR starts_with(kb_id, 'wk_'));
    END IF;
END $$;
