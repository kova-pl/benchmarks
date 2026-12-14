"""Smoke and parity tests for the T3 HTTP gateway shard (5-language open-loop & I-2 observability tax)."""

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
SUITE = REPO_ROOT / "workloads" / "t3-http-gateway"
ORDER = SUITE / "order"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _safe_tmp_parent() -> str | None:
    t = os.environ.get("TMPDIR", "").strip()
    if t and t != "/tmp":
        Path(t).mkdir(parents=True, exist_ok=True)
        return t
    if home := os.environ.get("HOME", "").strip():
        cand = Path(home) / ".cache" / "tmp"
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return str(cand)
        except OSError:
            pass
    return None


def _resolve_kova() -> str | None:
    for var in ("KOVA_BIN", "KEEL_BIN"):
        if val := os.environ.get(var):
            if Path(val).is_file() and os.access(val, os.X_OK):
                return val
    return shutil.which("kova") or shutil.which("keelc")


class TestT3HttpGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if str(SUITE) not in sys.path:
            sys.path.insert(0, str(SUITE))
        cls.oracle = _load_mod(SUITE / "oracle.py", "test_t3_gw_oracle")
        cls.loadgen = _load_mod(SUITE / "open_loop_loadgen.py", "test_t3_gw_loadgen")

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
        ):
            self.assertTrue((SUITE / name).is_file(), msg=name)
        for name in ("order.go", "order.h", "order.kova", "order.rs"):
            self.assertTrue((ORDER / name).is_file(), msg=name)

    def test_five_language_open_loop_layout_and_shell_syntax(self) -> None:
        for rel in (
            "oracle.py",
            "open_loop_loadgen.py",
            "run_bench.py",
            "kova/main.kova",
            "kova/e01_native_v045.kova",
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

    def test_open_loop_pacing_co_free_latency_and_i2_budget_evaluator(self) -> None:
        sched = self.loadgen.build_open_loop_schedule_ns(1_000_000_000, count=5, target_rps=1000)
        self.assertEqual(len(sched), 5)
        self.assertEqual(sched[1] - sched[0], 1_000_000)
        self.assertEqual(sched[4] - sched[0], 4_000_000)

        # Verify quantiles expose stall-anchored open-loop tail latencies cleanly
        lats_ns = [200_000] * 98 + [1_500_000, 4_200_000]
        q = self.loadgen.compute_latency_quantiles_us(lats_ns)
        self.assertAlmostEqual(q["p50_us"], 200.0, places=2)
        self.assertAlmostEqual(q["p99_us"], 1500.0, places=2)
        self.assertAlmostEqual(q["p999_us"], 4200.0, places=2)

        ok_budget = self.oracle.evaluate_i2_observability_budget(
            obs_off_rps=10000.0,
            obs_prod_rps=9400.0,
            obs_off_p99_us=450.0,
            obs_prod_p99_us=620.0,
            max_rps_drop_pct=15.0,
            max_p99_delta_us=2000.0,
        )
        self.assertTrue(ok_budget["i2_within_budget"])
        self.assertAlmostEqual(ok_budget["obs_tax_rps_delta_pct"], -6.0, places=3)
        self.assertAlmostEqual(ok_budget["obs_tax_p99_us_delta"], 170.0, places=3)

        bad_budget = self.oracle.evaluate_i2_observability_budget(
            obs_off_rps=10000.0,
            obs_prod_rps=7500.0,
            obs_off_p99_us=450.0,
            obs_prod_p99_us=3100.0,
            max_rps_drop_pct=15.0,
            max_p99_delta_us=2000.0,
        )
        self.assertFalse(bad_budget["i2_within_budget"])

    def test_kova_v045_sources_compile_cleanly(self) -> None:
        for rel in ("kova/main.kova", "kova/e01_native_v045.kova"):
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
        with tempfile.TemporaryDirectory(dir=_safe_tmp_parent()) as tmp:
            root = Path(tmp)
            env = os.environ.copy()
            env["TMPDIR"] = str(root)
            default_kcache = Path.home() / ".cache" / "kova"
            env["KOVA_CACHE_DIR"] = str(default_kcache if os.access(default_kcache.parent, os.W_OK) else (root / "kcache"))
            for idx, rel in enumerate(("kova/main.kova", "kova/e01_native_v045.kova")):
                out = root / f"bin_{idx}"
                subprocess.run(
                    [kova, "build", str(SUITE / rel), "--global-cache-dir", env["KOVA_CACHE_DIR"], "-O2", "-o", str(out)],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertTrue(out.is_file())

    def test_live_kova_rust_node_open_loop_ab_parity(self) -> None:
        expected = str(self.oracle.compute_oracle(45)["checksum"])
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

        with tempfile.TemporaryDirectory(dir=_safe_tmp_parent()) as tmp:
            for lang in langs:
                metrics_path = Path(tmp) / f"gw_{lang}.json"
                env = os.environ.copy()
                if kova:
                    env["KOVA_BIN"] = kova
                env["TMPDIR"] = str(tmp)
                env["KOVA_BENCH_METRICS_JSON"] = str(metrics_path)
                proc = subprocess.run(
                    [
                        "/bin/bash",
                        str(SUITE / f"run_{lang}.sh"),
                        "--requests",
                        "45",
                        "--conns",
                        "4",
                        "--target-rps",
                        "2500",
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
                self.assertEqual(data["obs_off"]["spans_recorded"], 0)
                self.assertGreaterEqual(data["obs_prod_standard"]["spans_recorded"], 45)
                self.assertIn("obs_tax_rps_delta_pct", data)
                self.assertIn("obs_tax_p99_us_delta", data)
                self.assertGreater(data["p50_us"], 0.0)
                self.assertGreaterEqual(data["p99_us"], data["p50_us"])
                self.assertGreaterEqual(data["p999_us"], data["p99_us"])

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
                [cc, "-std=c17", "-D_DEFAULT_SOURCE", "-D_DARWIN_C_SOURCE", "-O2", "-Wall",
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
