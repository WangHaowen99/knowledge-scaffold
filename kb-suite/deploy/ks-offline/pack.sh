#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
if [[ -z ${PYTHON:-} ]]; then
    if [[ -n ${MSYSTEM:-} ]]; then PYTHON=python; else PYTHON=python3; fi
fi
exec "$PYTHON" -B "$here/pack.py" "$@"
