"""Smoke and parity tests for the T3-C250K fanout suite (5-language density & pub/sub fan-out)."""

from __future__ import annotations

import importlib.util
import json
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


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_runner():
    return load_module(RUNNER, "t3_c250k_runner_test")


def _resolve_kova() -> str | None:
    for var in ("KOVA_BIN", "KEEL_BIN"):
        if val := os.environ.get(var):
            if Path(val).is_file() and os.access(val, os.X_OK):
                return val
    return shutil.which("kova") or shutil.which("keelc")


class TestT3C250kFanout(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if str(SUITE) not in sys.path:
            sys.path.insert(0, str(SUITE))
        cls.runner = load_runner()
        cls.oracle = load_module(SUITE / "oracle.py", "t3_c250k_oracle_test")
        cls.harness = load_module(SUITE / "fanout_harness.py", "t3_c250k_harness_test")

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

    def test_five_language_fanout_layout_and_shell_syntax(self) -> None:
        for rel in (
            "oracle.py",
            "fanout_harness.py",
            "run_bench.py",
            "kova/main.kova",
            "kova_v045/server_v045.kova",
            "kova_v045/spawn_v045.kova",
            "rust/main.rs",
            "go/main.go",
            "zig/main.zig",
            "node/main.mjs",
        ):
            self.assertTrue((SUITE / rel).is_file(), msg=rel)

        for lang in ("kova", "rust", "go", "zig", "node"):
            script = SUITE / f"run_{lang}.sh"
            self.assertTrue(script.is_file(), msg=str(script))
            subprocess.run(["bash", "-n", str(script)], check=True)

        rust_src = (SUITE / "rust" / "main.rs").read_text(encoding="utf-8")
        self.assertIn("#![forbid(unsafe_code)]", rust_src)

    def test_oracle_bytes_per_conn_and_quantile_helpers(self) -> None:
        ora = self.oracle.compute_oracle(conns=256, fanout_msgs=32)
        self.assertEqual(ora["active_subs"], 32)
        self.assertEqual(ora["idle_conns"], 224)
        self.assertEqual(ora["total_deliveries"], 32 * 8)

        bpc = self.harness.compute_bytes_per_conn(baseline_rss_kib=1024, peak_rss_after_conns_kib=2048, conns=256)
        self.assertAlmostEqual(bpc, 4096.0, places=2)

        q = self.harness.compute_latency_quantiles_us([120_000] * 90 + [850_000] * 9 + [2_400_000])
        self.assertAlmostEqual(q["p50_us"], 120.0, places=2)
        self.assertAlmostEqual(q["p99_us"], 850.0, places=2)
        self.assertAlmostEqual(q["p999_us"], 2400.0, places=2)

    def test_kova_v045_sources_compile_and_spawn_executes(self) -> None:
        for rel in ("kova/main.kova", "kova_v045/server_v045.kova", "kova_v045/spawn_v045.kova"):
            text = (SUITE / rel).read_text(encoding="utf-8")
            self.assertNotIn("orelse", text)
            self.assertNotIn("++", text)
            self.assertNotIn("catch |", text)
            self.assertNotIn("unsafe", text)

        kova = _resolve_kova()
        if not kova:
            if os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Kova compiler is required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = os.environ.copy()
            env["KOVA_CACHE_DIR"] = str(root / "kcache")
            for name, rel in (
                ("main", "kova/main.kova"),
                ("srv", "kova_v045/server_v045.kova"),
                ("spw", "kova_v045/spawn_v045.kova"),
            ):
                out = root / f"bin_{name}"
                subprocess.run(
                    [kova, "build", str(SUITE / rel), "-O2", "-o", str(out)],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertTrue(out.is_file())
            env["B8_TASKS"] = "1000"
            spw_res = subprocess.run([str(root / "bin_spw")], env=env, check=True, capture_output=True, text=True)
            self.assertIn("1000 454645343", spw_res.stdout)

    def test_live_kova_rust_node_fanout_parity(self) -> None:
        expected = str(self.oracle.compute_oracle(conns=48, fanout_msgs=16)["checksum"])
        kova = _resolve_kova()
        rustc = shutil.which("rustc")
        node = shutil.which("node")

        langs: list[str] = []
        if kova:
            langs.append("kova")
        elif os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
            self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
        if rustc:
            langs.append("rust")
        if node:
            langs.append("node")
        if not langs:
            self.skipTest("At least one of kova, rustc, or node is required")

        with tempfile.TemporaryDirectory() as tmp:
            for lang in langs:
                metrics_path = Path(tmp) / f"c250k_{lang}.json"
                env = os.environ.copy()
                if kova:
                    env["KOVA_BIN"] = kova
                env["KOVA_BENCH_METRICS_JSON"] = str(metrics_path)
                proc = subprocess.run(
                    [
                        "/bin/bash",
                        str(SUITE / f"run_{lang}.sh"),
                        "--conns",
                        "48",
                        "--fanout-msgs",
                        "16",
                        "--target-rps",
                        "2000",
                    ],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                self.assertEqual(lines[-1], expected, msg=f"{lang} checksum mismatch")
                data = json.loads(metrics_path.read_text(encoding="utf-8"))
                self.assertEqual(data["checksum"], expected)
                self.assertEqual(data["impl_origin"], "pure_native")
                self.assertEqual(data["conns"], 48)
                self.assertEqual(data["active_subs"], 12)
                self.assertEqual(data["idle_conns"], 36)
                self.assertEqual(data["total_deliveries"], 48)
                self.assertGreaterEqual(data["bytes_per_conn"], 0.0)
                self.assertGreater(data["p50_us"], 0.0)
                self.assertGreaterEqual(data["p99_us"], data["p50_us"])
                self.assertGreaterEqual(data["p999_us"], data["p99_us"])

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
