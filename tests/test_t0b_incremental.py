"""Unit and live-smoke tests for the T0-B incremental compile matrix."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from kova_bench.profiler import profile_command

REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t0b-incremental-matrix"
RUNNER = SUITE / "run_bench.py"


def load_bench():
    spec = importlib.util.spec_from_file_location("t0b_incremental_bench", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def find_kova() -> Path | None:
    explicit = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    for root in (REPO_ROOT.parent, REPO_ROOT.parent.parent):
        for name in ("kova", "keelc"):
            for candidate in (
                root / "keel-v044-main" / "build-unified" / name,
                root / "build-unified" / name,
                root / "build" / name,
                REPO_ROOT / "build" / name,
            ):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate.resolve()
    for name in ("kova", "keelc"):
        resolved = __import__("shutil").which(name)
        if resolved:
            return Path(resolved).resolve()
    return None


class TestGenerator(unittest.TestCase):
    def setUp(self):
        self.bench = load_bench()

    def test_dag_shape_and_checksum_oracle(self):
        for count in self.bench.PACKAGE_TIERS:
            dag = self.bench.build_dag(count)
            shared = self.bench.shared_package(count)
            self.assertEqual(len(dag), count)
            self.assertEqual(dag[0], ())
            self.assertTrue(all(dep < index for index, deps in enumerate(dag) for dep in deps))
            self.assertTrue(all(shared in deps for index, deps in enumerate(dag)
                                if index > shared and index % 5 == 0))
            cold = self.bench.expected_checksum(count, "cold")
            self.assertEqual(cold, self.bench.expected_checksum(count, "warm_noop"))
            self.assertEqual(cold, self.bench.expected_checksum(count, "warm_restore"))
            self.assertEqual(cold, self.bench.expected_checksum(count, "public_sig_edit"))
            self.assertNotEqual(cold, self.bench.expected_checksum(count, "private_body_edit"))
        self.assertEqual(self.bench.expected_checksum(20, "cold"), 29860001095410)
        self.assertEqual(self.bench.expected_checksum(20, "private_body_edit"), 29868001095770)
        self.assertEqual(self.bench.expected_checksum(50, "cold"), 748686062333008)
        self.assertEqual(self.bench.expected_checksum(50, "private_body_edit"), 748694062333848)

    def test_generation_and_single_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for count in self.bench.PACKAGE_TIERS:
                with self.subTest(packages=count):
                    self.bench.generate_workspace(root / str(count), count)
                    self.assertTrue((root / str(count) / "mod.kova").is_file())
                    for index in range(count):
                        self.assertTrue(self.bench.package_path(root / str(count), index).is_file())
                    baseline = {
                        path: path.read_bytes()
                        for path in (root / str(count)).rglob("*")
                        if path.is_file()
                    }
                    private = self.bench.package_path(
                        root / str(count), self.bench.private_leaf(count)
                    )
                    self.bench.apply_edit(root / str(count), count, "private_body_edit")
                    self.assertIn(
                        f"return seed % 97 + {self.bench.EDITED_PRIVATE_BIAS}".encode(),
                        private.read_bytes(),
                    )
                    snapshot = {
                        path: path.read_bytes()
                        for path in (root / str(count)).rglob("*")
                        if path.is_file()
                    }
                    changed = [path for path in baseline if baseline[path] != snapshot[path]]
                    self.assertEqual(changed, [private])
                    private.write_bytes(baseline[private])

                    shared = self.bench.package_path(
                        root / str(count), self.bench.shared_package(count)
                    )
                    self.bench.apply_edit(root / str(count), count, "public_sig_edit")
                    self.assertIn(b"pub fn anchor_bias(seed: BiasWideInput, weight: BiasInput)",
                                  shared.read_bytes())
                    snapshot = {
                        path: path.read_bytes()
                        for path in (root / str(count)).rglob("*")
                        if path.is_file()
                    }
                    changed = [path for path in baseline if baseline[path] != snapshot[path]]
                    self.assertEqual(changed, [shared])

    def test_environment_is_isolated_and_sets_matrix(self):
        bench = self.bench
        with tempfile.TemporaryDirectory() as directory:
            round_dir = Path(directory)
            env = bench.build_environment(round_dir, 0, 4, Path("/tmp/kova"))
            self.assertEqual(env["KEEL_CACHE_ACCEL"], "0")
            self.assertEqual(env["KEEL_CGU_COUNT"], "4")
            self.assertEqual(env["KEEL_CGU_CACHE"], "1")
            self.assertEqual(env["KEEL_CACHE_DIR"], str(round_dir / "cache" / "local"))
            self.assertEqual(env["KEEL_GLOBAL_CACHE_DIR"], str(round_dir / "cache" / "global"))
            self.assertEqual(env["TMPDIR"], str(round_dir / "tmp"))

    def test_report_shape_and_path_sanitization(self):
        bench = self.bench
        report = {
            "schema_version": 1,
            "suite": "t0b-incremental-matrix",
            "generated_at_utc": "2026-01-01T00:00:00+00:00",
            "runtime_seconds": 1.0,
            "provenance": {"platform": "Darwin arm64", "uname": "Darwin 27.0.0",
                           "python": "3.15.2", "compiler_version": "kova",
                           "compiler_sha256": "0" * 64, "compiler": "kova",
                           "toolchains": {"kova": "kova"}},
            "config": {"packages": [20], "scenarios": list(bench.SCENARIOS),
                       "cache_accel": [0, 1], "cgu_counts": [1, 2, 4],
                       "rounds": 1, "opt_level": "0", "auto_supported": False},
            "notes": {"headline": "headline"},
            "results": [],
        }
        for scenario in bench.SCENARIOS:
            report["results"].append({
                "packages": 20, "cache_accel": 1, "cgu_count": 2, "scenario": scenario,
                "wall_ns": 1000, "cpu_user_ns": 1, "cpu_sys_ns": 1, "max_rss_kib": 1024,
                "peak_phys_kib": 1024, "peak_job_commit_kib": 0, "peak_pagefile_kib": 0,
                "peak_memory_kib": 1024, "disk_read_bytes": 1, "disk_write_bytes": 2,
                "disk_write_ops": 0, "disk_peak_bytes": 3, "cache_bytes": 4,
                "cache_peak_bytes": 5, "binary_bytes": 6, "checksum": "7",
                "telemetry_source": "telemetry", "platform": "Darwin",
                "disk_write_method": "darwin_proc_pid_rusage_write",
                "timings": {key: 0 for key in bench.TIMING_KEYS},
                "rounds": [],
            })
        markdown = bench.render_markdown(report)
        self.assertIn("T0-B", markdown)
        self.assertIn("CGU hit/total", markdown)
        self.assertIn("cold", markdown)
        sanitized = bench.sanitize({"path": "/home/example/file", "nested": ["C:\\host\\file"]})
        self.assertNotIn("/home/", json.dumps(sanitized))
        self.assertEqual(sanitized["path"], "<path>")

    def test_build_report_visits_all_matrix_cells_and_rounds(self):
        bench = self.bench
        calls = []

        def fake_run_round_cell(
            kova, root, count, cache_accel, cgu_count, round_index, scenarios,
        ):
            calls.append((count, cache_accel, cgu_count, round_index))
            samples = []
            for scenario in scenarios:
                samples.append({
                    "packages": count,
                    "cache_accel": cache_accel,
                    "cgu_count": cgu_count,
                    "scenario": scenario,
                    "wall_ns": 1,
                    "cpu_user_ns": 0,
                    "cpu_sys_ns": 0,
                    "max_rss_kib": 0,
                    "peak_phys_kib": 0,
                    "peak_job_commit_kib": 0,
                    "peak_pagefile_kib": 0,
                    "peak_memory_kib": 0,
                    "disk_read_bytes": 0,
                    "disk_write_bytes": 0,
                    "disk_write_ops": 0,
                    "disk_peak_bytes": 0,
                    "cache_bytes": 0,
                    "cache_peak_bytes": 0,
                    "binary_bytes": 0,
                    "checksum": "0",
                    "telemetry_source": "test",
                    "platform": "test",
                    "disk_write_method": "test",
                    "timings": {key: 0 for key in bench.TIMING_KEYS},
                })
            return samples

        with (
            mock.patch.object(bench, "sha256_file", return_value="0" * 64),
            mock.patch.object(bench, "tool_version", return_value="test-compiler"),
            mock.patch.object(bench, "run_round_cell", side_effect=fake_run_round_cell),
        ):
            report = bench.build_report(
                Path("kova"), 3, (20, 50), (0, 1), (1, 2, 4), bench.SCENARIOS,
            )

        expected_calls = {
            (count, cache_accel, cgu_count, round_index)
            for count in (20, 50)
            for cache_accel in (0, 1)
            for cgu_count in (1, 2, 4)
            for round_index in range(1, 4)
        }
        self.assertEqual(set(calls), expected_calls)
        self.assertEqual(len(calls), 36)
        self.assertEqual(len(report["results"]), 60)
        self.assertTrue(all(len(row["rounds"]) == 3 for row in report["results"]))

    def test_parse_timings(self):
        bench = self.bench
        payload = {key: 1 for key in bench.TIMING_KEYS}
        self.assertEqual(bench.parse_timings(json.dumps(payload)), payload)
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.json"
            trace.write_text(json.dumps({"project_resolve_us": 1}), encoding="utf-8")
            timings = bench.parse_timing_trace(trace)
            self.assertEqual(timings["project_resolve_us"], 1)
            self.assertEqual(timings["cgu_total"], 0)
            chrome_trace = Path(directory) / "chrome_trace.json"
            chrome_trace.write_text(
                json.dumps({"traceEvents": [{"name": "kova build", "dur_us": 420}]}),
                encoding="utf-8",
            )
            self.assertEqual(bench.parse_timing_trace(chrome_trace)["total_us"], 420)


class TestLiveSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bench = load_bench()
        cls.kova = find_kova()
        if cls.kova is None:
            if os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
                raise AssertionError("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            raise unittest.SkipTest("Kova compiler not found; set KOVA_BIN")

    def test_runner_smoke_and_profiler_accounting(self):
        bench = self.bench
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run(
                [
                    sys.executable, str(RUNNER),
                    "--kova", str(self.kova),
                    "--packages", "20",
                    "--rounds", "1",
                    "--scenarios", ",".join(bench.SCENARIOS),
                    "--cache-accel", "1",
                    "--cgu-counts", "1",
                    "--out-json", str(root / "results.json"),
                    "--out-md", str(root / "results.md"),
                ],
                capture_output=True, text=True, timeout=300,
            )
            self.assertEqual(result.returncode, 0, result.stderr[-8000:])
            report = json.loads((root / "results.json").read_text(encoding="utf-8"))
            self.assertIn("results.md", os.listdir(root))
            self.assertEqual(
                {row["scenario"] for row in report["results"]},
                set(bench.SCENARIOS),
            )
            for row in report["results"]:
                with self.subTest(scenario=row["scenario"]):
                    self.assertEqual(row["packages"], 20)
                    self.assertEqual(row["cache_accel"], 1)
                    self.assertEqual(row["cgu_count"], 1)
                    self.assertGreater(row["wall_ns"], 0)
                    self.assertGreater(row["peak_memory_kib"], 0)
                    self.assertGreaterEqual(row["disk_write_bytes"], 0)
                    self.assertGreater(row["cache_bytes"], 0)
                    self.assertEqual(row["checksum"], str(bench.expected_checksum(20, row["scenario"])))
                    self.assertIn("disk_write_method", row)

    def test_official_profiler_captures_memory_and_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, BENCH_CACHE_DIR="cache")
            sample = profile_command(
                [
                    sys.executable, "-c",
                    "import json, os, pathlib\n"
                    "memory = bytearray(48 * 1024 * 1024)\n"
                    "pathlib.Path('cache').mkdir(exist_ok=True)\n"
                    "pathlib.Path('cache/value').write_bytes(b'x' * 4096)\n"
                    "print(json.dumps({'rss': len(memory)}))\n",
                ],
                cwd=directory, env=env, watch_dirs=[".", "cache"],
            )
            self.assertEqual(sample.exit_code, 0)
            self.assertGreater(sample.max_rss_kib, 0)
            self.assertGreater(sample.disk_write_bytes, 0)
            self.assertGreater(sample.cache_bytes, 0)


if __name__ == "__main__":
    unittest.main()
