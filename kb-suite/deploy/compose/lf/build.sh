#!/usr/bin/env bash
# Build the Loop Forest service image: service/lf-service (this repo) on top of
# agent-solution's loop-forest module, fetched from its remote repository (../sources.sh).
#
# Needs agent-core-java, agent-runtime-java and agent-core-ext-* already in the
# kbs-m2 Maven volume. Run ./kbsuite.sh build-da first; rebuild it if the branch dependencies changed.
# Output: image kb-suite/loop-forest:<solution commit> (+ :current).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../sources.sh
. "$HERE/../sources.sh"
source_defaults
WORK="${LF_BUILD_DIR:-/tmp/lf-build}"

solution=$(solution_commit)
rm -rf "$WORK" && mkdir -p "$WORK/agent-solution"
export_source solution "$solution" "$WORK/agent-solution" pom.xml common/agents/loop-forest
solution=${solution:0:9}
cp -r "$ROOT/service/lf-service" "$WORK/lf-service"
rm -rf "$WORK/lf-service/target"

cat > "$WORK/settings.xml" <<'XML'
<settings><mirrors><mirror><id>huaweicloud</id><mirrorOf>central</mirrorOf>
<url>https://repo.huaweicloud.com/repository/maven/</url></mirror></mirrors></settings>
XML
cat > "$WORK/build.sh" <<'SH'
set -e
cd /build
M="mvn -B -q -s /build/settings.xml"
test -d /root/.m2/repository/com/openjiuwen/agent-core-ext-react-rails \
  || { echo "agent-core-ext-react-rails missing in kbs-m2: run ./kbsuite.sh build-da first" >&2; exit 1; }
$M -N -f agent-solution/pom.xml install
$M -f agent-solution/common/agents/loop-forest/pom.xml install -DskipTests
# Use the exact module just built, even when the solution branch bumps its revision.
version=$(sed -n 's/^version=//p' agent-solution/common/agents/loop-forest/target/maven-archiver/pom.properties)
test -n "$version" || { echo "Missing Loop Forest artifact version" >&2; exit 1; }
$M -f lf-service/pom.xml package "-Dloop-forest.version=$version"
SH
mount_work="$(docker_host_path "$WORK")"
MSYS_NO_PATHCONV=1 docker run --rm -m "${LF_BUILD_MEMORY:-3g}" -e MAVEN_OPTS="${LF_MAVEN_OPTS:--Xmx1536m}" \
  -v "$mount_work:/build" -v kbs-m2:/root/.m2 maven:3.9-eclipse-temurin-17 bash /build/build.sh

lf_labels=()
mapfile -t lf_labels < <(build_input_labels loop-forest)
image_build --build-arg JRE_IMAGE="${LF_JRE_IMAGE:-eclipse-temurin:17-jre}" \
  "${lf_labels[@]}" \
  --label "kb-suite.lf-baseline=solution:$solution" \
  -t "kb-suite/loop-forest:${KBS_BUILD_TAG:-$solution}" -t kb-suite/loop-forest:"${KBS_BUILD_TAG:-current}" \
  -f "$HERE/Dockerfile" "$WORK/lf-service/target"
