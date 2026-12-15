#!/usr/bin/env bash
# Produce immutable execution and Web inputs without touching any developer checkout.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
source "$here/../../sources.sh"
source_defaults
out="${1:?usage: prepare_sources.sh NEW_OUTPUT_DIRECTORY}"
mkdir -- "$out"

archive_base() {
  local name="$1" series="$2" url="$3" branch="$4" sha actual
  sha="$(patch_baseline "$here/$series/BASE")"
  actual="$(fetch_source "$name" "$url" "$branch" "$sha")"
  if [ "$actual" != "$sha" ]; then
    echo "$name baseline mismatch: expected $sha, got $actual" >&2
    return 1
  fi
  # Documentation videos in Git LFS are not required by the runtime or frontend.
  GIT_LFS_SKIP_SMUDGE=1 git -c core.autocrlf=false -C "$KBS_SOURCE_CACHE/$name.git" archive --format=tar "$sha" > "$out/$name.tar"
  printf '%s %s\n' "$name" "$sha"
}

if [ "${2:-}" = --manager-only ]; then
  archive_base control-plane dependencies/control-plane "$AGENT_RUNTIME_URL" "$AGENT_RUNTIME_BRANCH"
  exit 0
fi
archive_base agent-runtime dependencies/agent-runtime "$AGENT_RUNTIME_URL" "$AGENT_RUNTIME_BRANCH"
archive_base jiuwenswarm patches/swarm "$SWARM_URL" "$SWARM_BRANCH"
archive_base agent-core patches/agent-core "$AGENT_CORE_URL" "$AGENT_CORE_BRANCH"
archive_base agent-gateway patches/agent-gateway "$AGENT_GATEWAY_URL" "$AGENT_GATEWAY_BRANCH"
archive_base agent-protocol dependencies/agent-protocol "$AGENT_PROTOCOL_URL" "$AGENT_PROTOCOL_BRANCH"
archive_base agent-memory dependencies/agent-memory "$AGENT_MEMORY_URL" "$AGENT_MEMORY_BRANCH"
archive_base computer-use dependencies/computer-use "$COMPUTER_USE_URL" "$COMPUTER_USE_BRANCH"
archive_base control-plane dependencies/control-plane "$AGENT_RUNTIME_URL" "$AGENT_RUNTIME_BRANCH"
