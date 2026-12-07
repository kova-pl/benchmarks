#!/usr/bin/env bash
# T1-C JSON/text workload — Node.js runner wrapper.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${DIR}/run_bench.py" --langs node "$@"
