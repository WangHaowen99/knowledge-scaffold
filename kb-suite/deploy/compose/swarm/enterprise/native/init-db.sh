#!/bin/sh
# Run only for a new PostgreSQL volume. Manager provisions the separate reader role.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE DATABASE identity;
CREATE DATABASE manager;
CREATE DATABASE gateway;
CREATE DATABASE web;
SQL
