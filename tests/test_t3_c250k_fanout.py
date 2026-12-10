"""Smoke tests for the migrated T3-C250K fanout suite."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

import pytest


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


@pytest.mark.parametrize("hard_limit_sufficient", [True, False])
def test_abba_fanout_raises_and_checks_linux_descriptor_limit(monkeypatch, tmp_path, hard_limit_sufficient):
    runner = load_runner()
    hard = runner.resource.RLIM_INFINITY if hard_limit_sufficient else 8000
    soft = 1024
    raised_to = []
    widths = []
    monkeypatch.setattr(runner.platform, "system", lambda: "Linux")
    read_text = Path.read_text

    def read_kernel_limit(path, *args, **kwargs):
        if path == Path("/proc/sys/fs/nr_open"):
            return "1048576"
        return read_text(path, *args, **kwargs)

    def set_limit(resource, limits):
        nonlocal soft
        assert resource == runner.resource.RLIMIT_NOFILE and limits[1] == hard
        soft = limits[0]
        raised_to.append(soft)

    def measure(server, loadgen, width, work, env):
        assert soft >= width + runner.FD_RESERVE
        widths.append(width)
        return {"response_checksum": 1, "elapsed_ns": 1, "server_peak_rss_bytes": 1024}

    monkeypatch.setattr(Path, "read_text", read_kernel_limit)
    monkeypatch.setattr(runner.resource, "getrlimit", lambda limit: (soft, hard))
    monkeypatch.setattr(runner.resource, "setrlimit", set_limit)
    monkeypatch.setattr(runner, "measure_connections", measure)
    monkeypatch.setattr(runner, "measure_spawn", lambda *args: {"checksum": 1})
    monkeypatch.setattr(runner.signal, "signal", lambda *args: None)
    monkeypatch.setitem(sys.modules, "run", runner)
    monkeypatch.setattr(sys, "argv", ["measure_fanout.py", "server", "spawn", "loadgen"])
    metrics = tmp_path / "sample.json"
    monkeypatch.setenv("KOVA_BENCH_METRICS_JSON", str(metrics))

    if hard_limit_sufficient:
        runpy.run_path(str(SUITE / "measure_fanout.py"), run_name="__main__")
        assert raised_to == [runner.FD_TARGET]
        assert widths == list(runner.WIDTHS)
        assert metrics.is_file()
    else:
        with pytest.raises(SystemExit, match="RLIMIT_NOFILE supports .*fanout requires 10000"):
            runpy.run_path(str(SUITE / "measure_fanout.py"), run_name="__main__")
        assert raised_to == [hard]
        assert widths == []
        assert not metrics.exists()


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
