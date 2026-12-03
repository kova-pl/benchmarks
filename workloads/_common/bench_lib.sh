#!/usr/bin/env bash
# Shared toolchain discovery, isolated target execution, and ELF section helpers.
set -euo pipefail

COMMON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

now_ns() {
  python3 -c 'import time; print(time.time_ns())'
}

resolve_exec_cache_dir() {
  local candidates=()
  if [[ -n "${BENCH_WORK_ROOT:-}" ]]; then
    candidates+=("${BENCH_WORK_ROOT}/work/bin-cache")
  fi
  if [[ -n "${HOME:-}" ]]; then
    candidates+=("${HOME}/.cache/kovar-bench/bin-cache")
  fi
  candidates+=(
    "/var/tmp/kovar-bench-bin-cache-${UID:-0}"
    "${TMPDIR:-/tmp}/kovar-bench-bin-cache-${UID:-0}"
  )

  local cand probe
  for cand in "${candidates[@]}"; do
    mkdir -p "${cand}" 2>/dev/null || continue
    probe="${cand}/.exec_probe_$$"
    if (printf '#!/bin/sh\nexit 0\n' > "${probe}" && chmod +x "${probe}" && "${probe}") 2>/dev/null; then
      rm -f "${probe}"
      printf '%s\n' "${cand}"
      return 0
    fi
    rm -f "${probe}" 2>/dev/null || true
  done

  echo "Error: No executable scratch directory available (all candidates mounted noexec)" >&2
  return 1
}

resolve_kovar_bin() {
  local tag="${BENCH_TAG:-HEAD}"
  local wroot="${BENCH_WORK_ROOT:-/mnt/bench}"
  local candidates=(
    "${wroot}/kovar/${tag}/bin/kovar"
    "${wroot}/kovar/${tag}/bin/kova"
    "${wroot}/kovar/${tag}/bin/keelc"
    "${wroot}/kovar/${tag}/kovar"
    "${wroot}/kovar/${tag}/kova"
    "${wroot}/kovar/${tag}/keelc"
    "${KOVAR_BIN:-}"
    "${KEEL_BIN:-}"
  )
  for c in "${candidates[@]}"; do
    if [[ -n "${c}" && -x "${c}" ]]; then
      printf '%s\n' "${c}"
      return 0
    fi
  done
  for name in kovar kova keelc; do
    if command -v "${name}" >/dev/null 2>&1; then
      command -v "${name}"
      return 0
    fi
  done
  echo "Error: Kovar compiler binary (kovar/kova/keelc) not found for tag=${tag}" >&2
  return 1
}

resolve_tool_bin() {
  local lang="$1"
  local bin_name="$2"
  local wroot="${BENCH_WORK_ROOT:-/mnt/bench}"
  local staged=(
    "${wroot}/toolchains/${lang}/bin/${bin_name}"
    "${wroot}/toolchains/${lang}/${bin_name}"
  )
  for s in "${staged[@]}"; do
    if [[ -x "${s}" ]]; then
      printf '%s\n' "${s}"
      return 0
    fi
  done
  if command -v "${bin_name}" >/dev/null 2>&1; then
    command -v "${bin_name}"
    return 0
  fi
  echo "Error: Required toolchain binary '${bin_name}' not found for lang=${lang}" >&2
  return 1
}

strip_copy_and_measure_sections() {
  local bin_path="$1"
  python3 "${COMMON_DIR}/elf_sections.py" "${bin_path}"
}

write_metrics_json() {
  local dest="${KOVAR_BENCH_METRICS_JSON:-}"
  [[ -z "${dest}" ]] && return 0
  mkdir -p "$(dirname "${dest}")"
  cat > "${dest}"
}

# Execute a compiled or interpreted target command in an isolated child process,
# capturing exact kernel ru_maxrss (KiB), wall_ns, optional "METRICS {...}" header,
# and final checksum line.
# Sets globals: MEASURED_WALL_NS, MEASURED_RSS_KIB, MEASURED_METRICS_LINE, MEASURED_CHECKSUM.
run_measured_target() {
  local meta_tmp
  meta_tmp="$(mktemp "${TMPDIR:-/tmp}/bench-meta-XXXXXX")"
  local out_raw=""
  out_raw="$(python3 - "${meta_tmp}" "$@" <<'PY'
import pathlib
import platform
import resource
import subprocess
import sys
import time

meta_path = pathlib.Path(sys.argv[1])
cmd = sys.argv[2:]
t0 = time.perf_counter_ns()
proc = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=sys.stderr, text=True)
wall_ns = time.perf_counter_ns() - t0
ru = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
rss_kib = int(ru // 1024) if platform.system() == "Darwin" else int(ru)
meta_path.write_text(f"{wall_ns} {rss_kib}\n", encoding="utf-8")
sys.stdout.write(proc.stdout)
PY
)"
  read -r MEASURED_WALL_NS MEASURED_RSS_KIB < "${meta_tmp}"
  rm -f "${meta_tmp}"

  MEASURED_METRICS_LINE=""
  local first_line
  first_line="$(printf '%s\n' "${out_raw}" | head -n 1 | tr -d '\r')"
  if [[ "${first_line}" == METRICS\ * ]]; then
    MEASURED_METRICS_LINE="${first_line#METRICS }"
  fi
  MEASURED_CHECKSUM="$(printf '%s\n' "${out_raw}" | tail -n 1 | tr -d '\r')"
}

emit_combined_metrics() {
  local wall_ns="$1"
  local rss_kib="$2"
  local sec_json="$3"
  local inner_json="${4-}"
  [[ -z "${inner_json}" ]] && inner_json="{}"
  local dest="${KOVAR_BENCH_METRICS_JSON:-}"
  [[ -z "${dest}" ]] && return 0
  mkdir -p "$(dirname "${dest}")"
  python3 - "${dest}" "${wall_ns}" "${rss_kib}" "${sec_json}" "${inner_json}" <<'PY'
import json
import pathlib
import sys

dest = pathlib.Path(sys.argv[1])
wall_ns = int(sys.argv[2])
rss_kib = int(sys.argv[3])
sec = json.loads(sys.argv[4]) if sys.argv[4] else {}
inner = json.loads(sys.argv[5]) if sys.argv[5] else {}

payload = {
    "wall_ns": int(inner.get("wall_ns", wall_ns)),
    "proc_wall_ns": wall_ns,
    "max_rss_kib": rss_kib,
    "text_bytes": int(sec.get("text_bytes", 0)),
    "bss_bytes": int(sec.get("bss_bytes", 0)),
}
for k in ("alloc_count", "alloc_bytes", "aba_rejects"):
    if k in inner and inner[k] is not None:
        payload[k] = int(inner[k])

dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
}
