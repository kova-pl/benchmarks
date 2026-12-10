import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.fixture(scope="session")
def kova_bin():
    configured = os.environ.get("KOVA_BIN")
    if configured:
        candidates = [Path(shutil.which(configured) or configured)]
    elif installed := shutil.which("kova"):
        candidates = [Path(installed)]
    else:
        siblings = Path(__file__).resolve().parents[2]
        candidates = [
            siblings / "keel-wt-dev-046/build/dev-046/kova",
            siblings / "keel-wt-kova-v1-rc2/build/rc2/kova",
        ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    pytest.fail("A working Kova compiler is required. Set KOVA_BIN or put kova on PATH.")


@pytest.fixture(scope="class")
def use_kova_bin(request, kova_bin):
    request.cls.kova = str(kova_bin)


@pytest.fixture
def build_kova(kova_bin, tmp_path):
    def build(source, *flags):
        binary = tmp_path / f"{source.stem}-bench"
        for args in (["check", source], ["build", source, "-O3", "-o", binary]):
            proc = subprocess.run([kova_bin, *args, *flags], cwd=tmp_path,
                                  capture_output=True, text=True, timeout=300)
            assert proc.returncode == 0, proc.stdout + proc.stderr
        assert binary.is_file() and os.access(binary, os.X_OK)
        return binary

    return build
