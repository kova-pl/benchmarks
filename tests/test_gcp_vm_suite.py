"""Dry-run validation tests for scripts/run_gcp_vm_suite.sh."""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


class TestGcpVmSuiteScript(unittest.TestCase):
    def test_dry_run_profiles_validate_fairness_and_oracles(self) -> None:
        script = REPO_ROOT / "scripts" / "run_gcp_vm_suite.sh"
        self.assertTrue(script.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            for profile in ("homepage", "comprehensive", "full-5lang"):
                proc = subprocess.run(
                    [
                        "/bin/bash",
                        str(script),
                        "--dry-run",
                        "--work-root",
                        tmp,
                        "--profile",
                        profile,
                        "--rounds",
                        "11",
                    ],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=f"{profile} failed:\n{proc.stdout}\n{proc.stderr}")
                self.assertIn("fairness[idiomatic]: PASS", proc.stdout)
                self.assertIn("fairness[safe-tuned]: PASS", proc.stdout)
                self.assertIn("oracles: PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
