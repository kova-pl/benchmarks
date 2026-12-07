#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${DIR}/run_bench.py" --packages "${BENCH_T0_PACKAGES:-50}" \
  --rounds "${BENCH_T0_ROUNDS:-1}" --opt "${BENCH_T0_OPT:-release}" "$@" --langs rust --wrapper
