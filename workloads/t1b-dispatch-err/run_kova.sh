#!/usr/bin/env bash
# T1-B Dispatch, Context & Value-Error Suite — Kova runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

ITERS="${BENCH_T1B_ITERS:-2000000}"
TRACK="${BENCH_TRACK:-idiomatic}"
TAG="${BENCH_TAG:-HEAD}"

KOVA_EXE="$(resolve_kova_bin)"
EXEC_BASE="$(resolve_exec_cache_dir)"
CACHE_DIR="${EXEC_BASE}/t1b-kova-${TAG}"
COMPILER_CACHE="${CACHE_DIR}/compiler-cache"
BIN_OUT="${CACHE_DIR}/t1b_kova"
mkdir -p "${COMPILER_CACHE}"

export KOVA_CACHE_DIR="${COMPILER_CACHE}"

if [[ ! -x "${BIN_OUT}" || "${DIR}/kova/src/main.kova" -nt "${BIN_OUT}" || "${KOVA_EXE}" -nt "${BIN_OUT}" ]]; then
  "${KOVA_EXE}" build "${DIR}/kova" -O3 --global-cache-dir "${COMPILER_CACHE}" -o "${BIN_OUT}" >/dev/null
fi

EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --iters "${ITERS}")"
run_measured_target "${BIN_OUT}" "${ITERS}" "${TRACK}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-B Kova checksum mismatch (${TAG}/${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
emit_combined_metrics "${MEASURED_WALL_NS}" "${MEASURED_RSS_KIB}" "${SEC_JSON}" "${MEASURED_METRICS_LINE}"
if [[ -n "${KOVA_BENCH_METRICS_JSON:-}" && -n "${MEASURED_METRICS_LINE}" ]]; then
  python3 - "${KOVA_BENCH_METRICS_JSON}" "${MEASURED_METRICS_LINE}" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
base = json.loads(p.read_text(encoding="utf-8"))
extra = json.loads(sys.argv[2])
for k, v in extra.items():
    if k not in base:
        base[k] = v
p.write_text(json.dumps(base, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
fi

[[ -n "${MEASURED_METRICS_LINE}" ]] && printf 'METRICS %s\n' "${MEASURED_METRICS_LINE}"
printf '%s\n' "${MEASURED_CHECKSUM}"
