#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"
RUSTC_EXE="$(resolve_tool_bin rust rustc)"
export CARGO_BIN="$(resolve_tool_bin rust cargo)"
exec python3 "${DIR}/run_bench.py" --lang rust --tool-bin "${RUSTC_EXE}" "$@"
