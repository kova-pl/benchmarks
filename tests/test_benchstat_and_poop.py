"""Protocol, statistics and real command-line integration tests."""

import json
import math
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kova_bench import benchstat, poop


ROOT = Path(__file__).resolve().parents[1]


class BenchstatTests(unittest.TestCase):
    def test_protocol(self):
        line = "BenchmarkFoo/bar-8 100 12.5 ns/op 32 B/op 1 allocs/op 500 max_rss_KiB 77 text_B"
        sample = benchstat.parse_line(line)
        self.assertEqual(sample["name"], "Foo/bar-8")
        self.assertEqual(sample["n"], 100)
        self.assertEqual(sample["metrics"]["ns/op"], 12.5)
        self.assertEqual(benchstat.format_line(sample), line)

    def test_exact_and_ties(self):
        self.assertAlmostEqual(benchstat.mann_whitney_u(range(5), range(5, 10)), 2 / 252)
        # Only one of ten labeled pairs contains both zeros.
        self.assertAlmostEqual(benchstat.mann_whitney_u([0, 0], [1, 1, 1]), .1)
        self.assertEqual(benchstat.mann_whitney_u([1] * 20, [2] * 20), 2 / math.comb(40, 20))

    def test_normal_tie_and_continuity_corrections(self):
        a, b = [0] * 15 + [1] * 10, [0] * 10 + [1] * 15
        # Two tied blocks of 25 give Var(U) = 25^4 / (4 * 49).
        expected = math.erfc(62 / math.sqrt(2 * 25**4 / (4 * 49)))
        self.assertAlmostEqual(benchstat.mann_whitney_u(a, b), expected)
        self.assertAlmostEqual(benchstat.mann_whitney_u(b, a), expected)
        self.assertEqual(benchstat.mann_whitney_u([1] * 50, [1] * 25), 1)

    def test_significance_and_interval(self):
        a, b = [100] * 3, [120] * 3
        self.assertEqual(benchstat.compare_samples(a, b, alpha=.1)["change"], "~")
        self.assertEqual(benchstat.compare_samples(a, b, alpha=.11)["change"], "+20.0%")
        self.assertEqual(benchstat.bootstrap_ci(a, b), [20, 20])
        self.assertAlmostEqual(benchstat.geomean([1, 100]), 10)

    def test_mixed_file_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / "old.txt", Path(tmp) / "new.json"
            old.write_text("goos: linux\n" + ("BenchmarkA 1 100 ns/op\nBenchmarkB 1 1 ns/op\n" * 6))
            new.write_text(json.dumps(dict(suite="s", target="t", samples=[
                dict(name="A", ns_per_op=50), dict(name="B", ns_per_op=2)] * 6)))
            cmd = [sys.executable, "-m", "kova_bench.benchstat", old, new, "--format"]
            result = json.loads(subprocess.check_output(cmd + ["json"], timeout=270))
            self.assertAlmostEqual(result["geomean"][0]["delta_pct"], 0)
            self.assertEqual(result["rows"][0]["change"], "-50.0%")
            self.assertEqual(result["rows"][0]["old_iqr"], 0)
            md = subprocess.check_output(cmd + ["md"], text=True, timeout=270)
            self.assertIn("| Benchmark |", md)
            self.assertIn("+100.0%", md)


class PoopTests(unittest.TestCase):
    def run_poop(self, *args):
        return subprocess.run([ROOT / "scripts/kova-poop", *args],
                              capture_output=True, text=True, timeout=270)

    def test_round_robin_and_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            order, raw, md, go = [Path(tmp) / n for n in ("order", "runs.json", "runs.md", "runs.txt")]

            def command(label):
                code = f"with open({str(order)!r}, 'a') as f: f.write({label!r})\nprint(42)"
                return shlex.join([sys.executable, "-c", code])

            proc = self.run_poop("--warmup", "1", "--rounds", "3", "--verify-checksum",
                                 "--json", raw, "--md", md, "--benchstat-out", go,
                                 "--label", "A=" + command("A"), "--label", "B=" + command("B"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(order.read_text(), "ABABABAB")
            report = json.loads(raw.read_text())
            self.assertEqual([s["name"] for s in report["samples"]], list("ABABAB"))
            for s in report["samples"]:
                self.assertGreater(s["wall_ns"], 0)
                for key in ("max_rss_kib", "minor_page_faults", "major_page_faults", "user_ns", "sys_ns"):
                    self.assertGreaterEqual(s[key], 0)
            summary = report["commands"][0]["wall_ns"]
            self.assertEqual(set(summary), {"min", "p50", "p95", "p99", "max", "mean", "stddev"})
            self.assertLessEqual(summary["p95"], summary["p99"])
            self.assertIn("| Metric | A | B |", md.read_text())
            self.assertIn("~", proc.stdout)
            self.assertEqual(benchstat.load_samples(raw), benchstat.load_samples(go))

    def test_checksum_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "report.json"
            for command, message in [("echo 43", "checksum mismatch"), ("true", "missing checksum"),
                                     ("exit 1", "status 1")]:
                with self.subTest(command=command):
                    proc = self.run_poop("--warmup", "0", "--rounds", "1", "--verify-checksum",
                                         "--json", output, "--", "echo 42", command)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn(message, proc.stderr)
                    self.assertFalse(output.exists())

    def test_optional_perf(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write("123,,instructions:u,0,100\n<not supported>,,cycles:u,0,0\n42,,cache-misses,0,100\n")
            f.flush()
            self.assertEqual(poop.perf_counts(f.name), dict(instructions=123, cache_misses=42))
        with patch.object(sys, "platform", "linux"), patch.object(poop.shutil, "which", return_value="perf"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(poop.perf_available())


if __name__ == "__main__":
    unittest.main()
