#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${DIR}/../_common/bench_lib.sh"
lang="$1"
case "$lang" in
  kova) compiler="$(resolve_kova_bin)"; input="${DIR}/main.kova"; flags=(build -O3) ;;
  go) compiler="$(resolve_tool_bin go go)"; input="${DIR}/main.go"; flags=(build -trimpath) ;;
  rust) compiler="$(resolve_tool_bin rust rustc)"; input="${DIR}/main.rs"; flags=(--edition=2024 -C opt-level=3) ;;
  *) exit 2 ;;
esac

cache="$(resolve_exec_cache_dir)/dispatch-${lang}-${BENCH_TAG:-pinned}"
mkdir -p "$cache"
binary="${cache}/dispatch"
if [[ ! -x "$binary" || "$input" -nt "$binary" || "$compiler" -nt "$binary" ]]; then
  "$compiler" "${flags[@]}" -o "$binary" "$input" >&2
fi

python3 - "$binary" "$lang" <<'PYBENCH'
import json
import os
from pathlib import Path
import subprocess
import sys

binary, language = sys.argv[1:]
phases = ["dynamic", "direct", "generator", "plain"]
expected_phases = phases + (["context"] if language == "kova" else [])
elapsed = 0
for seed, expected in (("0", "2142414646"), ("1", "882769167")):
    proc = subprocess.run([binary], input=seed, capture_output=True, text=True, check=True)
    rows = [line.split() for line in proc.stdout.splitlines()]
    if [row[0] for row in rows] != expected_phases or any(row[2] != expected for row in rows):
        raise SystemExit(f"Incorrect dispatch output for seed {seed}: {proc.stdout}")
    elapsed += sum(int(row[1]) for row in rows[:len(phases)])
if metrics := os.environ.get("KOVA_BENCH_METRICS_JSON"):
    Path(metrics).write_text(json.dumps({"wall_ns": elapsed}), encoding="utf-8")
print("2142414646:882769167")
PYBENCH
