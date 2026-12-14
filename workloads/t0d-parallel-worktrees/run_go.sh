#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"
GO_EXE="$(resolve_tool_bin go go)"
exec python3 "${DIR}/run_bench.py" --lang go --tool-bin "${GO_EXE}" "$@"
