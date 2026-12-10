#!/usr/bin/env bash
# Pre-warm GCS object cache with zstd/gzip-repacked toolchains, offline .deb packages,
# Kova release anchors, and benchmark corpora so Spot VMs hydrate in seconds.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOCK_FILE="${REPO_ROOT}/configs/toolchains.lock.json"

PROJECT=""
BUCKET=""
ARCH="x86_64"
ZONE="us-central1-a"
REMOTE_SEED=0
DRY_RUN=0
KOVA_TAG=""
KOVA_ARCHIVE=""
CORPORA_DIR=""

usage() {
  cat <<'EOF'
Usage: gcs_seed_cache.sh --project <id> --bucket <name> [options]

Options:
  --project <id>                 GCP project ID (required)
  --bucket <name>                GCS bucket name (required)
  --arch <x86_64|aarch64>        Target architecture (default: x86_64)
  --kova-tag <tag>              Tag name for Kova binary archive (e.g. v0.4.6 or HEAD)
  --kova-archive <path-or-url>  Local tarball/dir or HTTPS URL for Kova toolchain
  --corpora-dir <dir>            Directory of deterministic corpora subdirs to pack & upload
  --remote-seed                  Spawn a short-lived Spot VM inside GCP to mirror Rust/Go/Zig/Node
                                 and repack .tar.xz -> .tar.zst without using local upload bandwidth
  --zone <zone>                  Zone for --remote-seed VM (default: us-central1-a)
  --dry-run                      Print gcloud commands without executing them
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project) PROJECT="$2"; shift 2 ;;
    --bucket) BUCKET="${2#gs://}"; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --kova-tag) KOVA_TAG="$2"; shift 2 ;;
    --kova-archive) KOVA_ARCHIVE="$2"; shift 2 ;;
    --corpora-dir) CORPORA_DIR="$2"; shift 2 ;;
    --remote-seed) REMOTE_SEED=1; shift ;;
    --zone) ZONE="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "${PROJECT}" || -z "${BUCKET}" ]]; then
  echo "Error: --project and --bucket are required." >&2
  exit 2
fi

if [[ "${ARCH}" != "x86_64" && "${ARCH}" != "aarch64" ]]; then
  echo "Error: --arch must be x86_64 or aarch64." >&2
  exit 2
fi

export CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=True

LOCAL_EXT=".tar.gz"
if command -v zstd >/dev/null 2>&1; then
  LOCAL_EXT=".tar.zst"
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

gcs_exists() {
  local uri="$1"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    return 1
  fi
  gcloud storage ls "${uri}" --project="${PROJECT}" >/dev/null 2>&1
}

pack_dir_archive() {
  local src_dir="$1"
  local dst_file="$2"
  if [[ "${dst_file}" == *.tar.zst ]]; then
    tar -cf - -C "${src_dir}" . | zstd -3 -T0 -q -o "${dst_file}"
  else
    tar -cf - -C "${src_dir}" . | gzip -6 -n > "${dst_file}"
  fi
}

repack_archive() {
  local src_file="$1"
  local dst_file="$2"
  local tmp_extract
  tmp_extract="$(mktemp -d)"
  trap 'rm -rf "${tmp_extract}"' RETURN

  case "${src_file}" in
    *.tar.zst)
      if [[ "${dst_file}" == *.tar.zst ]]; then
        cp -f "${src_file}" "${dst_file}"
        return 0
      fi
      zstd -dc "${src_file}" | tar -xf - -C "${tmp_extract}"
      ;;
    *.tar.xz|*.txz)
      tar -xJf "${src_file}" -C "${tmp_extract}"
      ;;
    *.tar.gz|*.tgz)
      tar -xzf "${src_file}" -C "${tmp_extract}"
      ;;
    *)
      mkdir -p "${tmp_extract}/bin"
      cp -f "${src_file}" "${tmp_extract}/bin/"
      chmod +x "${tmp_extract}/bin/"*
      ;;
  esac

  pack_dir_archive "${tmp_extract}" "${dst_file}"
}

