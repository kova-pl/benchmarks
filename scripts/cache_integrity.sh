#!/usr/bin/env bash
# Shared by Spot bootstrap and GitHub Actions after authentication.

fetch_verified_archive() (
  set -euo pipefail
  local uri="$1" target="$2" sha="$3" scratch
  scratch="$(mktemp -d)"
  trap 'rm -rf "$scratch"' EXIT
  gcloud storage cp "$uri" "$scratch/archive"
  if ! printf '%s  %s\n' "$sha" "$scratch/archive" | sha256sum -c - >/dev/null; then
    echo "SHA-256 mismatch for $uri" >&2
    return 1
  fi
  mkdir -p "$target"
  case "$uri" in
    *.tar.zst) zstd -dc "$scratch/archive" | tar -xf - -C "$target" ;;
    *.tar.gz) tar -xzf "$scratch/archive" -C "$target" ;;
    *) echo "Unsupported cache archive $uri" >&2; return 1 ;;
  esac
)

kova_archive_spec() {
  local bucket="$1" arch="$2" tag="$3"
  local stem receipt ext sha
  if [[ ! "$tag" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
    echo "Invalid Kova archive tag $tag" >&2
    return 1
  fi
  bucket="${bucket#gs://}"
  stem="gs://${bucket%/}/cache/kova/$arch/$tag"
  if ! receipt="$(gcloud storage cat "$stem.json")" ||
     ! ext="$(jq -er --arg arch "$arch" --arg tag "$tag" '
       select(.tag == $tag and .arch == $arch)
       | .ext | select(. == ".tar.zst" or . == ".tar.gz")' <<< "$receipt")" ||
     ! sha="$(jq -er '.sha256 | select(test("^[0-9a-f]{64}$"))' <<< "$receipt")"; then
    echo "Missing or invalid Kova archive integrity metadata at $stem.json" >&2
    return 1
  fi
  printf '%s %s\n' "$stem$ext" "$sha"
}

check_kova_anchor() {
  local uri sha
  read -r uri sha < <(kova_archive_spec "$@") || return 1
  gcloud storage ls "$uri" >/dev/null
}

fetch_kova_anchor() {
  local bucket="$1" arch="$2" tag="$3" target="$4"
  local uri sha
  read -r uri sha < <(kova_archive_spec "$bucket" "$arch" "$tag") || return 1
  fetch_verified_archive "$uri" "$target" "$sha"
}

fetch_locked_toolchain() {
  local bucket="$1" arch="$2" tool="$3" lock="$4" target="$5"
  local sha version stem receipt repacked_sha
  if ! version="$(jq -er --arg tool "$tool" '.toolchains[$tool].version' "$lock")" ||
     ! sha="$(jq -er --arg tool "$tool" --arg arch "$arch" '
       .toolchains[$tool].sha256[$arch] | select(test("^[0-9a-f]{64}$"))' "$lock")"; then
    echo "Missing locked toolchain for $tool on $arch" >&2
    return 1
  fi
  stem="gs://${bucket#gs://}/cache/toolchains/$arch/$tool-$version-$sha"
  if ! receipt="$(gcloud storage cat "$stem.json")" ||
     ! repacked_sha="$(jq -er --arg source "$sha" '
       select(.source_sha256 == $source) | .sha256
       | select(test("^[0-9a-f]{64}$"))' <<< "$receipt")"; then
    echo "Missing or invalid locked toolchain integrity metadata at $stem.json" >&2
    return 1
  fi
  fetch_verified_archive "$stem.tar.zst" "$target" "$repacked_sha"
}
