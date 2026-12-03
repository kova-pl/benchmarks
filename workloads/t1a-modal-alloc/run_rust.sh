#!/usr/bin/env bash
# T1-A Modal Memory & Allocator Benchmark — Rust runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

NODES="${BENCH_T1A_NODES:-65536}"
SLOTS="${BENCH_T1A_SLOTS:-4096}"
REQS="${BENCH_T1A_REQUESTS:-20000}"
TRACK="${BENCH_TRACK:-idiomatic}"

RUSTC_EXE="$(resolve_tool_bin rust rustc)"
EXEC_BASE="$(resolve_exec_cache_dir)"
CACHE_DIR="${EXEC_BASE}/t1a-rust-${TRACK}"
BIN_OUT="${CACHE_DIR}/t1a_rust"
mkdir -p "${CACHE_DIR}"

if [[ ! -x "${BIN_OUT}" || "${DIR}/rust/main.rs" -nt "${BIN_OUT}" ]]; then
  EXTRA_FLAGS=()
  if [[ "${TRACK}" == "safe-tuned" ]]; then
    EXTRA_FLAGS=(-C codegen-units=1 -C lto=thin)
  fi
  "${RUSTC_EXE}" --edition=2021 -C opt-level=3 "${EXTRA_FLAGS[@]}" "${DIR}/rust/main.rs" -o "${BIN_OUT}"
fi

EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --nodes "${NODES}" --slots "${SLOTS}" --requests "${REQS}")"
run_measured_target "${BIN_OUT}" "${NODES}" "${SLOTS}" "${REQS}" "${TRACK}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-A Rust checksum mismatch (${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
emit_combined_metrics "${MEASURED_WALL_NS}" "${MEASURED_RSS_KIB}" "${SEC_JSON}" "${MEASURED_METRICS_LINE}"

printf '%s\n' "${MEASURED_CHECKSUM}"
