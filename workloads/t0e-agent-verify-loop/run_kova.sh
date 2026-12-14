#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"
KOVA_EXE="$(resolve_kova_bin)"
exec python3 "${DIR}/run_bench.py" --lang kova --tool-bin "${KOVA_EXE}" "$@"
