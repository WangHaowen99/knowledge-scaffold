# shellcheck shell=bash
# Profile "onto": the ontology-package agents. Sourced by kbsuite.sh, which defines compose, wait_healthy,
# env_export, trust_on, require_secrets, require_trust and (through sources.sh) resolve_source and archive_source.
#
#   build_onto                    onto-hub, onto-data, modeling-adapter, consumer-adapter from this checkout
#   build_onto_upstream [NAME...] ks-auth, knowledge-hub, onto-modeling, connector-gateway, ks-consumer,
#                                 jiuwenbox, eval-service from their repositories (sources.sh), committed files only
#   bootstrap_ksauth              ks-auth's part of onto.env and onto-federation.json (also used by the login,
#                                 KBS_TRUST_MODE=on, without profile onto)
#   bootstrap_onto                onto.env (keys, passwords) and onto-federation.json (ks-auth token exchange)
#   up_onto                       start the profile next to the running stack
#   seed_onto                     demo databases, the demo package in onto-hub, the demo connectors in onto-data,
#                                 the demo knowledge base 换热站运维知识库 in kb-gateway (onto/demo/kb/files)

ONTO_ENV="$KBS_SECRETS_DIR/onto.env"
ONTO_FEDERATION="$KBS_SECRETS_DIR/onto-federation.json"
ONTO_SERVICES=(onto-hub onto-data modeling-adapter consumer-adapter)
ONTO_UPSTREAM=(ks-auth knowledge-hub onto-modeling connector-gateway ks-consumer jiuwenbox eval-service)
# the ks-auth account the consumer adapter keeps for system settings (and both adapters act as when trust is off)
ONTO_ACCOUNT=onto-svc

onto_image() {
  case "$1" in
    onto-hub|onto-data|modeling-adapter|consumer-adapter) echo "kb-suite/$1:${ONTO_TAG:-dev}" ;;
    *) echo "kb-suite/$1:${ONTO_UPSTREAM_TAG:-current}" ;;
  esac
}

# onto_in WORD LIST...: WORD is one of LIST
onto_in() {
  local word="$1" item
  shift
  for item in "$@"; do
    [ "$item" = "$word" ] && return 0
  done
  return 1
}

build_onto() {
  local svc missing=""
  for svc in "${ONTO_SERVICES[@]}"; do
    if [ ! -f "$ROOT/service/$svc/Dockerfile" ]; then
      missing="$missing $svc"
      continue
    fi
    docker build -t "$(onto_image "$svc")" --build-context onto-kit="$ROOT/service/onto-kit" "$ROOT/service/$svc"
  done
  if [ -n "$missing" ]; then
    echo "not built, no Dockerfile:$missing" >&2
    return 1
  fi
}

# onto_export SOURCE: put the committed files SOURCE's images need into build/onto/<source>-<commit> (kept for the
# next build) and set ONTO_SOURCE, ONTO_COMMIT and ONTO_DIR. A *_SRC repository replaces the remote (sources.sh).
onto_export() {
  local repo local_ref url branch pin cache paths
  case "$1" in
    modeling)
      repo="$ONTO_MODELING_SRC" local_ref="$ONTO_MODELING_SRC_REF" url="$KS_URL" branch="$KS_MODELING_BRANCH"
      pin="$KS_MODELING_REF" cache=ks paths=(modeling/onto-modeling knowledge-hub) ;;
    ks-auth)
      repo="$KS_AUTH_SRC" local_ref="$KS_AUTH_SRC_REF" url="$KS_URL" branch="$KS_AUTH_BRANCH"
      pin="$KS_AUTH_REF" cache=ks paths=(auth-server) ;;
    ks-eval)
      repo="$KS_EVAL_SRC" local_ref="$KS_EVAL_SRC_REF" url="$KS_URL" branch="$KS_EVAL_BRANCH"
      pin="$KS_EVAL_REF" cache=ks paths=(eval-service) ;;
    consumer)
      repo="$KS_CONSUMER_SRC" local_ref="$KS_CONSUMER_SRC_REF" url="$DA_SOLUTION_URL" branch="$KS_CONSUMER_BRANCH"
      pin="$KS_CONSUMER_REF" cache=solution
      paths=(common/knowledge-scaffold/.dockerignore common/knowledge-scaffold/consumer common/knowledge-scaffold/plugins) ;;
    *) echo "unknown source $1" >&2; return 1 ;;
  esac
  ONTO_SOURCE="$1"
  ONTO_COMMIT="$(resolve_source "$cache" "$repo" "$local_ref" "$url" "$branch" "$pin")" || return 1
  ONTO_DIR="$HERE/build/onto/$1-${ONTO_COMMIT:0:9}"
  if [ ! -d "$ONTO_DIR" ]; then
    rm -rf "$ONTO_DIR.tmp"
    archive_source "$cache" "$repo" "$ONTO_COMMIT" "$ONTO_DIR.tmp" "${paths[@]}" || return 1
    mv "$ONTO_DIR.tmp" "$ONTO_DIR"
  fi
  # the branch or local repository, never the URL (it could carry credentials)
  if [ -n "$repo" ]; then echo "$1: $repo $local_ref = ${ONTO_COMMIT:0:9}"; else echo "$1: $branch = ${ONTO_COMMIT:0:9}"; fi
}

