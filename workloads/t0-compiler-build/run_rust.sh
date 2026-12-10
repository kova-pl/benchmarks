#!/usr/bin/env bash
# T0 Compiler & Artifact Benchmark — Rust (Cargo) runner.
# Supports diamond-50 and chain-12x48fn topologies and debug/release/both build profiles.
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

CARGO_EXE="$(resolve_tool_bin rust cargo)"
RUSTC_EXE="$(resolve_tool_bin rust rustc)"
export RUSTC="${RUSTC_EXE}"
export CARGO_NET_OFFLINE=true
export PYTHONPATH="${DIR}/../../src${PYTHONPATH:+:${PYTHONPATH}}"

EXEC_BASE="$(resolve_exec_cache_dir)"
SANDBOX="$(mktemp -d "${EXEC_BASE}/t0-rust-XXXXXX")"
trap 'rm -rf "${SANDBOX}"' EXIT

measure_cargo() {
  local ws_dir="$1"
  local target_dir="$2"
  local bin_path="$3"
  shift 3
  python3 - "${ws_dir}" "${target_dir}" "${bin_path}" "$@" <<'PY'
import json
import os
import pathlib
import sys
from kova_bench.profiler import profile_command

ws_dir = pathlib.Path(sys.argv[1])
target_dir = pathlib.Path(sys.argv[2])
bin_path = pathlib.Path(sys.argv[3])
cmd = sys.argv[4:]
env = os.environ.copy()
env["CARGO_TARGET_DIR"] = str(target_dir)
env["BENCH_CACHE_DIR"] = str(target_dir)
env["BENCH_BINARY_PATH"] = str(bin_path)
sample = profile_command(cmd, cwd=ws_dir, env=env, watch_dirs=(ws_dir, target_dir))
if sample.exit_code != 0:
    sys.exit(sample.exit_code)
bin_bytes = bin_path.stat().st_size if bin_path.is_file() else 0
written = max(sample.disk_write_bytes, max(0, sample.disk_footprint_after_bytes - sample.disk_footprint_before_bytes), bin_bytes)
print(json.dumps({
    "wall_ns": sample.wall_ns,
    "max_rss_kib": sample.max_rss_kib,
    "binary_bytes": bin_bytes,
    "written_bytes": written,
}))
PY
}

EXP_COLD="$(python3 "${DIR}/gen_workspace.py" --mode checksum --topology "${TOPOLOGY}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}")"
EXP_INCR="$(python3 "${DIR}/gen_workspace.py" --mode checksum --topology "${TOPOLOGY}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}" --edited)"

DEBUG_COLD_NS=0
DEBUG_RSS_KIB=0
DEBUG_BIN_B=0
DEBUG_WRITTEN_B=0

if [[ "${PROFILE}" == "debug" || "${PROFILE}" == "both" ]]; then
  WS_DBG="${SANDBOX}/ws_dbg"
  TARGET_DBG="${SANDBOX}/target_dbg"
  BIN_DBG="${TARGET_DBG}/debug/app"
  mkdir -p "${WS_DBG}" "${TARGET_DBG}"
  python3 "${DIR}/gen_workspace.py" --mode generate --lang rust --topology "${TOPOLOGY}" --dir "${WS_DBG}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}" --track "${BENCH_TRACK:-idiomatic}"

  DBG_JSON="$(measure_cargo "${WS_DBG}" "${TARGET_DBG}" "${BIN_DBG}" "${CARGO_EXE}" build --offline --quiet -p app)"
  DEBUG_COLD_NS="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["wall_ns"])' "${DBG_JSON}")"
  DEBUG_RSS_KIB="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["max_rss_kib"])' "${DBG_JSON}")"
  DEBUG_BIN_B="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["binary_bytes"])' "${DBG_JSON}")"
  DEBUG_WRITTEN_B="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["written_bytes"])' "${DBG_JSON}")"

  OUT_DBG="$("${BIN_DBG}" | tail -n 1 | tr -d '\r')"
  if [[ "${OUT_DBG}" != "${EXP_COLD}" ]]; then
    echo "T0 Rust debug cold checksum mismatch: got ${OUT_DBG}, expected ${EXP_COLD}" >&2
    exit 1
  fi
fi

