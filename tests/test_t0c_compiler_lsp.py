"""Smoke tests for the migrated T0-C compiler/LSP suite."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t0c-compiler-lsp"
RUNNER = SUITE / "run.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("t0c_runner_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_kova_build_generated_lsp_workspace(build_kova, kova_bin, tmp_path):
    workspace = tmp_path / "workspace"
    packages, main = load_runner().write_workspace(workspace, 7)
    binary = build_kova(workspace)
    result = subprocess.run([binary], capture_output=True, text=True, check=True, timeout=30)
    assert result.stdout.strip() == "bench b13 ok"
    node = shutil.which("node")
    assert node, "Node.js is required to verify the real Kova LSP session"
    result = subprocess.run(
        [node, SUITE / "lsp_bench.mjs", "--keelc", kova_bin,
         "--workspace", workspace, "--file", main, "--definition-file", packages[-1],
         "--prefix", "p06", "--iterations", "1"],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


class TestT0cCompilerLsp(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = load_runner()

    def test_core_root_contract(self) -> None:
        runner = self.runner
        self.assertEqual(runner.SOURCE_SUITE, "b13_compiler_lsp")
        self.assertEqual(runner.DESTINATION_WORKLOAD, "t0c-compiler-lsp")
        self.assertEqual(runner.SOURCE_COMMIT, "281da163028bd9f989a53b0c2fe876668db90821")
        self.assertEqual(
            runner.FULL_STAGE1_ENTRY,
            runner.CORE_ROOT / "compiler" / "kova_s1.keel",
        )
        self.assertEqual(
            runner.SMOKE_STAGE1_ENTRY,
            runner.CORE_ROOT / "compiler" / "tests" / "struct_handle_mutation.keel",
        )

    def test_workspace_generation_is_deterministic(self) -> None:
        runner = self.runner
        with tempfile.TemporaryDirectory() as temporary:
            left = Path(temporary) / "left"
            right = Path(temporary) / "right"
            files_a, main_a = runner.write_workspace(left, 7)
            files_b, main_b = runner.write_workspace(right, 7)
            self.assertEqual(len(files_a), 7)
            self.assertEqual(main_a.read_text(), main_b.read_text())
            for left_file, right_file in zip(files_a, files_b):
                self.assertEqual(left_file.name, right_file.name)
                self.assertEqual(left_file.read_text(), right_file.read_text())
            self.assertIn("p06_make", main_a.read_text())

    def test_node_lsp_client_parses(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is required")
        completed = subprocess.run(
            [node, "--check", str(SUITE / "lsp_bench.mjs")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
