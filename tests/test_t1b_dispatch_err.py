"""Unit and live end-to-end tests for T1-B dispatch, context, and value-error suite."""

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
SUITE = REPO_ROOT / "workloads" / "t1b-dispatch-err"
EXPECTED_B5 = {"0": 2142414646, "1": 882769167}
B5_PHASES = ("dynamic", "direct", "generator", "plain")


def load_oracle():
    spec = importlib.util.spec_from_file_location("t1b_oracle", SUITE / "oracle.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["t1b_oracle"] = mod
    spec.loader.exec_module(mod)
    return mod


def find_kova_bin() -> str | None:
    env_bin = os.environ.get("KOVA_BIN")
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return env_bin
    return shutil.which("kova")


class TestT1bDispatchErr(unittest.TestCase):
    def test_oracle_invariants_and_negative_guards(self) -> None:
        ora = load_oracle()
        ora.verify_negative_guards()

        res = ora.evaluate_phases(40000)
        self.assertEqual(res["direct"], res["dyn_pred"])
        self.assertEqual(res["dyn_shuf"], res["closed"])
        self.assertGreater(res["err_1pct_count"], 250)
        self.assertLess(res["err_1pct_count"], 550)
        self.assertGreater(res["err_50pct_count"], 19500)
        self.assertLess(res["err_50pct_count"], 20500)
        self.assertEqual(res["checksum"], 26969733879718937)

        proc = subprocess.run(
            [sys.executable, str(SUITE / "oracle.py"), "--verify-negative"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.stdout.strip(), "NEGATIVE_OK")

    def test_five_language_sources_and_shell_runners_present(self) -> None:
        for rel in (
            "kova/mod.kova",
            "kova/src/main.kova",
            "kova/b5_seed_parity.kova",
            "rust/main.rs",
            "go/main.go",
            "zig/main.zig",
            "node/main.mjs",
            "README.md",
            "main.kova",
            "main.rs",
            "main.go",
            "main.c",
        ):
            self.assertTrue((SUITE / rel).is_file(), msg=f"missing {rel}")

        # Active Kova 0.4.5 sources must have zero retired E0920 tokens and Rust must forbid unsafe.
        for kova_rel in ("kova/src/main.kova", "kova/b5_seed_parity.kova"):
            ksrc = (SUITE / kova_rel).read_text(encoding="utf-8")
            self.assertNotIn("orelse", ksrc)
            self.assertNotIn("++", ksrc)
            self.assertNotIn("catch |", ksrc)
        rsrc = (SUITE / "rust/main.rs").read_text(encoding="utf-8")
        self.assertIn("#![forbid(unsafe_code)]", rsrc)

        for lang in ("kova", "rust", "go", "zig", "node"):
            runner = SUITE / f"run_{lang}.sh"
            self.assertTrue(runner.is_file(), msg=f"missing runner {runner}")
            chk = subprocess.run(["/bin/bash", "-n", str(runner)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=chk.stderr)

    def test_migrated_kova_b5_seed_parity(self) -> None:
        kova_bin = find_kova_bin()
        if not kova_bin:
            if os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Kova compiler not available")
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            out_bin = tdir / "b5_seed_kova"
            cache_dir = tdir / "cache"
            subprocess.run(
                [
                    kova_bin,
                    "build",
                    str(SUITE / "kova" / "b5_seed_parity.kova"),
                    "--release",
                    "--global-cache-dir",
                    str(cache_dir),
                    "-o",
                    str(out_bin),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            for seed, exp in EXPECTED_B5.items():
                proc = subprocess.run(
                    [str(out_bin), seed],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                rows = [line.split() for line in proc.stdout.splitlines() if line.strip()]
                self.assertEqual([r[0] for r in rows[:4]], list(B5_PHASES))
                self.assertEqual({int(r[2]) for r in rows}, {exp})

    def _run_lang_dual_track(self, lang: str) -> None:
        ora = load_oracle()
        iters = 32000
        exp_chk = str(ora.compute_checksum(iters))

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            metrics_by_track = {}
            for track in ("idiomatic", "safe-tuned"):
                mpath = tdir / f"metrics_{lang}_{track}.json"
                env = os.environ.copy()
                env.update(
                    {
                        "BENCH_T1B_ITERS": str(iters),
                        "BENCH_TRACK": track,
                        "BENCH_WORK_ROOT": str(tdir / "work"),
                        "KOVA_BENCH_METRICS_JSON": str(mpath),
                    }
                )
                kova_bin = find_kova_bin()
                if kova_bin:
                    env["KOVA_BIN"] = kova_bin

                proc = subprocess.run(
                    ["/bin/bash", str(SUITE / f"run_{lang}.sh")],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                self.assertGreaterEqual(len(lines), 2)
                self.assertTrue(lines[0].startswith("METRICS "))
                self.assertEqual(lines[-1], exp_chk)

                mdata = json.loads(mpath.read_text(encoding="utf-8"))
                for key in (
                    "wall_ns",
                    "max_rss_kib",
                    "text_bytes",
                    "bss_bytes",
                    "ns_per_op",
                    "branch_mispredict_ratio",
                    "err_1pct_ns_per_op",
                    "err_50pct_ns_per_op",
                    "alloc_count",
                    "alloc_bytes",
                ):
                    self.assertIn(key, mdata, msg=f"{lang}/{track} missing metric {key}")
                self.assertGreater(mdata["wall_ns"], 0)
                self.assertGreater(mdata["text_bytes"], 0)
                metrics_by_track[track] = mdata

            self.assertLessEqual(
                metrics_by_track["safe-tuned"]["alloc_count"],
                metrics_by_track["idiomatic"]["alloc_count"],
            )

    def test_live_kova_dual_track(self) -> None:
        if not find_kova_bin():
            if os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Kova compiler not available")
        self._run_lang_dual_track("kova")

    def test_live_rust_dual_track(self) -> None:
        if not shutil.which("rustc"):
            self.skipTest("rustc not available")
        self._run_lang_dual_track("rust")

    def test_live_node_dual_track(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not available")
        self._run_lang_dual_track("node")


if __name__ == "__main__":
    unittest.main()
