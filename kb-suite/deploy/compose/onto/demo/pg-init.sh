#!/bin/sh
# Runs once, on a new onto-demo-pg volume (/docker-entrypoint-initdb.d): loads the synthetic operations
# database from /seed/postgres.sql, which also creates the read-only role "reader" with the password in
# DEMO_DB_READER_PASSWORD. Without the file the database stays empty.
set -eu
if [ -f /seed/postgres.sql ]; then
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --no-psqlrc -f /seed/postgres.sql
else
  echo "no /seed/postgres.sql: the demo database stays empty" >&2
fi
