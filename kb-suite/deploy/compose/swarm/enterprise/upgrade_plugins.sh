#!/usr/bin/env bash
# Pass the same --env-file and -f arguments as the enterprise deployment.
set -euo pipefail

compose() { docker compose "$@"; }
compose "$@" stop web-server gateway agentserver
recover() { compose "$@" start web-server gateway agentserver || true; }
trap 'recover "$@"' ERR
for host in web-server gateway; do
  compose "$@" run --rm --no-deps -T --user root --entrypoint sh "$host" -c '
    python /opt/enterprise-migrate-plugins.py &&
    chown -R app:app /home/app/.jiuwenswarm/profile/application_plugins/kb-manager
  '
done
compose "$@" up -d --no-deps --wait web-server gateway agentserver
trap - ERR
