"""Generation invariants and real compiler checks for T0-D."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SUITE = Path(__file__).resolve().parents[1] / "workloads/t0d-compiler-specimens"
sys.path.insert(0, str(SUITE))
import gen_specimens as gen
import oracle
import run_bench as bench
sys.path.remove(str(SUITE))


class TestSpecimens(unittest.TestCase):
    def test_reference_vectors(self):
        expected = {
            "empty-hello": (20, 20),
            "many-funcs": (158692690869983, 792791111361448),
            "serde-dtos": (5724214915050, 28238451374861),
            "generics-matrix": (619158819160993, 317390932723422),
            "huge-match-fsm": (150313036202393, 923379984155259),
        }
        for spec, values in expected.items():
            for scale, value in zip(oracle.SCALES, values):
                checks = [oracle.checksum(spec, scale, m) for m in oracle.MUTATIONS]
                self.assertEqual(checks[0], value)
                self.assertEqual(len(set(checks)), 3)
                self.assertTrue(all(0 < c < 2**63 for c in checks))

    def test_deterministic_local_edits(self):
        for lang in gen.EXT:
            for spec in oracle.SIZES:
                for scale in oracle.SCALES:
                    with self.subTest(lang=lang, spec=spec, scale=scale):
                        base = gen.Project(lang).render(spec, scale, "none")
                        if spec == "many-funcs":
                            modules = [v for k, v in base.items() if "group" in k]
                            self.assertEqual(len(modules), 4 if scale == "small" else 20)
                            self.assertEqual(sum(s.count("step") for s in modules),
                                             2 * oracle.size(spec, scale))
                        for mutation, edits in zip(oracle.MUTATIONS, [0, 1, 3]):
                            files = gen.Project(lang).render(spec, scale, mutation)
                            self.assertEqual(files, gen.Project(lang).render(spec, scale, mutation))
                            self.assertEqual(files.keys(), base.keys())
                            changed = []
                            for path in files:
                                before, after = base[path].splitlines(), files[path].splitlines()
                                self.assertEqual(len(before), len(after))
                                changed.extend(b for a, b in zip(before, after) if a != b)
                            self.assertEqual(len(changed), edits)
                            if mutation == "sig":
                                self.assertTrue(any("Entry" in s and "delta" in s for s in changed))

    def test_unchanged_modules_keep_mtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            gen.generate(tmp, "rust", "many-funcs", "small")
            module = Path(tmp) / "group0.rs"
            os.utime(module, (100, 100))
            gen.generate(tmp, "rust", "many-funcs", "small", "body")
            self.assertEqual(module.stat().st_mtime, 100)

    def test_small_release(self):
        tools = bench.discover(gen.EXT)
        if os.environ.get("KOVA_BIN"):
            self.assertIn("kova", tools)
        if not tools:
            self.skipTest("no runnable toolchain")
        for lang, compiler in tools.items():
            for spec in oracle.SIZES:
                with self.subTest(lang=lang, spec=spec):
                    row = bench.sample(lang, compiler, spec, "small", "cold-release")
                    self.assertEqual(row["checksum"], str(oracle.checksum(spec, "small")))
                    self.assertGreater(row["wall_ns"], 0)
                    self.assertGreater(row["max_rss_kib"], 0)
                    self.assertGreater(row["text_bytes"], 0)

    def test_reports_and_wrapper(self):
        if not bench.discover(["c"]):
            self.skipTest("clang unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metrics, report, md, stat = [root / p for p in ("metrics", "report", "md", "stat")]
            proc = subprocess.run(
                [SUITE / "run_c.sh", "--scale", "small", "--specimens", "empty-hello",
                 "--rounds", "2", "--out-json", report, "--out-md", md, "--benchstat-out", stat],
                env=dict(os.environ, KOVA_BENCH_METRICS_JSON=str(metrics)),
                capture_output=True, text=True, timeout=300, check=True)
            rows = json.loads(report.read_text())["rows"]
            self.assertEqual([r["checksum"] for r in rows], ["20", None, "21", "25"] * 2)
            self.assertEqual(json.loads(metrics.read_text()), bench.aggregate(rows))
            self.assertEqual(proc.stdout.splitlines()[-1], bench.aggregate(rows)["checksum"])
            self.assertIn("MiB/100k LOC", md.read_text())
            self.assertEqual(stat.read_text().count("ns/op"), len(rows))


if __name__ == "__main__":
    unittest.main()
