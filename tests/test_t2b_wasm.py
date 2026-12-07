"""Integration tests for the T2-B Wasm32 runtime benchmark."""

from __future__ import annotations

import gzip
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

REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t2b-wasm-runtime"
ORACLE = SUITE / "oracle.py"
RUNNER = SUITE / "run_bench.py"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def node_binary() -> str | None:
    candidate = shutil.which("node")
    if candidate is None:
        return None
    if Path(candidate).name == "node":
        try:
            resolved = subprocess.run(
                ["mise", "which", "node"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if resolved and Path(resolved).is_file():
                return resolved
        except (OSError, subprocess.CalledProcessError):
            pass
    return candidate


def kova_binary() -> str | None:
    explicit = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if explicit and Path(explicit).is_file():
        return explicit
    for name in ("kova", "keelc"):
        candidate = shutil.which(name)
        if candidate:
            return candidate
    search_root = Path.home() / "code"
    if search_root.is_dir():
        for pattern in ("keel*/build/kova", "keel*/build/keelc", "kova*/build/kova"):
            for candidate in sorted(search_root.glob(pattern), reverse=True):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
    return None


class TestOracle(unittest.TestCase):
    def test_canonical_checksum_and_sha256(self) -> None:
        oracle = load_module(ORACLE, "t2b_oracle_test")
        buffer = bytearray(oracle.BUFFER_BYTES)
        oracle.fill_buffer(buffer)
        self.assertEqual(oracle.compute_checksum(buffer), oracle.DEFAULT_CHECKSUM)
        self.assertEqual(
            oracle.buffer_sha256(buffer),
            "1bd66bacc42ad645783d20e620bf6008e986551fe912dd9979b18241e0cb8785",
        )

    def test_parser_emits_signed_checksum(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ORACLE)],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.stdout.strip(), "4534571369389734676")

    def test_oracle_detects_a_single_byte_change(self) -> None:
        oracle = load_module(ORACLE, "t2b_oracle_mutation_test")
        buffer = bytearray(oracle.BUFFER_BYTES)
        oracle.fill_buffer(buffer)
        original = oracle.compute_checksum(buffer)
        buffer[12345] ^= 0xFF
        self.assertNotEqual(oracle.compute_checksum(buffer), original)


class TestLiveKovaWasm(unittest.TestCase):
    def test_live_kova_build_and_node_execution(self) -> None:
        compiler = kova_binary()
        node = node_binary()
        if compiler is None:
            self.skipTest("Kova compiler not available")
        if node is None:
            self.skipTest("Node.js not available")

        with tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "report.json"
            markdown_out = Path(tmp) / "report.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--compiler",
                    compiler,
                    "--node",
                    node,
                    "--backends",
                    "kova",
                    "--build-rounds",
                    "1",
                    "--instantiate-rounds",
                    "1",
                    "--rounds",
                    "1",
                    "--warmup",
                    "0",
                    "--json-out",
                    str(json_out),
                    "--markdown-out",
                    str(markdown_out),
                    "--no-json",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0)
            report = json.loads(json_out.read_text(encoding="utf-8"))
            backend = report["backends"][0]
            self.assertEqual(backend["name"], "kova")
            self.assertEqual(backend["status"], "ok")
            self.assertEqual(backend["checksum"], "4534571369389734676")
            self.assertGreater(backend["build"]["cold_ms"]["median"], 0)
            self.assertGreater(backend["build"]["warm_ms"]["median"], 0)
            self.assertGreater(backend["footprint"]["raw_bytes"], 0)
            self.assertGreater(backend["footprint"]["gzip9_bytes"], 0)
            self.assertLessEqual(
                backend["footprint"]["gzip9_bytes"],
                backend["footprint"]["raw_bytes"],
            )
            self.assertGreaterEqual(
                backend["cold_instantiate"]["instantiate_ms"]["median"],
                0,
            )
            self.assertGreater(backend["execution"]["execution_ms"]["median"], 0)
            raw = (Path(tmp) / "artifact.wasm")
            self.assertFalse(raw.exists())
            self.assertIn("Wasm gzip-9", markdown_out.read_text(encoding="utf-8"))

    def test_runner_gzip_matches_stdlib(self) -> None:
        module = load_module(RUNNER, "t2b_runner_test")
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "artifact.wasm"
            payload = bytes(range(256)) * 8
            artifact.write_bytes(payload)
            measured = module.footprint(artifact)
            self.assertEqual(measured["raw_bytes"], len(payload))
            self.assertEqual(
                measured["gzip9_bytes"],
                len(gzip.compress(payload, compresslevel=9, mtime=0)),
            )

    def test_shell_entrypoints_have_valid_syntax(self) -> None:
        bash = shutil.which("bash")
        if os.name == "nt" or not bash:
            self.skipTest("POSIX shell wrappers require Bash")
        for script in (SUITE / "run_kova.sh", SUITE / "run_node.sh"):
            proc = subprocess.run(
                [bash, "-n", str(script)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)


class TestToolDiscovery(unittest.TestCase):
    def test_windows_rustup_proxy_finds_the_toolchain_compiler(self) -> None:
        module = load_module(RUNNER, "t2b_runner_rustc_test")
        with tempfile.TemporaryDirectory() as tmp:
            proxy = Path(tmp) / "shims" / "rustc.EXE"
            compiler = Path(tmp) / "rustc.exe"
            compiler.touch()
            with (patch.dict(os.environ, {"RUSTC_BIN": ""}),
                  patch.object(module.shutil, "which", return_value=str(proxy)),
                  patch.object(module, "run_capture", return_value=str(compiler)) as probe):
                self.assertEqual(module.default_rustc(), compiler.resolve())
                probe.assert_called_once_with(["rustup", "which", "rustc"], timeout=30)


if __name__ == "__main__":
    unittest.main()
