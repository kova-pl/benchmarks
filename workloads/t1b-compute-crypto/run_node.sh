#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ " $* " != *" --scale "* ]]; then set -- --scale "${BENCH_T1B_SCALE:-small}" "$@"; fi
exec python3 "${DIR}/run_bench.py" --langs node "$@"
