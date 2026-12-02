#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

: "${WEKNORA_AUTHZ_POSTGRES_CONTAINER:?specify the source PostgreSQL container}"
pg_exec() {
    docker exec -i "$WEKNORA_AUTHZ_POSTGRES_CONTAINER" sh -c 'exec psql -Xq -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' psql "$@"
}
revoke_api_keys=$(cat <<'SQL'
DO $body$
BEGIN
  IF to_regclass('public.tenant_api_keys') IS NOT NULL THEN
    REVOKE SELECT ON public.tenant_api_keys FROM authz_reader;
    REVOKE SELECT (id, scope_type, tenant_id, full_access, capabilities, knowledge_base_ids, expires_at, revoked_at)
      ON public.tenant_api_keys FROM authz_reader;
  END IF;
END
$body$;
SQL
)
if [[ ${1:-} == --revoke-api-keys-only ]]; then
    pg_exec -c "$revoke_api_keys"
    exit
fi
: "${WEKNORA_AUTHZ_DB_HOST:?specify the DB host from the adapter network}"
port=${WEKNORA_AUTHZ_DB_PORT:-5432}
[[ $WEKNORA_AUTHZ_DB_HOST =~ ^[a-zA-Z0-9.:-]+$ && $port =~ ^[0-9]+$ ]]
directory=$HOME/.config/ks-authz
mkdir -p -m 700 -- "$directory"
[[ ! -L $directory && $(stat -c '%u:%a' -- "$directory") == "$(id -u):700" ]]
exec {lock}<"$directory"
flock -x "$lock"
file=$directory/weknora-reader.env
database=$(pg_exec -Atc 'SELECT current_database()')
[[ $database =~ ^[a-zA-Z0-9_-]+$ ]]
if [[ -e $file || -L $file ]]; then
    [[ -f $file && ! -L $file && $(stat -c '%u:%a' -- "$file") == "$(id -u):600" ]]
    password=$(sed -n 's/^WEKNORA_AUTHZ_DB_PASSWORD=//p' "$file")
else
    password=$(openssl rand -hex 32)
fi
[[ $password =~ ^[0-9a-f]{64}$ ]]
temporary=$(mktemp -- "$directory/.weknora-reader.XXXXXXXX")
trap 'rm -f -- "$temporary"' EXIT
printf '%s\n' "WEKNORA_AUTHZ_DB_HOST=$WEKNORA_AUTHZ_DB_HOST" "WEKNORA_AUTHZ_DB_PORT=$port" \
    "WEKNORA_AUTHZ_DB_NAME=$database" "WEKNORA_AUTHZ_DB_USER=authz_reader" "WEKNORA_AUTHZ_DB_PASSWORD=$password" > "$temporary"

{
    cat <<'SQL'
BEGIN;
DO $body$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'authz_reader') THEN
    CREATE ROLE authz_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
  ELSIF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authz_reader' AND
                (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR rolinherit OR NOT rolcanlogin))
        OR EXISTS (SELECT FROM pg_auth_members WHERE member = 'authz_reader'::regrole) THEN
    RAISE EXCEPTION 'existing reader role has unexpected privileges';
  END IF;
END
$body$;
SET LOCAL password_encryption = 'scram-sha-256';
\password authz_reader
SQL
    printf '%s\n%s\n' "$password" "$password"
    cat <<'SQL'
ALTER ROLE authz_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE :"DBNAME" TO authz_reader;
GRANT USAGE ON SCHEMA public TO authz_reader;
GRANT SELECT (id, name, deleted_at) ON public.tenants, public.organizations TO authz_reader;
GRANT SELECT (id, is_active, email, username, deleted_at) ON public.users TO authz_reader;
GRANT SELECT (user_id, tenant_id, role, deleted_at, status) ON public.tenant_members TO authz_reader;
GRANT SELECT (id, name, tenant_id, creator_id, is_temporary, deleted_at) ON public.knowledge_bases TO authz_reader;
GRANT SELECT (organization_id, tenant_id, role) ON public.organization_tenant_members TO authz_reader;
GRANT SELECT (id, knowledge_base_id, organization_id, source_tenant_id, permission, deleted_at)
  ON public.kb_shares TO authz_reader;
GRANT SELECT (id, agent_id, organization_id, source_tenant_id, permission, deleted_at)
  ON public.agent_shares TO authz_reader;
GRANT SELECT (id, name, tenant_id, config, deleted_at, is_builtin) ON public.custom_agents TO authz_reader;
SQL
    printf '%s\n' "$revoke_api_keys" 'COMMIT;'
} | pg_exec -f - >/dev/null

mv -f -- "$temporary" "$file"
printf '%s\n' 'Reader configured; private environment file saved.'
