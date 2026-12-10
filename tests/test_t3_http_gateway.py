"""Smoke tests for the migrated T3 HTTP gateway shard."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t3-http-gateway"
ORDER = REPO_ROOT / "workloads" / "_archive" / "core-cross-lang" / "order"


@pytest.mark.parametrize("entry", ["native", "legacy"])
def test_kova_gateway_build_and_request_parity(build_kova, tmp_path, entry):
    binary = build_kova(SUITE / f"{entry}.kova")
    go = shutil.which("go")
    if not go:
        pytest.fail("Go is required to verify the Kova gateway with the shared load generator")
    loadgen = tmp_path / "loadgen"
    subprocess.run([go, "build", "-trimpath", "-o", loadgen, SUITE / "loadgen.go"],
                   check=True, capture_output=True, text=True)
    result = subprocess.run([sys.executable, SUITE / "measure_gateway.py", binary, loadgen],
                            capture_output=True, text=True, timeout=150)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "orders:10000:10000"


class TestT3HttpGateway(unittest.TestCase):
    def test_source_layout_is_complete(self) -> None:
        for name in (
            "README.md",
            "api.kova",
            "legacy.kova",
            "loadgen.go",
            "main.c",
            "main.go",
            "main.rs",
            "native.kova",
            "order.kova",
        ):
            self.assertTrue((SUITE / name).is_file(), msg=name)
        for name in ("order.go", "order.h", "order.keel", "order.rs"):
            self.assertTrue((ORDER / name).is_file(), msg=name)

    def test_go_c_rust_and_loadgen_compile(self) -> None:
        go = shutil.which("go")
        cc = shutil.which("clang") or shutil.which("cc")
        rustc = shutil.which("rustc")
        if not go or not cc or not rustc:
            self.skipTest("Go, C, and Rust toolchains are required")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            staged = root / "b3"
            order = root / "order"
            staged.mkdir()
            order.mkdir()
            for name in ("main.c", "main.go", "main.rs"):
                shutil.copyfile(SUITE / name, staged / name)
            for name in ("order.go",):
                shutil.copyfile(ORDER / name, staged / name)
            for name in ("order.h", "order.rs"):
                shutil.copyfile(ORDER / name, order / name)

            subprocess.run(
                [go, "build", "-trimpath", "-o", str(root / "server-go"),
                 str(staged / "main.go"), str(staged / "order.go")],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [go, "build", "-trimpath", "-o", str(root / "loadgen"),
                 str(SUITE / "loadgen.go")],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [cc, "-std=c17", "-D_DARWIN_C_SOURCE", "-O2", "-Wall",
                 "-Wextra", "-Werror", "-pthread", str(staged / "main.c"),
                 "-o", str(root / "server-c")],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [rustc, "--edition=2024", "-C", "opt-level=2",
                 str(staged / "main.rs"), "-o", str(root / "server-rust")],
                check=True, capture_output=True, text=True,
            )
            for name in ("server-go", "loadgen", "server-c", "server-rust"):
                self.assertTrue((root / name).is_file(), msg=name)


if __name__ == "__main__":
    unittest.main()
