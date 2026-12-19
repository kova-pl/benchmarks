import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SUITE = Path(__file__).resolve().parents[1] / "workloads" / "t1e-clbg-codegen"
ORACLE = runpy.run_path(str(SUITE / "oracle.py"))
SMALL = {
    "binary_trees": 674478,
    "fannkuch": 8629,
    "max_flips": 30,
    "nbody": -169079859,
    "spectral": 1274223866,
    "lz4": 8738686768671780866,
    "checksum": 452798128541486649,
}


class ClbgCodegenTests(unittest.TestCase):
    def test_reference_vectors(self):
        self.assertEqual(ORACLE["expected"]("small"), SMALL)
        self.assertEqual(ORACLE["expected"]("small", recompute=True), SMALL)
        self.assertEqual(ORACLE["expected"]("default"), dict(
            binary_trees=14985902, fannkuch=556355, max_flips=51, nbody=-169083133,
            spectral=1274224152, lz4=5083671159426365856, checksum=9378453991808755180,
        ))

    def test_reject_incorrect_phase_even_with_matching_total(self):
        with patch.object(sys, "path", [str(SUITE), *sys.path]):
            runner = runpy.run_path(str(SUITE / "run_bench.py"))
        metrics = json.dumps(dict(SMALL, spectral=0))
        output = f'100 20\n{metrics}\n{SMALL["checksum"]}'
        measure = runner["measure"]
        with patch.dict(measure.__globals__, shell=lambda *args: output):
            with self.assertRaisesRegex(ValueError, "spectral"):
                measure(Path("dummy"), "small", SMALL)

    def test_small_interleaved(self):
        required = set()
        if os.environ.get("KOVA_BIN") or shutil.which("kova"):
            required.add("kova")
        for lang, tool, flag in (("go", "go", "version"), ("c", "clang", "--version"),
                                 ("rust", "rustc", "-V"), ("zig", "zig", "version")):
            if shutil.which(tool) and subprocess.run(
                [tool, flag], capture_output=True, timeout=300
            ).returncode == 0:
                required.add(lang)
        if not required:
            self.skipTest("no active local compiler")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            proc = subprocess.run(
                [sys.executable, SUITE / "run_bench.py", "--scale", "small",
                 "--rounds", "2", "--out-dir", out],
                capture_output=True, text=True, timeout=300,
                env=dict(os.environ, KOVA_BENCH_METRICS_JSON="", BENCH_WORK_ROOT=tmp),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-4000:])
            report = json.loads((out / "results.json").read_text())
            self.assertEqual(report["expected"], SMALL)
            self.assertEqual(proc.stdout.splitlines()[-1], str(SMALL["checksum"]))
            langs = list(report["compilers"])
            self.assertTrue(required.issubset(langs), proc.stderr)
            self.assertEqual([r["language"] for r in report["results"]], langs + langs[::-1])
            markdown = (out / "results.md").read_text()
            bench = (out / "benchstat.txt").read_text()
            for row in report["results"]:
                lang = row["language"]
                with self.subTest(language=lang, sample=row["round"]):
                    self.assertIn(f"| {lang} |", markdown)
                    self.assertIn(f"BenchmarkT1E/small/{lang}/wall 1 ", bench)
                    for name, value in SMALL.items():
                        self.assertEqual(row[name], value)
                    for key in ("wall_ns", "proc_wall_ns", "max_rss_kib", "text_bytes",
                                "binary_trees_ns", "fannkuch_ns", "nbody_ns",
                                "spectral_ns", "lz4_ns", "lz4_mib_s"):
                        self.assertGreater(row[key], 0)
                    self.assertGreaterEqual(row["bss_bytes"], 0)
