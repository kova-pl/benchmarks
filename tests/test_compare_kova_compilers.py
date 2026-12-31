"""Unit tests for scripts/compare_kova_compilers.py and v0.5.1 t1c profile detection."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPARE_SCRIPT = REPO_ROOT / "scripts" / "compare_kova_compilers.py"
T1C_RUNNER = REPO_ROOT / "workloads" / "t1c-json-text" / "run_bench.py"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestCompareKovaCompilers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cmp = _load_mod(COMPARE_SCRIPT, "compare_kova_compilers_mod")
        cls.t1c = _load_mod(T1C_RUNNER, "t1c_runner_v051_mod")

    def test_resolve_workloads_aliases_and_dedup(self) -> None:
        plans = self.cmp.resolve_workloads("t1a,t1b-compute-crypto,t1a,t1c,t0e", "quick", "idiomatic", "auto")
        self.assertEqual(
            [p.workload_id for p in plans],
            [
                "t1a-modal-alloc",
                "t1b-compute-crypto",
                "t1c-json-text",
                "t0e-agent-verify-loop",
            ],
        )
        for p in plans:
            self.assertTrue(p.oracle_path.is_file(), f"missing oracle: {p.oracle_path}")

    def test_resolve_workloads_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            self.cmp.resolve_workloads("t1a,does-not-exist", "quick", "idiomatic", "auto")

    def test_summarize_and_render_markdown(self) -> None:
        row = self.cmp.summarize_comparison(
            "t1c-json-text",
            "17376083249227965513",
            {"status": "PASS", "median_wall_ns": 10_000_000.0},
            {"status": "PASS", "median_wall_ns": 8_000_000.0},
        )
        self.assertTrue(row["oracle_ok"])
        self.assertAlmostEqual(row["speedup"], 1.25, places=6)
        self.assertAlmostEqual(row["delta_pct"], -20.0, places=6)
        report = {
            "meta": {
                "baseline_bin": "/bin/stage0",
                "candidate_bin": "/bin/stage1",
                "baseline_label": "stage0",
                "candidate_label": "stage1",
                "profile": "quick",
                "runs": 3,
                "warmup": 1,
                "platform": "Linux-test",
            },
            "comparisons": [row],
        }
        md = self.cmp.render_markdown(report)
        self.assertIn("| `t1c-json-text` | PASS | 10.00 | 8.00 | 1.250x | -20.00% |", md)

    def test_dry_run_cli(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(COMPARE_SCRIPT),
                "--baseline",
                "/nonexistent/kova-stage0",
                "--candidate",
                "/nonexistent/kova-stage1",
                "--workloads",
                "t1a,t1b,t1c,t0e",
                "--profile",
                "quick",
                "--dry-run",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(len(payload["workloads"]), 4)
        self.assertTrue(all(w["oracle_exists"] for w in payload["workloads"]))

    def test_t1c_profile_detection_v050_vs_v051(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Fake v0.5.0-breaking layout
            v050_bin = root / "v050" / "bin" / "kova"
            v050_mem = root / "v050" / "std" / "mem" / "mem.kova"
            v050_bin.parent.mkdir(parents=True)
            v050_mem.parent.mkdir(parents=True)
            v050_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            v050_mem.write_text("pub fn new(budget: i64) -> ArenaMgr\n", encoding="utf-8")
            prof, has_reset = self.t1c.detect_kova_profile(str(v050_bin))
            self.assertEqual((prof, has_reset), ("v050", False))
            src, resolved_prof, resolved_mode = self.t1c.resolve_kova_source_and_mode(str(v050_bin))
            self.assertEqual(src.name, "main.kova")
            self.assertEqual((resolved_prof, resolved_mode), ("v050", "recreate"))
            with self.assertRaises(RuntimeError):
                self.t1c.resolve_kova_source_and_mode(str(v050_bin), arena_mode_arg="reset")

            # Fake v0.5.1 layout without ArenaMgr.reset() (ByteSize only, even if another type defines reset())
            v051_recreate_bin = root / "v051_recreate" / "bin" / "kova"
            v051_recreate_mem = root / "v051_recreate" / "std" / "mem" / "mem.kova"
            v051_recreate_bin.parent.mkdir(parents=True)
            v051_recreate_mem.parent.mkdir(parents=True)
            v051_recreate_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            v051_recreate_mem.write_text(
                "impl ArenaMgr {\n    pub fn new(budget: ByteSize) -> ArenaMgr\n}\n"
                "pub trait MemManager {\n    pub fn reset(self) -> void\n}\n",
                encoding="utf-8",
            )
            prof, has_reset = self.t1c.detect_kova_profile(str(v051_recreate_bin))
            self.assertEqual((prof, has_reset), ("v051", False))
            src, resolved_prof, resolved_mode = self.t1c.resolve_kova_source_and_mode(str(v051_recreate_bin))
            self.assertEqual(src.name, "main_v051.kova")
            self.assertEqual((resolved_prof, resolved_mode), ("v051", "recreate"))
            with self.assertRaises(RuntimeError):
                self.t1c.resolve_kova_source_and_mode(str(v051_recreate_bin), arena_mode_arg="reset")

            # Fake v0.5.2 layout without ArenaMgr.reset() but with ScopeArena.step()
            v052_bin = root / "v052" / "bin" / "kova"
            v052_mem = root / "v052" / "std" / "mem" / "mem.kova"
            v052_sa = root / "v052" / "std" / "mem" / "scope_arena.kova"
            v052_bin.parent.mkdir(parents=True)
            v052_mem.parent.mkdir(parents=True)
            v052_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            v052_mem.write_text(
                "impl ArenaMgr {\n    pub fn new(budget: ByteSize) -> ArenaMgr\n}\n",
                encoding="utf-8",
            )
            v052_sa.write_text(
                "impl ScopeArena {\n    pub fn step[R](mut self, f: fn() -> R) -> R\n}\n",
                encoding="utf-8",
            )
            prof, has_reset = self.t1c.detect_kova_profile(str(v052_bin))
            self.assertEqual((prof, has_reset), ("v051", True))
            src, resolved_prof, resolved_mode = self.t1c.resolve_kova_source_and_mode(str(v052_bin))
            self.assertEqual(src.name, "main_v051_reset.kova")
            self.assertEqual((resolved_prof, resolved_mode), ("v051", "reset"))

            # Fake v0.5.1 Wave 1 layout (exercises impl ArenaMgr positive branch)
            v051_bin = root / "v051" / "bin" / "kova"
            v051_mem = root / "v051" / "std" / "mem" / "mem.kova"
            v051_bin.parent.mkdir(parents=True)
            v051_mem.parent.mkdir(parents=True)
            v051_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            v051_mem.write_text(
                "impl ArenaMgr {\n"
                "    pub fn new(budget: ByteSize) -> ArenaMgr\n"
                "    pub fn reset(self) -> void\n"
                "    pub fn try_reset(self) -> bool\n"
                "}\n",
                encoding="utf-8",
            )
            prof, has_reset = self.t1c.detect_kova_profile(str(v051_bin))
            self.assertEqual((prof, has_reset), ("v051", True))
            src, resolved_prof, resolved_mode = self.t1c.resolve_kova_source_and_mode(str(v051_bin))
            self.assertEqual(src.name, "main_v051_reset.kova")
            self.assertEqual((resolved_prof, resolved_mode), ("v051", "reset"))
            src_recreate, resolved_prof_r, resolved_mode_r = self.t1c.resolve_kova_source_and_mode(
                str(v051_bin), arena_mode_arg="recreate"
            )
            self.assertEqual(src_recreate.name, "main_v051.kova")
            self.assertEqual((resolved_prof_r, resolved_mode_r), ("v051", "recreate"))


if __name__ == "__main__":
    unittest.main()
