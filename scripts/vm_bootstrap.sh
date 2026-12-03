#!/usr/bin/env bash
# GCE Spot VM startup script.
# Mounts local NVMe or tmpfs, installs cached .debs without apt-get update,
# streams zstd/gzip-compressed toolchains/anchors/corpora from GCS in parallel,
# tunes kernel parameters, and launches a Spot preemption watcher.
set -euo pipefail

META_URL="http://metadata.google.internal/computeMetadata/v1/instance"
META_HDR="Metadata-Flavor: Google"

meta_attr() {
  local key="$1"
  local default_val="${2:-}"
  curl -fsSL -H "${META_HDR}" "${META_URL}/attributes/${key}" 2>/dev/null || printf '%s' "${default_val}"
}

BUCKET="$(meta_attr bench_bucket)"
RUN_ID="$(meta_attr bench_run_id)"
SUITE_EXT="$(meta_attr bench_suite_ext .tar.zst)"
ROLE="$(meta_attr bench_role sut)"
ARCH="$(uname -m)"
LANGS_CSV="$(meta_attr bench_langs kovar)"
CORPORA_CSV="$(meta_attr bench_corpora "")"
ANCHOR_BASE="$(meta_attr bench_anchor_base v0.4.3)"
ANCHOR_PREV="$(meta_attr bench_anchor_prev "")"
HEAD_TAG="$(meta_attr bench_head_tag HEAD)"

# Enable multi-process sliced downloads for high-throughput GCS -> GCE pulls.
export CLOUDSDK_STORAGE_PROCESS_COUNT=8
export CLOUDSDK_STORAGE_THREAD_COUNT=4
export CLOUDSDK_STORAGE_SLICED_OBJECT_DOWNLOAD_ENABLED=True
export CLOUDSDK_STORAGE_SLICED_OBJECT_DOWNLOAD_THRESHOLD=16M

# 1. Prepare workspace on local Titanium NVMe if attached, otherwise fast disk/tmpfs.
WORK_ROOT="/mnt/bench"
mkdir -p "${WORK_ROOT}"
if [[ -b /dev/nvme0n1 ]] && ! mountpoint -q "${WORK_ROOT}"; then
  mkfs.ext4 -F -E lazy_itable_init=0,lazy_journal_init=0 /dev/nvme0n1 >/dev/null 2>&1 || true
  mount -o noatime,nodiscard /dev/nvme0n1 "${WORK_ROOT}" || true
fi
mkdir -p "${WORK_ROOT}"/{toolchains,kovar,corpora,suite,work,out}

