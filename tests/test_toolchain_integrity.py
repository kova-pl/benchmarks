import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_every_toolchain_download_has_a_locked_sha256():
    lock = json.loads((ROOT / "configs/toolchains.lock.json").read_text())
    assert lock["toolchains"]
    for entry in lock["toolchains"].values():
        for arch in ("x86_64", "aarch64"):
            assert entry[arch].startswith("https://")
            assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"][arch])


@pytest.mark.parametrize("corrupt", [False, True])
def test_kova_cache_integrity_checked_before_unpacking(tmp_path, corrupt):
    cache = tmp_path / "cache"
    cache.mkdir()
    entry = tarfile.TarInfo("bin/kova")
    contents = b"fixture payload\n"
    entry.size = len(contents)
    in_memory = io.BytesIO()
    with tarfile.open(fileobj=in_memory, mode="w") as tar:
        tar.addfile(entry, io.BytesIO(contents))
    archive = gzip.compress(in_memory.getvalue())
    (cache / "HEAD.tar.gz").write_bytes(archive + (b"corrupt" if corrupt else b""))
    (cache / "HEAD.json").write_text(json.dumps({
        "tag": "HEAD", "arch": "x86_64", "ext": ".tar.gz",
        "sha256": hashlib.sha256(archive).hexdigest(),
    }), encoding="utf-8")
    gcloud = tmp_path / "gcloud"
    gcloud.write_text(
        '#!/bin/bash\n'
        'case "$2" in\n'
        '  cat) cat "$MOCK_CACHE/${3##*/}" ;;\n'
        '  cp) cp "$MOCK_CACHE/${3##*/}" "$4" ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    gcloud.chmod(0o755)
    target = tmp_path / "target"
    proc = subprocess.run(
        ["bash", "-euc", 'source "$1"; fetch_kova_anchor test x86_64 HEAD "$2"',
         "bash", ROOT / "scripts/cache_integrity.sh", target],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "MOCK_CACHE": str(cache)},
        capture_output=True, text=True, timeout=30,
    )
    if corrupt:
        assert proc.returncode != 0
        assert "SHA-256 mismatch" in proc.stderr
        assert not target.exists()
    else:
        assert proc.returncode == 0, proc.stderr
        assert (target / entry.name).read_bytes() == contents


@pytest.mark.parametrize("missing", ["receipt", "archive", None])
def test_kova_preflight_requires_receipt_and_its_archive(tmp_path, missing):
    if missing != "receipt":
        (tmp_path / "prev.json").write_text(json.dumps({
            "tag": "prev", "arch": "aarch64", "ext": ".tar.gz", "sha256": "0" * 64,
        }), encoding="utf-8")
    if missing != "archive":
        (tmp_path / "prev.tar.gz").touch()
    mock = tmp_path / "gcloud"
    mock.write_text(
        '#!/bin/bash\n'
        'case "$2" in\n'
        '  cat) cat "$MOCK_CACHE/${3##*/}" ;;\n'
        '  ls) test -f "$MOCK_CACHE/${3##*/}" ;;\n'
        '  *) exit 2 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    mock.chmod(0o755)
    proc = subprocess.run(
        ["bash", "-euc", 'source "$1"; check_kova_anchor bucket aarch64 prev',
         "bash", ROOT / "scripts/cache_integrity.sh"],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "MOCK_CACHE": str(tmp_path)},
        capture_output=True, text=True, timeout=30,
    )
    assert (proc.returncode == 0) == (missing is None), proc.stderr


@pytest.mark.parametrize("mode", ["complete", "timeout", "dry-run"])
def test_remote_cache_seed_requires_done_marker_after_vm_cleanup(tmp_path, mode):
    mock = tmp_path / "gcloud"
    mock.write_text(
        '#!/bin/bash\n'
        'printf "%s\n" "$*" >> "$MOCK_CALLS"\n'
        'case "$1 $2 $3" in\n'
        '  "compute instances create"|"compute instances delete") exit 0 ;;\n'
        'esac\n'
        'case "$1 $2" in\n'
        '  "storage ls") [[ "$MOCK_MODE" == complete && "$3" == *.done ]] ;;\n'
        '  "storage rm") [[ "$3" == *.done ]] ;;\n'
        '  *) exit 2 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    mock.chmod(0o755)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    calls = tmp_path / "calls"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    args = ["bash", ROOT / "scripts/gcs_seed_cache.sh", "--project", "project",
            "--bucket", "bucket", "--remote-seed"]
    if mode == "dry-run":
        args.append("--dry-run")
    proc = subprocess.run(
        args,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "TMPDIR": str(scratch), "MOCK_CALLS": str(calls), "MOCK_MODE": mode},
        capture_output=True, text=True, timeout=30,
    )
    assert list(scratch.iterdir()) == []
    if mode == "dry-run":
        assert not calls.exists()
        assert proc.returncode == 0, proc.stderr
        return

    commands = calls.read_text(encoding="utf-8").splitlines()
    assert commands[0].startswith("compute instances create ")
    vm_name = commands[0].split()[3]
    assert commands[-1].startswith(f"compute instances delete {vm_name} ")
    assert f"storage ls gs://bucket/tmp/{vm_name}.done --project=project" in commands
    if mode == "complete":
        assert f"storage rm gs://bucket/tmp/{vm_name}.done --project=project" in commands
        assert proc.returncode == 0, proc.stderr
        assert "GCS cache sync complete" in proc.stdout
    else:
        assert proc.returncode != 0
        assert "never published its DONE marker" in proc.stderr
        assert "GCS cache sync complete" not in proc.stdout
