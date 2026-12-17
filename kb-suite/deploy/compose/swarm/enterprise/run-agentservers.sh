#!/usr/bin/env bash
set -eu
umask 0002
case "${KBS_AGENTSERVER_INSTANCES:-1}" in
    1|2) ;;
    *) echo 'KBS_AGENTSERVER_INSTANCES must be 1 or 2' >&2; exit 2 ;;
esac
python /src/jiuwenswarm/docker/jiuwenswarm-ee/update_conf.py
if [ "${KBS_AGENTSERVER_INSTANCES:-1}" = 1 ]; then
    exec jiuwenswarm-agentserver
fi

children=()
stop_all() {
    trap - TERM INT EXIT
    for child in "${children[@]}"; do
        kill -TERM "$child" 2>/dev/null || true
    done
    wait || true
}
trap stop_all EXIT
trap 'exit 0' INT TERM
for index in 0 1; do
    JIUWENSWARM_RUNTIME_INSTANCE="agentserver-$index" \
    AGENT_SERVER_PORT=$((18092 + index)) AGENT_HTTP_PORT=$((8766 + index)) \
        jiuwenswarm-agentserver &
    children+=("$!")
done
wait -n || true
echo 'AgentServer exited unexpectedly; restarting the execution pair' >&2
exit 1
