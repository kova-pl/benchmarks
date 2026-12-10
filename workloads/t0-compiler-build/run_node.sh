#!/usr/bin/env bash
# T0 Startup & Module Graph Link Benchmark — Node.js ESM runner.
# Measures cold V8 startup + ESM module graph parse/link/eval before and after leaf edit.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

TOPOLOGY="${BENCH_T0_TOPOLOGY:-diamond-50}"
FNS_PER_LAYER="${BENCH_T0_FNS_PER_LAYER:-48}"
if [[ -n "${BENCH_T0_PACKAGES:-}" ]]; then
  PKGS="${BENCH_T0_PACKAGES}"
elif [[ "${TOPOLOGY}" == "chain-12x48fn" ]]; then
  PKGS=12
else
  PKGS=50
fi
PROFILE="${BENCH_BUILD_PROFILE:-release}"

NODE_EXE="$(resolve_tool_bin node node)"

SANDBOX="$(mktemp -d "${TMPDIR:-/tmp}/t0-node-XXXXXX")"
trap 'rm -rf "${SANDBOX}"' EXIT

WS="${SANDBOX}/ws"
mkdir -p "${WS}"

python3 "${DIR}/gen_workspace.py" --mode generate --lang node --topology "${TOPOLOGY}" --dir "${WS}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}"
EXP_COLD="$(python3 "${DIR}/gen_workspace.py" --mode checksum --topology "${TOPOLOGY}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}")"
EXP_INCR="$(python3 "${DIR}/gen_workspace.py" --mode checksum --topology "${TOPOLOGY}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}" --edited)"

run_measured_target "${NODE_EXE}" "${WS}/src/main.mjs"
COLD_NS="${MEASURED_WALL_NS}"
COLD_RSS_KIB="${MEASURED_RSS_KIB}"
OUT_COLD="${MEASURED_CHECKSUM}"

if [[ "${OUT_COLD}" != "${EXP_COLD}" ]]; then
  echo "T0 Node cold checksum mismatch: got ${OUT_COLD}, expected ${EXP_COLD}" >&2
  exit 1
fi

DEBUG_COLD_NS=0
DEBUG_RSS_KIB=0
if [[ "${PROFILE}" == "debug" ]]; then
  DEBUG_COLD_NS="${COLD_NS}"
  DEBUG_RSS_KIB="${COLD_RSS_KIB}"
elif [[ "${PROFILE}" == "both" ]]; then
  run_measured_target "${NODE_EXE}" "${WS}/src/main.mjs"
  DEBUG_COLD_NS="${MEASURED_WALL_NS}"
  DEBUG_RSS_KIB="${MEASURED_RSS_KIB}"
  if [[ "${MEASURED_CHECKSUM}" != "${EXP_COLD}" ]]; then
    echo "T0 Node debug cold checksum mismatch: got ${MEASURED_CHECKSUM}, expected ${EXP_COLD}" >&2
    exit 1
  fi
fi

python3 "${DIR}/gen_workspace.py" --mode edit-leaf --lang node --topology "${TOPOLOGY}" --dir "${WS}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}"

run_measured_target "${NODE_EXE}" "${WS}/src/main.mjs"
INCR_NS="${MEASURED_WALL_NS}"
INCR_RSS_KIB="${MEASURED_RSS_KIB}"
OUT_INCR="${MEASURED_CHECKSUM}"

if [[ "${OUT_INCR}" != "${EXP_INCR}" ]]; then
  echo "T0 Node edited checksum mismatch: got ${OUT_INCR}, expected ${EXP_INCR}" >&2
  exit 1
fi

MAX_RSS_KIB="${COLD_RSS_KIB}"
if (( DEBUG_RSS_KIB > MAX_RSS_KIB )); then MAX_RSS_KIB="${DEBUG_RSS_KIB}"; fi
if (( INCR_RSS_KIB > MAX_RSS_KIB )); then MAX_RSS_KIB="${INCR_RSS_KIB}"; fi

BUNDLE_BYTES="$(python3 -c 'import pathlib,sys; print(sum(p.stat().st_size for p in pathlib.Path(sys.argv[1]).rglob("*") if p.is_file()))' "${WS}")"

SEC_JSON="$(strip_copy_and_measure_sections "${NODE_EXE}")"
TEXT_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['text_bytes'])" "${SEC_JSON}")"
BSS_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['bss_bytes'])" "${SEC_JSON}")"
TOTAL_NS=$((COLD_NS + INCR_NS))
if [[ "${PROFILE}" == "both" ]]; then
  TOTAL_NS=$((DEBUG_COLD_NS + COLD_NS + INCR_NS))
fi

write_metrics_json <<EOF
{
  "topology": "${TOPOLOGY}",
  "profile": "${PROFILE}",
  "packages": ${PKGS},
  "wall_ns": ${TOTAL_NS},
  "cold_build_ns": ${COLD_NS},
  "debug_cold_build_ns": ${DEBUG_COLD_NS},
  "incr_leaf_ns": ${INCR_NS},
  "max_rss_kib": ${MAX_RSS_KIB},
  "debug_max_rss_kib": ${DEBUG_RSS_KIB},
  "binary_bytes": ${BUNDLE_BYTES},
  "debug_binary_bytes": ${BUNDLE_BYTES},
  "written_bytes": ${BUNDLE_BYTES},
  "text_bytes": ${TEXT_B},
  "bss_bytes": ${BSS_B}
}
EOF

printf '%s\n' "${OUT_INCR}"
