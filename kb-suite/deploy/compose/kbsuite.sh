#!/usr/bin/env bash
# Manage the kb-suite stack with Docker Compose.
#
# ==============================================================================
# 【AI Agent 执行须知 / NOTICE FOR AI AGENTS】
# 如果由 AI Agent（自动编程助手 / 运维 Agent）执行本脚本构建或部署：
#   1. 必须先停下来向用户逐项询问并确认所有交互输入参数，包括：
#      - 登录认证方式（--auth / KBS_AUTH_MODE：local / oauth2 / oauth2-demo）
#      - 是否开启知识权限栈（--authz / --no-authz）与知识库后端（--backends：dap / weknora / dap,weknora）
#      - 访问主机名或 IP、服务端口、若选 oauth2 的 connections.json 路径或连接字段
#      - 模型接口地址（KBS_LLM_BASE_URL）、密钥（KBS_LLM_API_KEY）与对话/向量模型名
#   2. 严禁 Agent 未经用户明确确认，直接按默认值、通过环境变量或管道/重定向静默部署。
#   3. 仅当用户明确提供了 --config 配置文件路径时才允许传入，严禁 AI Agent 自行拼接 --config 文件绕过用户交互确认。
# ==============================================================================
#
#   ./kbsuite.sh            start the enterprise platform, engines and DA knowledge authorization by default
#   ./kbsuite.sh build      build kb-gateway + adapters, OJW-Knora, plugin frontend and Swarm (default release 0.2.8)
#   ./kbsuite.sh build-plugin      plugin pages only (frontend/dist, picked up on the next swarm restart)
#   ./kbsuite.sh build-da          DA-java from agent-core-java / agent-runtime-java develop + agent-solution common
#   ./kbsuite.sh build-lf          Loop Forest service (needs build-da's Maven artifacts)
#   ./kbsuite.sh build-swarm       plugin pages + Swarm release image (workswarm from PyPI, default 0.2.8, with the DA harness provider)
#   ./kbsuite.sh build-enterprise  build identity, management, execution and both web interfaces
#   ./kbsuite.sh bootstrap-enterprise-authz  prepare credentials for an external knowledge permission bundle
#   ./kbsuite.sh build-manager     build the management backend and console only
#   ./kbsuite.sh build-gateway     kb-gateway and the WeKnora / DA / OJW knowledge adapters
#   ./kbsuite.sh build-auth        kb-auth, the login in front of Swarm (used with KBS_TRUST_MODE=on)
#   ./kbsuite.sh add-user NAME [admin]  add a ks-auth account (or reset its password) for the login; asks for the
#                                  password without echo; admin also makes the user kb-admin and swarm-admin
#   ./kbsuite.sh build-dap         platform knowledge service and its database image, from agent-solution
#   ./kbsuite.sh build-ojw         OJW-Knora from OJW_KNORA_URL / OJW_KNORA_BRANCH (dev) and its adapter
#   ./kbsuite.sh trust-jwks [output-file]  export the running enterprise stack public JWKS
#   ./kbsuite.sh plan       preview enterprise service changes without installing or building
#   ./kbsuite.sh rollback   restore the preceding successful built-in enterprise deployment
#   ./kbsuite.sh up         same as no arguments; waits for both enterprise consoles
#   ./kbsuite.sh up-weknora        start only the WeKnora backend and set it up for the adapter
#   ./kbsuite.sh up-dap            start the DA knowledge pipeline on the platform knowledge service (needs build-dap)
#   ./kbsuite.sh up-ojw            start only the OJW backend; build its missing images automatically
#   ./kbsuite.sh build-onto        the ontology-package agents' services: onto-hub, onto-data, modeling-adapter, consumer-adapter
#   ./kbsuite.sh build-onto-upstream [name...]  what they drive: ks-auth knowledge-hub onto-modeling connector-gateway
#                                  ks-consumer jiuwenbox eval-service (default all; sources in sources.sh)
#   ./kbsuite.sh bootstrap-onto    write onto.env and onto-federation.json (up-onto does it too; needs the ks-auth image)
#   ./kbsuite.sh up-onto           start profile onto next to the running stack (after up)
#   ./kbsuite.sh seed-onto         demo databases, the demo package and the demo connectors (sets KBS_ONTO_DEMO=on)
#   ./kbsuite.sh status | stop | down   enterprise status or non-destructive stop
#   KBS_EDITION=release ./kbsuite.sh up   legacy single-container release only
#
# First launch prepares enterprise configuration and prompts for the model endpoint and key.
#
# Source code comes from this repository and from agent-solution (DA-java, Loop Forest, the platform
# knowledge service and its schema) and OJW-Knora, fetched from the remote repositories sources.sh lists;
# no local clone is needed. DA-java also fetches agent-core-java and agent-runtime-java, which are not on a
# Maven repository yet; build-enterprise uses the fixed enterprise sources. Used as released: the WeKnora images
# (wechatopenai/weknora-app, weknora-docreader; WEKNORA_VERSION, default latest) and Swarm from PyPI (workswarm==SWARM_TAG).
#
# KBS_PROJECT (default kb-suite) and the *_PORT variables in compose.yaml run a
# second stack next to the first; give it its own KBS_SECRETS_DIR as well.
#
# Secrets live in $KBS_SECRETS_DIR (default ~/.config/kb-suite), never in git:
#   secrets.env  KBS_LLM_BASE_URL, KBS_LLM_API_KEY, KBS_RERANK_URL,
#                SWARM_API_BASE, SWARM_API_KEY, DA_ENGINE_SECRET; for profile onto also KBS_ANTHROPIC_BASE_URL,
#                KBS_ANTHROPIC_AUTH_TOKEN, KBS_ANTHROPIC_MODEL (onto-modeling's stable engine) and optionally
#                KBS_ONTO_LLM_MODEL, KBS_CONSUMER_LLM_MODEL, KBS_EVAL_JUDGE_MODEL (all default qwen-plus)
#   keys.env     written by `bootstrap`: KBS_PLUGIN_KEY, KBS_MCP_KEY, KBS_DA_KEY
#   gateway.env  generated: KBGW_WEKNORA_ADAPTER_KEY, KBGW_DAP_ADAPTER_KEY, KBGW_OJW_ADAPTER_KEY (gateway -> adapters)
#   weknora.env  generated passwords; `up-weknora` adds WEKNORA_API_KEY and the model ids
#   da-platform.env  generated: DAP_DB_PASSWORD; set DAP_MINERU_ENABLED=true, DAP_MINERU_API_URL and
#                DAP_EXTRA_FILE_TYPES yourself when a MinerU of your own is available
#   onto.env     written by up-onto (bootstrap-onto): the keys and passwords of profile onto, mode 600;
#                onto-federation.json next to it is ks-auth's token exchange (client secrets as SHA-256 only);
#                with KBS_TRUST_MODE=on `up` writes ks-auth's part of both (KSAUTH_*) already
#   deploy.env   optional, not secret: SWARM_TAG, KB_PLUGINS_SRC (where build-plugin stages the plugins),
#                KBS_TRUST_MODE, KBS_ONTO_DEMO, and the source URLs, branches and pinned commits of sources.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
export KBS_SECRETS_DIR="${KBS_SECRETS_DIR:-$HOME/.config/kb-suite}"
SECRETS="$KBS_SECRETS_DIR/secrets.env"