# onto_build NAME CONTEXT [docker build options]: tag NAME as <commit> and as ONTO_UPSTREAM_TAG, labelled with its source
onto_build() {
  local name="$1" context="$2"
  shift 2
  docker build "$@" --label "kb-suite.source=$ONTO_SOURCE:${ONTO_COMMIT:0:9}" \
    -t "kb-suite/$name:${ONTO_COMMIT:0:9}" -t "$(onto_image "$name")" "$context"
}

build_onto_upstream() {
  local name want=("$@") ks
  [ "$#" -gt 0 ] || want=("${ONTO_UPSTREAM[@]}")
  for name in "${want[@]}"; do
    onto_in "$name" "${ONTO_UPSTREAM[@]}" || { echo "unknown image $name (one of: ${ONTO_UPSTREAM[*]})" >&2; return 1; }
  done
  if onto_in ks-auth "${want[@]}"; then
    onto_export ks-auth || return 1
    onto_build ks-auth "$ONTO_DIR/auth-server" || return 1
  fi
  if onto_in onto-modeling "${want[@]}" || onto_in connector-gateway "${want[@]}" || onto_in knowledge-hub "${want[@]}"; then
    onto_export modeling || return 1
    if onto_in onto-modeling "${want[@]}"; then
      onto_build onto-modeling "$ONTO_DIR/modeling/onto-modeling" || return 1
    fi
    if onto_in connector-gateway "${want[@]}"; then
      onto_build connector-gateway "$ONTO_DIR/modeling/onto-modeling" --target connector-gateway || return 1
    fi
    if onto_in knowledge-hub "${want[@]}"; then
      onto_build knowledge-hub "$ONTO_DIR/knowledge-hub" || return 1
    fi
  fi
  if onto_in eval-service "${want[@]}"; then
    onto_export ks-eval || return 1
    onto_build eval-service "$ONTO_DIR/eval-service" || return 1
  fi
  if onto_in ks-consumer "${want[@]}" || onto_in jiuwenbox "${want[@]}"; then
    onto_export consumer || return 1
    ks="$ONTO_DIR/common/knowledge-scaffold"
    if onto_in ks-consumer "${want[@]}"; then
      onto_build ks-consumer "$ks" -f "$ks/consumer/backend/Dockerfile" || return 1
    fi
    if onto_in jiuwenbox "${want[@]}"; then
      # agent-solution's own build: JiuwenBox from the jiuwenswarm commit its runtime contract pins, plus the
      # consumer's sandbox runtime; then the policy file its compose mounts, baked in
      bash "$ks/consumer/deploy/build_jiuwenbox.sh" "kb-suite/jiuwenbox-runtime:${ONTO_COMMIT:0:9}" || return 1
      printf 'FROM %s\nCOPY jiuwenbox-policy.yaml /app/jiuwenbox-policy.yaml\n' \
        "kb-suite/jiuwenbox-runtime:${ONTO_COMMIT:0:9}" | onto_build jiuwenbox "$ks/consumer/deploy" -f - || return 1
    fi
  fi
}

# onto_secret KIND: a fresh random value of the shape its consumer wants
onto_secret() {
  case "$1" in
    key) openssl rand -hex 16 ;;
    long) openssl rand -hex 32 ;;
    b64) openssl rand -base64 32 ;;
    fernet) openssl rand -base64 32 | tr '+/' '-_' ;;
    # auth-server's policy wants three character classes
    password) printf 'Kb-%s\n' "$(openssl rand -hex 12)" ;;
  esac
}

# onto_gen KIND VAR...: add VAR=<random> to onto.env for each VAR not there yet
onto_gen() {
  local kind="$1" var
  shift
  for var in "$@"; do
    grep -q "^$var=" "$ONTO_ENV" || echo "$var=$(onto_secret "$kind")" >>"$ONTO_ENV"
  done
}

