import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "workloads" / "t1g-json-corpora-vm"
SMALL = {
    "canada": 16856569641491526460,
    "twitter": 2355363383406320590,
    "citm_catalog": 5156590139996557142,
    "ast-eval": 6086282465152760618,
}
DEFAULT = {
    "canada": 1586407760157356128,
    "twitter": 16645574902045383785,
    "citm_catalog": 12035707928354718338,
    "ast-eval": 11287079583327910195,
}


class CorpusVMTests(unittest.TestCase):
    def invoke(self, *args):
        with tempfile.TemporaryFile() as log:
            proc = subprocess.run([sys.executable, *args], cwd=ROOT, timeout=300,
                                  stdout=log, stderr=subprocess.STDOUT)
            log.seek(0)
            output = log.read().decode()
        if proc.returncode:
            self.fail("\n".join(output.splitlines()[-80:]))
        return output

    def test_determinism_and_reference(self):
        for scale, count, size, reference in (("small", 500, 65536, SMALL),
                                              ("default", 10000, 4194304, DEFAULT)):
            with self.subTest(scale=scale), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for dest in ("a", "b"):
                    self.invoke("gen_corpora.py", "--scale", scale, "--out", root / dest)
                for path in (root / "a").iterdir():
                    self.assertEqual(path.read_bytes(), (root / "b" / path.name).read_bytes())
                actual = sum(p.stat().st_size for p in (root / "a").glob("*.json"))
                self.assertAlmostEqual(actual, size, delta=size * 0.2)
                lines = (root / "a" / "expressions.txt").read_bytes().splitlines()
                self.assertEqual(len(lines), count)
                self.assertEqual(len(set(lines)), count)
                self.assertEqual(json.loads(self.invoke("oracle.py", root / "a")), reference)

    def test_supplied_files_and_projections(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            dest = source / "fixtures"
            ring = [[-1.1234567, 2], [3, 4], [0, 0], [-1.1234567, 2]]
            geom = dict(type="MultiPolygon", coordinates=[[ring], [ring]])
            post = dict(text='雪🚀\n"\\', user=dict(verified=True))
            show = dict(prices=[dict(amount=25), dict(amount=50)])
            files = {
                "canada": ("canada_like", dict(features=[dict(geometry=geom)])),
                "twitter": ("twitter_like", dict(statuses=[dict(post, retweeted_status=post)])),
                "citm_catalog": ("citm_like", dict(events={"1": {}}, performances=[show])),
            }
            for name, (_, data) in files.items():
                (source / (name + ".json")).write_bytes(json.dumps(data, indent=1).encode())
            self.invoke("gen_corpora.py", "--corpus-dir", source, "--scale", "small",
                        "--out", dest)
            for name, (target, _) in files.items():
                self.assertEqual((source / (name + ".json")).read_bytes(),
                                 (dest / (target + ".json")).read_bytes())
            (dest / "expressions.txt").write_bytes(b"L3?<x4-x8+xx\nL5?<x4-x8+xx\n")

            def digest(*values):
                state = 0xcbf29ce484222325
                for n in values:
                    for b in n.to_bytes(8, "little", signed=True):
                        state = ((state ^ b) * 0x100000001b3) & 0xffffffffffffffff
                return state

            self.assertEqual(json.loads(self.invoke("oracle.py", dest)), {
                "canada": digest(2, 8, -1123457, 0, 3000000, 4000000),
                "twitter": digest(1, 1, 10, 3),
                "citm_catalog": digest(1, 1, 2, 75),
                "ast-eval": digest(-5, 10),
            })

    def check_compiler(self, lang, tool, version="--version"):
        env_key = lang.upper() + "_BIN"
        try:
            probe = subprocess.run([os.environ.get(env_key) or tool, version], timeout=270,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            if os.environ.get(env_key):
                raise
            self.skipTest(f"{tool} unavailable")
        if probe.returncode and not os.environ.get(env_key):
            self.skipTest(f"{tool} not configured")
        result = self.invoke("run_bench.py", "--scale", "small", "--langs", lang,
                             "--rounds", "1")
        rows = [json.loads(line) for line in result.splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["phase"]: r["checksum"] for r in rows}, SMALL)
        for row in rows:
            self.assertEqual(row["lang"], lang)
            self.assertGreater(row["median_ns"], 0)
            if row["phase"] == "ast-eval":
                self.assertEqual(row["expressions"], 500)
                self.assertGreater(row["expr/s"], 0)
            else:
                self.assertGreater(row["MiB/s"], 0)

    def test_kova(self):
        self.check_compiler("kova", "kova")

    def test_c(self):
        self.check_compiler("c", "clang")

    def test_rust(self):
        self.check_compiler("rust", "rustc")

    def test_go(self):
        self.check_compiler("go", "go", "version")

    def test_zig(self):
        self.check_compiler("zig", "zig", "version")
