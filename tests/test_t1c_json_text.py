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
WORKLOAD = REPO_ROOT / "workloads" / "t1c-json-text"
DEFAULT_RECORDS = 10000
DEFAULT_ROUNDS = 5
DEFAULT_CHECKSUM = "14908833035170882605"
DEFAULT_INPUT_BYTES = 2737861
DEFAULT_OUTPUT_BYTES = 8205915
DEFAULT_MATCHED = 37790


def load_oracle():
    spec = importlib.util.spec_from_file_location("t1c_oracle", WORKLOAD / "oracle.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["t1c_oracle"] = module
    spec.loader.exec_module(module)
    return module


def load_runner():
    spec = importlib.util.spec_from_file_location("t1c_runner", WORKLOAD / "run_bench.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["t1c_runner"] = module
    spec.loader.exec_module(module)
    return module


def find_kova() -> str | None:
    env = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if env and Path(env).is_file() and tool_probe(env, "help"):
        return env
    for candidate in (
        REPO_ROOT.parent / "keel-v044-main" / "build" / "kova",
        REPO_ROOT.parent / "keel-v044-main" / "build-unified" / "kova",
        REPO_ROOT.parent / "keel" / "build" / "kova",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK) and tool_probe(str(candidate), "help"):
            return str(candidate)
    for name in ("kova", "keelc"):
        found = shutil.which(name)
        if found:
            return found
    return None


def tool_probe(candidate: str, *probe: str) -> bool:
    try:
        proc = subprocess.run(
            [candidate, *probe],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def tool_available(name: str, *probe: str) -> bool:
    candidate = shutil.which(name)
    if candidate and tool_probe(candidate, *(probe or ("--version",))):
        return True
    mise_root = Path(os.environ.get("MISE_DATA_DIR", Path.home() / ".local" / "share" / "mise"))
    installs = mise_root / "installs" / name
    if installs.is_dir():
        for version in sorted(installs.iterdir(), reverse=True):
            candidate = version / name
            if candidate.is_file() and tool_probe(str(candidate), *(probe or ("--version",))):
                return True
    return False


def run_json(*args: str, timeout: float = 300.0) -> dict:
    proc = subprocess.run(
        [sys.executable, str(WORKLOAD / "run_bench.py"), *args, "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(f"runner failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return json.loads(proc.stdout)


def run_kova_self_test(kova: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    runner = load_runner()
    source_path, _profile, _mode = runner.resolve_kova_source_and_mode(kova)
    cache = Path(tempfile.gettempdir()) / "t1c-kova-self-test"
    cache.mkdir(parents=True, exist_ok=True)
    source = cache / "main.kova"
    shutil.copyfile(source_path, source)
    binary = cache / ("t1c_kova_self_test.exe" if os.name == "nt" else "t1c_kova_self_test")
    subprocess.run([kova, "build", str(source), "-O3", "-o", str(binary)], check=True, timeout=timeout)
    return subprocess.run([str(binary), "--parser-self-test", "1"], capture_output=True, text=True, timeout=timeout)


class TestT1cJsonTextOracle(unittest.TestCase):
    def test_default_checksum_and_byte_counts(self) -> None:
        oracle = load_oracle()
        result = oracle.evaluate_payload(
            oracle.build_payload(DEFAULT_RECORDS), DEFAULT_RECORDS, DEFAULT_ROUNDS
        )
        self.assertEqual(str(result.checksum), DEFAULT_CHECKSUM)
        self.assertEqual(result.matched, DEFAULT_MATCHED)
        self.assertEqual(result.input_bytes, DEFAULT_INPUT_BYTES)
        self.assertEqual(result.output_bytes, DEFAULT_OUTPUT_BYTES)

    def test_payload_is_deterministic_and_contains_escapes(self) -> None:
        oracle = load_oracle()
        first = oracle.build_payload(8)
        second = oracle.build_payload(8)
        self.assertEqual(first, second)
        self.assertIn('said \\"quoted\\"', first)
        payload = json.loads(first.splitlines()[1])
        self.assertTrue(payload["active"])
        self.assertIsInstance(payload["checks"], list)
        self.assertEqual(len(payload["tags"]), 3)
        self.assertIn("\n\tstatus=ok", payload["message"])

    def test_filter_and_projection_shape(self) -> None:
        oracle = load_oracle()
        record = json.loads(oracle.build_payload(2).splitlines()[1])
        self.assertTrue(oracle.include_record(record))
        projected = oracle.project_record(record)
        self.assertEqual(list(projected), [
            "id", "tenant", "region", "amount", "score", "tags", "checks_ok", "message",
        ])
        self.assertEqual(projected["checks_ok"], 2)
        self.assertEqual(projected["score"], projected["amount"] // 100 + 9 + 14)

    def test_oracle_cli_default_checksum(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(WORKLOAD / "oracle.py")],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.stdout.strip(), DEFAULT_CHECKSUM)


class TestT1cJsonTextToolchains(unittest.TestCase):
    def test_resource_measurement_drains_both_output_pipes(self):
        spec = importlib.util.spec_from_file_location("t1c_runner", WORKLOAD / "run_bench.py")
        assert spec is not None and spec.loader is not None
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        program = "import sys; sys.stderr.write('e' * 65536); print('x' * 65536); print(42)"
        sample = runner.measure([sys.executable, "-c", program], timeout=10)
        self.assertEqual(sample["checksum"], "42")
        self.assertGreater(sample["wall_ns"], 0)
        self.assertGreater(sample["max_rss_kib"], 0)

    def assert_run(self, lang: str) -> None:
        result = run_json(
            "--records", str(DEFAULT_RECORDS),
            "--rounds", str(DEFAULT_ROUNDS),
            "--langs", lang,
        )
        self.assertEqual(result["failures"], [])
        self.assertEqual(result["expected_checksum"], DEFAULT_CHECKSUM)
        row = result["results"][0]
        self.assertEqual(row["checksum"], DEFAULT_CHECKSUM)
        self.assertEqual(row["matched"], DEFAULT_MATCHED)
        self.assertEqual(row["input_bytes"], DEFAULT_INPUT_BYTES)
        self.assertEqual(row["output_bytes"], DEFAULT_OUTPUT_BYTES)
        self.assertGreater(row["wall_ns"], 0)
        self.assertGreater(row["max_rss_kib"], 0)
        self.assertGreater(row["records_per_sec"], 0)

    def test_node(self) -> None:
        if not tool_available("node"):
            self.skipTest("node not installed")
        self.assert_run("node")

    def test_rust(self) -> None:
        if not tool_available("rustc"):
            self.skipTest("rustc not installed")
        self.assert_run("rust")

    def test_go(self) -> None:
        if not tool_available("go", "version"):
            self.skipTest("go not installed")
        self.assert_run("go")

    def test_zig(self) -> None:
        if not tool_available("zig", "version"):
            self.skipTest("zig not installed")
        self.assert_run("zig")

    def test_kova_live(self) -> None:
        kova = find_kova()
        if not kova:
            self.skipTest("Kova compiler not found; set KOVA_BIN")
        result = run_json(
            "--records", str(DEFAULT_RECORDS),
            "--rounds", str(DEFAULT_ROUNDS),
            "--langs", "kova",
            "--kova-bin", kova,
        )
        self.assertEqual(result["failures"], [])
        row = result["results"][0]
        self.assertEqual(row["checksum"], DEFAULT_CHECKSUM)
        self.assertGreater(row["wall_ns"], 0)
        self.assertGreater(row["max_rss_kib"], 0)

    def test_kova_parser_rejects_malformed_frame(self) -> None:
        kova = find_kova()
        if not kova:
            self.skipTest("Kova compiler not found; set KOVA_BIN")
        proc = run_kova_self_test(kova)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_small_sweep_all_available(self) -> None:
        langs = [
            lang
            for lang, probe in (
                ("rust", ("--version",)),
                ("go", ("version",)),
                ("zig", ("version",)),
                ("node", ("--version",)),
            )
            if tool_available(lang, *probe)
        ]
        kova = find_kova()
        if kova and "kova" not in langs:
            langs.append("kova")
        if not langs:
            self.skipTest("no toolchains installed")
        extra = ["--kova-bin", kova] if kova and "kova" in langs else []
        result = run_json("--records", "100", "--rounds", "1", "--langs", ",".join(langs), *extra)
        self.assertEqual(sorted(row["lang"] for row in result["results"]), sorted(langs))
        self.assertTrue(all(row["checksum"] == result["expected_checksum"] for row in result["results"]))

    def test_runner_reports_consistent_triangle(self) -> None:
        if not tool_available("rustc", "--version"):
            self.skipTest("rustc not installed")
        result = run_json("--records", "100", "--rounds", "2", "--langs", "rust")
        row = result["results"][0]
        self.assertEqual(row["triangle"], {
            "matched": result["oracle"]["matched"],
            "input_bytes": result["oracle"]["input_bytes"],
            "output_bytes": result["oracle"]["output_bytes"],
        })
        self.assertEqual(row["records"], 100)
        self.assertEqual(row["rounds"], 2)

    def test_abba_contract(self) -> None:
        if not tool_available("rustc", "--version"):
            self.skipTest("rustc not installed")
        with tempfile.TemporaryDirectory() as tmp:
            metrics = Path(tmp) / "metrics.json"
            env = os.environ.copy()
            env["KOVA_BENCH_METRICS_JSON"] = str(metrics)
            env["BENCH_T1C_RECORDS"] = "100"
            env["BENCH_T1C_ROUNDS"] = "1"
            if os.name == "nt":
                command = [sys.executable, str(WORKLOAD / "run_bench.py"), "--langs", "rust"]
            else:
                command = ["/bin/bash", str(WORKLOAD / "run_rust.sh")]
            proc = subprocess.run(
                command,
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertEqual(proc.stdout.strip().splitlines()[-1], "8784958006234690879")
            data = json.loads(metrics.read_text(encoding="utf-8"))
            self.assertEqual(data["checksum"], "8784958006234690879")
            self.assertEqual(data["records"], 100)
            self.assertEqual(data["rounds"], 1)
            self.assertEqual(data["matched"], 79)
            self.assertGreater(data["max_rss_kib"], 0)


if __name__ == "__main__":
    unittest.main()