# onto_set VAR VALUE: set VAR in onto.env (not secret: values the deployment works out, like ONTODATA_EGRESS_DENY)
onto_set() {
  local tmp="$ONTO_ENV.tmp"
  (umask 077 && { grep -v "^$1=" "$ONTO_ENV" || true; } >"$tmp" && echo "$1=$2" >>"$tmp")
  mv "$tmp" "$ONTO_ENV"
}

# onto_auth_cli [docker run options] -- ARG...: auth-server's command line (python -m auth_server.federation) in the
# ks-auth image; its library's deprecation notices are shown only when the command fails
onto_auth_cli() {
  local opts=() log status=0
  while [ "$1" != -- ]; do opts+=("$1"); shift; done
  shift
  log="$(mktemp)"
  docker run --rm "${opts[@]}" "$(onto_image ks-auth)" python -m auth_server.federation "$@" 2>"$log" || status=$?
  [ "$status" -eq 0 ] || cat "$log" >&2
  rm -f "$log"
  return "$status"
}

# onto_hash VAR: the SHA-256 auth-server keeps of the client secret VAR of onto.env, by its own hash-secret
# command; the secret goes over stdin, never on a command line
onto_hash() {
  (env_export "$ONTO_ENV" "$1" && printf '%s' "${!1}") | onto_auth_cli -i -- hash-secret
}

# The token exchange of ks-auth (auth-server README, 令牌交换): Swarm delegation tokens for aud=ks-auth with scope
# ks:act, from the three participants that act for a user, presented by three clients
onto_federation() {
  local image tmp modeling consumer hub
  image="$(onto_image ks-auth)"
  docker image inspect "$image" >/dev/null 2>&1 ||
    { echo "$image missing (./kbsuite.sh build-onto-upstream ks-auth): its hash-secret command hashes the client secrets" >&2; return 1; }
  modeling="$(onto_hash KSAUTH_MODELING_KEY)" && consumer="$(onto_hash KSAUTH_CONSUMER_KEY)" &&
    hub="$(onto_hash KSAUTH_ONTOHUB_KEY)" || return 1
  tmp="$ONTO_FEDERATION.tmp"
  (umask 077 && cat >"$tmp" <<EOF
{
  "issuers": [
    {
      "issuer": "swarm",
      "jwks_url": "http://swarm:5173/.well-known/jwks.json",
      "algorithms": ["EdDSA"],
      "audiences": ["ks-auth"],
      "allowed_actors": ["agent:kb-modeling", "agent:kb-consumer", "plugin:kb-onto"],
      "allowed_clients": ["modeling-adapter", "consumer-adapter", "onto-hub"],
      "required_scopes": ["ks:act"],
      "user_prefix": "kbs.",
      "tenant_claim": "tenant",
      "default_role": "user"
    }
  ],
  "clients": [
    {"client_id": "modeling-adapter", "secret_sha256": "$modeling"},
    {"client_id": "consumer-adapter", "secret_sha256": "$consumer"},
    {"client_id": "onto-hub", "secret_sha256": "$hub"}
  ]
}
EOF
  )
  if ! onto_auth_cli -v "$tmp:/config/federation.json:ro" -- check /config/federation.json >/dev/null; then
    rm -f "$tmp"
    echo "the generated token exchange configuration does not pass auth-server's check" >&2
    return 1
  fi
  mv "$tmp" "$ONTO_FEDERATION"
}

bootstrap_ksauth() {
  touch "$ONTO_ENV" && chmod 600 "$ONTO_ENV"
  # client secrets of the token exchange (ks-auth keeps only their SHA-256) and its admin token.
  # Initial admin password is no longer auto-generated: first-time deployments create the admin in
  # the browser at /auth/setup (or set KSAUTH_ADMIN_PASSWORD explicitly for unattended deployments).
  onto_gen long KSAUTH_MODELING_KEY KSAUTH_CONSUMER_KEY KSAUTH_ONTOHUB_KEY KSAUTH_ADMIN_TOKEN
  [ -f "$ONTO_FEDERATION" ] || onto_federation
}

