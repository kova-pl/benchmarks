#!/usr/bin/env bash
# T0 Startup & Module Graph Link Benchmark — Node.js ESM runner.
# Measures cold V8 startup + 50-module ESM graph parse/link/eval before and after leaf edit,
# plus the Node runtime binary's .text/.bss baseline footprint.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

PKGS="${BENCH_T0_PACKAGES:-50}"
NODE_EXE="$(resolve_tool_bin node node)"

SANDBOX="$(mktemp -d "${TMPDIR:-/tmp}/t0-node-XXXXXX")"
trap 'rm -rf "${SANDBOX}"' EXIT

WS="${SANDBOX}/ws"
mkdir -p "${WS}"

python3 "${DIR}/gen_workspace.py" --mode generate --lang node --dir "${WS}" --packages "${PKGS}"
EXP_COLD="$(python3 "${DIR}/gen_workspace.py" --mode checksum --packages "${PKGS}")"
EXP_INCR="$(python3 "${DIR}/gen_workspace.py" --mode checksum --packages "${PKGS}" --edited)"

t0="$(now_ns)"
OUT_COLD="$("${NODE_EXE}" "${WS}/src/main.mjs" | tail -n 1 | tr -d '\r')"
t1="$(now_ns)"
COLD_NS=$((t1 - t0))

if [[ "${OUT_COLD}" != "${EXP_COLD}" ]]; then
  echo "T0 Node cold checksum mismatch: got ${OUT_COLD}, expected ${EXP_COLD}" >&2
  exit 1
fi

python3 "${DIR}/gen_workspace.py" --mode edit-leaf --lang node --dir "${WS}" --packages "${PKGS}"

t2="$(now_ns)"
OUT_INCR="$("${NODE_EXE}" "${WS}/src/main.mjs" | tail -n 1 | tr -d '\r')"
t3="$(now_ns)"
INCR_NS=$((t3 - t2))

if [[ "${OUT_INCR}" != "${EXP_INCR}" ]]; then
  echo "T0 Node edited checksum mismatch: got ${OUT_INCR}, expected ${EXP_INCR}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${NODE_EXE}")"
TEXT_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['text_bytes'])" "${SEC_JSON}")"
BSS_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['bss_bytes'])" "${SEC_JSON}")"
TOTAL_NS=$((COLD_NS + INCR_NS))

write_metrics_json <<EOF
{
  "wall_ns": ${TOTAL_NS},
  "cold_build_ns": ${COLD_NS},
  "incr_leaf_ns": ${INCR_NS},
  "text_bytes": ${TEXT_B},
  "bss_bytes": ${BSS_B}
}
EOF

printf '%s\n' "${OUT_INCR}"
