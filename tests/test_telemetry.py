import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest

from kova_bench.stats import (
    apply_holm_bonferroni_gate,
    compare_resource_samples,
    welch_compare_samples,
)
from kova_bench.telemetry import (
    ProcessTreeSampler,
    UNSUPPORTED,
    measure_directory_footprint,
    resolve_metrics_json_path,
    run_sampled_command,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_LIB = REPO_ROOT / "workloads" / "_common" / "bench_lib.sh"


class TestTelemetry(unittest.TestCase):
    @unittest.skipUnless(platform.system() == "Linux", "Requires Linux /proc filesystem")
    def test_concurrent_vs_staggered_children_tree_peak_rss_and_clean_exit(self) -> None:
        baseline_threads = len(threading.enumerate())
        driver_code = textwrap.dedent(
            """\
            import subprocess
            import sys

            mode = sys.argv[1]
            mb = int(sys.argv[2])
            child_code = (
                "import time\\n"
                f"buf = bytearray({mb} * 1024 * 1024)\\n"
                "for i in range(0, len(buf), 4096):\\n"
                "    buf[i] = 1\\n"
                "time.sleep(0.10)\\n"
            )
            if mode == "staggered":
                for _ in range(2):
                    subprocess.run([sys.executable, "-c", child_code], check=True)
            else:
                p1 = subprocess.Popen([sys.executable, "-c", child_code])
                p2 = subprocess.Popen([sys.executable, "-c", child_code])
                assert p1.wait() == 0
                assert p2.wait() == 0
            print("done")
            """
        )

        staggered = run_sampled_command(
            [sys.executable, "-c", driver_code, "staggered", "32"],
            interval_ms=2.0,
            check=True,
        )
        concurrent = run_sampled_command(
            [sys.executable, "-c", driver_code, "concurrent", "32"],
            interval_ms=2.0,
            check=True,
        )

        self.assertEqual(len(threading.enumerate()), baseline_threads)
        self.assertEqual(staggered.stdout.strip(), "done")
        self.assertEqual(concurrent.stdout.strip(), "done")
        self.assertIsInstance(staggered.simultaneous_tree_peak_rss_kib, int)
        self.assertIsInstance(concurrent.simultaneous_tree_peak_rss_kib, int)

        stag_rss = int(staggered.simultaneous_tree_peak_rss_kib)
        conc_rss = int(concurrent.simultaneous_tree_peak_rss_kib)
        # Staggered runs 1 x 32 MiB child at a time; concurrent runs 2 x 32 MiB children simultaneously.
        # Concurrent peak must exceed staggered peak by at least 20 MiB, while staggered stays well below
        # the naive sum of two sequential 32 MiB children + parent (~80+ MiB).
        self.assertGreater(stag_rss, 30 * 1024)
        self.assertLess(stag_rss, 68 * 1024)
        self.assertGreater(conc_rss - stag_rss, 20 * 1024)
        self.assertGreaterEqual(concurrent.peak_live_pids, 3)

    def test_hardlink_deduplication_in_directory_footprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cas"
            root.mkdir()
            blob = root / "obj_a.bin"
            payload = b"K" * (128 * 1024)
            with blob.open("wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            hardlink = root / "obj_b.bin"
            os.link(blob, hardlink)

            st_single = os.lstat(blob)
            footprint = measure_directory_footprint(root)

            self.assertEqual(footprint.total_dentry_count, 2)
            self.assertEqual(footprint.unique_inode_count, 1)
            self.assertEqual(footprint.logical_bytes, len(payload))
            if hasattr(st_single, "st_blocks"):
                self.assertEqual(footprint.allocated_disk_bytes, st_single.st_blocks * 512)

    def test_unsupported_markers_when_proc_or_smaps_rollup_unavailable(self) -> None:
        # 1. Non-Linux / missing /proc -> all /proc metrics explicitly "unsupported" (never 0).
        with tempfile.TemporaryDirectory() as tmp:
            missing_proc = Path(tmp) / "no_proc_here"
            sampler = ProcessTreeSampler(
                12345,
                interval_ms=2.0,
                proc_root=missing_proc,
                platform_name="Darwin",
            )
            sampler.sample_once()
            snap = sampler.snapshot(wall_ns=5000)
            self.assertEqual(snap.simultaneous_tree_peak_rss_kib, UNSUPPORTED)
            self.assertEqual(snap.simultaneous_tree_peak_pss_kib, UNSUPPORTED)
            self.assertEqual(snap.os_read_bytes, UNSUPPORTED)
            self.assertEqual(snap.os_write_bytes, UNSUPPORTED)

        # 2. Synthetic /proc where statm works, but smaps_rollup and io are missing/unreadable.
        with tempfile.TemporaryDirectory() as tmp:
            fake_proc = Path(tmp) / "proc"
            pid_dir = fake_proc / "4242"
            pid_dir.mkdir(parents=True)
            # pid (comm) state ppid pgrp session tty_nr tpgid flags minflt cminflt majflt cmajflt
            # utime stime cutime cstime priority nice num_threads itrealvalue starttime ...
            fields_after_comm = ["S", "1", "4242"] + ["0"] * 17 + ["99999", "0", "0"]
            (pid_dir / "stat").write_text(
                f"4242 (kova-worker) {' '.join(fields_after_comm)}\n",
                encoding="ascii",
            )
            (pid_dir / "statm").write_text("1024 512 128 64 0 384 0\n", encoding="ascii")

            sampler2 = ProcessTreeSampler(
                4242,
                interval_ms=2.0,
                proc_root=fake_proc,
                platform_name="Linux",
            )
            self.assertTrue(sampler2.sample_once())
            snap2 = sampler2.snapshot(wall_ns=1000)
            self.assertIsInstance(snap2.simultaneous_tree_peak_rss_kib, int)
            self.assertGreater(int(snap2.simultaneous_tree_peak_rss_kib), 0)
            self.assertEqual(snap2.simultaneous_tree_peak_pss_kib, UNSUPPORTED)
            self.assertEqual(snap2.os_read_bytes, UNSUPPORTED)
            self.assertEqual(snap2.os_write_bytes, UNSUPPORTED)

    def test_bench_lib_integration_and_kovar_env_fallback(self) -> None:
        self.assertEqual(
            resolve_metrics_json_path({"KOVAR_BENCH_METRICS_JSON": "/tmp/legacy.json"}),
            Path("/tmp/legacy.json"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            artifact_dir = tdir / "artifacts"
            artifact_dir.mkdir()
            (artifact_dir / "out.bin").write_bytes(b"A" * 16384)
            os.link(artifact_dir / "out.bin", artifact_dir / "out_hardlink.bin")

            metrics_out = tdir / "metrics.json"
            env = os.environ.copy()
            env.pop("KOVA_BENCH_METRICS_JSON", None)
            env["KOVAR_BENCH_METRICS_JSON"] = str(metrics_out)
            env["BENCH_FOOTPRINT_DIRS"] = str(artifact_dir)

            bash_cmd = textwrap.dedent(
                f"""\
                source {str(BENCH_LIB)!r}
                run_measured_target "{sys.executable}" -c 'print("METRICS {{\\"alloc_count\\": 4, \\"alloc_bytes\\": 256}}"); print("777")'
                emit_combined_metrics "${{MEASURED_WALL_NS}}" "${{MEASURED_RSS_KIB}}" '{{"text_bytes": 1024, "bss_bytes": 64}}' "${{MEASURED_METRICS_LINE}}"
                printf '%s\\n' "${{MEASURED_CHECKSUM}}"
                """
            )
            proc = subprocess.run(["/bin/bash", "-c", bash_cmd], env=env, check=True, capture_output=True, text=True)
            self.assertEqual(proc.stdout.strip(), "777")
            emitted = json.loads(metrics_out.read_text(encoding="utf-8"))
            self.assertEqual(emitted["alloc_count"], 4)
            self.assertEqual(emitted["unique_inode_count"], 1)
            self.assertGreater(emitted["allocated_disk_bytes"], 0)
            self.assertIn("simultaneous_tree_peak_rss_kib", emitted)
            self.assertIn("simultaneous_tree_peak_pss_kib", emitted)
            self.assertIn("os_read_bytes", emitted)
            self.assertIn("os_write_bytes", emitted)

    def test_dual_gate_separation_in_stats(self) -> None:
        base_wall = [100.0, 100.2, 99.8, 100.1, 99.9, 100.0]
        exp_wall = [100.1, 99.9, 100.0, 100.2, 99.8, 100.0]

        # 1. +1.0% unique_inode_count triggers deterministic 0.5% gate, while "unsupported" is ignored safely.
        c_inode = welch_compare_samples(
            shard="t0-compiler-build",
            baseline_target="kova:v0.4.3",
            experiment_target="kova:HEAD",
            base_ns=base_wall,
            exp_ns=exp_wall,
            det_base={"unique_inode_count": 200, "allocated_disk_bytes": "unsupported"},
            det_exp={"unique_inode_count": 202, "allocated_disk_bytes": "unsupported"},
        )
        self.assertEqual(len(c_inode.deterministic_alerts), 1)
        self.assertIn("unique_inode_count", c_inode.deterministic_alerts[0])

        # 2. +1.2% noisy RSS jitter does NOT trigger regression under statistical Welch/CI gate,
        # whereas a +20% tight RSS jump DOES trigger resource_alerts!
        c_rss_noise = welch_compare_samples(
            shard="t1a-modal-alloc",
            baseline_target="kova:v0.4.3",
            experiment_target="kova:HEAD",
            base_ns=base_wall,
            exp_ns=exp_wall,
            resource_base={
                "simultaneous_tree_peak_rss_kib": [10000, 10200, 9900, 10100, 9850, 10050],
                "simultaneous_tree_peak_pss_kib": ["unsupported"] * 6,
            },
            resource_exp={
                "simultaneous_tree_peak_rss_kib": [10120, 10250, 9980, 10180, 9950, 10150],
                "simultaneous_tree_peak_pss_kib": ["unsupported"] * 6,
            },
        )
        self.assertEqual(c_rss_noise.resource_alerts, ())

        c_rss_reg = welch_compare_samples(
            shard="t1a-modal-alloc",
            baseline_target="kova:v0.4.3",
            experiment_target="kova:HEAD",
            base_ns=base_wall,
            exp_ns=exp_wall,
            resource_base={"simultaneous_tree_peak_rss_kib": [10000, 10050, 9980, 10020, 9990, 10010]},
            resource_exp={"simultaneous_tree_peak_rss_kib": [12200, 12250, 12180, 12210, 12190, 12230]},
        )
        self.assertEqual(len(c_rss_reg.resource_alerts), 1)
        self.assertIn("simultaneous_tree_peak_rss_kib", c_rss_reg.resource_alerts[0])

        res_direct = compare_resource_samples(
            {"simultaneous_tree_peak_pss_kib": ["unsupported", "unsupported"]},
            {"simultaneous_tree_peak_pss_kib": ["unsupported", "unsupported"]},
        )
        self.assertEqual(res_direct["simultaneous_tree_peak_pss_kib"].status, "unsupported")

        gated = apply_holm_bonferroni_gate([c_inode, c_rss_noise, c_rss_reg])
        self.assertEqual(gated[0].status, "regression")
        self.assertEqual(gated[1].status, "ok")
        self.assertEqual(gated[2].status, "regression")


if __name__ == "__main__":
    unittest.main()
