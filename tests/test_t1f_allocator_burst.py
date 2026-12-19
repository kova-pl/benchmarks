import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "workloads" / "t1f-allocator-burst"
SMALL = 6705848380440371881
DEFAULT = 4332074094180808185


def invoke(*args):
    with tempfile.TemporaryFile(mode="w+") as log:
        result = subprocess.run([sys.executable, *args], cwd=ROOT, timeout=295,
                                stdout=log, stderr=subprocess.STDOUT)
        log.seek(0)
        lines = log.read().splitlines()
        if result.returncode:
            raise AssertionError("\n".join(lines[-80:]))
        return lines


class AllocatorBurstTests(unittest.TestCase):
    def test_oracle(self):
        for scale, expected in (("small", SMALL), ("default", DEFAULT)):
            self.assertEqual(invoke("oracle.py", "--scale", scale), [str(expected)])

    def test_external_phase_request(self):
        with patch.dict(sys.modules), patch.object(sys, "path", [str(ROOT), *sys.path]):
            sys.modules.pop("oracle", None)
            sample = runpy.run_path(str(ROOT / "run_bench.py"))["sample_child"]
        timeline = []
        parent, peer = socket.socketpair()
        with parent:
            thread = threading.Thread(target=sample, args=(
                os.getpid(), time.monotonic_ns(), parent, timeline))
            thread.start()
            with peer:
                peer.settimeout(5)
                peer.sendall(b"?")
                rss, = struct.unpack("=q", peer.recv(8, socket.MSG_WAITALL))
                self.assertGreater(rss, 0)
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertTrue(timeline)

    def assert_percentiles(self, row):
        values = [row[f"p{p}_ns"] for p in (50, 95, 99, 999)]
        self.assertTrue(all(type(v) is int and v >= 0 for v in values))
        self.assertEqual(values, sorted(values))
        self.assertGreater(row["wall_ns"], 0)

    def check_port(self, lang, *args):
        if not shutil.which("clang"):
            self.skipTest("clang unavailable for the shared meter")
        compiler = {"kova": os.environ.get("KOVA_BIN", "kova"), "c": "clang",
                    "rust": "rustc", "go": "go", "zig": os.environ.get("ZIG_BIN", "zig")}[lang]
        if not shutil.which(compiler):
            self.skipTest(f"{compiler} unavailable")
        if lang == "zig" and "ZIG_BIN" not in os.environ:
            version = subprocess.run([compiler, "version"], capture_output=True,
                                     text=True, timeout=270)
            if not version.stdout.startswith("0.15."):
                self.skipTest("requires Zig 0.15.x")
        lines = invoke("run_bench.py", "--scale", "small", "--langs", lang, *args)
        self.assertEqual(lines[-1], str(SMALL))
        self.assertTrue(lines[-2].startswith("METRICS "))
        metrics = json.loads(lines[-2][8:])
        self.assertEqual(metrics["lang"], lang)
        self.assert_percentiles(metrics)
        counts = {"burst-rss-decay": 1032, "larson-churn": 4096,
                  "rptest-mixed": 256, "xmalloc-handoff": 256}
        self.assertEqual(set(metrics["kernels"]), set(counts))
        for name, expected in counts.items():
            row = metrics["kernels"][name]
            self.assertEqual(row["requests"], expected)
            self.assertGreater(row["rss_kib"], 0)
            self.assert_percentiles(row)
        for key in ("baseline_rss_kib", "peak_rss_kib", "post_burst_rss_kib"):
            self.assertGreater(metrics[key], 0)
        self.assertEqual(metrics["steady_rss_kib"], metrics["post_burst_rss_kib"])
        self.assertIn("decay_ratio", metrics)
        self.assertIsInstance(metrics["rss_timeline_us_kib"], list)
        return metrics

    def test_kova(self):
        for policy in ("adaptive", "first-chunk", "keep-all"):
            with self.subTest(policy=policy):
                flags = [] if policy == "adaptive" else ["--kova-policy", policy]
                metrics = self.check_port("kova", *flags)
                self.assertEqual(metrics["kova_policy"], policy)
                warm, spike, post = metrics["arena_retained_bytes"]
                self.assertEqual(warm, 32768)
                if policy == "first-chunk":
                    self.assertEqual(spike, warm)
                else:
                    self.assertGreater(spike, warm)
                self.assertEqual(post, spike if policy == "keep-all" else warm)

    def test_clang(self):
        self.check_port("c")

    def test_rust(self):
        self.check_port("rust")

    def test_go(self):
        self.check_port("go")

    def test_zig(self):
        self.check_port("zig")


if __name__ == "__main__":
    unittest.main()