upload_kova_anchor() {
  [[ -z "${KOVA_TAG}" || -z "${KOVA_ARCHIVE}" ]] && return 0
  local dest_uri="gs://${BUCKET}/cache/kova/${ARCH}/${KOVA_TAG}${LOCAL_EXT}"
  local work_dir
  work_dir="$(mktemp -d)"
  local out_archive="${work_dir}/${KOVA_TAG}${LOCAL_EXT}"

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] Pack ${KOVA_ARCHIVE} -> ${dest_uri}"
    rm -rf "${work_dir}"
    return 0
  fi

  if [[ -d "${KOVA_ARCHIVE}" ]]; then
    pack_dir_archive "${KOVA_ARCHIVE}" "${out_archive}"
  elif [[ "${KOVA_ARCHIVE}" =~ ^https?:// ]]; then
    local without_query="${KOVA_ARCHIVE%%\?*}"
    local dl_path="${work_dir}/${without_query##*/}"
    curl -fsSL -A "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)" \
      "${KOVA_ARCHIVE}" -o "${dl_path}"
    repack_archive "${dl_path}" "${out_archive}"
  else
    repack_archive "${KOVA_ARCHIVE}" "${out_archive}"
  fi

  local sha
  sha="$(sha256sum "${out_archive}" | awk '{print $1}')"
  run_cmd gcloud storage cp "${out_archive}" "${dest_uri}" --project="${PROJECT}"
  printf '{"tag":"%s","arch":"%s","ext":"%s","sha256":"%s"}\n' "${KOVA_TAG}" "${ARCH}" "${LOCAL_EXT}" "${sha}" > "${work_dir}/meta.json"
  run_cmd gcloud storage cp "${work_dir}/meta.json" "gs://${BUCKET}/cache/kova/${ARCH}/${KOVA_TAG}.json" --project="${PROJECT}"
  rm -rf "${work_dir}"
}

upload_corpora() {
  [[ -z "${CORPORA_DIR}" ]] && return 0
  if [[ ! -d "${CORPORA_DIR}" ]]; then
    echo "Error: corpora directory not found: ${CORPORA_DIR}" >&2
    exit 1
  fi
  local work_dir
  work_dir="$(mktemp -d)"
  for sub in "${CORPORA_DIR}"/*; do
    [[ -d "${sub}" ]] || continue
    local name
    name="$(basename "${sub}")"
    local dest_uri="gs://${BUCKET}/cache/corpora/${name}${LOCAL_EXT}"
    if gcs_exists "gs://${BUCKET}/cache/corpora/${name}.tar.zst" || gcs_exists "gs://${BUCKET}/cache/corpora/${name}.tar.gz"; then
      echo "Skip existing corpus ${name}"
      continue
    fi
    if [[ "${DRY_RUN}" -eq 1 ]]; then
      echo "[dry-run] Pack corpus ${sub} -> ${dest_uri}"
    else
      local out_archive="${work_dir}/${name}${LOCAL_EXT}"
      pack_dir_archive "${sub}" "${out_archive}"
      run_cmd gcloud storage cp "${out_archive}" "${dest_uri}" --project="${PROJECT}"
    fi
  done
  rm -rf "${work_dir}"
}

seed_toolchains_remotely() {
  local vm_name="kova-cache-seeder-${ARCH//_/-}-$$"
  local machine_type="e2-standard-4"
  local image_family="ubuntu-2404-lts-amd64"
  if [[ "${ARCH}" == "aarch64" ]]; then
    machine_type="t2a-standard-4"
    image_family="ubuntu-2404-lts-arm64"
  fi

  local seed_script seeded=0
  seed_script="$(mktemp)"
  cat > "${seed_script}" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
BUCKET="${BUCKET}"
ARCH="${ARCH}"

apt-get update -qq
mkdir -p /tmp/debs /tmp/seed
apt-get install -y --download-only -o Dir::Cache::archives=/tmp/debs zstd jq numactl ca-certificates binutils
tar -cf /tmp/seed/debs.tar -C /tmp/debs .
gcloud storage cp /tmp/seed/debs.tar "gs://\${BUCKET}/cache/sysroot/\${ARCH}/debs.tar"

apt-get install -y -qq zstd jq curl xz-utils

cat > /tmp/seed/lock.json <<'JSON_EOF'
$(cat "${LOCK_FILE}")
JSON_EOF

for tool in rust go zig node oha; do
  ver=\$(jq -er --arg tool "\${tool}" '.toolchains[\$tool].version' /tmp/seed/lock.json)
  url=\$(jq -er --arg tool "\${tool}" --arg arch "\${ARCH}" '.toolchains[\$tool][\$arch]' /tmp/seed/lock.json)
  sha=\$(jq -er --arg tool "\${tool}" --arg arch "\${ARCH}" '
    .toolchains[\$tool].sha256[\$arch] | select(test("^[0-9a-f]{64}$"))' /tmp/seed/lock.json)
  dest="gs://\${BUCKET}/cache/toolchains/\${ARCH}/\${tool}-\${ver}-\${sha}"
  if gcloud storage ls "\${dest}.tar.zst" >/dev/null 2>&1 &&
     gcloud storage ls "\${dest}.json" >/dev/null 2>&1; then
    continue
  fi
  rm -rf /tmp/seed/dl /tmp/seed/unpack /tmp/seed/install
  mkdir -p /tmp/seed/dl /tmp/seed/unpack
  fname="\$(basename "\${url}")"
  curl -fsSL "\${url}" -o "/tmp/seed/dl/\${fname}"
  printf '%s  %s\n' "\${sha}" "/tmp/seed/dl/\${fname}" | sha256sum -c -
  case "\${fname}" in
    *.tar.xz) tar -xJf "/tmp/seed/dl/\${fname}" -C /tmp/seed/unpack --strip-components=1 ;;
    *.tar.gz) tar -xzf "/tmp/seed/dl/\${fname}" -C /tmp/seed/unpack --strip-components=1 ;;
    *) mkdir -p /tmp/seed/unpack/bin && cp "/tmp/seed/dl/\${fname}" "/tmp/seed/unpack/bin/\${tool}" && chmod +x "/tmp/seed/unpack/bin/\${tool}" ;;
  esac
  payload=/tmp/seed/unpack
  if [[ "\${tool}" == "rust" ]]; then
    /tmp/seed/unpack/install.sh --prefix=/tmp/seed/install --without=rust-docs --disable-ldconfig
    payload=/tmp/seed/install
  fi
  repacked="/tmp/seed/\${tool}.tar.zst"
  tar -cf - -C "\${payload}" . | zstd -3 -T0 -q -o "\${repacked}"
  repacked_sha=\$(sha256sum "\${repacked}" | awk '{print \$1}')
  printf '{"source_sha256":"%s","sha256":"%s"}\n' "\${sha}" "\${repacked_sha}" > /tmp/seed/meta.json
  gcloud storage cp "\${repacked}" "\${dest}.tar.zst"
  gcloud storage cp /tmp/seed/meta.json "\${dest}.json"
done

touch /tmp/seed/DONE
gcloud storage cp /tmp/seed/DONE "gs://\${BUCKET}/tmp/${vm_name}.done"
shutdown -h now || true
EOF

  run_cmd gcloud compute instances create "${vm_name}" \
    --project="${PROJECT}" \
    --zone="${ZONE}" \
    --machine-type="${machine_type}" \
    --provisioning-model=SPOT \
    --instance-termination-action=DELETE \
    --maintenance-policy=TERMINATE \
    --max-run-duration=1800s \
    --image-family="${image_family}" \
    --image-project=ubuntu-os-cloud \
    --boot-disk-size=40GB \
    --scopes=https://www.googleapis.com/auth/devstorage.read_write \
    --metadata-from-file="startup-script=${seed_script}"

  if [[ "${DRY_RUN}" -eq 0 ]]; then
    echo "Waiting for remote Spot seeder ${vm_name} to populate gs://${BUCKET}/cache/ ..."
    for _ in $(seq 1 90); do
      if gcloud storage ls "gs://${BUCKET}/tmp/${vm_name}.done" --project="${PROJECT}" >/dev/null 2>&1; then
        gcloud storage rm "gs://${BUCKET}/tmp/${vm_name}.done" --project="${PROJECT}" >/dev/null 2>&1 || true
        seeded=1
        break
      fi
      sleep 10
    done
    gcloud compute instances delete "${vm_name}" --project="${PROJECT}" --zone="${ZONE}" --quiet >/dev/null 2>&1 || true
  fi
  rm -f "${seed_script}"
  if [[ "${DRY_RUN}" -eq 0 && "${seeded}" -eq 0 ]]; then
    echo "Error: remote Spot seeder ${vm_name} never published its DONE marker." >&2
    return 1
  fi
}

upload_kova_anchor
upload_corpora
if [[ "${REMOTE_SEED}" -eq 1 ]]; then
  seed_toolchains_remotely
fi
echo "GCS cache sync complete for gs://${BUCKET} (arch=${ARCH})."
