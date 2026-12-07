import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


WORKLOAD = Path(__file__).resolve().parents[1] / "workloads" / "t2a-concurrency"
RUNNER = WORKLOAD / "run_bench.py"


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, WORKLOAD / filename)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: module}):
        spec.loader.exec_module(module)
    return module


oracle = load_module("t2a_test_oracle", "oracle.py")
with patch.dict(sys.modules, {"oracle": oracle}):
    runner = load_module("t2a_test_runner", "run_bench.py")


class TestT2AConcurrency(unittest.TestCase):
    def test_oracle_known_values(self):
        cases = [
            ("fan-out", 0, 0, 0),
            ("pipeline", 0, 0, 0),
            ("fan-out", 1, 2391539541053276776, 2391539541053276776),
            ("pipeline", 1, 16294208416658607535, 16294208416658607535),
            ("fan-out", oracle.TASKS, 15569409195340668016, 8362980444742446726),
            ("pipeline", oracle.MESSAGES, 4585503891714830623, 7859731810393343525),
        ]
        for phase, count, total, xor in cases:
            with self.subTest(phase=phase, count=count):
                self.assertEqual(oracle.expected_checksum(phase, count), oracle.Checksum(count, total, xor))

    def test_oracle_rejects_invalid_count(self):
        for count in (-1, oracle.MAX_COUNT + 1):
            with self.subTest(count=count), self.assertRaises(ValueError):
                oracle.expected_checksum("fan-out", count)

    def test_rejects_corrupt_delivery_with_correct_count(self):
        command = [sys.executable, "-c", 'import sys; print("1 0 0 1000", flush=True); sys.stdin.read(1)']
        expected = oracle.expected_checksum("pipeline", 1)
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            runner.run_phase("test", command, "pipeline", [1, 1, 1, 1], expected)

    def check_language(self, language):
        if not runner.resolve_tool(language):
            self.skipTest(f"{language} toolchain unavailable (set KOVA_BIN for a local Kova build)")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics.json"
            env = {
                **os.environ,
                "BENCH_T2A_TASKS": "257",
                "BENCH_T2A_MESSAGES": "1037",
                "BENCH_T2A_PRODUCERS": "3",
                "BENCH_T2A_CONSUMERS": "5",
                "BENCH_T2A_CAPACITY": "1",
                "KOVA_BENCH_METRICS_JSON": str(path),
            }
            process = subprocess.run(
                [sys.executable, str(RUNNER), "--lang", language, "--json"],
                env=env, capture_output=True, text=True, timeout=360,
            )
            self.assertEqual(process.returncode, 0, msg=process.stderr)
            report = json.loads(process.stdout)
            (run,) = report["runs"]
            self.assertEqual(run["language"], language)
            self.assertEqual(run, json.loads(path.read_text(encoding="utf-8")))

        checksums = []
        for phase, count in (("fan-out", 257), ("pipeline", 1037)):
            sample = run["phases"][phase]
            expected = oracle.expected_checksum(phase, count)
            checksums.append(expected.token())
            self.assertEqual(oracle.Checksum(sample["count"], int(sample["sum"]), int(sample["xor"])), expected)
            self.assertGreater(sample["wall_ns"], 0)
            self.assertGreater(sample["proc_wall_ns"], 0)
            self.assertGreater(sample["max_rss_kib"], 0)
            self.assertEqual(sample["ops_per_sec"], count * 1_000_000_000 / sample["wall_ns"])

        self.assertEqual(run["phases"]["pipeline"]["dropped"], 0)
        self.assertEqual(run["wall_ns"], sum(sample["wall_ns"] for sample in run["phases"].values()))
        self.assertEqual(run["max_rss_kib"], max(sample["max_rss_kib"] for sample in run["phases"].values()))
        self.assertEqual(report["checksum"], "|".join(checksums))

    def test_kova_live(self):
        self.check_language("kova")

    def test_go_live(self):
        self.check_language("go")

    def test_rust_live(self):
        self.check_language("rust")

    def test_node_live(self):
        self.check_language("node")

    def test_shell_wrapper_preserves_final_checksum_line(self):
        bash = shutil.which("bash")
        if os.name == "nt" or not bash or not runner.resolve_tool("node"):
            self.skipTest("POSIX shell wrapper requires Bash and Node.js")
        env = {**os.environ, "PYTHON": sys.executable}
        env.pop("KOVA_BENCH_METRICS_JSON", None)
        process = subprocess.run(
            [bash, str(WORKLOAD / "run_node.sh"), "--tasks", "0", "--messages", "2",
             "--producers", "5", "--consumers", "7", "--capacity", "1"],
            env=env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(process.returncode, 0, msg=process.stderr)
        wave = oracle.expected_checksum("fan-out", 0)
        pipeline = oracle.expected_checksum("pipeline", 2)
        self.assertEqual(process.stdout.splitlines()[-1], f"{wave.token()}|{pipeline.token()}")


if __name__ == "__main__":
    unittest.main()