if [[ "${PROFILE}" == "debug" ]]; then
  WS="${WS_DBG}"
  TARGET_DIR="${TARGET_DBG}"
  BIN_OUT="${BIN_DBG}"
  COLD_NS="${DEBUG_COLD_NS}"
  REL_RSS_KIB="${DEBUG_RSS_KIB}"
  BIN_B="${DEBUG_BIN_B}"
  WRITTEN_B="${DEBUG_WRITTEN_B}"

  python3 "${DIR}/gen_workspace.py" --mode edit-leaf --lang rust --topology "${TOPOLOGY}" --dir "${WS}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}"
  INCR_JSON="$(measure_cargo "${WS}" "${TARGET_DIR}" "${BIN_OUT}" "${CARGO_EXE}" build --offline --quiet -p app)"
else
  WS="${SANDBOX}/ws"
  TARGET_DIR="${SANDBOX}/target"
  BIN_OUT="${TARGET_DIR}/release/app"
  mkdir -p "${WS}" "${TARGET_DIR}"
  python3 "${DIR}/gen_workspace.py" --mode generate --lang rust --topology "${TOPOLOGY}" --dir "${WS}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}" --track "${BENCH_TRACK:-idiomatic}"

  REL_JSON="$(measure_cargo "${WS}" "${TARGET_DIR}" "${BIN_OUT}" "${CARGO_EXE}" build --release --offline --quiet -p app)"
  COLD_NS="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["wall_ns"])' "${REL_JSON}")"
  REL_RSS_KIB="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["max_rss_kib"])' "${REL_JSON}")"
  BIN_B="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["binary_bytes"])' "${REL_JSON}")"
  WRITTEN_B="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["written_bytes"])' "${REL_JSON}")"

  OUT_COLD="$("${BIN_OUT}" | tail -n 1 | tr -d '\r')"
  if [[ "${OUT_COLD}" != "${EXP_COLD}" ]]; then
    echo "T0 Rust cold checksum mismatch: got ${OUT_COLD}, expected ${EXP_COLD}" >&2
    exit 1
  fi

  python3 "${DIR}/gen_workspace.py" --mode edit-leaf --lang rust --topology "${TOPOLOGY}" --dir "${WS}" --packages "${PKGS}" --fns-per-layer "${FNS_PER_LAYER}"
  INCR_JSON="$(measure_cargo "${WS}" "${TARGET_DIR}" "${BIN_OUT}" "${CARGO_EXE}" build --release --offline --quiet -p app)"
fi

INCR_NS="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["wall_ns"])' "${INCR_JSON}")"
INCR_RSS_KIB="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["max_rss_kib"])' "${INCR_JSON}")"
INCR_WRITTEN_B="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["written_bytes"])' "${INCR_JSON}")"

OUT_INCR="$("${BIN_OUT}" | tail -n 1 | tr -d '\r')"
if [[ "${OUT_INCR}" != "${EXP_INCR}" ]]; then
  echo "T0 Rust incremental checksum mismatch: got ${OUT_INCR}, expected ${EXP_INCR}" >&2
  exit 1
fi

MAX_RSS_KIB="${REL_RSS_KIB}"
if (( DEBUG_RSS_KIB > MAX_RSS_KIB )); then MAX_RSS_KIB="${DEBUG_RSS_KIB}"; fi
if (( INCR_RSS_KIB > MAX_RSS_KIB )); then MAX_RSS_KIB="${INCR_RSS_KIB}"; fi

SEC_JSON="$(strip_copy_and_measure_sections "${BIN_OUT}")"
TEXT_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['text_bytes'])" "${SEC_JSON}")"
BSS_B="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['bss_bytes'])" "${SEC_JSON}")"
TOTAL_NS=$((COLD_NS + INCR_NS))
if [[ "${PROFILE}" == "both" ]]; then
  TOTAL_NS=$((DEBUG_COLD_NS + COLD_NS + INCR_NS))
fi
TOTAL_WRITTEN_B=$((DEBUG_WRITTEN_B + WRITTEN_B + INCR_WRITTEN_B))
if [[ "${PROFILE}" == "debug" ]]; then
  TOTAL_WRITTEN_B=$((WRITTEN_B + INCR_WRITTEN_B))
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
  "binary_bytes": ${BIN_B},
  "debug_binary_bytes": ${DEBUG_BIN_B},
  "written_bytes": ${TOTAL_WRITTEN_B},
  "text_bytes": ${TEXT_B},
  "bss_bytes": ${BSS_B}
}
EOF

printf '%s\n' "${OUT_INCR}"
