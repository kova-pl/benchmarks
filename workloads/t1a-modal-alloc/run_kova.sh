#!/usr/bin/env bash
# T1-A Modal Memory & Allocator Benchmark — Kova runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

NODES="${BENCH_T1A_NODES:-65536}"
SLOTS="${BENCH_T1A_SLOTS:-4096}"
REQS="${BENCH_T1A_REQUESTS:-20000}"
TRACK="${BENCH_TRACK:-idiomatic}"
TAG="${BENCH_TAG:-HEAD}"
SAFE_BOOL="false"
[[ "${TRACK}" == "safe-tuned" ]] && SAFE_BOOL="true"

KOVA_EXE="$(resolve_kova_bin)"
BIN_BASENAME="$(basename "${KOVA_EXE}")"
EXEC_BASE="$(resolve_exec_cache_dir)"
CACHE_DIR="${EXEC_BASE}/t1a-kova-${TAG}-${TRACK}-${NODES}-${SLOTS}-${REQS}"
WS_STAGE="${CACHE_DIR}/ws"
COMPILER_CACHE="${CACHE_DIR}/compiler-cache"
BIN_OUT="${CACHE_DIR}/t1a_kova"
mkdir -p "${WS_STAGE}/src" "${COMPILER_CACHE}"

export KEEL_CACHE_DIR="${COMPILER_CACHE}"
export KEEL_GLOBAL_CACHE_DIR="${COMPILER_CACHE}"
export KOVA_CACHE_DIR="${COMPILER_CACHE}"

if [[ ! -x "${BIN_OUT}" || "${DIR}/kova/src/main.kova" -nt "${BIN_OUT}" || "${KOVA_EXE}" -nt "${BIN_OUT}" ]]; then
  if [[ "${BIN_BASENAME}" == "keelc" ]]; then
    cp "${DIR}/kova-legacy/keel.mod" "${WS_STAGE}/keel.mod"
    sed \
      -e "s/const CFG_NODES: i64 = 65536/const CFG_NODES: i64 = ${NODES}/" \
      -e "s/const CFG_SLOTS: i64 = 4096/const CFG_SLOTS: i64 = ${SLOTS}/" \
      -e "s/const CFG_REQUESTS: i64 = 20000/const CFG_REQUESTS: i64 = ${REQS}/" \
      -e "s/const CFG_SAFE_TUNED: bool = false/const CFG_SAFE_TUNED: bool = ${SAFE_BOOL}/" \
      "${DIR}/kova-legacy/src/main.keel" > "${WS_STAGE}/src/main.keel"
  else
    cp "${DIR}/kova/mod.kova" "${WS_STAGE}/mod.kova"
    cp "${DIR}/kova/src/main.kova" "${WS_STAGE}/src/main.kova"
    cat > "${WS_STAGE}/src/bench_cfg.kova" <<EOF
package main

pub const CFG_NODES: i64 = ${NODES}
pub const CFG_SLOTS: i64 = ${SLOTS}
pub const CFG_REQUESTS: i64 = ${REQS}
pub const CFG_SAFE_TUNED: bool = ${SAFE_BOOL}
EOF
  fi
  "${KOVA_EXE}" build "${WS_STAGE}" -O3 -o "${BIN_OUT}" >/dev/null
fi

EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --nodes "${NODES}" --slots "${SLOTS}" --requests "${REQS}")"
run_measured_target "${BIN_OUT}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-A Kova checksum mismatch (${TAG}/${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
emit_combined_metrics "${MEASURED_WALL_NS}" "${MEASURED_RSS_KIB}" "${SEC_JSON}" "${MEASURED_METRICS_LINE}"

printf '%s\n' "${MEASURED_CHECKSUM}"