bootstrap_onto() {
  bootstrap_ksauth
  # service keys, <callee>_<caller>_KEY: the key the caller presents to the callee
  onto_gen key ONTOHUB_PLUGIN_KEY ONTOHUB_AGENT_KEY ONTOHUB_DATA_KEY ONTOHUB_MODELING_KEY ONTOHUB_CONSUMER_KEY \
    ONTOHUB_EVAL_KEY ONTODATA_PLUGIN_KEY ONTODATA_HUB_KEY ONTODATA_GATEWAY_KEY MODELING_ADAPTER_HUB_KEY \
    CONSUMER_ADAPTER_HUB_KEY KBS_ONTOHUB_KEY KBS_ONTOPLUGIN_KEY KSHUB_MODELING_KEY
  # encryption keys, demo databases, the service account
  onto_gen long ONTODATA_SECRET_KEY KSMODELING_SECRET_KEY ONTO_DEMO_PG_PASSWORD ONTO_DEMO_PG_READER_PASSWORD \
    ONTO_DEMO_NEO4J_PASSWORD
  onto_gen b64 KSCONSUMER_SECRET_KEY
  onto_gen fernet KSEVAL_SECRET_KEY
  onto_gen password KSAUTH_SVC_PASSWORD
  # the third-party experts Swarm may run (patch 0003); only a deployment with profile onto turns them on
  onto_set KBS_EXTERNAL_HARNESS_PROVIDERS "${KBS_EXTERNAL_HARNESS_PROVIDERS:-kb-modeling,kb-consumer,deepanalyze}"
  onto_federation
}

# onto-data may not connect into the deployment: the compose network, Docker's default bridge and the host
# address containers see (host-gateway), plus KBS_ONTO_EGRESS_DENY_EXTRA. Written to onto.env on every up-onto,
# as the network can be recreated with another subnet.
onto_egress_deny() {
  local deny subnet host
  # the deployment network has to exist (up-onto starts ks-auth on it first)
  deny="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}},{{end}}' "${PROJECT}_default" 2>/dev/null)" || deny=""
  [ -n "$deny" ] || { echo "cannot read the subnet of network ${PROJECT}_default" >&2; return 1; }
  deny="${deny%,}"
  for subnet in $(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' bridge 2>/dev/null); do
    deny="$deny,$subnet"
  done
  host="$(docker run --rm --add-host kbs-host:host-gateway "$(onto_image onto-hub)" \
    python -c 'import socket; print(socket.gethostbyname("kbs-host"))' 2>/dev/null)" || host=""
  [ -z "$host" ] || deny="$deny,$host/32"
  [ -z "${KBS_ONTO_EGRESS_DENY_EXTRA:-}" ] || deny="$deny,$KBS_ONTO_EGRESS_DENY_EXTRA"
  onto_set ONTODATA_EGRESS_DENY "$deny"
}

onto_account() {
  (env_export "$ONTO_ENV" KSAUTH_ADMIN_TOKEN KSAUTH_SVC_PASSWORD &&
    ONTO_ACCOUNT_PASSWORD="$KSAUTH_SVC_PASSWORD" &&
    export ONTO_ACCOUNT_PASSWORD &&
    docker run --rm --network "${PROJECT}_default" -v "$HERE/onto/account.py:/account.py:ro" \
      -e KSAUTH_URL=http://ks-auth:5056 -e KSAUTH_ADMIN_TOKEN -e ONTO_ACCOUNT_PASSWORD -e ONTO_ACCOUNT="$ONTO_ACCOUNT" \
      -e ONTO_ACCOUNT_ROLE=admin "$(onto_image ks-auth)" python /account.py)
}

up_onto() {
  require_secrets
  require_trust
  # the providers, the kb_onto plugin and the expert packages only exist in the development Swarm image
  case "${SWARM_TAG:-}" in
    dev|dev-*) ;;
    *) echo "profile onto needs the development Swarm: SWARM_TAG=dev (./kbsuite.sh build-swarm-dev)" >&2; exit 1 ;;
  esac
  [ -f "$KEYS" ] || { echo "start the stack first (./kbsuite.sh up): the onto services join it" >&2; exit 1; }
  local svc missing=""
  for svc in "${ONTO_SERVICES[@]}" "${ONTO_UPSTREAM[@]}"; do
    docker image inspect "$(onto_image "$svc")" >/dev/null 2>&1 || missing="$missing $(onto_image "$svc")"
  done
  [ -z "$missing" ] || { echo "missing images (./kbsuite.sh build-onto, build-onto-upstream):$missing" >&2; exit 1; }
  bootstrap_onto
  onto_compose up -d ks-auth
  wait_healthy ks-auth
  onto_account
  onto_egress_deny
  onto_compose up -d knowledge-hub connector-gateway onto-modeling jiuwenbox
  onto_compose up -d ks-consumer eval-service
  if [ "${KBS_ONTO_DEMO:-off}" = on ]; then onto_compose up -d onto-demo-pg onto-demo-neo4j; fi
  onto_compose up -d onto-data onto-hub modeling-adapter consumer-adapter
  wait_healthy onto-hub
  # kb-gateway takes onto-hub's and the plugin's keys, Swarm the onto settings (recreated only when they changed;
  # Swarm after the gateway, its MCP session does not reconnect by itself)
  compose up -d kb-gateway
  wait_healthy kb-gateway
  compose up -d swarm
  onto_compose ps
}

