import importlib.util
from pathlib import Path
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
            200: (34137135844701105, 34137135844701105, 34137143844704345, 34226715871993413),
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
                actual = tuple(bench.expected_checksum(count, s) for s in bench.SCENARIOS)
                self.assertEqual(actual, checksums)
                self.assertTrue(all(0 < value < 2**63 for value in actual))

    def test_generation_and_single_file_edits(self):
        markers = {"kova": "keel.mod", "rust": "Cargo.toml", "go": "go.mod", "zig": "build.zig"}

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


if __name__ == "__main__":
    unittest.main()
