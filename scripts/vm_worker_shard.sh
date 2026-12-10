#!/usr/bin/env bash
# Execute a single self-contained benchmark shard on a Spot SUT VM.
# Runs co-scheduled ABBA anchor rounds in isolated child processes and uploads
# the completed JSONL atomically to GCS only if no preemption occurred.
set -euo pipefail

WORK_ROOT="/mnt/bench"
BUCKET=""
RUN_ID=""
SHARD_ID=""
ROUNDS=10
LANGS_CSV="kova"
ANCHOR_BASE="v0.4.6"
ANCHOR_PREV=""
HEAD_TAG="HEAD"
TRACK="idiomatic"
LOADGEN_IP=""

while [[ $# -gt 0 ]]; do
  case "$1" in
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
export PYTHONPATH="${WORK_ROOT}/suite/src"
export BENCH_REQUIRE_STAGED_KOVA=1

OUT_FILE="${WORK_ROOT}/out/${SHARD_ID}.jsonl"
rm -f "${OUT_FILE}"

python3 -m kova_bench.abba \
  --work-root "${WORK_ROOT}" \
  --shard "${SHARD_ID}" \
  --rounds "${ROUNDS}" \
  --langs "${LANGS_CSV}" \
  --anchor-base "${ANCHOR_BASE}" \
  --anchor-prev "${ANCHOR_PREV}" \
  --head "${HEAD_TAG}" \
  --track "${TRACK}" \
  --loadgen-ip "${LOADGEN_IP}" \
  --output "${OUT_FILE}"

if [[ -f "${WORK_ROOT}/PREEMPTED" ]]; then
  echo "Spot preemption detected during shard ${SHARD_ID}; discarding partial output." >&2
  rm -f "${OUT_FILE}"
  exit 75
fi

gcloud storage cp "${OUT_FILE}" "gs://${BUCKET}/runs/${RUN_ID}/shards/${SHARD_ID}.jsonl"
