#!/usr/bin/env bash
# Shared toolchain discovery, isolated process-tree telemetry execution, and ELF section helpers.
set -euo pipefail

COMMON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_SRC_DIR="$(cd "${COMMON_DIR}/../../src" 2>/dev/null && pwd || true)"

# Support KOVA_BENCH_METRICS_JSON with legacy KOVAR_BENCH_METRICS_JSON fallback.
export KOVA_BENCH_METRICS_JSON="${KOVA_BENCH_METRICS_JSON:-${KOVAR_BENCH_METRICS_JSON:-}}"

now_ns() {
  python3 -c 'import time; print(time.time_ns())'
}

resolve_exec_cache_dir() {
  local candidates=()
  if [[ -n "${BENCH_WORK_ROOT:-}" ]]; then
    candidates+=("${BENCH_WORK_ROOT}/work/bin-cache")
  fi
  if [[ -n "${HOME:-}" ]]; then
    candidates+=("${HOME}/.cache/kova-bench/bin-cache")
  fi
  candidates+=(
    "/var/tmp/kova-bench-bin-cache-${UID:-0}"
    "${TMPDIR:-/tmp}/kova-bench-bin-cache-${UID:-0}"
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

resolve_kova_bin() {
  local tag="${BENCH_TAG:-HEAD}"
  local wroot="${BENCH_WORK_ROOT:-/mnt/bench}"
  local candidates=(
    "${wroot}/kova/${tag}/bin/kova"
    "${wroot}/kova/${tag}/bin/keelc"
    "${wroot}/kova/${tag}/kova"
    "${wroot}/kova/${tag}/keelc"
    "${KOVA_BIN:-}"
    "${KEEL_BIN:-}"
  )
  for c in "${candidates[@]}"; do
    if [[ -n "${c}" && -x "${c}" ]]; then
      printf '%s\n' "${c}"
      return 0
    fi
  done
  for name in kova keelc; do
    if command -v "${name}" >/dev/null 2>&1; then
      command -v "${name}"
      return 0
    fi
  done
  echo "Error: Kova compiler binary (kova/keelc) not found for tag=${tag}" >&2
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
  local dest="${KOVA_BENCH_METRICS_JSON:-${KOVAR_BENCH_METRICS_JSON:-}}"
  [[ -z "${dest}" ]] && return 0
  mkdir -p "$(dirname "${dest}")"
  if [[ -n "${MEASURED_TELEMETRY_JSON:-}" ]]; then
    local py_merge='import json, pathlib, sys
dest = pathlib.Path(sys.argv[1])
telem = json.loads(sys.argv[2]) if sys.argv[2] else {}
raw = sys.stdin.read()
payload = json.loads(raw) if raw.strip() else {}
for key in ("simultaneous_tree_peak_rss_kib", "simultaneous_tree_peak_pss_kib", "os_read_bytes", "os_write_bytes", "allocated_disk_bytes", "unique_inode_count"):
    if key not in payload and key in telem:
        payload[key] = telem[key]
dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")'
    python3 -c "${py_merge}" "${dest}" "${MEASURED_TELEMETRY_JSON}" 
  else
    cat > "${dest}"
  fi
}

# Execute a target command under the high-frequency kova_bench.telemetry /proc tree sampler.
# Optional leading flags: --footprint-path <dir_or_file> (repeatable), --interval-ms <ms>.
# Sets globals:
#   MEASURED_WALL_NS, MEASURED_RSS_KIB, MEASURED_METRICS_LINE, MEASURED_CHECKSUM,
#   MEASURED_TELEMETRY_JSON, MEASURED_TREE_PEAK_RSS_KIB, MEASURED_TREE_PEAK_PSS_KIB,
#   MEASURED_OS_READ_BYTES, MEASURED_OS_WRITE_BYTES, MEASURED_ALLOCATED_DISK_BYTES,
#   MEASURED_UNIQUE_INODE_COUNT.
run_sampled_tree_target() {
  local footprint_args=()
  local interval_ms="${KOVA_BENCH_SAMPLE_MS:-2.0}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --footprint-path|--footprint-dir)
        footprint_args+=("--footprint-path" "$2")
        shift 2
        ;;
      --interval-ms)
        interval_ms="$2"
        shift 2
        ;;
      --)
        shift
        break
        ;;
      *)
        break
        ;;
    esac
  done

  if [[ ${#footprint_args[@]} -eq 0 ]]; then
    if [[ -n "${BENCH_FOOTPRINT_DIRS:-}" ]]; then
      local IFS=":"
      local fdir
      for fdir in ${BENCH_FOOTPRINT_DIRS}; do
        [[ -n "${fdir}" ]] && footprint_args+=("--footprint-path" "${fdir}")
      done
    else
      [[ -n "${KOVA_CACHE_DIR:-}" && -e "${KOVA_CACHE_DIR}" ]] && footprint_args+=("--footprint-path" "${KOVA_CACHE_DIR}")
      [[ -n "${BENCH_CACHE_DIR:-}" && -e "${BENCH_CACHE_DIR}" ]] && footprint_args+=("--footprint-path" "${BENCH_CACHE_DIR}")
      if [[ $# -ge 1 && -e "$1" ]]; then
        case "$1" in
          /usr/*|/bin/*|/sbin/*|/lib/*|/opt/*) ;;
          *) footprint_args+=("--footprint-path" "$1") ;;
        esac
      fi
      if [[ ${#footprint_args[@]} -eq 0 && $# -ge 2 && -f "$2" ]]; then
        case "$2" in
          /usr/*|/bin/*|/sbin/*|/lib/*|/opt/*) ;;
          *) footprint_args+=("--footprint-path" "$2") ;;
        esac
      fi
    fi
  fi

  local meta_tmp
  meta_tmp="$(mktemp "${TMPDIR:-/tmp}/bench-meta-XXXXXX")"
  local py_path="${REPO_SRC_DIR}${PYTHONPATH:+:${PYTHONPATH}}"
  local out_raw=""
  out_raw="$(PYTHONPATH="${py_path}" python3 -m kova_bench.telemetry \
    --meta-out "${meta_tmp}" \
    --interval-ms "${interval_ms}" \
    "${footprint_args[@]}" \
    -- "$@")"

  MEASURED_TELEMETRY_JSON="$(cat "${meta_tmp}")"
  rm -f "${meta_tmp}"

  local parsed_fields
  parsed_fields="$(python3 - "${MEASURED_TELEMETRY_JSON}" <<'PY'
import json
import sys

d = json.loads(sys.argv[1])
fields = [
    str(d.get("wall_ns", 0)),
    str(d.get("max_rss_kib", 0)),
    str(d.get("simultaneous_tree_peak_rss_kib", "unsupported")),
    str(d.get("simultaneous_tree_peak_pss_kib", "unsupported")),
    str(d.get("os_read_bytes", "unsupported")),
    str(d.get("os_write_bytes", "unsupported")),
    str(d.get("allocated_disk_bytes", 0)),
    str(d.get("unique_inode_count", 0)),
]
print("\t".join(fields))
PY
)"
  IFS=$'\t' read -r \
    MEASURED_WALL_NS \
    MEASURED_RSS_KIB \
    MEASURED_TREE_PEAK_RSS_KIB \
    MEASURED_TREE_PEAK_PSS_KIB \
    MEASURED_OS_READ_BYTES \
    MEASURED_OS_WRITE_BYTES \
    MEASURED_ALLOCATED_DISK_BYTES \
    MEASURED_UNIQUE_INODE_COUNT <<< "${parsed_fields}"

  MEASURED_METRICS_LINE=""
  local first_line
  first_line="$(printf '%s\n' "${out_raw}" | head -n 1 | tr -d '\r')"
  if [[ "${first_line}" == METRICS\ * ]]; then
    MEASURED_METRICS_LINE="${first_line#METRICS }"
  fi
  MEASURED_CHECKSUM="$(printf '%s\n' "${out_raw}" | tail -n 1 | tr -d '\r')"
}

# Backward-compatible wrapper around run_sampled_tree_target.
run_measured_target() {
  run_sampled_tree_target -- "$@"
}

emit_combined_metrics() {
  local wall_ns="$1"
  local rss_kib="$2"
  local sec_json="$3"
  local inner_json="${4-}"
  local telem_json="${5-${MEASURED_TELEMETRY_JSON:-}}"
  [[ -z "${inner_json}" ]] && inner_json="{}"
  [[ -z "${telem_json}" ]] && telem_json="{}"
  local dest="${KOVA_BENCH_METRICS_JSON:-${KOVAR_BENCH_METRICS_JSON:-}}"
  [[ -z "${dest}" ]] && return 0
  mkdir -p "$(dirname "${dest}")"
  python3 - "${dest}" "${wall_ns}" "${rss_kib}" "${sec_json}" "${inner_json}" "${telem_json}" <<'PY'
import json
import pathlib
import sys

dest = pathlib.Path(sys.argv[1])
wall_ns = int(sys.argv[2])
rss_kib = int(sys.argv[3])
sec = json.loads(sys.argv[4]) if sys.argv[4] else {}
inner = json.loads(sys.argv[5]) if sys.argv[5] else {}
telem = json.loads(sys.argv[6]) if sys.argv[6] else {}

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

for k in (
    "simultaneous_tree_peak_rss_kib",
    "simultaneous_tree_peak_pss_kib",
    "os_read_bytes",
    "os_write_bytes",
    "allocated_disk_bytes",
    "unique_inode_count",
):
    if k in inner and inner[k] is not None:
        payload[k] = inner[k]
    elif k in telem and telem[k] is not None:
        payload[k] = telem[k]

dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
}
