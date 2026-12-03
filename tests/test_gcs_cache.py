from pathlib import Path
import tempfile
import unittest

from kovar_bench.gcs_cache import (
    build_deterministic_bundle,
    compute_tree_sha256,
    gcs_suite_cache_uris,
    parse_completed_shards,
)


class TestGcsCache(unittest.TestCase):
    def test_deterministic_tree_digest_and_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configs").mkdir()
            (root / "configs" / "a.json").write_text('{"k":1}\n', encoding="utf-8")
            (root / "scripts").mkdir()
            (root / "scripts" / "run.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

            d1 = compute_tree_sha256(root, ["configs", "scripts"])
            d2, archive_path, ext = build_deterministic_bundle(root, ["configs", "scripts"], root / "out")
            self.assertEqual(d1, d2)
            self.assertIn(ext, {".tar.zst", ".tar.gz"})
            self.assertTrue(archive_path.is_file())
            self.assertGreater(archive_path.stat().st_size, 20)

            cache_uri, run_uri = gcs_suite_cache_uris("gs://my-bench-bkt/", "run-001", d1, ext)
            self.assertEqual(cache_uri, f"gs://my-bench-bkt/cache/suites/{d1}{ext}")
            self.assertEqual(run_uri, f"gs://my-bench-bkt/runs/run-001/bundle/suite{ext}")

    def test_parse_completed_shards(self) -> None:
        sample = "\n".join(
            [
                "gs://bkt/runs/r1/shards/t0-compiler-build-x86_64.jsonl",
                "gs://bkt/runs/r1/shards/t1a-modal-alloc-x86_64.jsonl",
                "gs://bkt/runs/r1/shards/",
            ]
        )
        self.assertEqual(
            parse_completed_shards(sample),
            {"t0-compiler-build-x86_64", "t1a-modal-alloc-x86_64"},
        )


if __name__ == "__main__":
    unittest.main()
