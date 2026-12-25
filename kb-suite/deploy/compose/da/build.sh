#!/usr/bin/env bash
# Build DA-java from the three development branches (see DA deploy-dev/README):
# agent-core-java@develop, agent-runtime-java@develop, agent-solution@common, each fetched from its
# remote repository (../sources.sh: agent-solution follows its branch; no local clone).
# Output: image kb-suite/deepanalyze-java:<solution commit> (+ :current) and
# deploy/compose/da/build/knowledge-service.json. DA_IMAGE_TAG names the second tag instead of
# :current (the tag compose deploys by default), for a build a test stack tries first.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=../sources.sh
. "$HERE/../sources.sh"
source_defaults
WORK="${DA_BUILD_DIR:-/tmp/da-build}"

mkdir -p "$WORK"
core=$(fetch_source core "$DA_CORE_URL" "$DA_CORE_BRANCH" "${DA_CORE_REF:-}")
runtime=$(fetch_source runtime "$DA_RUNTIME_URL" "$DA_RUNTIME_BRANCH" "${DA_RUNTIME_REF:-}")
solution=$(solution_commit)
for part in agent-core-java:core:$core agent-runtime-java:runtime:$runtime agent-solution:solution:$solution; do
  IFS=: read -r dir name commit <<<"$part"
  rm -rf "${WORK:?}/$dir"
  export_source "$name" "$commit" "$WORK/$dir"
done
core=${core:0:9} runtime=${runtime:0:9} solution=${solution:0:9}
echo "core=$core runtime=$runtime solution=$solution" | tee "$WORK/BASELINE"

cat > "$WORK/settings.xml" <<'XML'
<settings><mirrors><mirror><id>huaweicloud</id><mirrorOf>central</mirrorOf>
<url>https://repo.huaweicloud.com/repository/maven/</url></mirror></mirrors></settings>
XML
cat > "$WORK/build.sh" <<'SH'
set -e
cd /build
M="mvn -B -q -s /build/settings.xml"
if [ "${DA_SKIP_DEPS:-0}" != 1 ]; then
  $M -f agent-core-java/pom.xml clean install -Dmaven.test.skip=true
  $M -f agent-runtime-java/pom.xml clean install -DskipTests
  # Module builds do not install their parent POM; install it on its own first.
  $M -U -N -f agent-solution/pom.xml install
  $M -f agent-solution/common/agent-core-ext-java/pom.xml clean install -DskipTests
  $M -f agent-solution/common/agent-runtime-ext-java/pom.xml clean install -DskipTests
fi
if [ "${KBS_DEPS_ONLY:-0}" = 1 ]; then exit 0; fi
$M -f agent-solution/common/agents/deepanalyze-java/pom.xml clean package -DskipTests
SH
# Every module targets Java 17, so the JDK 17 Maven image is enough. The memory
# cap keeps a hungry build from taking the whole (shared) host down.
# DA_SKIP_DEPS=1 reuses core/runtime/ext already installed in kbs-m2 (same refs).
mount_work="$(docker_host_path "$WORK")"
MSYS_NO_PATHCONV=1 docker run --rm -m "${DA_BUILD_MEMORY:-4g}" -e MAVEN_OPTS="${DA_MAVEN_OPTS:--Xmx2g}" \
  -e DA_SKIP_DEPS="${DA_SKIP_DEPS:-0}" -e KBS_DEPS_ONLY="${KBS_DEPS_ONLY:-0}" \
  -v "$mount_work:/build" -v kbs-m2:/root/.m2 maven:3.9-eclipse-temurin-17 bash /build/build.sh

if [ "${KBS_DEPS_ONLY:-0}" = 1 ]; then exit 0; fi
DA_DIR="$WORK/agent-solution/common/agents/deepanalyze-java"
da_labels=()
mapfile -t da_labels < <(build_input_labels deepanalyze-java)
image_build --build-arg PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple \
  --build-arg JRE_IMAGE="${DA_JRE_IMAGE:-eclipse-temurin:21-jre-jammy}" \
  "${da_labels[@]}" \
  --label "kb-suite.da-baseline=core:$core runtime:$runtime solution:$solution" \
  -t "kb-suite/deepanalyze-java:${KBS_BUILD_TAG:-$solution}" -t "kb-suite/deepanalyze-java:${DA_IMAGE_TAG:-current}" \
  -f "$HERE/Dockerfile" "$DA_DIR"
# the engine keeps no copy of the tool specs: its build takes them from the platform code next to it
"${PYTHON:-python3}" "$HERE/make_kb_spec.py" "$DA_DIR/DeepAnalyze/openapi" "${KBS_DA_SPEC_OUT:-$HERE/build/knowledge-service.json}"
