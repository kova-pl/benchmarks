"""Smoke tests for the migrated T1-B dispatch/generator shard."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t1b-dispatch-err"
EXPECTED = {"0": 2142414646, "1": 882769167}
PHASES = ("dynamic", "direct", "generator", "plain")


def tool(name: str) -> str | None:
    return shutil.which(name)


class TestT1bDispatchErr(unittest.TestCase):
    def test_keel_source_and_contract_are_preserved(self) -> None:
        source = (SUITE / "main.keel").read_text(encoding="utf-8")
        self.assertIn("Key[i64]", source)
        self.assertIn("orelse", source)
        self.assertIn("++", source)
        readme = (SUITE / "README.md").read_text(encoding="utf-8")
        for seed, checksum in EXPECTED.items():
            self.assertIn(str(checksum), readme)
            self.assertIn(f'"{seed}"', readme)

    def test_c_go_rust_seed_parity(self) -> None:
        cc = tool("clang") or tool("cc")
        go = tool("go")
        rustc = tool("rustc")
        if not cc or not go or not rustc:
            self.skipTest("C, Go, and Rust toolchains are required")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binaries = {
                "c": root / "dispatch-c",
                "go": root / "dispatch-go",
                "rust": root / "dispatch-rust",
            }
            subprocess.run(
                [cc, "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
                 str(SUITE / "main.c"), "-o", str(binaries["c"])],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [go, "build", "-trimpath", "-o", str(binaries["go"]),
                 str(SUITE / "main.go")],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [rustc, "--edition=2024", "-C", "opt-level=3",
                 "-C", "debug-assertions=no", str(SUITE / "main.rs"),
                 "-o", str(binaries["rust"])],
                check=True, capture_output=True, text=True,
            )
            for seed, expected in EXPECTED.items():
                for language, binary in binaries.items():
                    with self.subTest(seed=seed, language=language):
                        proc = subprocess.run(
                            [str(binary)],
                            input=seed.encode(),
                            check=True,
                            capture_output=True,
                            timeout=60,
                        )
                        rows = [
                            line.split()
                            for line in proc.stdout.decode().splitlines()
                            if line.strip()
                        ]
                        self.assertEqual([row[0] for row in rows], list(PHASES))
                        self.assertTrue(all(row[0] == phase for row, phase in zip(rows, PHASES)))
                        self.assertEqual(
                            {int(row[2]) for row in rows},
                            {expected},
                        )


if __name__ == "__main__":
    unittest.main()
