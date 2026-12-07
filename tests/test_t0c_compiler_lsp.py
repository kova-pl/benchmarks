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
            runner.CORE_ROOT / "stage1" / "keelc_s1.keel",
        )
        self.assertEqual(
            runner.SMOKE_STAGE1_ENTRY,
            runner.CORE_ROOT / "stage1" / "tests" / "struct_handle_mutation.keel",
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
