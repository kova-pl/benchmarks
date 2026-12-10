#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${DIR}/../_common/bench_lib.sh"

lang="$1"
go="$(resolve_tool_bin go go)"
codec="${DIR}/../_archive/core-cross-lang/order"
cache="$(resolve_exec_cache_dir)/gateway-${lang}-${BENCH_TAG:-pinned}"
mkdir -p "$cache"
server="${cache}/server"
loadgen="${cache}/loadgen"
if [[ ! -x "$loadgen" || "${DIR}/loadgen.go" -nt "$loadgen" || "$go" -nt "$loadgen" ]]; then
  "$go" build -trimpath -o "$loadgen" "${DIR}/loadgen.go"
fi

case "$lang" in
  kova)
    kova="$(resolve_kova_bin)"
    if [[ ! -x "$server" || "$kova" -nt "$server" || "${DIR}/native.kova" -nt "$server" ||
          "${DIR}/api.kova" -nt "$server" || "${DIR}/order.kova" -nt "$server" ]]; then
      "$kova" build "${DIR}/native.kova" -O3 -o "$server" >&2
    fi
    ;;
  go)
    if [[ ! -x "$server" || "$go" -nt "$server" || "${DIR}/main.go" -nt "$server" ||
          "${codec}/order.go" -nt "$server" ]]; then
      cp "${DIR}/main.go" "${codec}/order.go" "$cache/"
      "$go" build -trimpath -o "$server" "${cache}/main.go" "${cache}/order.go"
    fi
    ;;
  rust)
    rustc="$(resolve_tool_bin rust rustc)"
    if [[ ! -x "$server" || "$rustc" -nt "$server" || "${DIR}/main.rs" -nt "$server" ||
          "${codec}/order.rs" -nt "$server" ]]; then
      mkdir -p "${cache}/gateway" "${cache}/order"
      cp "${DIR}/main.rs" "${cache}/gateway/"
      cp "${codec}/order.rs" "${cache}/order/"
      "$rustc" --edition=2024 -C opt-level=3 -o "$server" "${cache}/gateway/main.rs"
    fi
    ;;
  *) exit 2 ;;
esac

exec python3 "${DIR}/measure_gateway.py" "$server" "$loadgen"
