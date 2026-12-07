#!/usr/bin/env bash
# T2-B Wasm32 runtime benchmark — pure V8 JavaScript baseline entrypoint.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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

DEFAULT_JSON="${TMPDIR:-/tmp}/t2b-wasm-node.json"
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
  --node "${NODE_EXE}" \
  --backends js \
  "${@}" \
  ${JSON_ARGS[@]+"${JSON_ARGS[@]}"}
