#!/usr/bin/env bash
# T0 Compiler & Artifact Benchmark — Rust (Cargo) runner.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../_common/bench_lib.sh
source "${DIR}/../_common/bench_lib.sh"

PKGS="${BENCH_T0_PACKAGES:-50}"
CARGO_EXE="$(resolve_tool_bin rust cargo)"
RUSTC_EXE="$(resolve_tool_bin rust rustc)"
export RUSTC="${RUSTC_EXE}"

EXEC_BASE="$(resolve_exec_cache_dir)"
SANDBOX="$(mktemp -d "${EXEC_BASE}/t0-rust-XXXXXX")"
trap 'rm -rf "${SANDBOX}"' EXIT

WS="${SANDBOX}/ws"
TARGET_DIR="${SANDBOX}/target"
mkdir -p "${WS}" "${TARGET_DIR}"

python3 "${DIR}/gen_workspace.py" --mode generate --lang rust --dir "${WS}" --packages "${PKGS}" --track "${BENCH_TRACK:-idiomatic}"
EXP_COLD="$(python3 "${DIR}/gen_workspace.py" --mode checksum --packages "${PKGS}")"
EXP_INCR="$(python3 "${DIR}/gen_workspace.py" --mode checksum --packages "${PKGS}" --edited)"

export CARGO_TARGET_DIR="${TARGET_DIR}"
export CARGO_NET_OFFLINE=true

t0="$(now_ns)"
(cd "${WS}" && "${CARGO_EXE}" build --release --offline --quiet -p app)
t1="$(now_ns)"
COLD_NS=$((t1 - t0))

BIN_OUT="${TARGET_DIR}/release/app"
OUT_COLD="$("${BIN_OUT}" | tail -n 1 | tr -d '\r')"
if [[ "${OUT_COLD}" != "${EXP_COLD}" ]]; then
  echo "T0 Rust cold checksum mismatch: got ${OUT_COLD}, expected ${EXP_COLD}" >&2
  exit 1
fi

python3 "${DIR}/gen_workspace.py" --mode edit-leaf --lang rust --dir "${WS}" --packages "${PKGS}"

t2="$(now_ns)"
(cd "${WS}" && "${CARGO_EXE}" build --release --offline --quiet -p app)
t3="$(now_ns)"
INCR_NS=$((t3 - t2))

OUT_INCR="$("${BIN_OUT}" | tail -n 1 | tr -d '\r')"
if [[ "${OUT_INCR}" != "${EXP_INCR}" ]]; then
  echo "T0 Rust incremental checksum mismatch: got ${OUT_INCR}, expected ${EXP_INCR}" >&2
  exit 1
fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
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
