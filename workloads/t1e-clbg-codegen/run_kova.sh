#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$DIR/../_common/bench_lib.sh"
lang=kova
cache="$(resolve_exec_cache_dir)/t1e-clbg-codegen/abba/$lang"
python3 "$DIR/run_bench.py" --scale "${BENCH_T1E_SCALE:-small}" --out-dir "$cache" \
    "$@" --langs "$lang" --rounds 1 | tail -n 2
