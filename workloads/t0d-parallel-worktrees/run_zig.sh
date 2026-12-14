#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"
ZIG_EXE="$(resolve_tool_bin zig zig)"
exec python3 "${DIR}/run_bench.py" --lang zig --tool-bin "${ZIG_EXE}" "$@"
