# shellcheck shell=bash
# Upstream sources for the kb-suite images, taken straight from their remote repositories:
# no local clone is needed. Sourced by kbsuite.sh, da/build.sh and lf/build.sh.
#
# Each source has a URL, a branch (its latest commit is built) and an optional pinned commit id; set
# them in the environment or in deploy.env (kbsuite.sh reads them from there, then calls source_defaults):
#
#   source    URL / branch / pinned commit                              used by
#   solution  DA_SOLUTION_URL / DA_SOLUTION_BRANCH (common) / DA_SOLUTION_REF   build-da, build-lf, build-dap
#   core      DA_CORE_URL / DA_CORE_BRANCH (develop) / DA_CORE_REF             build-da
#   runtime   DA_RUNTIME_URL / DA_RUNTIME_BRANCH (develop) / DA_RUNTIME_REF    build-da
#   swarm     SWARM_URL / SWARM_BRANCH (develop) / SWARM_REF                   build-swarm-dev only
#   ojw       OJW_KNORA_URL / OJW_KNORA_BRANCH (dev) / OJW_KNORA_REF           build-ojw
#   agent-core  AGENT_CORE_URL / AGENT_CORE_BRANCH (develop) / AGENT_CORE_REF    build-swarm-dev only (default ref:
#             swarm/patches/agent-core/BASE, the openjiuwen commit Swarm pins)
#   modeling  KS_URL / KS_MODELING_BRANCH (PR 555) / KS_MODELING_REF           build-onto-upstream (onto-modeling, connector-gateway, knowledge-hub)
#   ks-auth   KS_URL / KS_AUTH_BRANCH (feat/auth-server-token-exchange) / KS_AUTH_REF   build-onto-upstream (ks-auth)
#   ks-eval   KS_URL / KS_EVAL_BRANCH (develop) / KS_EVAL_REF                  build-onto-upstream (eval-service)
#   consumer  DA_SOLUTION_URL / KS_CONSUMER_BRANCH (main) / KS_CONSUMER_REF    build-onto-upstream (ks-consumer, jiuwenbox)
#
# KS_URL is the knowledge-scaffold repository (this one): when unset, the URL of this checkout's remote
# "origin". The four onto sources can come from a local repository instead (ONTO_MODELING_SRC, KS_AUTH_SRC,
# KS_EVAL_SRC, KS_CONSUMER_SRC: a clone or worktree; *_SRC_REF picks the commit, default HEAD). Either way only
# committed files are built: they are taken with `git archive`, never from a working tree.
#
# agent-core-java and agent-runtime-java are built from source only because the versions agent-solution
# needs are not published to a Maven repository yet. A repository that needs a login uses git's credential
# helper: never put a user name, password or token into a URL.
#
# Fetched commits are kept in bare repositories under KBS_SOURCE_CACHE (default deploy/compose/build/sources),
# only as deep as needed, and reused by the next build.

SOURCE_SETTINGS=(DA_SOLUTION_URL DA_SOLUTION_BRANCH DA_SOLUTION_REF DA_CORE_URL DA_CORE_BRANCH DA_CORE_REF
  DA_RUNTIME_URL DA_RUNTIME_BRANCH DA_RUNTIME_REF SWARM_URL SWARM_BRANCH SWARM_REF
  OJW_KNORA_URL OJW_KNORA_BRANCH OJW_KNORA_REF
  AGENT_CORE_URL AGENT_CORE_BRANCH AGENT_CORE_REF
  KS_URL KS_MODELING_BRANCH KS_MODELING_REF KS_AUTH_BRANCH KS_AUTH_REF KS_EVAL_BRANCH KS_EVAL_REF
  KS_CONSUMER_BRANCH KS_CONSUMER_REF
  ONTO_MODELING_SRC ONTO_MODELING_SRC_REF KS_AUTH_SRC KS_AUTH_SRC_REF KS_EVAL_SRC KS_EVAL_SRC_REF
  KS_CONSUMER_SRC KS_CONSUMER_SRC_REF)

