#!/usr/bin/env bash
# Initialize the GCS bucket used for pre-warmed benchmark caches and run ledgers.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT=""
BUCKET=""
LOCATION="us-central1"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: gcs_init_bucket.sh --project <gcp-project> --bucket <bucket-name> [options]

Options:
  --project <id>      Google Cloud project ID (required)
  --bucket <name>     GCS bucket name without gs:// prefix (required)
  --location <loc>    Bucket location (default: us-central1, colocated with cheapest Spot pool)
  --dry-run           Print gcloud storage commands without executing them
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project) PROJECT="$2"; shift 2 ;;
    --bucket) BUCKET="${2#gs://}"; shift 2 ;;
    --location) LOCATION="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown flag: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "${PROJECT}" || -z "${BUCKET}" ]]; then
  echo "Error: --project and --bucket are required." >&2
  usage >&2
  exit 2
fi

run_cmd() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

LIFECYCLE_FILE="${REPO_ROOT}/configs/bucket-lifecycle.json"

if [[ "${DRY_RUN}" -eq 0 ]] && gcloud storage buckets describe "gs://${BUCKET}" --project="${PROJECT}" >/dev/null 2>&1; then
  echo "Bucket gs://${BUCKET} already exists; updating lifecycle and access controls."
else
  run_cmd gcloud storage buckets create "gs://${BUCKET}" \
    --project="${PROJECT}" \
    --location="${LOCATION}" \
    --default-storage-class=STANDARD \
    --uniform-bucket-level-access \
    --public-access-prevention
fi

run_cmd gcloud storage buckets update "gs://${BUCKET}" \
  --project="${PROJECT}" \
  --lifecycle-file="${LIFECYCLE_FILE}" \
  --uniform-bucket-level-access \
  --public-access-prevention

echo "Configured gs://${BUCKET} (location=${LOCATION}, lifecycle=${LIFECYCLE_FILE})."
