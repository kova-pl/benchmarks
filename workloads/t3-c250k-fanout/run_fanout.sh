#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${DIR}/../_common/bench_lib.sh"

lang="$1"
go="$(resolve_tool_bin go go)"
case "$lang" in
  kova) compiler="$(resolve_kova_bin)"; ext=kova; flags=(build -O3) ;;
  go) compiler="$go"; ext=go; flags=(build -trimpath) ;;
  *) exit 2 ;;
esac
cache="$(resolve_exec_cache_dir)/fanout-${lang}-${BENCH_TAG:-pinned}"
mkdir -p "$cache"
for workload in server spawn; do
  input="${DIR}/${lang}/${workload}.${ext}"
  binary="${cache}/${workload}"
  if [[ ! -x "$binary" || "$input" -nt "$binary" || "$compiler" -nt "$binary" ]]; then
    "$compiler" "${flags[@]}" -o "$binary" "$input" >&2
  fi
done
loadgen="${cache}/loadgen"
if [[ ! -x "$loadgen" || "${DIR}/loadgen.go" -nt "$loadgen" || "$go" -nt "$loadgen" ]]; then
  "$go" build -trimpath -o "$loadgen" "${DIR}/loadgen.go"
fi
exec python3 "${DIR}/measure_fanout.py" "${cache}/server" "${cache}/spawn" "$loadgen"