ENV_FILES=(secrets.env gateway.env weknora.env da-platform.env onto.env deploy.env)

compose() {
  local args=() name
  for name in "${ENV_FILES[@]}"; do
    [ -f "$KBS_SECRETS_DIR/$name" ] && args+=(--env-file "$KBS_SECRETS_DIR/$name")
  done
  if trust_on; then args+=(--profile trust); fi
  # once profile onto is bootstrapped kb-gateway also takes onto-hub's and the kb-onto plugin's keys
  # (onto.env alone may hold only ks-auth's secrets, written for the login)
  if grep -q '^KBS_ONTOHUB_KEY=' "$KBS_SECRETS_DIR/onto.env" 2>/dev/null; then
    export KBS_GATEWAY_ONTO_KEYS=";ontohub=KBS_ONTOHUB_KEY:retrieve;ontoplugin=KBS_ONTOPLUGIN_KEY:retrieve"
  fi
  docker compose -p "$PROJECT" "${args[@]}" -f "$HERE/compose.yaml" "$@"
}
compose_all() { compose --profile weknora --profile da-platform --profile ojw --profile onto "$@"; }

# gen_env FILE VAR... : add a random value for each VAR not yet in FILE (mode 600)
gen_env() {
  local file="$KBS_SECRETS_DIR/$1" var value
  shift
  (umask 077 && touch "$file") && chmod 600 "$file"
  for var in "$@"; do
    if ! grep -q "^$var=." "$file"; then
      value="$(openssl rand -hex 16)"
      # Match WeKnora's password policy: 8-32 chars, at least one letter and one number.
      if [ "$cmd" = bootstrap-enterprise-authz ] && [ "$var" = WEKNORA_ADMIN_PASSWORD ]; then
        value="Aa1!$(openssl rand -hex 12)"
      fi
      printf '%s=%s\n' "$var" "$value" >>"$file"
    fi
  done
}

# env_export FILE VAR... : export each VAR that FILE sets, read the way Compose reads an
# env file rather than run as shell (values may contain $, &, ; or spaces): optional
# "export " prefix, quoted values taken inside the quotes, " #" starts a comment otherwise.
env_export() {
  local file="$1" var line
  shift
  for var in "$@"; do
    line="$(tr -d '\r' <"$file" | grep -E "^(export[[:space:]]+)?$var=" | tail -n 1)" || continue
    line="${line#*=}"
    case "$line" in
      \"*) line="${line#\"}"; line="${line%%\"*}" ;;
      \'*) line="${line#\'}"; line="${line%%\'*}" ;;
      *) line="${line%% #*}"; line="${line%"${line##*[![:space:]]}"}" ;;
    esac
    export "$var=$line"
  done
}

# deploy.env settings read before any command dispatch: project names and ports are needed by
# both the legacy Compose path and the enterprise launcher (platform and knowledge projects
# must agree on network names). Environment and command-line options still take priority.
DEPLOY_ENV_SETTINGS=(
  KBS_PROJECT KBS_ENTERPRISE_PROJECT DOCKER_DEFAULT_PLATFORM KBS_PYPI_INDEX
  KBS_AUTH_MODE KBS_KNOWLEDGE_AUTHZ IDENTITY_FEDERATION_ONLY KBGW_AUTHZ_MODE
  KBS_USER_PORT KBS_MANAGER_PORT KBS_WEB_BIND KBS_PUBLIC_HOST KBS_DEMO_IDP_PORT KBS_ALLOWED_HOSTS
  IDENTITY_DESKTOP_SERVER_ORIGIN
  KBS_PRIVATE_SKILLHUB KBS_SKILLHUB_PORT KBS_SKILLHUB_ORIGIN KBS_SKILLHUB_BIND KBS_SKILLHUB_ARCHIVE KBS_SKILLHUB_BACKEND_IMAGE
  KBS_APT_MIRROR KBS_PGDG_MIRROR
  KBS_SKILLHUB_FRONTEND_IMAGE KBS_SKILLHUB_STORAGE_IMAGE KBS_S3_IMAGE KBS_MINERU_SSRF_ALLOW KBS_KNOWLEDGE_BACKENDS KBS_EDGE_BIND KBS_EDGE_HOSTS
  KBS_EDGE_PORT KBS_EDGE_CONF KBGW_PORT DA_ENGINE_PORT LF_ENGINE_PORT
  KBS_AUTHZ_CONSOLE_PORT KBS_AUTHZ_ADMIN_PORT ONTOHUB_PORT ONTODATA_PORT
  KBS_START_TIMEOUT KBS_DOCKER_DATA_DIR KBS_SOURCE_CACHE KBS_OFFLINE_SOURCES WORK_ORIGIN KBS_AGENTSERVER_INSTANCES
)
load_deploy_env() {
  local overwrite="${1:-0}" setting
  [ -f "$KBS_SECRETS_DIR/deploy.env" ] || return 0
  for setting in "${DEPLOY_ENV_SETTINGS[@]}"; do
    if [ "$overwrite" = 1 ] || [ -z "${!setting+x}" ]; then
      env_export "$KBS_SECRETS_DIR/deploy.env" "$setting"
    fi
  done
}
load_deploy_env 0
# Default package mirrors for networks where upstream pypi.org / apt.postgresql.org are slow or
# unreachable (deploy.env / environment above override them).
: "${KBS_PYPI_INDEX:=https://pypi.tuna.tsinghua.edu.cn/simple}"
: "${KBS_PGDG_MIRROR:=http://mirrors.aliyun.com/postgresql/repos/apt}"
: "${KBS_APT_MIRROR:=http://mirrors.huaweicloud.com}"
export KBS_PYPI_INDEX KBS_PGDG_MIRROR KBS_APT_MIRROR

PROJECT="${KBS_PROJECT:-kb-suite}"
export KBS_PROJECT="$PROJECT"


# First built-in enterprise install (or explicit --reconfigure): run the shared interactive/config
# setup wizard before start.py so online and offline installs collect the same settings and persist deploy.env.
# 【AI Agent 执行须知】若由 AI Agent 触发首次部署，必须先向用户逐项确认上述认证方式、权限开关、
# 知识库后端、connections.json 以及模型地址/密钥，不允许 Agent 绕过交互或自行拼接 --config 静默部署。
prompt_enterprise_modes() {
  [ ! -e "$KBS_SECRETS_DIR/enterprise-start.json" ] && [ ! -e "$KBS_SECRETS_DIR/enterprise/deploy" ] || return 0
  [ -z "${KBS_OFFLINE_BUNDLE:-}" ] || return 0
  local has_config=0 has_reconfigure=0
  [ -n "${KBS_DEPLOY_CONFIG:-}" ] && has_config=1
  case "${KBS_RECONFIGURE:-}" in
    1|true|yes|on|TRUE|YES|ON) has_reconfigure=1 ;;
  esac
  if [ "$has_config" = 0 ] && [ "$has_reconfigure" = 0 ] && [ ! -t 0 ]; then
    return 0
  fi
  if [ ! -f "$HERE/swarm/enterprise/setup_wizard.py" ]; then
    [ "$has_config" = 0 ] && [ "$has_reconfigure" = 0 ] || { echo 'Missing setup_wizard.py for --config / --reconfigure' >&2; exit 1; }
    return 0
  fi
  "$python_bin" -B "$HERE/swarm/enterprise/setup_wizard.py" --online "$KBS_SECRETS_DIR"
  load_deploy_env 1
  PROJECT="${KBS_PROJECT:-kb-suite}"
  export KBS_PROJECT="$PROJECT"
}

