#!/usr/bin/env bash
# T1-A Modal Memory & Allocator Benchmark — Zig runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

NODES="${BENCH_T1A_NODES:-65536}"
SLOTS="${BENCH_T1A_SLOTS:-4096}"
REQS="${BENCH_T1A_REQUESTS:-20000}"
TRACK="${BENCH_TRACK:-idiomatic}"
SAFE_BOOL="false"
[[ "${TRACK}" == "safe-tuned" ]] && SAFE_BOOL="true"

ZIG_EXE="$(resolve_tool_bin zig zig)"
EXEC_BASE="$(resolve_exec_cache_dir)"
CACHE_DIR="${EXEC_BASE}/t1a-zig-${TRACK}-${NODES}-${SLOTS}-${REQS}"
BIN_OUT="${CACHE_DIR}/t1a_zig"
SRC_STAGE="${CACHE_DIR}/src"
mkdir -p "${SRC_STAGE}" "${CACHE_DIR}/zig-cache"

export ZIG_LOCAL_CACHE_DIR="${CACHE_DIR}/zig-cache/local"
export ZIG_GLOBAL_CACHE_DIR="${CACHE_DIR}/zig-cache/global"

if [[ ! -x "${BIN_OUT}" || "${DIR}/zig/main.zig" -nt "${BIN_OUT}" ]]; then
  cp "${DIR}/zig/main.zig" "${SRC_STAGE}/main.zig"
  cat > "${SRC_STAGE}/bench_cfg.zig" <<EOF
pub const nodes: usize = ${NODES};
pub const slots: usize = ${SLOTS};
pub const requests: usize = ${REQS};
pub const safe_tuned: bool = ${SAFE_BOOL};
EOF
  "${ZIG_EXE}" build-exe "${SRC_STAGE}/main.zig" -OReleaseFast -femit-bin="${BIN_OUT}"
fi

EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --nodes "${NODES}" --slots "${SLOTS}" --requests "${REQS}")"
run_measured_target "${BIN_OUT}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-A Zig checksum mismatch (${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
emit_combined_metrics "${MEASURED_WALL_NS}" "${MEASURED_RSS_KIB}" "${SEC_JSON}" "${MEASURED_METRICS_LINE}"

printf '%s\n' "${MEASURED_CHECKSUM}"
