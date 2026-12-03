#!/usr/bin/env bash
# T1-A Modal Memory & Allocator Benchmark — Node.js runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

NODES="${BENCH_T1A_NODES:-65536}"
SLOTS="${BENCH_T1A_SLOTS:-4096}"
REQS="${BENCH_T1A_REQUESTS:-20000}"
TRACK="${BENCH_TRACK:-idiomatic}"

NODE_EXE="$(resolve_tool_bin node node)"
EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --nodes "${NODES}" --slots "${SLOTS}" --requests "${REQS}")"

run_measured_target "${NODE_EXE}" "${DIR}/node/main.mjs" "${NODES}" "${SLOTS}" "${REQS}" "${TRACK}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-A Node checksum mismatch (${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${NODE_EXE}")"
emit_combined_metrics "${MEASURED_WALL_NS}" "${MEASURED_RSS_KIB}" "${SEC_JSON}" "${MEASURED_METRICS_LINE}"

printf '%s\n' "${MEASURED_CHECKSUM}"
