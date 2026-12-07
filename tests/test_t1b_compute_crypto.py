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
SUITE = REPO_ROOT / "workloads" / "t1b-compute-crypto"
RUNNER = SUITE / "run_bench.py"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def find_kova() -> str | None:
    explicit = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if explicit and Path(explicit).is_file():
        return explicit
    return shutil.which("kova") or shutil.which("keelc")


def find_zig() -> str | None:
    explicit = os.environ.get("KOVA_BENCH_ZIG")
    if explicit and Path(explicit).is_file():
        return explicit
    home = Path(os.environ.get("HOME", ""))
    if home:
        for candidate in sorted((home / ".local/share/mise/installs/zig").glob("*/zig"), reverse=True):
            if candidate.is_file():
                probe = subprocess.run([str(candidate), "version"], capture_output=True, text=True)
                if probe.returncode == 0 and probe.stdout.strip().startswith("0.15"):
                    return str(candidate)
    return shutil.which("zig")


def tool_available(name: str) -> bool:
    if name == "zig":
        return find_zig() is not None
    return shutil.which(name) is not None


class TestT1bComputeCrypto(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.oracle = load_module(SUITE / "oracle.py", "t1b_oracle_test")
        cls.known = cls.oracle.KNOWN_CHECKSUMS

    def test_oracle_small_vector(self) -> None:
        phases, total = self.known["small"]
        self.assertEqual(phases["numeric"], 0x164BB7948653C0EA)
        self.assertEqual(phases["sort"], 0xDA17B2E6366A4BFB)
        self.assertEqual(phases["hash"], 0x83F0ABAC20867DB6)
        self.assertEqual(phases["vm"], 0xBB80631AE8DE95CF)
        self.assertEqual(total, 0x9816398688997ADD)
        self.assertEqual(self.oracle.compute_total(self.oracle.SCALES["small"]), total)

    def test_oracle_sha256_matches_hashlib_boundaries(self) -> None:
        import hashlib

        for size in (0, 1, 55, 56, 63, 64, 65, 119, 120):
            data = self.oracle.deterministic_bytes(size)
            expected = hashlib.sha256(data).digest()
            expected_words = tuple(int.from_bytes(expected[i : i + 4], "big") for i in range(0, 32, 4))
            self.assertEqual(self.oracle.sha256_digest(data), expected_words)

    def test_oracle_volume_guard(self) -> None:
        size = 64 << 10
        self.assertEqual(len(self.oracle.deterministic_bytes(size)), size)
        self.assertIsNotNone(self.oracle.compute_hash(size))

    def test_cli_helpers(self) -> None:
        expected = self.known["small"][1]
        proc = subprocess.run(
            [sys.executable, str(SUITE / "oracle.py"), "--scale", "small"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(int(proc.stdout.strip()), self.oracle.signed64(expected))

        proc = subprocess.run(
            [sys.executable, str(SUITE / "oracle.py"), "--scale", "small", "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["checksum_hex"], f"0x{expected:016x}")
        self.assertTrue(payload["precomputed"])

    def test_language_checksum_equality(self) -> None:
        available = {
            "kova": find_kova() is not None,
            "rust": tool_available("rustc"),
            "go": tool_available("go"),
            "zig": tool_available("zig"),
            "node": tool_available("node"),
        }
        if not any(available.values()):
            self.skipTest("no host language toolchain available")

        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            kova = find_kova()
            if kova:
                env["KOVA_BIN"] = kova
            zig = find_zig()
            if zig:
                env["KOVA_BENCH_ZIG"] = zig
            env["KOVA_BENCH_EXEC_CACHE"] = str(Path(tmp) / "cache")
            selected = ",".join(name for name, present in available.items() if present)
            out = Path(tmp) / "results.json"
            proc = subprocess.run(
                [sys.executable, str(RUNNER), "--scale", "small", "--phase", "all", "--langs", selected, "--json-out", str(out)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["failures"], [])
            self.assertEqual(report["expected"], f"0x{self.known['small'][1]:016x}")
            observed = {row["language"] for row in report["results"]}
            self.assertEqual(observed, set(name for name, present in available.items() if present))
            for row in report["results"]:
                self.assertEqual(row["checksum"], report["expected"])
                if isinstance(row.get("phase_ns"), dict) and row["phase_ns"]:
                    self.assertGreater(sum(int(value) for value in row["phase_ns"].values()), 0)

    def test_wrapper_metrics_contract(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as tmp:
            metrics = Path(tmp) / "metrics.json"
            env = os.environ.copy()
            env["BENCH_T1B_SCALE"] = "small"
            env["KOVA_BENCH_METRICS_JSON"] = str(metrics)
            env["KOVA_BENCH_EXEC_CACHE"] = str(Path(tmp) / "cache")
            proc = subprocess.run(
                ["/bin/bash", str(SUITE / "run_node.sh")],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip().splitlines()[-1], f"0x{self.known['small'][1]:016x}")
            payload = json.loads(metrics.read_text(encoding="utf-8"))
            self.assertGreater(payload["wall_ns"], 0)
            self.assertGreater(payload["max_rss_kib"], 0)
            self.assertGreater(payload["hash_mib_s"], 0)
            self.assertEqual(payload["checksum"], str(self.oracle.signed64(self.known["small"][1])))

    def test_runner_oracle_only(self) -> None:
        expected = self.known["small"][1]
        proc = subprocess.run(
            [sys.executable, str(RUNNER), "--scale", "small", "--print-oracle"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), f"0x{expected:016x}")

    def test_oracle_cli_selftest(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SUITE / "oracle.py"), "--selftest"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_matrix_registration_shape_if_present(self) -> None:
        matrix_path = REPO_ROOT / "configs" / "matrix.json"
        if not matrix_path.is_file():
            self.skipTest("matrix not present")
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
        existing = [shard for shard in matrix.get("shards", []) if shard.get("id") == "t1b-compute-crypto"]
        if existing:
            entry = existing[0]
            self.assertEqual(entry["tier"], "T1")
            self.assertEqual(entry["phase"], "t0-t2")
            self.assertEqual(entry["languages"], ["kova", "rust", "go", "zig", "node"])


if __name__ == "__main__":
    unittest.main()
