#!/usr/bin/env bash
# T1-B Dispatch, Context & Value-Error Suite — Go runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

ITERS="${BENCH_T1B_ITERS:-2000000}"
TRACK="${BENCH_TRACK:-idiomatic}"

GO_EXE="$(resolve_tool_bin go go)"
EXEC_BASE="$(resolve_exec_cache_dir)"
CACHE_DIR="${EXEC_BASE}/t1b-go-${TRACK}"
BIN_OUT="${CACHE_DIR}/t1b_go"
mkdir -p "${CACHE_DIR}" "${CACHE_DIR}/gocache"

export GOCACHE="${CACHE_DIR}/gocache"
export CGO_ENABLED=0
export GOTOOLCHAIN=local

if [[ ! -x "${BIN_OUT}" || "${DIR}/go/main.go" -nt "${BIN_OUT}" ]]; then
  LDFLAGS=""
  if [[ "${TRACK}" == "safe-tuned" ]]; then
    LDFLAGS="-s -w"
  fi
  "${GO_EXE}" build -trimpath ${LDFLAGS:+-ldflags="${LDFLAGS}"} -o "${BIN_OUT}" "${DIR}/go/main.go"
fi

EXP_CHECKSUM="$(python3 "${DIR}/oracle.py" --iters "${ITERS}")"
run_measured_target "${BIN_OUT}" "${ITERS}" "${TRACK}"

if [[ "${MEASURED_CHECKSUM}" != "${EXP_CHECKSUM}" ]]; then
  echo "T1-B Go checksum mismatch (${TRACK}): got ${MEASURED_CHECKSUM}, expected ${EXP_CHECKSUM}" >&2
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
