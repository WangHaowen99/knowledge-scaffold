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
#
# agent-core-java and agent-runtime-java are built from source only because the versions agent-solution
# needs are not published to a Maven repository yet. A repository that needs a login uses git's credential
# helper: never put a user name, password or token into a URL.
#
# Fetched commits are kept in bare repositories under KBS_SOURCE_CACHE (default deploy/compose/build/sources),
# only as deep as needed, and reused by the next build.

SOURCE_SETTINGS=(DA_SOLUTION_URL DA_SOLUTION_BRANCH DA_SOLUTION_REF DA_CORE_URL DA_CORE_BRANCH DA_CORE_REF
  DA_RUNTIME_URL DA_RUNTIME_BRANCH DA_RUNTIME_REF SWARM_URL SWARM_BRANCH SWARM_REF)

# source_defaults: fill in what neither the environment nor deploy.env set, and export the lot for
# the build scripts kbsuite.sh starts
source_defaults() {
  : "${DA_SOLUTION_URL:=https://gitcode.com/openJiuwen/agent-solution.git}" "${DA_SOLUTION_BRANCH:=common}"
  : "${DA_CORE_URL:=https://gitcode.com/openJiuwen/agent-core-java.git}" "${DA_CORE_BRANCH:=develop}"
  : "${DA_RUNTIME_URL:=https://gitcode.com/openJiuwen/agent-runtime-java.git}" "${DA_RUNTIME_BRANCH:=develop}"
  : "${SWARM_URL:=https://gitcode.com/openJiuwen/jiuwenswarm.git}" "${SWARM_BRANCH:=develop}"
  : "${DA_SOLUTION_REF:=}" "${DA_CORE_REF:=}" "${DA_RUNTIME_REF:=}" "${SWARM_REF:=}"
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
