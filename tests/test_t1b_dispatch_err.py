"""Smoke tests for the migrated T1-B dispatch/generator shard."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t1b-dispatch-err"
EXPECTED = {"0": 2142414646, "1": 882769167}
PHASES = ("dynamic", "direct", "generator", "plain")


def tool(name: str) -> str | None:
    return shutil.which(name)


def test_kova_build_and_seed_parity(build_kova):
    binary = build_kova(SUITE / "main.kova")
    TestT1bDispatchErr().assert_seed_parity("kova", binary, (*PHASES, "context"))


class TestT1bDispatchErr(unittest.TestCase):
    def assert_seed_parity(self, language: str, binary: Path, phases=PHASES) -> None:
        for seed, expected in EXPECTED.items():
            with self.subTest(seed=seed, language=language):
                proc = subprocess.run(
                    [str(binary)],
                    input=seed.encode(),
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
                rows = [
                    line.split()
                    for line in proc.stdout.decode().splitlines()
                    if line.strip()
                ]
                self.assertEqual([row[0] for row in rows], list(phases))
                self.assertEqual(
                    {int(row[2]) for row in rows},
                    {expected},
                )

    def test_c_seed_parity(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("C harness uses Darwin clock_gettime_nsec_np")
        cc = tool("clang") or tool("cc")
        if not cc:
            self.skipTest("C compiler is required")

        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / "dispatch-c"
            subprocess.run(
                [cc, "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
                 str(SUITE / "main.c"), "-o", str(binary)],
                check=True, capture_output=True, text=True,
            )
            self.assert_seed_parity("c", binary)

    def test_go_seed_parity(self) -> None:
        go = tool("go")
        if not go:
            self.skipTest("Go toolchain is required")

        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / "dispatch-go"
            subprocess.run(
                [go, "build", "-trimpath", "-o", str(binary),
                 str(SUITE / "main.go")],
                check=True, capture_output=True, text=True,
            )
            self.assert_seed_parity("go", binary)

    def test_rust_seed_parity(self) -> None:
        rustc = tool("rustc")
        if not rustc:
            self.skipTest("Rust toolchain is required")

        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / "dispatch-rust"
            subprocess.run(
                [rustc, "--edition=2024", "-C", "opt-level=3",
                 "-C", "debug-assertions=no", str(SUITE / "main.rs"),
                 "-o", str(binary)],
                check=True, capture_output=True, text=True,
            )
            self.assert_seed_parity("rust", binary)


if __name__ == "__main__":
    unittest.main()