# 2. Install offline .deb cache from GCS if zstd or jq is missing (avoids apt mirror latency).
if ! command -v zstd >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
  mkdir -p /dev/shm/bench-debs
  if gcloud storage cat "gs://${BUCKET}/cache/sysroot/${ARCH}/debs.tar" 2>/dev/null | tar -xf - -C /dev/shm/bench-debs; then
    dpkg -i /dev/shm/bench-debs/*.deb >/dev/null 2>&1 || true
  else
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq && apt-get install -y -qq zstd jq numactl binutils
  fi
  rm -rf /dev/shm/bench-debs
fi

# 3. Kernel & CPU governor tuning for low-jitter benchmarking.
sysctl -w net.core.somaxconn=65535 >/dev/null 2>&1 || true
sysctl -w net.ipv4.ip_local_port_range="10240 65535" >/dev/null 2>&1 || true
sysctl -w fs.file-max=2097152 >/dev/null 2>&1 || true
ulimit -n 1048576 || true
for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
  [[ -w "${gov}" ]] && echo performance > "${gov}" || true
done

# 4. Stream and unpack required bundles from GCS concurrently.
LOCK_JSON="${WORK_ROOT}/toolchains/toolchains.lock.json"
gcloud storage cp "gs://${BUCKET}/cache/toolchains/${ARCH}/toolchains.lock.json" "${LOCK_JSON}" 2>/dev/null || true

pids=()

fetch_archive_dir() {
  local gcs_uri="$1"
  local target_dir="$2"
  mkdir -p "${target_dir}"
  case "${gcs_uri}" in
    *.tar.zst)
      gcloud storage cat "${gcs_uri}" | zstd -d -T0 -q | tar -xf - -C "${target_dir}"
      ;;
    *.tar.gz|*.tgz)
      gcloud storage cat "${gcs_uri}" | gzip -dc | tar -xf - -C "${target_dir}"
      ;;
    *)
      gcloud storage cat "${gcs_uri}" | tar -xf - -C "${target_dir}"
      ;;
  esac
}

fetch_cached_stem() {
  local gcs_stem="$1"
  local target_dir="$2"
  fetch_archive_dir "${gcs_stem}.tar.zst" "${target_dir}" 2>/dev/null \
    || fetch_archive_dir "${gcs_stem}.tar.gz" "${target_dir}"
}

# Always pull the benchmark harness snapshot for this run.
fetch_archive_dir "gs://${BUCKET}/runs/${RUN_ID}/bundle/suite${SUITE_EXT}" "${WORK_ROOT}/suite" &
pids+=("$!")

if [[ "${ROLE}" == "loadgen" ]]; then
  if [[ -f "${LOCK_JSON}" ]]; then
    oha_ver="$(jq -r '.toolchains.oha.version' "${LOCK_JSON}")"
    fetch_cached_stem "gs://${BUCKET}/cache/toolchains/${ARCH}/oha-${oha_ver}" "${WORK_ROOT}/toolchains/oha" &
    pids+=("$!")
  fi
else
  # Pull co-scheduled Kovar anchors + HEAD in parallel.
  for tag in "${ANCHOR_BASE}" "${ANCHOR_PREV}" "${HEAD_TAG}"; do
    [[ -z "${tag}" ]] && continue
    if [[ ! -d "${WORK_ROOT}/kovar/${tag}" ]]; then
      (fetch_cached_stem "gs://${BUCKET}/cache/kovar/${ARCH}/${tag}" "${WORK_ROOT}/kovar/${tag}" || true) &
      pids+=("$!")
    fi
  done

  # Pull only the peer language toolchains requested for this run.
  IFS=',' read -r -a req_langs <<< "${LANGS_CSV}"
  for lang in "${req_langs[@]}"; do
    [[ "${lang}" == "kovar" || -z "${lang}" ]] && continue
    if [[ -f "${LOCK_JSON}" ]]; then
      ver="$(jq -r ".toolchains.${lang}.version // empty" "${LOCK_JSON}")"
      if [[ -n "${ver}" ]]; then
        (
          fetch_cached_stem "gs://${BUCKET}/cache/toolchains/${ARCH}/${lang}-${ver}" "${WORK_ROOT}/toolchains/${lang}" || true
          fetch_cached_stem "gs://${BUCKET}/cache/toolchains/${ARCH}/${lang}-deps" "${WORK_ROOT}/toolchains/${lang}-deps" 2>/dev/null || true
        ) &
        pids+=("$!")
      fi
    fi
  done

  # Pull only the corpora referenced by scheduled shards.
  IFS=',' read -r -a req_corpora <<< "${CORPORA_CSV}"
  for corpus in "${req_corpora[@]}"; do
    [[ -z "${corpus}" ]] && continue
    (fetch_cached_stem "gs://${BUCKET}/cache/corpora/${corpus}" "${WORK_ROOT}/corpora/${corpus}" || true) &
    pids+=("$!")
  done
fi

for pid in "${pids[@]}"; do
  wait "${pid}"
done

# 5. Launch Spot preemption watcher daemon.
cat > /usr/local/bin/kovar-preempt-watch <<EOF
#!/usr/bin/env bash
while true; do
  state="\$(curl -fsSL -m 35 -H "${META_HDR}" "${META_URL}/preempted?wait_for_change=true" 2>/dev/null || echo FALSE)"
  if [[ "\${state}" == "TRUE" ]]; then
    touch "${WORK_ROOT}/PREEMPTED"
    pkill -TERM -f vm_worker_shard.sh || true
    printf '{"vm":"%s","ts":"%s","event":"preempted"}\n' "\$(hostname)" "\$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      | gcloud storage cp - "gs://${BUCKET}/runs/${RUN_ID}/events/preempt-\$(hostname).json" 2>/dev/null || true
    exit 0
  fi
  sleep 1
done
EOF
chmod +x /usr/local/bin/kovar-preempt-watch
nohup /usr/local/bin/kovar-preempt-watch >/var/log/kovar-preempt.log 2>&1 &

touch "${WORK_ROOT}/BOOTSTRAP_READY"
printf '{"vm":"%s","role":"%s","arch":"%s","ready_at":"%s"}\n' \
  "$(hostname)" "${ROLE}" "${ARCH}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  | gcloud storage cp - "gs://${BUCKET}/runs/${RUN_ID}/events/ready-$(hostname).json"
