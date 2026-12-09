"""Content-addressed GCS staging and shard checkpoint inspection."""

from __future__ import annotations

import gzip
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from typing import Iterable, List, Set, Tuple


EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", ".bench-staging", ".bench-local-out"}


def compute_tree_sha256(root: Path, include_rel_paths: Iterable[str]) -> str:
    """Compute a deterministic SHA-256 digest over selected repository paths."""
    hasher = hashlib.sha256()
    files: List[Path] = []
    for rel in sorted(include_rel_paths):
        target = root / rel
        if not target.exists():
            continue
        if target.is_file():
            files.append(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
                for fname in sorted(filenames):
                    if fname.endswith((".pyc", ".pyo", ".tar.zst", ".tar.gz")):
                        continue
                    files.append(Path(dirpath) / fname)

    for fpath in sorted(set(files)):
        rel_posix = fpath.relative_to(root).as_posix()
        hasher.update(rel_posix.encode("utf-8"))
        hasher.update(b"\0")
        data = fpath.read_bytes()
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(data)
        hasher.update(b"\0")
    return hasher.hexdigest()


def build_deterministic_bundle(
    root: Path,
    include_rel_paths: Iterable[str],
    output_dir: Path,
    prefer_zstd: bool = True,
) -> Tuple[str, Path, str]:
    """Pack selected repo files into a reproducible .tar.zst (or .tar.gz fallback).

    Returns (sha256_digest, archive_path, extension).
    """
    existing = [rel for rel in sorted(include_rel_paths) if (root / rel).exists()]
    if not existing:
        raise ValueError(f"No matching paths to bundle under {root}")

    digest = compute_tree_sha256(root, existing)
    output_dir.mkdir(parents=True, exist_ok=True)
    has_zstd = prefer_zstd and (shutil.which("zstd") is not None)
    ext = ".tar.zst" if has_zstd else ".tar.gz"
    archive_path = output_dir / f"suite{ext}"

    with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as tmp_tar:
        tar_path = Path(tmp_tar.name)

    try:
        def _reset_tarinfo(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
            parts = Path(ti.name).parts
            if any(p in EXCLUDED_DIRS for p in parts) or ti.name.endswith((".pyc", ".pyo")):
                return None
            ti.uid = 0
            ti.gid = 0
            ti.uname = ""
            ti.gname = ""
            ti.mtime = 1577836800  # 2020-01-01T00:00:00Z
            return ti

        entries: List[Path] = []
        for rel in existing:
            target = root / rel
            entries.append(target)
            if target.is_dir():
                for dirpath, dirnames, filenames in os.walk(target):
                    dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
                    for d in dirnames:
                        entries.append(Path(dirpath) / d)
                    for fname in sorted(filenames):
                        if not fname.endswith((".pyc", ".pyo")):
                            entries.append(Path(dirpath) / fname)

        seen_arc: Set[str] = set()
        with tarfile.open(tar_path, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for entry in sorted(entries, key=lambda p: p.relative_to(root).as_posix()):
                arcname = entry.relative_to(root).as_posix()
                if arcname in seen_arc:
                    continue
                seen_arc.add(arcname)
                tf.add(str(entry), arcname=arcname, recursive=False, filter=_reset_tarinfo)
        if has_zstd:
            subprocess.run(
                ["zstd", "-3", "-T0", "-q", "-f", str(tar_path), "-o", str(archive_path)],
                check=True,
            )
        else:
            with (
                tar_path.open("rb") as src_f,
                archive_path.open("wb") as raw_out,
                gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, compresslevel=6, mtime=0) as gz_f,
            ):
                shutil.copyfileobj(src_f, gz_f)
    finally:
        tar_path.unlink(missing_ok=True)

    return digest, archive_path, ext


def gcs_suite_cache_uris(bucket: str, run_id: str, digest: str, ext: str = ".tar.zst") -> Tuple[str, str]:
    """Return (content-addressed cache URI, per-run bundle URI)."""
    clean = bucket.removeprefix("gs://").strip("/")
    cache_uri = f"gs://{clean}/cache/suites/{digest}{ext}"
    run_uri = f"gs://{clean}/runs/{run_id}/bundle/suite{ext}"
    return cache_uri, run_uri


def parse_completed_shards(ls_stdout: str) -> Set[str]:
    """Extract completed shard IDs from `gcloud storage ls gs://.../shards/` output."""
    completed: Set[str] = set()
    for raw in ls_stdout.splitlines():
        line = raw.strip()
        if not line.endswith(".jsonl"):
            continue
        name = line.rsplit("/", 1)[-1]
        completed.add(name[:-6])
    return completed
