"""Smoke and live compiler/LSP verification tests for the migrated T0-C compiler/LSP suite."""

from __future__ import annotations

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
SUITE = REPO_ROOT / "workloads" / "t0c-compiler-lsp"
RUNNER = SUITE / "run.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("t0c_runner_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def resolve_kova() -> Path | None:
    explicit = os.environ.get("KOVA_BIN")
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    found = shutil.which("kova")
    if found:
        candidates.append(Path(found))
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand.resolve()
    return None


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
            runner.CORE_ROOT / "compiler" / "kova_s1.kova",
        )
        self.assertEqual(
            runner.SMOKE_STAGE1_ENTRY,
            runner.CORE_ROOT / "compiler" / "tests" / "struct_handle_mutation.kova",
        )

    def test_workspace_generation_is_deterministic(self) -> None:
        runner = self.runner
        with tempfile.TemporaryDirectory() as temporary:
            left = Path(temporary) / "left"
            right = Path(temporary) / "right"
            files_a, main_a = runner.write_workspace(left, 7)
            files_b, main_b = runner.write_workspace(right, 7)
            self.assertEqual(len(files_a), 7)
            self.assertTrue((left / "mod.kova").is_file())
            self.assertEqual(main_a.name, "main.kova")
            self.assertEqual(files_a[-1].name, "pkg06.kova")
            self.assertEqual((left / "mod.kova").read_text(), (right / "mod.kova").read_text())
            self.assertEqual(main_a.read_text(), main_b.read_text())
            for left_file, right_file in zip(files_a, files_b):
                self.assertEqual(left_file.name, right_file.name)
                self.assertEqual(left_file.read_text(), right_file.read_text())
            self.assertIn("p06_make", main_a.read_text())

    def test_node_lsp_client_parses(self) -> None:
        node = shutil.which("node")
        if not node:
            if os.environ.get("KOVA_REQUIRE_BIN") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("Node.js is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Node.js is required")
        completed = subprocess.run(
            [node, "--check", str(SUITE / "lsp_bench.mjs")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_live_kova_build_check_and_lsp_session(self) -> None:
        kova = resolve_kova()
        node = shutil.which("node")
        require_live = (
            os.environ.get("KOVA_REQUIRE_BIN") == "1"
            or os.environ.get("GITHUB_ACTIONS") == "true"
        )
        if kova is None:
            if require_live:
                self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Kova compiler is required")
        if not node:
            if require_live:
                self.fail("Node.js is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Node.js is required")

        runner = self.runner
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            ws = troot / "workspace"
            files, main_file = runner.write_workspace(ws, 6)
            env = runner.benchmark_environment(troot, troot / "cache")

            # 1. Real `kova build` and execution check (`bench b13 ok`).
            out_bin = troot / "b13_app"
            build_proc = subprocess.run(
                [str(kova), "build", str(ws), "-o", str(out_bin)],
                cwd=troot,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(
                build_proc.returncode,
                0,
                msg=f"kova build failed:\n{build_proc.stdout}\n{build_proc.stderr}",
            )
            exec_proc = subprocess.run(
                [str(out_bin)],
                cwd=troot,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(exec_proc.returncode, 0, msg=exec_proc.stderr)
            self.assertEqual(exec_proc.stdout.strip(), "bench b13 ok")

            # 2. Real `kova check --json` validation.
            chk_proc = subprocess.run(
                [str(kova), "check", str(ws), "--json"],
                cwd=troot,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(chk_proc.returncode, 0, msg=chk_proc.stderr)
            chk_payload = json.loads(chk_proc.stdout)
            runner.validate_check_json(chk_payload)

            # 3. Real persistent stdio LSP session via `node lsp_bench.mjs`.
            lsp_proc = subprocess.run(
                [
                    node,
                    str(SUITE / "lsp_bench.mjs"),
                    "--keelc",
                    str(kova),
                    "--workspace",
                    str(ws),
                    "--file",
                    str(main_file),
                    "--definition-file",
                    str(files[-1]),
                    "--prefix",
                    runner.symbol_prefix(5),
                    "--sessions",
                    "1",
                    "--warmup-sessions",
                    "0",
                    "--iterations",
                    "3",
                    "--timeout-ms",
                    "120000",
                ],
                cwd=troot,
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(
                lsp_proc.returncode,
                0,
                msg=f"lsp_bench.mjs failed:\n{lsp_proc.stdout}\n{lsp_proc.stderr}",
            )
            lsp_result = json.loads(lsp_proc.stdout)
            self.assertEqual(lsp_result["sessions"], 1)
            self.assertGreater(lsp_result["workspace_symbol_count"], 0)
            self.assertTrue(all(lsp_result["assertions"].values()), msg=str(lsp_result["assertions"]))


if __name__ == "__main__":
    unittest.main()
