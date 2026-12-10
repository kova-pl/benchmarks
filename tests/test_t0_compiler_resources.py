import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / "workloads" / "t0-compiler-resources" / "run_bench.py"
SPEC = importlib.util.spec_from_file_location("t0_compiler_resources", RUNNER)
assert SPEC is not None and SPEC.loader is not None
bench = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = bench
SPEC.loader.exec_module(bench)


class TestWorkspace(unittest.TestCase):
    def test_dag_and_checksum_oracle(self):
        golden = {
            10: (5181000110847, 5181000110847, 5189000111047, 5385000115203),
            50: (594217049418529, 594217049418529, 594225049419369, 600277049899237),
            200: (11640700346482151, 11640700346482151, 11640708346485391, 11675368355827067),
        }
        for count, checksums in golden.items():
            with self.subTest(packages=count):
                dag = bench.build_dag(count)
                shared = bench.shared_package(count)
                self.assertEqual(len(dag), count)
                self.assertEqual(dag[1:4], ((0,), (0,), (1, 2)))
                self.assertTrue(all(dep < i for i, deps in enumerate(dag) for dep in deps))
                self.assertNotIn(count - 1, {dep for deps in dag for dep in deps})
                self.assertGreaterEqual(sum(shared in deps for deps in dag), 2)
                depth = [0] * count
                for i in range(shared + 1, count):
                    depth[i] = 1 + max(depth[dep] for dep in dag[i])
                self.assertLessEqual(max(depth), 8)
                actual = tuple(bench.expected_checksum(count, s) for s in bench.SCENARIOS)
                self.assertEqual(actual, checksums)
                self.assertTrue(all(0 < value < 2**63 for value in actual))

    def test_generation_and_single_file_edits(self):
        markers = {"kova": "mod.kova", "rust": "Cargo.toml", "go": "go.mod", "zig": "build.zig"}

        def snapshot(root):
            return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

        with tempfile.TemporaryDirectory() as directory:
            for lang in bench.LANGUAGES:
                for count in bench.PACKAGE_TIERS:
                    with self.subTest(language=lang, packages=count):
                        root = Path(directory) / lang / str(count)
                        bench.generate_workspace(root, lang, count)
                        self.assertTrue((root / markers[lang]).is_file())
                        for i in range(count):
                            self.assertTrue(bench.package_path(root, lang, i).is_file())
                        baseline = snapshot(root)
                        for scenario, index, template, before, after in (
                            ("incr_private_body", count - 1, bench.PRIVATE_BODIES[lang], 3, 11),
                            ("incr_public_api", bench.shared_package(count),
                             bench.PUBLIC_CONSTANTS[lang], 17, 29),
                        ):
                            target = bench.package_path(root, lang, index)
                            bench.apply_edit(root, lang, count, scenario)
                            expected = baseline.copy()
                            expected[target] = expected[target].replace(
                                template.format(before).encode(), template.format(after).encode(), 1
                            )
                            self.assertNotEqual(expected[target], baseline[target])
                            self.assertEqual(snapshot(root), expected)
                            target.write_bytes(baseline[target])


class TestLiveBenchmark(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "requires Windows Job Objects")
    def test_windows_job_counts_child_peak_commit_and_writes(self):
        child = (
            "from pathlib import Path; data = bytearray(32 * 1024**2); "
            "Path('artifact').write_bytes(data)"
        )
        parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]], check=True)"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "cache"
            cache.mkdir()
            build = bench.Build([sys.executable, "-c", parent, child], root, root, cache,
                                root / "artifact", os.environ.copy())
            sample = bench.measure_build(build)

        self.assertEqual(sample["disk_write_method"], "windows_job_write_transfer")
        self.assertGreaterEqual(sample["disk_write_counter_mb"], 32)
        self.assertGreaterEqual(sample["peak_job_commit_mb"], 32)

    def test_installed_compilers_match_oracle(self):
        override = os.environ.get("KOVA_BIN")
        if not override:
            checkout = RUNNER.parents[3] / "keel-v044-main"
            for build in ("build/macos-arm64-release", "build-unified", "build"):
                candidate = checkout / build / "kova"
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    override = str(candidate)
                    break

        languages = []
        for lang in bench.LANGUAGES:
            try:
                names = ("cargo", "rustc") if lang == "rust" else (lang,)
                for name in names:
                    executable = bench.resolve_tool(name, lang, override if lang == "kova" else None)
                    bench.tool_version(name, executable)
            except (ValueError, OSError, subprocess.SubprocessError):
                if lang == "kova" and override:
                    raise
            else:
                languages.append(lang)
        require_kova = (
            os.environ.get("KOVA_REQUIRE_BIN") == "1"
            or os.environ.get("GITHUB_ACTIONS") == "true"
        )
        if require_kova and "kova" not in languages:
            self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
        if not languages:
            self.skipTest("no compiler toolchains available")

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "results.json"
            markdown = Path(directory) / "results.md"
            command = [
                sys.executable, str(RUNNER), "--langs", ",".join(languages),
                "--packages", "10", "--rounds", "1",
                "--out-json", str(output), "--out-md", str(markdown),
            ]
            if override:
                command.extend(["--kova", override])
            result = subprocess.run(command, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["rounds"], 1)
            self.assertIn("warm_noop", markdown.read_text(encoding="utf-8"))
            rows = {(row["language"], row["scenario"]): row for row in report["results"]}
            self.assertEqual(set(rows), {(lang, scenario) for lang in languages for scenario in bench.SCENARIOS})
            for (lang, scenario), row in rows.items():
                with self.subTest(language=lang, scenario=scenario):
                    self.assertEqual(row["packages"], 10)
                    self.assertEqual(row["checksum"], str(bench.expected_checksum(10, scenario)))
                    for metric in ("wall_ms", "peak_rss_mb", "binary_kb"):
                        self.assertGreater(row[metric], 0)
                    for metric in ("build_dir_mb", "cache_dir_mb"):
                        self.assertGreaterEqual(row[metric]["peak"], row[metric]["final"])
                        self.assertGreaterEqual(row[metric]["final"], 0)
                    self.assertGreaterEqual(row["disk_write_mb"], 0)
                    self.assertEqual(row["disk_write_methods"], [row["rounds"][0]["disk_write_method"]])
                    if os.name == "nt":
                        self.assertGreater(row["peak_job_commit_mb"], 0)
                    else:
                        self.assertIsNone(row["peak_job_commit_mb"])


if __name__ == "__main__":
    unittest.main()
