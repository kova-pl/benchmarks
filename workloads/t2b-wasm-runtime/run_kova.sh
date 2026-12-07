#!/usr/bin/env bash
# T2-B Wasm32 runtime benchmark — Kova build + Node execution entrypoint.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

KOVA_EXE="${KOVA_BIN:-}"
if [[ -z "${KOVA_EXE}" ]]; then
  for candidate in \
    "${BENCH_WORK_ROOT:-}/kova/${BENCH_TAG:-HEAD}/bin/kova" \
    "$(command -v kova 2>/dev/null || true)" \
    "$(command -v keelc 2>/dev/null || true)"; do
    if [[ -n "${candidate}" && -x "${candidate}" ]]; then
      KOVA_EXE="${candidate}"
      break
    fi
  done
fi
if [[ -z "${KOVA_EXE}" ]]; then
  echo "Error: Kova compiler not found; set KOVA_BIN" >&2
  exit 1
fi

NODE_EXE="${NODE_BIN:-}"
if [[ -z "${NODE_EXE}" ]]; then
  NODE_EXE="$(command -v node 2>/dev/null || true)"
fi
if [[ -z "${NODE_BIN:-}" && -n "${NODE_EXE}" ]] && command -v mise >/dev/null 2>&1; then
  RESOLVED_NODE="$(mise which node 2>/dev/null || true)"
  if [[ -n "${RESOLVED_NODE}" && -x "${RESOLVED_NODE}" ]]; then
    NODE_EXE="${RESOLVED_NODE}"
  fi
fi
if [[ -z "${NODE_EXE}" ]]; then
  echo "Error: Node.js not found; set NODE_BIN" >&2
  exit 1
fi

DEFAULT_JSON="${TMPDIR:-/tmp}/t2b-wasm-kova.json"
HAS_JSON_OUT="false"
for arg in "$@"; do
  if [[ "${arg}" == "--json-out" || "${arg}" == "--json-out="* ]]; then
    HAS_JSON_OUT="true"
    break
  fi
done

JSON_ARGS=()
if [[ "${HAS_JSON_OUT}" == "false" ]]; then
  OUT_JSON="${KOVA_BENCH_METRICS_JSON:-${DEFAULT_JSON}}"
  JSON_ARGS=(--json-out "${OUT_JSON}")
fi

exec python3 "${DIR}/run_bench.py" \
  --compiler "${KOVA_EXE}" \
  --node "${NODE_EXE}" \
  --backends kova \
  "${@}" \
  ${JSON_ARGS[@]+"${JSON_ARGS[@]}"}
