"""Unit, charter, and live end-to-end tests for v0.5.0 homepage shards (T0-D & T0-E)."""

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

from kova_bench.cli import load_matrix
from kova_bench.report import audit_fairness_charter, verify_workload_oracles

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKLOADS_DIR = REPO_ROOT / "workloads"
LOCK_PATH = REPO_ROOT / "configs" / "toolchains.lock.json"
T0D_DIR = WORKLOADS_DIR / "t0d-parallel-worktrees"
T0E_DIR = WORKLOADS_DIR / "t0e-agent-verify-loop"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _safe_temp_dir() -> str | None:
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp and env_tmp != "/tmp":
        Path(env_tmp).mkdir(parents=True, exist_ok=True)
        return env_tmp
    home = os.environ.get("HOME", "").strip()
    if home:
        cand = Path(home) / ".cache" / "tmp"
        cand.mkdir(parents=True, exist_ok=True)
        return str(cand)
    return None


class TestV050HomepageWorkloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.t0d_oracle = _load_mod(T0D_DIR / "oracle.py", "test_t0d_oracle_mod")
        cls.t0d_runner = _load_mod(T0D_DIR / "run_bench.py", "test_t0d_runner_mod")
        cls.t0e_oracle = _load_mod(T0E_DIR / "oracle.py", "test_t0e_oracle_mod")
        cls.t0e_runner = _load_mod(T0E_DIR / "run_bench.py", "test_t0e_runner_mod")
        cls.lock_data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))

    def test_matrix_registration_and_oracle_preflight(self) -> None:
        shards = {s["id"]: s for s in load_matrix(validate=True)}
        self.assertIn("t0d-parallel-worktrees", shards)
        self.assertIn("t0e-agent-verify-loop", shards)

        t0d = shards["t0d-parallel-worktrees"]
        self.assertEqual(t0d["tier"], "T0")
        self.assertEqual(t0d["phase"], "t0-t2")
        self.assertEqual(t0d["languages"], ["kova", "rust", "go", "zig"])

        t0e = shards["t0e-agent-verify-loop"]
        self.assertEqual(t0e["tier"], "T0")
        self.assertEqual(t0e["phase"], "t0-t2")
        self.assertEqual(t0e["languages"], ["kova", "rust", "go", "zig", "node"])

        ora_res = verify_workload_oracles(
            WORKLOADS_DIR,
            shards=["t0d-parallel-worktrees", "t0e-agent-verify-loop"],
        )
        self.assertTrue(ora_res.passed, msg=str(ora_res.to_dict()))
        self.assertEqual(ora_res.checked_oracles, 2)

    def test_t0d_trajectory_steps_workspace_generation_and_fairness(self) -> None:
        self.assertTrue(self.t0d_oracle.verify_negative_input())
        self.assertEqual(len(self.t0d_oracle.TRAJECTORY_STEPS), 10)
        counts = {}
        for step in self.t0d_oracle.TRAJECTORY_STEPS:
            counts[step] = counts.get(step, 0) + 1
        self.assertEqual(
            counts,
            {
                "cold_check": 1,
                "private_body_edit": 5,
                "public_sig_edit": 2,
                "warm_noop": 2,
            },
        )

        with tempfile.TemporaryDirectory(dir=_safe_temp_dir()) as tmp:
            troot = Path(tmp)
            markers = {
                "kova": "mod.kova",
                "rust": "Cargo.toml",
                "go": "go.mod",
                "zig": "src/main.zig",
            }
            for lang, marker in markers.items():
                wt = troot / "t0d-gen" / lang
                self.t0d_runner.write_worktree(wt, lang, 8, 0)
                self.assertTrue((wt / marker).is_file(), msg=f"missing {marker} for {lang}")
                for step_idx in range(1, len(self.t0d_oracle.TRAJECTORY_STEPS)):
                    self.t0d_runner.apply_worktree_step(wt, lang, 8, 0, step_idx)

            for track in ("idiomatic", "safe-tuned"):
                audit = audit_fairness_charter(
                    troot,
                    self.lock_data,
                    track=track,
                    shards=["t0d-gen"],
                )
                self.assertTrue(audit.passed, msg=str(audit.to_dict()))

    def test_t0e_sources_fairness_and_seed_sites(self) -> None:
        self.assertTrue(self.t0e_oracle.verify_negative_input())
        for track in ("idiomatic", "safe-tuned"):
            audit = audit_fairness_charter(
                WORKLOADS_DIR,
                self.lock_data,
                track=track,
                shards=["t0e-agent-verify-loop"],
            )
            self.assertTrue(audit.passed, msg=str(audit.to_dict()))

        with tempfile.TemporaryDirectory(dir=_safe_temp_dir()) as tmp:
            for lang in ("kova", "rust", "go", "zig", "node"):
                _, src_file = self.t0e_runner.stage_workspace(lang, Path(tmp) / lang)
                good_line, _ = self.t0e_runner.SEED_MUTATIONS[lang]
                self.assertEqual(
                    src_file.read_text(encoding="utf-8").count(good_line),
                    1,
                    msg=f"missing unique T0E_SEED_SITE for {lang}",
                )

    def test_t0d_live_worktree_checksum_parity(self) -> None:
        available = [
            lang
            for lang, binary in (("kova", "kova"), ("go", "go"), ("zig", "zig"))
            if shutil.which(binary)
        ]
        if shutil.which("rustc") and shutil.which("cargo"):
            available.append("rust")
        if not available:
            self.skipTest("no T0-D compiler toolchain available")

        pkgs = 6
        wts = 4
        expected = str(self.t0d_oracle.compute_checksum(pkgs, wts))

        with tempfile.TemporaryDirectory(dir=_safe_temp_dir()) as tmp:
            troot = Path(tmp)
            for lang in available:
                mpath = troot / f"t0d_{lang}.json"
                env = os.environ.copy()
                env.update(
                    {
                        "TMPDIR": str(troot),
                        "BENCH_T0D_PACKAGES": str(pkgs),
                        "BENCH_T0D_WORKTREES": str(wts),
                        "BENCH_TRACK": "idiomatic",
                        "KOVA_BENCH_METRICS_JSON": str(mpath),
                    }
                )
                proc = subprocess.run(
                    ["/bin/bash", str(T0D_DIR / f"run_{lang}.sh")],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=240,
                )
                self.assertEqual(proc.returncode, 0, msg=f"t0d {lang} failed:\n{proc.stderr}")
                self.assertEqual(proc.stdout.strip().splitlines()[-1], expected)
                metrics = json.loads(mpath.read_text(encoding="utf-8"))
                self.assertEqual(metrics["checksum"], expected)
                self.assertEqual(metrics["worktrees"], wts)
                self.assertEqual(metrics["steps_per_worktree"], 10)
                self.assertGreater(metrics["wall_ns"], 0)
                self.assertGreater(metrics["allocated_disk_bytes"], 0)
                self.assertIn("simultaneous_tree_peak_rss_kib", metrics)
                self.assertIn("os_write_bytes", metrics)

    def test_t0e_live_agent_verify_loop_dual_track_parity(self) -> None:
        available = [
            lang
            for lang, binary in (
                ("kova", "kova"),
                ("rust", "rustc"),
                ("go", "go"),
                ("zig", "zig"),
                ("node", "node"),
            )
            if shutil.which(binary)
        ]
        if not available:
            self.skipTest("no T0-E toolchain available")

        frames = 12000
        expected = str(self.t0e_oracle.compute_checksum(frames))

        with tempfile.TemporaryDirectory(dir=_safe_temp_dir()) as tmp:
            troot = Path(tmp)
            for lang in available:
                for track in ("idiomatic", "safe-tuned"):
                    mpath = troot / f"t0e_{lang}_{track}.json"
                    env = os.environ.copy()
                    env.update(
                        {
                            "TMPDIR": str(troot),
                            "BENCH_T0E_FRAMES": str(frames),
                            "BENCH_TRACK": track,
                            "KOVA_BENCH_METRICS_JSON": str(mpath),
                        }
                    )
                    proc = subprocess.run(
                        ["/bin/bash", str(T0E_DIR / f"run_{lang}.sh")],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                    self.assertEqual(
                        proc.returncode,
                        0,
                        msg=f"t0e {lang}/{track} failed:\n{proc.stdout}\n{proc.stderr}",
                    )
                    self.assertEqual(proc.stdout.strip().splitlines()[-1], expected)
                    metrics = json.loads(mpath.read_text(encoding="utf-8"))
                    self.assertEqual(metrics["checksum"], expected)
                    self.assertGreater(metrics["wall_ns"], 0)
                    self.assertGreater(metrics["diag_loop_ns"], 0)
                    self.assertGreater(metrics["diag_bytes"], 0)
                    self.assertGreater(metrics["diag_est_tokens"], 0)
                    self.assertGreater(metrics["baseline_kernel_ns"], 0)
                    self.assertGreater(metrics["verified_kernel_ns"], 0)
                    if lang in {"kova", "rust"}:
                        self.assertTrue(metrics["diag_structured"])


if __name__ == "__main__":
    unittest.main()
