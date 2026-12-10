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


def test_installed_compilers_match_oracle(kova_bin, tmp_path):
    workspace = tmp_path / "resources"
    bench.generate_workspace(workspace, "kova", 10)
    result = subprocess.run([kova_bin, "check", workspace], capture_output=True,
                            text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr

    languages = ["kova"]
    for lang in ("rust", "go", "zig"):
        try:
            names = ("cargo", "rustc") if lang == "rust" else (lang,)
            for name in names:
                bench.tool_version(name, bench.resolve_tool(name, lang))
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        languages.append(lang)

    output = tmp_path / "results.json"
    markdown = tmp_path / "results.md"
    command = [
        sys.executable, str(RUNNER), "--langs", ",".join(languages),
        "--packages", "10", "--rounds", "1",
        "--out-json", str(output), "--out-md", str(markdown), "--kova", str(kova_bin),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["rounds"] == 1
    assert "warm_noop" in markdown.read_text(encoding="utf-8")
    rows = {(row["language"], row["scenario"]): row for row in report["results"]}
    assert set(rows) == {(lang, scenario) for lang in languages for scenario in bench.SCENARIOS}
    for (lang, scenario), row in rows.items():
        assert row["packages"] == 10
        assert row["checksum"] == str(bench.expected_checksum(10, scenario)), (lang, scenario)
        for metric in ("wall_ms", "peak_rss_mb", "binary_kb"):
            assert row[metric] > 0, (lang, scenario, metric)
        for metric in ("build_dir_mb", "cache_dir_mb"):
            assert row[metric]["peak"] >= row[metric]["final"] >= 0, (lang, scenario, metric)
        assert row["disk_write_mb"] >= 0
        assert row["disk_write_methods"] == [row["rounds"][0]["disk_write_method"]]
        if os.name == "nt":
            assert row["peak_job_commit_mb"] > 0
        else:
            assert row["peak_job_commit_mb"] is None


if __name__ == "__main__":
    unittest.main()