trust_on() { [ "${KBS_TRUST_MODE:-off}" = on ]; }

# login and the trust layer need a Swarm with the trust patch, kb-auth and ks-auth (who may log in)
require_trust() {
  trust_on || return 0
  [ -n "${KBS_COMPAT_SWARM_IMAGE:-}" ] || {
    echo 'Legacy trust requires an existing compatible KBS_COMPAT_SWARM_IMAGE. For development use swarm/enterprise/README.md.' >&2
    exit 1
  }
  docker image inspect kb-suite/kb-auth:"${KBAUTH_TAG:-dev}" >/dev/null 2>&1 ||
    { echo "kb-suite/kb-auth:${KBAUTH_TAG:-dev} missing (run ./kbsuite.sh build-auth)" >&2; exit 1; }
  docker image inspect "$(onto_image ks-auth)" >/dev/null 2>&1 ||
    { echo "$(onto_image ks-auth) missing (run ./kbsuite.sh build-onto-upstream ks-auth)" >&2; exit 1; }
}

build_auth() { docker build -t kb-suite/kb-auth:"${KBAUTH_TAG:-dev}" "$ROOT/service/kb-auth"; }

# A login account in ks-auth (onto/account.py: created, or its password, role and email updated).
# The password is read without echo and handed over in the environment, never on a command line.
add_user() {
  local name="${1:-}" role="user" email="" password arg
  shift || true
  while [ "$#" -gt 0 ]; do
    arg="$1"; shift
    case "$arg" in
      admin|user) role="$arg" ;;
      --email) email="${1:-}"; shift || true ;;
      --email=*) email="${arg#--email=}" ;;
      *@*) email="$arg" ;;
      *) echo "usage: ./kbsuite.sh add-user NAME [user|admin] [--email EMAIL]" >&2; exit 1 ;;
    esac
  done
  [ -n "$name" ] || { echo "usage: ./kbsuite.sh add-user NAME [user|admin] [--email EMAIL]" >&2; exit 1; }
  [ -f "$ONTO_ENV" ] && grep -q '^KSAUTH_ADMIN_TOKEN=' "$ONTO_ENV" ||
    { echo "ks-auth is not set up yet: KBS_TRUST_MODE=on ./kbsuite.sh up" >&2; exit 1; }
  read -r -s -p "Password for $name (not echoed): " password && echo
  (env_export "$ONTO_ENV" KSAUTH_ADMIN_TOKEN &&
    ONTO_ACCOUNT_PASSWORD="$password" && export ONTO_ACCOUNT_PASSWORD &&
    docker run --rm --network "${PROJECT}_default" -v "$HERE/onto/account.py:/account.py:ro" \
      -e KSAUTH_URL=http://ks-auth:5056 -e KSAUTH_ADMIN_TOKEN -e ONTO_ACCOUNT_PASSWORD -e ONTO_ACCOUNT="$name" \
      -e ONTO_ACCOUNT_ROLE="$role" -e ONTO_ACCOUNT_EMAIL="$email" "$(onto_image ks-auth)" python /account.py)
}

print_auth_hint() {
  local port="${SWARM_PORT:-5199}" caps
  caps="$(docker exec "$PROJECT-kb-auth-1" python -c \
    'import urllib.request, json; d=json.loads(urllib.request.urlopen("http://ks-auth:5056/capabilities", timeout=3).read()); print("1" if d.get("needs_setup") else "0")' \
    2>/dev/null)" || return 0
  if [ "$caps" = "1" ]; then
    cat <<EOF

========================================================================
首次部署尚未创建管理员账号：
  1. 在浏览器打开 http://<host>:${port}/auth/setup 创建首个管理员
  2. 或在命令行创建：./kbsuite.sh add-user <用户名> admin
  （访问 /auth/login 时也会自动引导到初始化页面）
========================================================================
EOF
  fi
}

require_secrets() {
  [ -f "$SECRETS" ] || { echo "missing $SECRETS (see deploy/compose/README.md)" >&2; exit 1; }
}

wait_healthy() {
  local svc="$1" i
  for i in $(seq 1 60); do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' "$PROJECT-$svc-1" 2>/dev/null)" = "healthy" ]; then
      return 0
    fi
    sleep 2
  done
  echo "$svc did not become healthy" >&2
  return 1
}