# source_defaults: fill in what neither the environment nor deploy.env set, and export the lot for
# the build scripts kbsuite.sh starts
source_defaults() {
  : "${DA_SOLUTION_URL:=https://gitcode.com/openJiuwen/agent-solution.git}" "${DA_SOLUTION_BRANCH:=common}"
  : "${DA_CORE_URL:=https://gitcode.com/openJiuwen/agent-core-java.git}" "${DA_CORE_BRANCH:=develop}"
  : "${DA_RUNTIME_URL:=https://gitcode.com/openJiuwen/agent-runtime-java.git}" "${DA_RUNTIME_BRANCH:=develop}"
  : "${SWARM_URL:=https://gitcode.com/openJiuwen/jiuwenswarm.git}" "${SWARM_BRANCH:=develop}"
  : "${OJW_KNORA_URL:=https://gitcode.com/gcw_zLI99QHm/ojw-knora.git}" "${OJW_KNORA_BRANCH:=dev}" "${OJW_KNORA_REF:=}"
  : "${AGENT_CORE_URL:=https://gitcode.com/openJiuwen/agent-core.git}" "${AGENT_CORE_BRANCH:=develop}"
  : "${DA_SOLUTION_REF:=}" "${DA_CORE_REF:=}" "${DA_RUNTIME_REF:=}" "${SWARM_REF:=}" "${AGENT_CORE_REF:=}"
  : "${KS_URL:=$(git -C "$(dirname "${BASH_SOURCE[0]}")" remote get-url origin 2>/dev/null || true)}"
  : "${KS_MODELING_BRANCH:=feat/develop-onto-modeling-plugin-architecture}" "${KS_MODELING_REF:=}"
  : "${KS_AUTH_BRANCH:=feat/auth-server-token-exchange}" "${KS_AUTH_REF:=}"
  : "${KS_EVAL_BRANCH:=develop}" "${KS_EVAL_REF:=}" "${KS_CONSUMER_BRANCH:=main}" "${KS_CONSUMER_REF:=}"
  : "${ONTO_MODELING_SRC:=}" "${ONTO_MODELING_SRC_REF:=HEAD}" "${KS_AUTH_SRC:=}" "${KS_AUTH_SRC_REF:=HEAD}"
  : "${KS_EVAL_SRC:=}" "${KS_EVAL_SRC_REF:=HEAD}" "${KS_CONSUMER_SRC:=}" "${KS_CONSUMER_SRC_REF:=HEAD}"
  export "${SOURCE_SETTINGS[@]}"
}
KBS_SOURCE_CACHE="${KBS_SOURCE_CACHE:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/build/sources}"
# the platform knowledge service and its database schema inside agent-solution
SOLUTION_PLATFORM_DIR=common/agents/deepanalyze-java/DeepAnalyze
SOLUTION_SCHEMA_DIR=common/agents/deepanalyze-java/deploy/postgres

# fetch_source NAME URL BRANCH [REF]: bring the branch's latest commit, or the pinned commit REF, into
# the bare cache NAME.git and print its full commit id.
fetch_source() {
  local name="$1" url="$2" branch="$3" ref="${4:-}" cache="$KBS_SOURCE_CACHE/$1.git"
  local refspec="+refs/heads/$branch:refs/heads/$branch"
  [ -d "$cache" ] || git init -q --bare "$cache"
  if [ -z "$ref" ]; then
    git -C "$cache" fetch -q --depth 1 "$url" "$refspec" || { echo "cannot fetch $name ($branch)" >&2; return 1; }
    git -C "$cache" rev-parse --verify "refs/heads/$branch^{commit}"
    return
  fi
  if ! git -C "$cache" cat-file -e "$ref^{commit}" 2>/dev/null; then
    # by commit id where the server allows it, otherwise the branch's whole history
    git -C "$cache" fetch -q --depth 1 "$url" "$ref" 2>/dev/null ||
      if [ "$(git -C "$cache" rev-parse --is-shallow-repository)" = true ]; then
        git -C "$cache" fetch -q --unshallow "$url" "$refspec"
      else
        git -C "$cache" fetch -q "$url" "$refspec"
      fi
  fi
  git -C "$cache" rev-parse --verify "$ref^{commit}" 2>/dev/null ||
    { echo "$name has no commit $ref on $branch" >&2; return 1; }
}

# export_source NAME COMMIT DEST [PATH...]: write the files of COMMIT (or only PATHs) into DEST.
export_source() {
  local name="$1" commit="$2" dest="$3"
  shift 3
  mkdir -p "$dest"
  git -C "$KBS_SOURCE_CACHE/$name.git" archive "$commit" "$@" | tar -x -C "$dest"
}

# solution_commit: the agent-solution commit to build (DA_SOLUTION_REF, or the branch's latest)
solution_commit() {
  fetch_source solution "$DA_SOLUTION_URL" "$DA_SOLUTION_BRANCH" "${DA_SOLUTION_REF:-}"
}

# resolve_source NAME LOCAL_REPO LOCAL_REF URL BRANCH [REF]: print the full commit id to build. With LOCAL_REPO
# (a clone or worktree) it is LOCAL_REF there and nothing is fetched; otherwise the branch's latest commit, or the
# pinned REF, fetched into the cache NAME.git.
resolve_source() {
  local name="$1" repo="$2" local_ref="${3:-HEAD}" url="$4" branch="$5" ref="${6:-}"
  if [ -n "$repo" ]; then
    git -C "$repo" rev-parse --verify --quiet "$local_ref^{commit}" ||
      { echo "$name: no commit $local_ref in $repo" >&2; return 1; }
    return
  fi
  [ -n "$url" ] || { echo "$name: no repository URL (set it in deploy.env, or point the *_SRC variable at a local clone)" >&2; return 1; }
  fetch_source "$name" "$url" "$branch" "$ref"
}

# archive_source NAME LOCAL_REPO COMMIT DEST PATH...: write the committed files of PATHs at COMMIT into DEST,
# from LOCAL_REPO when given, otherwise from the cache NAME.git. Uncommitted changes never get in.
archive_source() {
  local name="$1" repo="$2" commit="$3" dest="$4"
  shift 4
  if [ -z "$repo" ]; then
    export_source "$name" "$commit" "$dest" "$@"
    return
  fi
  mkdir -p "$dest"
  git -C "$repo" archive "$commit" "$@" | tar -x -C "$dest"
}
