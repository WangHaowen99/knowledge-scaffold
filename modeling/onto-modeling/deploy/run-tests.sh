#!/usr/bin/env bash
# Run against the complete checkout: tests also read packs, plugins and Consumer.
set -euo pipefail

usage() {
    echo "Usage: bash modeling/onto-modeling/deploy/run-tests.sh [all|frontend|backend|cross-repo]"
    echo "Dependencies must be installed first. PYTHON selects the test interpreter."
    echo "ONTO_TEST_REPORT_DIR selects the report directory (default: .tmp/onto-modeling-tests)."
    echo "Backend/cross-repo require CONSUMER_TEST_BACKEND and CONSUMER_TEST_REVISION (full commit SHA)."
    echo "CONSUMER_TEST_ALLOW_DIRTY=1 permits local development only, never release evidence."
}

mode=${1:-all}
case "$mode" in
    all|frontend|backend|cross-repo) ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    usage >&2
    exit 2
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$script_dir/../../.." && pwd)
modeling_root="$repo_root/modeling/onto-modeling"
python_bin=${PYTHON:-python3}

# Check before running either suite, so an incomplete sandbox fails immediately.
required=(
    modeling/onto-modeling/Dockerfile
    modeling/onto-modeling/backend/tests/fixtures/ui_api_ranges.json
    modeling/onto-modeling/assets/packs/diagram/ui/flowchart/FlowchartDialog.jsx
    modeling/onto-modeling/plugins/build_pack.py
    modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py
    modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py
    modeling/onto-modeling/plugins/common-ontology/ui/page/index.html
    modeling/onto-modeling/frontend/package.json
    modeling/onto-modeling/frontend/tests/pack-resolve.mjs
    modeling/onto-modeling/frontend/tests/pack-resolve-hooks.mjs
    modeling/onto-modeling/frontend/build/precompress.js
    consumer/backend/agent/direct_execution/provider_broker.py
    consumer/backend/ontology/operation_execution.py
)
missing=0
for path in "${required[@]}"; do
    if [[ ! -f "$repo_root/$path" ]]; then
        echo "Missing test source: $path" >&2
        missing=1
    fi
done
if (( missing )); then
    echo "Use a complete repository checkout and preserve modeling/onto-modeling and consumer/backend paths." >&2
    exit 2
fi

report_dir=${ONTO_TEST_REPORT_DIR:-"$repo_root/.tmp/onto-modeling-tests"}
mkdir -p -- "$report_dir"
report_dir=$(cd -- "$report_dir" && pwd)

if [[ "$mode" != frontend ]]; then
    export CONSUMER_TEST_BACKEND=${CONSUMER_TEST_BACKEND:-"$repo_root/../agent-solution/common/knowledge-scaffold/consumer/backend"}
    export ONTO_WEB_DATA_DIR="$report_dir/runtime"
    export LOG_DIR="$report_dir/logs"
    "$python_bin" "$script_dir/check-consumer-tests.py" \
        --report "$report_dir/consumer-test-environment.json"
fi

run_frontend() (
    cd -- "$modeling_root/frontend"
    # package.json owns the @packs/@onto loader; do not replace this with node --test.
    npm test -- --test-reporter=spec --test-reporter=junit \
        --test-reporter-destination=stdout \
        --test-reporter-destination="$report_dir/onto-modeling-frontend.xml"
)

run_backend() (
    cd -- "$modeling_root/backend"
    # Keep test state outside the source tree, including for a read-only checkout.
    export ONTO_WEB_DATA_DIR="$report_dir/runtime"
    export LOG_DIR="$report_dir/logs"
    if [[ "$mode" == cross-repo ]]; then
        "$python_bin" -m pytest \
            tests/test_deterministic_contract.py::test_exported_package_passes_consumer_install_validation \
            tests/test_deterministic_contract.py::test_generated_parser_runs_through_consumer_execution_service \
            --junitxml="$report_dir/onto-modeling-cross-repo.xml"
    else
        "$python_bin" -m pytest tests/ --junitxml="$report_dir/onto-modeling-backend.xml"
    fi
)

frontend_status=0
backend_status=0
if [[ "$mode" == all || "$mode" == frontend ]]; then
    run_frontend || frontend_status=$?
fi
if [[ "$mode" != frontend ]]; then
    run_backend || backend_status=$?
fi
echo "onto-modeling: frontend exit=$frontend_status; backend exit=$backend_status"
if (( frontend_status != 0 || backend_status != 0 )); then
    exit 1
fi
