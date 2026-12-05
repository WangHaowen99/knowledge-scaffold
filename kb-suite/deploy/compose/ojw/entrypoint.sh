#!/bin/sh
# OJW-Knora behind ojw-adapter.
#
# The first start creates the organization, its administrator and a team workspace
# (OJW's own `init`). OJW issues bearer tokens that expire within 24 hours, so every
# start and then every OJW_TOKEN_ROTATE_S seconds a fresh administrator token is
# written to /token/adapter-token (mode 600, replaced atomically); ojw-adapter reads it
# from the shared volume. The token never appears in logs or environment variables.
set -eu

ORG="${OJW_ORG:-kb-suite}"
ADMIN="${OJW_ADMIN:-kb-gateway}"
ROTATE_S="${OJW_TOKEN_ROTATE_S:-21600}"
DB_URL="${OJW_DATABASE_URL:-sqlite:////data/ojw.db}"
ASSETS="${OJW_ASSETS:-/data/assets}"

ojw() { ojw-knora --database-url "$DB_URL" --assets "$ASSETS" "$@"; }

rotate() {
  tmp="/token/.adapter-token.$$"
  rm -f "$tmp"
  ojw token --org "$ORG" --admin "$ADMIN" --token-file "$tmp" >/dev/null
  mv -f "$tmp" /token/adapter-token
}

if [ ! -f /data/.initialized ]; then
  rm -f /token/.init-token
  ojw init --org "$ORG" --admin "$ADMIN" --token-file /token/.init-token >/dev/null
  rm -f /token/.init-token
  touch /data/.initialized
fi
rotate
echo "ojw-entrypoint: adapter token refreshed"

(
  while sleep "$ROTATE_S"; do
    if rotate; then echo "ojw-entrypoint: adapter token refreshed"; else echo "ojw-entrypoint: token refresh failed" >&2; fi
  done
) &

exec ojw-knora --database-url "$DB_URL" --assets "$ASSETS" serve --host 0.0.0.0 --port 8000 \
  --engine "${OJW_ENGINE:-local}" --model "${OJW_MODEL:-off}"
