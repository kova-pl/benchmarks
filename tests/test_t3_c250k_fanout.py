"""Smoke tests for the migrated T3-C250K fanout suite."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t3-c250k-fanout"
RUNNER = SUITE / "run.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("t3_c250k_runner_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_kova_fanout_builds_and_spawn_checksum(build_kova, tmp_path):
    build_kova(SUITE / "kova/server.kova")
    spawn = build_kova(SUITE / "kova/spawn.kova")
    row = load_runner().measure_spawn(spawn, 1000, tmp_path, dict(os.environ, LC_ALL="C"))
    assert row["checksum"] == 454_645_343


class TestT3C250kFanout(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = load_runner()

    def test_migration_metadata_and_defaults(self) -> None:
        runner = self.runner
        self.assertEqual(runner.SOURCE_SUITE, "b8_c10k_io")
        self.assertEqual(runner.SOURCE_COMMIT, "281da163028bd9f989a53b0c2fe876668db90821")
        self.assertEqual(runner.DESTINATION_WORKLOAD, "t3-c250k-fanout")
        self.assertEqual(runner.SUITE_NAME, "t3-c250k-fanout")
        args = runner.parse_args([])
        self.assertEqual(args.rounds, 3)
        self.assertEqual(args.out_dir, runner.SUITE)
        smoke = runner.parse_args(["--smoke"])
        self.assertEqual(smoke.rounds, 1)

    def test_http_checksum_and_summary_helpers(self) -> None:
        runner = self.runner
        self.assertEqual(runner.http_checksum(1), runner.http_checksum(1))
        different = runner.http_checksum(2)
        self.assertNotEqual(runner.http_checksum(1), different)
        rows = [{"wall_ms": value, "peak_rss_bytes": value * 1024} for value in (1, 2, 3)]
        summary = runner.summarize(rows, ("wall_ms", "peak_rss_bytes"))
        self.assertEqual(summary["median"]["wall_ms"], 2)
        self.assertEqual(summary["min"]["peak_rss_bytes"], 1024)
        self.assertEqual(summary["max"]["wall_ms"], 3)

    def test_c_go_rust_sources_compile(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        go = shutil.which("go")
        rustc = shutil.which("rustc")
        if not cc or not go or not rustc:
            self.skipTest("C, Go, and Rust toolchains are required")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for source, output, command in (
                (
                    SUITE / "c" / "spawn.c",
                    root / "c-spawn",
                    [cc, "-std=c17", "-D_DARWIN_C_SOURCE", "-O2", "-Wall",
                     "-Wextra", "-Werror", "-pthread"],
                ),
                (
                    SUITE / "go" / "spawn.go",
                    root / "go-spawn",
                    [go, "build", "-trimpath", "-o", str(root / "go-spawn")],
                ),
                (
                    SUITE / "rust" / "spawn.rs",
                    root / "rust-spawn",
                    [rustc, "--edition=2024", "-C", "opt-level=2"],
                ),
            ):
                if source.suffix == ".go":
                    argv = command + [str(source)]
                elif source.suffix == ".rs":
                    argv = command + [str(source), "-o", str(output)]
                else:
                    argv = command + [str(source), "-o", str(output)]
                subprocess.run(argv, check=True, capture_output=True, text=True)
                self.assertTrue(output.is_file(), msg=str(output))


if __name__ == "__main__":
    unittest.main()
