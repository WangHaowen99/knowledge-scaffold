#!/usr/bin/env bash
# Start one knowledge-plane service with the official Lite functions on Linux.
set -euo pipefail
integration_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${IDENTITY_FEDERATION_ONLY:-false}" in
  true|false) ;;
  *) echo "IDENTITY_FEDERATION_ONLY expects true or false" >&2; exit 2 ;;
esac
umask 077
: "${LITE_WORK:?Use prepare_lite.py first}" "${LITE_PYTHON:?Set the Python path of the Lite environment}"
[[ $LITE_WORK =~ ^/[a-zA-Z0-9_./-]+$ && $LITE_PYTHON =~ ^/[a-zA-Z0-9_./-]+$ && -x $LITE_PYTHON ]] || exit 2
cd "$LITE_WORK"
export BIND_HOST=127.0.0.1
RUN_DIR="$LITE_WORK/run"
REPO_RUNTIME="$RUN_DIR/repos/agent-runtime"
REPO_JIUWENCLAW="$RUN_DIR/repos/jiuwenswarm"
REPO_GATEWAY="$RUN_DIR/repos/agent-gateway"
DATA_DIR="$RUN_DIR/data"
LOG_DIR="$RUN_DIR/logs"
PID_DIR="$RUN_DIR/pids"
PORT_IDENTITY=28770 PORT_MANAGER=28765 PORT_MANAGER_WEB=29004
PORT_GATEWAY_WEB=29000 PORT_USER_WEB=29012 PORT_USER_BACKEND=29013
PORT_GATEWAY_TUI=29001 PORT_RUNTIME=28091 PORT_MOCK_LLM=28501 PORT_USERWEB_STUB=29002
VENV_IDENTITY_PY="$LITE_PYTHON" VENV_MANAGER_PY="$LITE_PYTHON" VENV_JIUWENCLAW_PY="$LITE_PYTHON"
VENV_GATEWAY_PY="$LITE_PYTHON" VENV_RUNTIME_PY="$LITE_PYTHON"
[[ ! -e deploy/jiuwenswarm-ee-lite/.env.custom ]] || exit 2
# Ignore ambient upstream development overrides so every service uses the staged sources.
MODE=product
source deploy/jiuwenswarm-ee-lite/lib/process.sh
source "$ROOT/lib/services.sh"
control="$RUN_DIR/repos/control-plane"
IDENTITY_CENTER_DIR="$control/applications/manager/identity_center"
MANAGER_SERVER_DIR="$control/applications/manager/manager_server"
MANAGER_WEB_DIST="$control/applications/manager/manager_web/dist"
e2a_dir="$RUN_DIR/repos/agent-protocol/e2a-python-sdk"
[[ -d "$e2a_dir" ]] || e2a_dir="$RUN_DIR/repos/agent-protocol/openjiuwen-e2a"
control_common="$control/foundation:$control/service:$control/management:$e2a_dir"
common="$REPO_RUNTIME/foundation:$REPO_RUNTIME/service:$REPO_RUNTIME/management:$e2a_dir"
PP_MANAGER="$MANAGER_SERVER_DIR/src:$control/applications/manager:$control_common"
export MANAGER_LOCAL_DEV=true MANAGER_DEV_OFFLINE=true MANAGER_WEB_IDP_TARGET="$IDENTITY_URL"
export PYTHONPATH="$REPO_JIUWENCLAW:$REPO_GATEWAY:$common:$RUN_DIR/repos/agent-core:$RUN_DIR/repos/agent-memory:$RUN_DIR/repos/computer-use"
export JIUWENSWARM_TRUST_MODE=on JIUWENSWARM_TRUST_LOCAL_URL="$USER_BACKEND_URL"
export JIUWENSWARM_TRUST_STATE_DIR="$DATA_DIR/trust"
export SWARM_TRUST_URL="$USER_BACKEND_URL"
export AGENT_GATEWAY_HOME="$DATA_DIR/gateway_home" AGENT_SERVER_PORT=29014
export JIUWENSWARM_DATA_DIR="$DATA_DIR/swarm" NAMESPACE=knowledge-lite
export PYTHONNOUSERSITE=1 OTEL_SDK_DISABLED=true
export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
check_plugin() {
    "$LITE_PYTHON" - "$GATEWAY_URL" <<'PY'
import json
import sys
import urllib.request

client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with client.open(sys.argv[1] + "/api/application-plugins", timeout=5) as response:
    plugins = json.load(response)["plugins"]
if not any(p.get("plugin_id") == "kb-manager" and p.get("enabled") and p.get("entry_url") for p in plugins):
    sys.exit("kb-manager is unavailable. Check gateway.log for extension load errors.")
print("kb-manager ready")
PY
}
case "${1:-}" in
  status)
    result=0
    while IFS='|' read -r _ name port probe
    do
        [[ $name == mock_llm ]] && continue
        if curl -fsS --max-time 5 -o /dev/null "http://127.0.0.1:$port$probe"; then
            echo "$name $port ready"
            if [[ $name == gateway ]]; then
                check_plugin || result=1
            fi
        else
            echo "$name $port unavailable" >&2
            result=1
        fi
    done < <(_status_specs)
    exit "$result"
    ;;
  identity)
    : "${IDENTITY_ADMIN_PASSWORD:?Set the test administrator password}" "${IDENTITY_KNOWLEDGE_MEMBERSHIP_KEY:?Missing membership key}"
    export PYTHONPATH="$IDENTITY_CENTER_DIR/src:$control_common"
    ;;
  manager|manager_web)
    export PYTHONPATH="$PP_MANAGER"
    ;;
  views)
    [[ -f $MANAGER_DB_FILE ]] || exit 1
    provision_views
    exit 0
    ;;
  runtime)
    export PYTHONPATH="$REPO_RUNTIME/applications/agent_runtime/src:$PYTHONPATH:$RUN_DIR/runtime-deps"
    mkdir -p "$DATA_DIR/agentserver_pods"
    ;;
  gateway)
    : "${KB_SERVICE_URL:?Set kb-gateway URL}" "${KBS_PLUGIN_KEY:?Set the plugin key}"
    export PYTHONPATH="$PYTHONPATH:$RUN_DIR/gateway-deps"
    export AGENT_GATEWAY_DATA_DIR="$DATA_DIR/gateway_workspace"
    [[ -f "$AGENT_GATEWAY_DATA_DIR/profile/application_plugins/kb-manager/frontend/dist/index.html" ]] || exit 2
    ;;
  user_backend|user_web)
    if [[ $1 == user_web ]]; then
        "$LITE_PYTHON" -B "$integration_dir/federation/lite_login.py" "$USER_WEB_DIST/index.html" "${IDENTITY_FEDERATION_ONLY:-false}"
    fi
    # Keep short-lived login codes out of the proxy's request log.
    export UVICORN_ACCESS_LOG=false
    mkdir -p "$DATA_DIR/${1}_workspace"
    ;;
  *) echo "Expected identity, manager, views, runtime, gateway, manager_web, user_backend, user_web or status" >&2
     exit 2 ;;
esac

while IFS='|' read -r _ name port probe
do
    [[ $name == "$1" ]] || continue
    "$LITE_PYTHON" -c 'import socket,sys
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", int(sys.argv[1])))' "$port"
    "start_$name"
    wait_http "http://127.0.0.1:$port$probe" 35 "$name" || exit 1
    if [[ $name == gateway ]]; then
        check_plugin
    fi
    exit 0
done < <(_status_specs)
exit 1
