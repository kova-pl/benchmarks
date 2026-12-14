#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"
NODE_EXE="$(resolve_tool_bin node node)"
exec python3 "${DIR}/run_bench.py" --lang node --tool-bin "${NODE_EXE}" "$@"
