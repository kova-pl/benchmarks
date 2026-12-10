#!/usr/bin/env bash
# Execute a single self-contained benchmark shard on a Spot SUT VM.
# Supports stateless ABBA rounds and stateful multi-step trajectory sessions,
# preserving committed session checkpoints across Spot preemption retries while
# discarding any interrupted half-session.
set -euo pipefail

WORK_ROOT="${BENCH_WORK_ROOT:-/mnt/bench}"
BUCKET=""
RUN_ID=""
SHARD_ID=""
ROUNDS=10
LANGS_CSV="kova"
ANCHOR_BASE="v0.4.3"
ANCHOR_PREV=""
HEAD_TAG="HEAD"
TRACK="idiomatic"
LOADGEN_IP=""
MODE="auto"
SEED="20261210"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --work-root) WORK_ROOT="$2"; shift 2 ;;
    --bucket) BUCKET="${2#gs://}"; shift 2 ;;
    --run-id) RUN_ID="$2"; shift 2 ;;
    --shard) SHARD_ID="$2"; shift 2 ;;
    --rounds) ROUNDS="$2"; shift 2 ;;
    --langs) LANGS_CSV="$2"; shift 2 ;;
    --anchor-base) ANCHOR_BASE="$2"; shift 2 ;;
    --anchor-prev) ANCHOR_PREV="$2"; shift 2 ;;
    --head) HEAD_TAG="$2"; shift 2 ;;
    --track) TRACK="$2"; shift 2 ;;
    --loadgen-ip) LOADGEN_IP="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --seed) SEED="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

for _ in $(seq 1 120); do
  [[ -f "${WORK_ROOT}/BOOTSTRAP_READY" ]] && break
  sleep 1
done
if [[ ! -f "${WORK_ROOT}/BOOTSTRAP_READY" ]]; then
  echo "Error: VM bootstrap did not complete within timeout." >&2
  exit 1
fi

export PATH="${WORK_ROOT}/toolchains/rust/bin:${WORK_ROOT}/toolchains/go/bin:${WORK_ROOT}/toolchains/zig:${WORK_ROOT}/toolchains/node/bin:${WORK_ROOT}/toolchains/oha/bin:${PATH}"
export PYTHONPATH="${WORK_ROOT}/suite/src${PYTHONPATH:+:${PYTHONPATH}}"

# Auto-detect trajectory.json in the resolved workload directory when --mode is not explicitly fixed.
if [[ "${MODE}" == "auto" ]]; then
  STRIPPED_SHARD="$(printf '%s' "${SHARD_ID}" | sed -E 's/-(x86_64|aarch64|arm64|amd64)$//')"
  if [[ -f "${WORK_ROOT}/suite/workloads/${SHARD_ID}/trajectory.json" || -f "${WORK_ROOT}/suite/workloads/${STRIPPED_SHARD}/trajectory.json" ]]; then
    MODE="trajectory"
  else
    MODE="abba"
  fi
fi

mkdir -p "${WORK_ROOT}/out"
OUT_FILE="${WORK_ROOT}/out/${SHARD_ID}.jsonl"

# Always discard uncommitted half-session or half-pair staging journals from any interrupted attempt.
rm -f "${OUT_FILE}.session.tmp" "${OUT_FILE}.pair.tmp"

# Hydrate any committed session checkpoint from GCS when resuming on a replacement Spot VM.
if [[ ! -f "${OUT_FILE}" && -n "${BUCKET}" && -n "${RUN_ID}" ]] && command -v gcloud >/dev/null 2>&1; then
  gcloud storage cp "gs://${BUCKET}/runs/${RUN_ID}/checkpoints/${SHARD_ID}.jsonl" "${OUT_FILE}" >/dev/null 2>&1 || true
fi

set +e
python3 -m kova_bench.abba \
  --work-root "${WORK_ROOT}" \
  --run-id "${RUN_ID}" \
  --shard "${SHARD_ID}" \
  --rounds "${ROUNDS}" \
  --langs "${LANGS_CSV}" \
  --anchor-base "${ANCHOR_BASE}" \
  --anchor-prev "${ANCHOR_PREV}" \
  --head "${HEAD_TAG}" \
  --track "${TRACK}" \
  --loadgen-ip "${LOADGEN_IP}" \
  --mode "${MODE}" \
  --seed "${SEED}" \
  --output "${OUT_FILE}"
RUNNER_RC=$?
set -e

rm -f "${OUT_FILE}.session.tmp" "${OUT_FILE}.pair.tmp"

if [[ -f "${WORK_ROOT}/PREEMPTED" || "${RUNNER_RC}" -eq 75 ]]; then
  echo "Spot preemption detected during shard ${SHARD_ID}; discarded uncommitted half-session while preserving committed checkpoints." >&2
  if [[ -s "${OUT_FILE}" && -n "${BUCKET}" && -n "${RUN_ID}" ]] && command -v gcloud >/dev/null 2>&1; then
    gcloud storage cp "${OUT_FILE}" "gs://${BUCKET}/runs/${RUN_ID}/checkpoints/${SHARD_ID}.jsonl" >/dev/null 2>&1 || true
  fi
  exit 75
fi

if [[ "${RUNNER_RC}" -ne 0 ]]; then
  exit "${RUNNER_RC}"
fi

if [[ -n "${BUCKET}" && -n "${RUN_ID}" ]]; then
  gcloud storage cp "${OUT_FILE}" "gs://${BUCKET}/runs/${RUN_ID}/shards/${SHARD_ID}.jsonl"
fi