build_plugin() {
  # 产物连同插件后端一起放到 $KB_PLUGINS_SRC（默认仓库里的 plugin 目录），swarm 从那里只读挂载；
  # 线上用发布快照目录、测试栈用自己的目录，重建一边的页面不会改到另一边。
  local repo="$ROOT/swarm-kb-plugin/plugin" out="${KB_PLUGINS_SRC:-$ROOT/swarm-kb-plugin/plugin}"
  case "$out" in /*) ;; *) out="$HERE/$out" ;; esac
  mkdir -p "$out"
  out="$(cd "$out" && pwd)"
  if [ "$out" != "$repo" ]; then
    mkdir -p "$out/kb-manager"
    cp "$repo/kb-manager/"*.py "$repo/kb-manager/extension.yaml" "$out/kb-manager/"
  fi
  local src mount_out
  src="$(docker_host_path "$ROOT/swarm-kb-plugin")"
  mount_out="$(docker_host_path "$out")"
  MSYS_NO_PATHCONV=1 docker run --rm -v "$src:/src:ro" -v "$mount_out:/out" \
    "${KBS_PLUGIN_NODE_IMAGE:-node:22-slim}" sh -c "
    mkdir -p /work && tar -C /src/frontend --exclude=node_modules --exclude=dist -cf - . | tar -C /work -xf - && cd /work &&
    npm ci --registry=https://registry.npmmirror.com --no-audit --no-fund --loglevel=error &&
    npx tsc --noEmit &&
    npx vite build --outDir /out/kb-manager/frontend/dist --emptyOutDir &&
    chown -R $(id -u):$(id -g) /out/kb-manager"
}

bootstrap() {
  gen_env keys.env KBS_PLUGIN_KEY KBS_MCP_KEY KBS_DA_KEY
}

bootstrap_weknora() {
  gen_env gateway.env KBGW_WEKNORA_ADAPTER_KEY
  gen_env weknora.env WEKNORA_DB_PASSWORD WEKNORA_REDIS_PASSWORD WEKNORA_AES_KEY WEKNORA_JWT_SECRET WEKNORA_ADMIN_PASSWORD
}

# Only the retired services in this Compose project are removed on upgrade.
# Leave named volumes and other profiles alone.
retire_old_backend() {
  local service id ids
  for service in kbs-api kbs-worker kbs-docreader kbs-postgres; do
    ids="$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" \
      --filter "label=com.docker.compose.service=$service")"
    for id in $ids; do docker rm -f "$id" >/dev/null; done
  done
}

load_sources() {
  # where the sources come from (sources.sh): the environment first, then deploy.env, then the defaults
  # shellcheck source=sources.sh
  . "$HERE/sources.sh"
  if [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
    for setting in "${SOURCE_SETTINGS[@]}"; do
      [ -n "${!setting+x}" ] || env_export "$KBS_SECRETS_DIR/deploy.env" "$setting"
    done
  fi
  source_defaults
}

validate_auth() {
  case "$1" in
    local|oauth2|oauth2-demo) ;;
    *) echo '--auth / KBS_AUTH_MODE requires local, oauth2 or oauth2-demo' >&2; exit 1 ;;
  esac
}

# Global switches may precede or follow the command and service names.
remaining=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --auth)
      [ "$#" -ge 2 ] || { echo '--auth requires local, oauth2 or oauth2-demo' >&2; exit 1; }
      validate_auth "$2"
      export KBS_AUTH_MODE="$2"; shift 2 ;;
    --auth=*) validate_auth "${1#--auth=}"; export KBS_AUTH_MODE="${1#--auth=}"; shift ;;
    --authz) export KBS_KNOWLEDGE_AUTHZ=on; shift ;;
    --no-authz) export KBS_KNOWLEDGE_AUTHZ=off; shift ;;
    --backends)
      [ "$#" -ge 2 ] || { echo '--backends requires dap, weknora or dap,weknora' >&2; exit 1; }
      export KBS_KNOWLEDGE_BACKENDS="$2"; shift 2 ;;
    --backends=*) export KBS_KNOWLEDGE_BACKENDS="${1#--backends=}"; shift ;;
    --config)
      [ "$#" -ge 2 ] || { echo '--config requires a configuration file path' >&2; exit 1; }
      export KBS_DEPLOY_CONFIG="$2"; shift 2 ;;
    --config=*)
      [ -n "${1#--config=}" ] || { echo '--config requires a configuration file path' >&2; exit 1; }
      export KBS_DEPLOY_CONFIG="${1#--config=}"; shift ;;
    --reconfigure)
      export KBS_RECONFIGURE=1; shift ;;
    *) remaining+=("$1"); shift ;;
  esac
done
set -- "${remaining[@]}"
if [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
  # Reject the obsolete setting even when a replacement is also present.
  env_export "$KBS_SECRETS_DIR/deploy.env" KBS_LOGIN_MODE
fi
if [ "${KBS_LOGIN_MODE+x}" ]; then
  echo 'KBS_LOGIN_MODE is retired; use --auth or KBS_AUTH_MODE: local, oauth2, oauth2-demo' >&2
  exit 1
fi
if [ "${KBS_AUTH_MODE+x}" ]; then
  case "$KBS_AUTH_MODE" in
    local|oauth2|oauth2-demo) ;;
    *) echo '--auth / KBS_AUTH_MODE requires local, oauth2 or oauth2-demo' >&2; exit 1 ;;
  esac
fi
if [ "${KBS_KNOWLEDGE_BACKENDS+x}" ]; then
  case "$KBS_KNOWLEDGE_BACKENDS" in
    dap|weknora|dap,weknora) ;;
    *) echo '--backends / KBS_KNOWLEDGE_BACKENDS requires dap, weknora or dap,weknora' >&2; exit 1 ;;
  esac
fi
cmd="${1:-up}"
if [ "$#" -gt 0 ]; then shift; fi
python_bin="${PYTHON:-python3}"
if [ -z "${PYTHON:-}" ] && { [ -n "${MSYSTEM:-}" ] || ! command -v python3 >/dev/null; }; then
  python_bin=python
fi
# The native enterprise launcher needs tarfile data filters (Python 3.11.4+); fail before any build.
check_enterprise_python() {
  "$python_bin" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11, 4) else 1)' 2>/dev/null && return 0
  echo "需要 Python 3.11.4 或更高版本（$python_bin 为 $("$python_bin" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))' 2>/dev/null || echo 未知)）；请设置 PYTHON 指向合适的解释器后重试" >&2
  exit 1
}
# The native enterprise bundle is separate from the legacy one-container release.
# Dispatch before reading legacy trust and image settings from deploy.env.
case "$cmd" in
  trust-jwks)
    if [ -f "$KBS_SECRETS_DIR/deploy.env" ] && [ -z "${KBS_ENTERPRISE_PROJECT+x}" ]; then
      env_export "$KBS_SECRETS_DIR/deploy.env" KBS_ENTERPRISE_PROJECT
    fi
    exec "${PYTHON:-python3}" -B "$HERE/swarm/enterprise/trust_jwks.py" "$@" ;;
  up|plan|rollback|status|stop|down|logs|restart|configure-login)
    if [ "${KBS_EDITION:-enterprise}" != release ]; then
      [ "${KBS_EDITION:-enterprise}" = enterprise ] || { echo 'KBS_EDITION must be enterprise or release' >&2; exit 1; }
      if [ "$cmd" != logs ] && [ "$cmd" != restart ] && [ "$#" -ne 0 ]; then
        echo "Unexpected argument for $cmd" >&2; exit 1
      fi
      check_enterprise_python
      export PYTHON="$python_bin"
      [ "$cmd" != down ] || cmd=stop
      [ "$cmd" != up ] || prompt_enterprise_modes
      launcher=("$python_bin" -B "$HERE/swarm/enterprise/start.py" "$KBS_SECRETS_DIR")
      if [ ! -e "$KBS_SECRETS_DIR/enterprise-start.json" ] && [ ! -e "$KBS_SECRETS_DIR/enterprise/deploy" ]; then
        if [ -z "${KBS_OFFLINE_BUNDLE:-}" ] && { [ "$cmd" = up ] || [ "$cmd" = plan ]; }; then
          load_sources
          export KBS_BASH KBS_CACHE_PATH
          KBS_BASH="$(docker_host_path "$BASH")"
          KBS_CACHE_PATH="$(docker_host_path "$KBS_SOURCE_CACHE")"
        fi
        exec "${launcher[@]}" "$cmd" "$@"
      fi
      if [ "$cmd" = up ]; then
        plan="$("${launcher[@]}" plan)"
        while IFS= read -r dependency; do
          dependency="${dependency%$'\r'}"
          case "$dependency" in
            '') continue ;;
            build-da|build-lf|build-dap|build-ojw|build-gateway|build-enterprise|build-enterprise-plugins|build-enterprise-authz)
              echo "Preparing enterprise dependency: $dependency" >&2
              "$BASH" "$HERE/kbsuite.sh" "$dependency" ;;
            *) echo 'Unexpected enterprise build step' >&2; exit 1 ;;
          esac
        done <<< "$plan"
      fi
      exec "${launcher[@]}" "$cmd" "$@"
    fi
    ;;
esac
if [ -z "${SWARM_TAG+x}" ] && [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
  env_export "$KBS_SECRETS_DIR/deploy.env" SWARM_TAG
fi
if [ -z "${KBS_COMPAT_SWARM_IMAGE+x}" ] && [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
  env_export "$KBS_SECRETS_DIR/deploy.env" KBS_COMPAT_SWARM_IMAGE
fi
if [ -z "${KBS_TRUST_MODE+x}" ] && [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
  env_export "$KBS_SECRETS_DIR/deploy.env" KBS_TRUST_MODE
fi
if [ -z "${KBS_ONTO_DEMO+x}" ] && [ -f "$KBS_SECRETS_DIR/deploy.env" ]; then
  env_export "$KBS_SECRETS_DIR/deploy.env" KBS_ONTO_DEMO
fi
# shellcheck source=onto/onto.sh
. "$HERE/onto/onto.sh"
if trust_on; then
  # compose.yaml reads these: the gateway refuses plugin/MCP/DA key calls without a user, the edge asks kb-auth
  export KBS_GATEWAY_TRUST_MODE="${KBS_GATEWAY_TRUST_MODE:-required}"
  export KBS_EDGE_CONF="${KBS_EDGE_CONF:-./edge/nginx.trust.conf}"
  # profile onto: every call carries a delegation token, the adapters act as that user (ks-auth token exchange)
  export KBS_ONTO_TRUST_MODE=required KBS_ONTO_IDENTITY=exchange
else
  # profile onto without the trust layer: X-User-Id, and the adapters share one ks-auth account (demo only)
  export KBS_ONTO_TRUST_MODE=off KBS_ONTO_IDENTITY=static KBS_ONTO_STATIC_USER="$ONTO_ACCOUNT"
fi
# seed-onto: onto-hub imports the demo package into an empty registry
if [ "${KBS_ONTO_DEMO:-off}" = on ]; then export KBS_ONTO_SEED_DIR=/seed; fi
load_sources
swarm_release=0.2.8
case "${SWARM_TAG:-}" in
  "") ;;
  0.2.*) swarm_release="$SWARM_TAG" ;;
  *)
    case "$cmd" in
      build|build-swarm|up|restart|up-onto)
        echo 'The personal development image is retired. Use ./kbsuite.sh build-enterprise and swarm/enterprise/README.md.' >&2
        exit 1 ;;
    esac
    ;;
esac

build_swarm() {
  image_build -t "kb-suite/swarm:$swarm_release" --build-arg "WORKSWARM_VERSION=$swarm_release" \
    --build-context da-harness="$ROOT/harness/da-harness" "$HERE/swarm"
}

build_enterprise_authz() (
  set -euo pipefail
  local integration="$HERE/swarm/enterprise" work runtime files tag component
  work="$(mktemp -d)"
  trap 'rm -rf -- "$work"' EXIT
  tag="${KBS_AUTHZ_TAG:-knowledge}"
  runtime="$work/agent-runtime"
  files="$runtime/docker/jiuwenswarm-ee"
  bash "$integration/prepare_sources.sh" "$work/archives" --manager-only
  "${PYTHON:-python3}" -B "$integration/prepare_manager.py" --archives "$work/archives" --checkout "$runtime"
  image_build -f "$files/base/Dockerfile.base" -t "workswarm-enterprise/base:$tag" "$runtime"
  image_build -f "$files/base/Dockerfile.manager-server.base" --build-arg "BASE_IMAGE=workswarm-enterprise/base:$tag" \
    -t "workswarm-enterprise/manager-base:$tag" "$runtime"
  image_build -f "$files/Dockerfile.identity" --build-arg "BASE_IMAGE=workswarm-enterprise/base:$tag" \
    -t "workswarm-enterprise/identity:$tag" "$runtime"
  image_build -f "$files/Dockerfile.manager-server" --build-arg "BASE_IMAGE=workswarm-enterprise/manager-base:$tag" \
    -t "workswarm-enterprise/manager-server:$tag" "$runtime"
  image_build -f "$files/Dockerfile.manager-web" -t "workswarm-enterprise/manager-web:$tag" "$runtime"
  image_build -t "kb-suite/authz:$tag" "$ROOT/../authz"
  for component in kb-gateway authz-admin; do
    image_build -t "kb-suite/$component:$tag" "$ROOT/service/$component"
  done
)

# Standard images are derived from the same checked archives as the integration patches.
# No retired developer image or locally prepared native tag is required.
build_native() {
  local stage="$1" image="$2" extra=()
  case "$stage" in
    management|manager-web)
      if [ ! -d "$work/manager-sources" ]; then
        "$python_bin" -B "$integration/prepare_manager.py" --archives "$work/archives" \
          --checkout "$work/manager-sources"
      fi
      extra+=(--build-context "manager-sources=$work/manager-sources")
      ;;
  esac
  image_build -f "$integration/native/Dockerfile" --target "$stage" \
    --build-arg "PIP_INDEX_URL=${KBS_PYPI_INDEX}" \
    --build-arg "UV_DEFAULT_INDEX=${KBS_PYPI_INDEX}" \
    --label "$input_label" --label "org.workswarm.enterprise.role=$stage" \
    "${extra[@]}" --build-context "enterprise-sources=$work/archives" -t "$image" "$integration"
}

image_matches() {
  local role="$1" actual
  actual="$(docker image inspect --format '{{index .Config.Labels "org.workswarm.enterprise.inputs"}} {{index .Config.Labels "org.workswarm.enterprise.role"}}' \
    "workswarm-enterprise/$role:$tag" 2>/dev/null)" || return 1
  [ "${actual%$'\r'}" = "${input_label#*=} $role" ]
}

build_enterprise() (
  set -euo pipefail
  local integration="$HERE/swarm/enterprise" work tag python_bin plugin_dir input_label
  work="$(mktemp -d)"
  trap 'rm -rf -- "$work"' EXIT
  tag="${ENTERPRISE_TAG:-local}"
  python_bin="${PYTHON:-python3}"
  if [ -z "${PYTHON:-}" ] && { [ -n "${MSYSTEM:-}" ] || ! command -v python3 >/dev/null; }; then
    python_bin=python
  fi
  "$python_bin" -B "$integration/start.py" "$KBS_SECRETS_DIR" check-build-space
  plugin_dir="${KB_PLUGINS_SRC:-$ROOT/swarm-kb-plugin/plugin}"
  case "$plugin_dir" in /*) ;; *) plugin_dir="$HERE/$plugin_dir" ;; esac
  local role
  echo "[企业镜像] 正在准备源码归档（prepare_sources.sh）..."
  if selected execution || selected user-web; then
    bash "$integration/prepare_sources.sh" "$work/archives"
  else
    bash "$integration/prepare_sources.sh" "$work/archives" --manager-only
  fi
  local roles_to_build=() role_idx=0 role_total=0
  for role in management manager-web user-web execution; do
    selected "$role" && roles_to_build+=("$role")
  done
  role_total="${#roles_to_build[@]}"
  for role in "${roles_to_build[@]}"; do
    role_idx=$((role_idx + 1))
    input_label="$("$python_bin" -B "$integration/enterprise_images.py" "$role")"
    input_label="${input_label%$'\r'}"
    if image_matches "$role"; then
      echo "[企业镜像 $role_idx/$role_total] $role 命中本地缓存，跳过重建。"
      continue
    fi
    echo "[企业镜像 $role_idx/$role_total] 正在构建 workswarm-enterprise/$role:$tag ..."
    "$python_bin" -B "$integration/start.py" "$KBS_SECRETS_DIR" check-build-space
    case "$role" in
      management|manager-web) build_native "$role" "workswarm-enterprise/$role:$tag" ;;
      user-web)
        build_native user-web-base "workswarm-enterprise/user-web-base:$tag"
        echo "[企业镜像 $role_idx/$role_total] 正在编译前端（npm ci && npm run build，约 1-3 分钟）..."
        "$python_bin" "$integration/build_frontend.py" --archives "$work/archives" --checkout "$work/web"
        image_build -f "$integration/Dockerfile.user-web" --build-arg "NATIVE_IMAGE=workswarm-enterprise/user-web-base:$tag" \
          --build-context "frontend-dist=$work/web/jiuwenswarm/channels/web/frontend/dist" \
          --build-context "user-web-config=$work/web/docker/jiuwenswarm-ee" \
          --label "$input_label" --label org.workswarm.enterprise.role=user-web \
          -t "workswarm-enterprise/user-web:$tag" "$integration"
        ;;
      execution)
        build_native execution-base "workswarm-enterprise/execution-base:$tag"
        echo "[企业镜像 $role_idx/$role_total] 正在构建应用插件前端（build-plugin）..."
        build_plugin
        "$python_bin" -B "$integration/start.py" "$KBS_SECRETS_DIR" check-build-space
        image_build -f "$integration/Dockerfile.execution" --build-arg "NATIVE_IMAGE=workswarm-enterprise/execution-base:$tag" \
          --build-context "enterprise-sources=$work/archives" \
          --build-context "desktop-adapter=$ROOT/desktop-enterprise/server" \
          --build-context "da-harness=$ROOT/harness/da-harness" \
          --build-context "lf-harness=$ROOT/harness/lf-harness" \
          --build-context "application-plugins=$plugin_dir" \
          --build-context "swarm-onto-experts=$ROOT/swarm-onto-plugin/experts" \
          --label "$input_label" --label org.workswarm.enterprise.role=execution \
          -t "workswarm-enterprise/execution:$tag" "$integration"
        ;;
    esac
    echo "[企业镜像 $role_idx/$role_total] workswarm-enterprise/$role:$tag 构建完成。"
  done
)

# An explicit manual build still builds its whole group.
selected() { [ -z "${KBS_BUILD_TARGETS:-}" ] || [[ " $KBS_BUILD_TARGETS " == *" $1 "* ]]; }

build_gateway() {
  local extra_labels=()
  if [ -n "${KBS_BUILD_TARGETS:-}" ]; then
    if selected authz; then
      mapfile -t extra_labels < <(build_input_labels authz)
      image_build "${extra_labels[@]}" -t "kb-suite/authz:${KBS_BUILD_TAG:-knowledge}" "$ROOT/../authz"
    fi
    if selected authz-admin; then
      mapfile -t extra_labels < <(build_input_labels authz-admin)
      image_build "${extra_labels[@]}" -t "kb-suite/authz-admin:${KBS_BUILD_TAG:-knowledge}" "$ROOT/service/authz-admin"
    fi
  fi
  if selected kb-gateway; then
    mapfile -t extra_labels < <(build_input_labels kb-gateway)
    image_build "${extra_labels[@]}" -t kb-suite/kb-gateway:"${KBGW_TAG:-dev}" "$ROOT/service/kb-gateway"
  fi
  local adapter
  for adapter in weknora-adapter da-kb-adapter ojw-knora-adapter; do
    selected "$adapter" || continue
    mapfile -t extra_labels < <(build_input_labels "$adapter")
    image_build "${extra_labels[@]}" -t kb-suite/"$adapter":"${KBGW_TAG:-dev}" --build-context provider-kit="$ROOT/service/provider-kit" \
      "$ROOT/service/$adapter"
  done
}

up_weknora() {
  require_secrets
  bootstrap_weknora
  compose --profile weknora up -d weknora-postgres weknora-redis weknora-docreader weknora-app
  wait_healthy weknora-app
  (
    env_export "$SECRETS" KBS_LLM_BASE_URL KBS_LLM_API_KEY
    env_export "$KBS_SECRETS_DIR/weknora.env" WEKNORA_ADMIN_PASSWORD \
      WEKNORA_CHAT_MODEL WEKNORA_CHAT_BASE_URL WEKNORA_CHAT_API_KEY WEKNORA_CHAT_PROVIDER \
      WEKNORA_EMBED_MODEL WEKNORA_EMBED_BASE_URL WEKNORA_EMBED_API_KEY WEKNORA_EMBED_PROVIDER WEKNORA_EMBED_DIM
    compose run --rm --no-deps --user "$(id -u):$(id -g)" --entrypoint python \
      -v "$HERE/weknora/bootstrap.py:/bootstrap.py:ro" -v "$KBS_SECRETS_DIR:/secrets" \
      -e WEKNORA_URL=http://weknora-app:8080 -e WEKNORA_ADMIN_EMAIL=kbgw-owner@example.com \
      -e WEKNORA_ADMIN_PASSWORD -e KBS_LLM_BASE_URL -e KBS_LLM_API_KEY \
      -e WEKNORA_CHAT_MODEL -e WEKNORA_CHAT_BASE_URL -e WEKNORA_CHAT_API_KEY -e WEKNORA_CHAT_PROVIDER \
      -e WEKNORA_EMBED_MODEL -e WEKNORA_EMBED_BASE_URL -e WEKNORA_EMBED_API_KEY \
      -e WEKNORA_EMBED_PROVIDER -e WEKNORA_EMBED_DIM \
      kb-gateway /bootstrap.py /secrets/weknora.env
  )
  # the bootstrap account exists now; close self-registration
  grep -q '^WEKNORA_DISABLE_REGISTRATION=' "$KBS_SECRETS_DIR/weknora.env" ||
    echo "WEKNORA_DISABLE_REGISTRATION=true" >>"$KBS_SECRETS_DIR/weknora.env"
  compose --profile weknora up -d weknora-app weknora-adapter
  compose up -d --force-recreate kb-gateway
}

# The DeepAnalyze platform knowledge service as agent-solution carries it, and the database image with
# agent-solution's schema package from the same commit (dap/Dockerfile.postgres).
build_dap() (
  set -euo pipefail
  local commit short ctx
  commit="$(solution_commit)" || return 1
  short="${commit:0:9}"
  ctx="$(mktemp -d)"
  trap 'rm -rf -- "$ctx"' EXIT
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=false \
    export_source solution "$commit" "$ctx/src" "$SOLUTION_PLATFORM_DIR" "$SOLUTION_SCHEMA_DIR"
  # Do not silently downgrade when the solution mirror has not yet received the platform change.
  if ! grep -q 'parserSignal: AbortSignal' "$ctx/src/$SOLUTION_PLATFORM_DIR/packages/service-knowledge/src/da/services/processing-queue.ts"; then
    echo "agent-solution $short lacks document parser cancellation. Sync DeepAnalyze into $DA_SOLUTION_BRANCH before building." >&2
    return 1
  fi
  if selected da-platform-knowledge; then
    local extra_labels=()
    mapfile -t extra_labels < <(build_input_labels da-platform-knowledge)
    image_build -f "$ctx/src/$SOLUTION_PLATFORM_DIR/deploy/knowledge-service.Dockerfile" \
      "${extra_labels[@]}" \
      --label kb-suite.platform-source="agent-solution:$short" \
      -t kb-suite/da-platform-knowledge:"${KBS_BUILD_TAG:-$short}" \
      -t kb-suite/da-platform-knowledge:"${KBS_BUILD_TAG:-current}" "$ctx/src/$SOLUTION_PLATFORM_DIR"
  fi
  selected dap-postgres || exit 0
  mkdir -p "$ctx/pg"
  cp "$HERE/dap/Dockerfile.postgres" "$ctx/pg/Dockerfile"
  cp -r "$ctx/src/$SOLUTION_SCHEMA_DIR" "$ctx/pg/schema"
  # DAP_PG_BASE_IMAGE: a mirror, or an approved digest, of pgvector/pgvector:0.8.7-pg17;
  # DAP_APT_MIRROR: the Debian mirror the build installs from ("" keeps the image's own sources)
  local pg_labels=()
  mapfile -t pg_labels < <(build_input_labels dap-postgres)
  image_build ${DAP_PG_BASE_IMAGE:+--build-arg "PG_IMAGE=$DAP_PG_BASE_IMAGE"}     ${DAP_APT_MIRROR+--build-arg "APT_MIRROR=$DAP_APT_MIRROR"} \
    ${KBS_PGDG_MIRROR+--build-arg "PGDG_MIRROR=$KBS_PGDG_MIRROR"} \
    "${pg_labels[@]}" \
    --label kb-suite.schema-source="agent-solution:$short" \
    -t kb-suite/dap-postgres:"${KBS_BUILD_TAG:-$short}" -t kb-suite/dap-postgres:"${KBS_BUILD_TAG:-current}" "$ctx/pg"
)

up_dap() {
  require_secrets
  local image
  for image in "kb-suite/da-platform-knowledge:${DAP_TAG:-current}" "${DAP_PG_IMAGE:-kb-suite/dap-postgres:current}"; do
    docker image inspect "$image" >/dev/null 2>&1 || { echo "$image missing (run ./kbsuite.sh build-dap)" >&2; exit 1; }
  done
  gen_env gateway.env KBGW_WEKNORA_ADAPTER_KEY KBGW_DAP_ADAPTER_KEY
  gen_env da-platform.env DAP_DB_PASSWORD
  compose --profile da-platform up -d dap-postgres
  local psql=(compose --profile da-platform exec -T dap-postgres psql -U deepanalyze -d deepanalyze -v ON_ERROR_STOP=1 -tA)
  local i
  # pg_isready passes on the first start while the init server still refuses TCP; wait for a TCP connection
  for i in $(seq 1 60); do
    compose --profile da-platform exec -T dap-postgres pg_isready -h 127.0.0.1 -U deepanalyze -d deepanalyze >/dev/null 2>&1 && break
    sleep 2
  done
  # The platform creates no tables. A new database gets agent-solution's schema package, baked into the
  # database image; the package refuses a database that already has tables, so an existing one is kept.
  if [ "$("${psql[@]}" -c "SELECT to_regclass('public.settings') IS NOT NULL")" != t ]; then
    compose --profile da-platform exec -T -e PGUSER=deepanalyze -e PGDATABASE=deepanalyze dap-postgres \
      sh -c 'sh /opt/deepanalyze-schema/bootstrap-deepanalyze.sh' ||
      { echo "schema initialization failed (./kbsuite.sh logs dap-postgres)" >&2; exit 1; }
  fi
  (env_export "$SECRETS" KBS_LLM_BASE_URL KBS_LLM_API_KEY DA_KB_CHAT_MODEL DA_KB_EMBED_MODEL
   python3 "$HERE/dap/providers.py") | "${psql[@]}" >/dev/null
  # settings.mineru_config outranks the platform's MINERU_* variables: a row someone else wrote goes, so that
  # DAP_MINERU_* apply; the one kb-suite wrote (the MinerU setting saved on the knowledge-base page) stays
  "${psql[@]}" -c "DELETE FROM settings WHERE key = 'mineru_config' AND value->>'source' IS DISTINCT FROM 'kb-suite'" >/dev/null
  # the schema package seeds auto_process=false; kb-gateway expects an upload to be parsed without a further call
  "${psql[@]}" -c "INSERT INTO settings (key, value) VALUES ('auto_process', 'true'::jsonb)
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value" >/dev/null
  # Chinese keyword search: switch DA's "chinese" text search configuration to zhparser
  "${psql[@]}" <"$HERE/dap/zhparser.sql" >/dev/null
  compose --profile da-platform up -d dap-knowledge
  wait_healthy dap-knowledge
  compose --profile da-platform up -d dap-adapter
  compose up -d --force-recreate kb-gateway
}

# OJW-Knora uses the same remote source cache as the other upstream images.
build_ojw() {
  local commit src stage
  commit="$(fetch_source ojw-knora "$OJW_KNORA_URL" "$OJW_KNORA_BRANCH" "$OJW_KNORA_REF")"
  src="$HERE/build/ojw-knora-$commit"
  if [ ! -d "$src" ]; then
    mkdir -p "$HERE/build"
    stage="$(mktemp -d "$HERE/build/ojw-knora-$commit.XXXXXX")"
    export_source ojw-knora "$commit" "$stage"
    mv "$stage" "$src"
  fi
  echo "OJW-Knora branch=$OJW_KNORA_BRANCH commit=$commit"
  local ojw_labels=() adapter_labels=()
  mapfile -t ojw_labels < <(build_input_labels ojw-knora)
  image_build -t kb-suite/ojw-knora:"${OJW_TAG:-dev}" --build-context ojw-src="$src" \
    "${ojw_labels[@]}" \
    --label "org.opencontainers.image.source=$OJW_KNORA_URL" \
    --label "org.opencontainers.image.revision=$commit" \
    --label "kb-suite.ojw-commit=$commit" "$HERE/ojw"
  selected ojw-knora-adapter || return 0
  mapfile -t adapter_labels < <(build_input_labels ojw-knora-adapter)
  image_build "${adapter_labels[@]}" -t kb-suite/ojw-knora-adapter:"${KBGW_TAG:-dev}" --build-context provider-kit="$ROOT/service/provider-kit" \
    "$ROOT/service/ojw-knora-adapter"
}

# Start the backend before recreating the gateway, so its first refresh discovers OJW.
start_ojw() {
  local image
  for image in "kb-suite/ojw-knora:${OJW_TAG:-dev}" "kb-suite/ojw-knora-adapter:${KBGW_TAG:-dev}"; do
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      echo "$image missing; building OJW-Knora from the configured remote source"
      build_ojw
      break
    fi
  done
  gen_env gateway.env KBGW_WEKNORA_ADAPTER_KEY KBGW_OJW_ADAPTER_KEY
  compose --profile ojw up -d ojw-knora
  wait_healthy ojw-knora
  compose --profile ojw up -d ojw-adapter
  wait_healthy ojw-adapter
  # Confirm both the adapter credential and the OJW token before exposing the backend.
  compose --profile ojw exec -T ojw-adapter python -c '
import os, urllib.request
request = urllib.request.Request("http://127.0.0.1:8080/v1/kbs", headers={
    "Authorization": "Bearer " + os.environ["OJW_ADAPTER_KEY"]})
with urllib.request.urlopen(request, timeout=120) as response:
    response.read()
'
}

# OJW-Knora's first start creates its organization, administrator and workspace (OJW's own init).
up_ojw() {
  require_secrets
  start_ojw
  compose up -d --force-recreate kb-gateway
  wait_healthy kb-gateway
}

case "$cmd" in
  build)
    build_gateway
    build_ojw
    build_auth
    build_plugin
    build_swarm
    ;;
  build-plugin) build_plugin ;;
  build-swarm) build_plugin; build_swarm ;;
  build-enterprise) build_enterprise ;;
  build-manager) KBS_BUILD_TARGETS="management manager-web" build_enterprise ;;
  build-enterprise-plugins) KBS_BUILD_TARGETS="execution user-web" ENTERPRISE_TAG="${KBS_AUTHZ_TAG:-knowledge}" build_enterprise ;;
  build-enterprise-authz) build_enterprise_authz ;;
  bootstrap-enterprise-authz)
    backends="${KBS_KNOWLEDGE_BACKENDS:-}"
    if [ -f "$KBS_SECRETS_DIR/enterprise-start.json" ]; then
      backends="$("$python_bin" -B "$HERE/swarm/enterprise/start.py" "$KBS_SECRETS_DIR" knowledge-backends)"
    elif [ -z "$backends" ] && [ -f "$KBS_SECRETS_DIR/enterprise/backends-mode" ]; then
      backends="$(tr -d '\r\n' < "$KBS_SECRETS_DIR/enterprise/backends-mode")"
    fi
    mkdir -p "$KBS_SECRETS_DIR"
    bootstrap
    gen_env enterprise-authz.env AUTHZ_DB_PASSWORD AUTHZ_MEMBERSHIP_KEY AUTHZ_ACCESS_KEY AUTHZ_ADMIN_KEY
    gen_env da-platform.env DAP_DB_PASSWORD
    gen_env gateway.env KBGW_DAP_ADAPTER_KEY KBGW_OJW_ADAPTER_KEY
    if [[ ",$backends," == *,weknora,* ]]; then
      bootstrap_weknora
    fi
    ;;
  build-swarm-dev) echo 'Personal development builds retired; use ./kbsuite.sh build-enterprise.' >&2; exit 1 ;;
  up)
    require_secrets
    require_trust
    bootstrap
    start_ojw
    # The legacy release starts WeKnora and (re)starts kb-gateway here.
    up_weknora
    wait_healthy kb-gateway
    if trust_on; then
      # who may log in: ks-auth's accounts (add them with ./kbsuite.sh add-user)
      bootstrap_ksauth
      compose up -d ks-auth
      wait_healthy ks-auth
      compose up -d kb-auth
      wait_healthy kb-auth
    fi
    # kb-gateway was recreated: restart Swarm's process so its MCP connection uses the new gateway.
    compose up -d --force-recreate swarm
    # The static Web port opens while auth still returns 502. Keep custom
    # compatibility images on their existing startup path.
    if [ -z "${KBS_COMPAT_SWARM_IMAGE:-}" ]; then
      echo 'Waiting for WorkSwarm auth, the knowledge expert and MCP search...'
      compose exec -T swarm python - --wait-ready < "$HERE/swarm/provision_swarm.py"
    fi
    compose up -d edge
    # Retire the old backend only after the replacement gateway and Swarm switched successfully.
    retire_old_backend
    if ! docker image inspect kb-suite/deepanalyze-java:"${DA_TAG:-current}" >/dev/null 2>&1; then
      echo "DA image missing, skipped da-engine (run ./kbsuite.sh build-da)"
    elif [ ! -f "$HERE/da/build/knowledge-service.json" ]; then
      # without it Docker mounts an empty directory there and the engine fails to start
      echo "da/build/knowledge-service.json missing, skipped da-engine (run ./kbsuite.sh build-da)"
    else
      compose up -d kbs-redis da-engine
    fi
    if docker image inspect kb-suite/loop-forest:"${LF_TAG:-current}" >/dev/null 2>&1; then
      compose up -d lf-engine
    else
      echo "Loop Forest image missing, skipped lf-engine (run ./kbsuite.sh build-lf)"
    fi
    compose ps
    if trust_on; then
      print_auth_hint
    fi
    ;;
  bootstrap) require_secrets; bootstrap ;;
  build-da) "$HERE/da/build.sh" ;;
  build-lf) "$HERE/lf/build.sh" ;;
  build-gateway) build_gateway ;;
  build-auth) build_auth ;;
  add-user) add_user "$@" ;;
  build-dap) build_dap ;;
  build-ojw) build_ojw ;;
  up-weknora) up_weknora ;;
  up-dap) up_dap ;;
  up-ojw) up_ojw ;;
  build-onto) build_onto ;;
  build-onto-upstream) build_onto_upstream "$@" ;;
  bootstrap-onto) require_secrets; bootstrap_onto ;;
  up-onto) up_onto ;;
  seed-onto) seed_onto ;;
  status) compose_all ps ;;
  logs) compose_all logs -f --tail=200 "$@" ;;
  restart) compose_all restart "$@" ;;
  down) compose_all down ;;
  *) sed -n '2,56p' "$0"; exit 1 ;;
esac