# The demo graph (MERGE only, safe to repeat). Bolt can open a little after the HTTP port the health check sees;
# the password stays inside the container.
onto_seed_graph() {
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    # shellcheck disable=SC2016  # expanded by the container's shell
    if onto_compose exec -T -e NEO4J_USERNAME=neo4j onto-demo-neo4j \
        sh -c 'NEO4J_PASSWORD="${NEO4J_AUTH#neo4j/}" cypher-shell -f /seed/neo4j.cypher' >/dev/null; then
      echo "onto-demo-neo4j: graph loaded"
      return 0
    fi
    echo "onto-demo-neo4j: not ready ($i), retrying" >&2
    sleep 3
  done
  return 1
}

# The demo knowledge base (onto/demo/kb/files, built by onto/demo/kb/build.py) through kb-gateway's management API
# with the plugin key; safe to repeat. With the trust layer on the key needs a user: it only says what to upload.
# KBS_DEMO_KB_BACKEND (optional) is the kb-gateway backend id to create it on, default the gateway's default.
onto_seed_kb() {
  [ -d "$HERE/onto/demo/kb/files" ] || { echo "no onto/demo/kb/files: the demo knowledge base stays empty" >&2; return 1; }
  (env_export "$KEYS" KBS_PLUGIN_KEY &&
    docker run --rm --network "${PROJECT}_default" -v "$HERE/onto/demo/kb:/kb:ro" \
      -e KBGW_URL=http://kb-gateway:8080 -e KBS_PLUGIN_KEY -e KBGW_TRUST_MODE="${KBS_GATEWAY_TRUST_MODE:-off}" \
      -e KBS_DEMO_KB_BACKEND="${KBS_DEMO_KB_BACKEND:-}" "$(onto_image onto-hub)" python /kb/seed_kb.py /kb/files)
}

seed_onto() {
  local status=0
  require_secrets
  [ -f "$ONTO_ENV" ] || { echo "run ./kbsuite.sh up-onto first" >&2; exit 1; }
  if [ "${KBS_ONTO_DEMO:-off}" != on ]; then
    # from now on up-onto keeps the demo databases and onto-hub's seed directory
    echo "KBS_ONTO_DEMO=on" >>"$KBS_SECRETS_DIR/deploy.env"
    echo "KBS_ONTO_DEMO=on written to $KBS_SECRETS_DIR/deploy.env"
    export KBS_ONTO_DEMO=on KBS_ONTO_SEED_DIR=/seed
  fi
  [ -f "$HERE/onto/demo/db/postgres.sql" ] || echo "no onto/demo/db/postgres.sql: the demo database stays empty" >&2
  onto_compose up -d onto-demo-pg onto-demo-neo4j
  wait_healthy onto-demo-pg
  wait_healthy onto-demo-neo4j
  # the readings end yesterday (in the deployment's zone, like onto-data's 「昨天」)
  onto_compose exec -T -e PGTZ="${TZ:-Asia/Shanghai}" onto-demo-pg psql -q -v ON_ERROR_STOP=1 -U ops_admin -d ops \
    <"$HERE/onto/demo/db/shift_dates.sql" || status=$?
  if [ -f "$HERE/onto/demo/db/neo4j.cypher" ]; then
    onto_seed_graph
  fi
  # an empty registry gets the demo package when onto-hub starts with ONTOHUB_SEED_DIR
  onto_compose up -d onto-hub
  wait_healthy onto-hub
  (env_export "$ONTO_ENV" ONTOHUB_PLUGIN_KEY ONTODATA_PLUGIN_KEY ONTO_DEMO_PG_READER_PASSWORD ONTO_DEMO_NEO4J_PASSWORD &&
    docker run --rm --network "${PROJECT}_default" -v "$HERE/onto/seed.py:/seed.py:ro" \
      -e ONTOHUB_URL=http://onto-hub:8080 -e ONTODATA_URL=http://onto-data:8080 -e ONTOHUB_PLUGIN_KEY \
      -e ONTODATA_PLUGIN_KEY -e ONTO_DEMO_PG_READER_PASSWORD -e ONTO_DEMO_NEO4J_PASSWORD \
      -e KBS_ONTO_TRUST_MODE="${KBS_ONTO_TRUST_MODE:-off}" "$(onto_image onto-hub)" python /seed.py) || status=$?
  # the knowledge base does not depend on the steps above: seeded even when a connector test failed
  onto_seed_kb || status=$?
  return "$status"
}

onto_compose() { compose --profile onto "$@"; }
