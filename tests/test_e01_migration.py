"""Audit P-KOV-118 E01 migration mapping, KOV-1423 archive retirement, and path hygiene."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "workloads" / "e01-migration.json"
MIGRATED_ROOTS = (
    REPO_ROOT / "workloads" / "t0c-compiler-lsp",
    REPO_ROOT / "workloads" / "t1b-dispatch-err",
    REPO_ROOT / "workloads" / "t1d-err-obs-overhead",
    REPO_ROOT / "workloads" / "t3-c250k-fanout",
    REPO_ROOT / "workloads" / "t3-http-gateway",
)
FORBIDDEN_TOKENS = (
    "/Users/",
    "/home/",
    "/Applications/",
    "/Library/",
    "/private/var/",
    "C:\\Users",
    "jihuayu",
)
TEXT_SUFFIXES = {
    ".c",
    ".cpp",
    ".go",
    ".h",
    ".json",
    ".keel",
    ".kova",
    ".md",
    ".mjs",
    ".py",
    ".rs",
    ".sh",
}


class TestE01Migration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def test_classification_counts_match_inventory(self) -> None:
        self.assertEqual(
            self.manifest["classification_counts"],
            {
                "ALREADY_PRESENT": 44,
                "DEFER_TO_UI": 18,
                "KEEP_IN_CORE_SMOKE": 4,
                "MIGRATE_TO_DEST": 50,
            },
        )
        self.assertEqual(len(self.manifest["migrated"]), 50)
        self.assertEqual(len(self.manifest["already_present"]), 44)
        self.assertEqual(len(self.manifest["deferred_to_ui"]), 18)
        self.assertEqual(len(self.manifest["keep_in_core_smoke"]), 4)

    def test_manifest_uses_expected_source_and_destination(self) -> None:
        self.assertEqual(
            self.manifest["source_sha"],
            "281da163028bd9f989a53b0c2fe876668db90821",
        )
        self.assertEqual(
            self.manifest["destination_base"],
            "db898612f9d59140cf7f9647fbce867fe0d32494",
        )

    def test_archive_and_legacy_dirs_retired_and_active_hashes_match(self) -> None:
        self.assertFalse((REPO_ROOT / "workloads" / "_archive").exists())
        self.assertFalse((REPO_ROOT / "workloads" / "t1a-modal-alloc" / "kova-legacy").exists())

        destinations = set()
        active_count = 0
        retired_count = 0
        for item in self.manifest["migrated"]:
            source = item["source"]
            destination = item["destination"]
            self.assertNotIn(destination, destinations)
            destinations.add(destination)
            path = REPO_ROOT / destination
            if item.get("retired_in_kov_1423"):
                retired_count += 1
                self.assertFalse(path.exists(), msg=f"retired archive path still exists: {destination}")
                continue
            active_count += 1
            self.assertTrue(path.is_file(), msg=f"missing {destination} for {source}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(
                digest,
                item["destination_sha256"],
                msg=f"destination changed outside the manifest: {destination}",
            )
            if item["adapted"]:
                self.assertNotEqual(item["source_sha256"], digest)
            else:
                self.assertEqual(item["source_sha256"], digest)

        self.assertEqual(active_count, 42)
        self.assertEqual(retired_count, 8)
        r11_meta = self.manifest["r11_deduplication_status"]
        self.assertEqual(r11_meta["ticket"], "KOV-1423")
        self.assertEqual(r11_meta["canonical_macro_and_cross_lang_owner"], "kova-pl/benchmarks")

    def test_no_machine_specific_paths_in_migrated_contents(self) -> None:
        failures = []
        for root in MIGRATED_ROOTS:
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
                    continue
                text = path.read_text(encoding="utf-8")
                for token in FORBIDDEN_TOKENS:
                    if token in text:
                        failures.append(f"{path.relative_to(REPO_ROOT)} contains {token!r}")
        if MANIFEST_PATH.exists():
            text = MANIFEST_PATH.read_text(encoding="utf-8")
            for token in FORBIDDEN_TOKENS:
                if token in text:
                    failures.append(f"{MANIFEST_PATH.name} contains {token!r}")
        self.assertEqual(failures, [])

    def test_skipped_classes_are_not_migrated(self) -> None:
        migrated_sources = {item["source"] for item in self.manifest["migrated"]}
        skipped_sources = {
            item["source"]
            for key in ("deferred_to_ui", "keep_in_core_smoke")
            for item in self.manifest[key]
        }
        self.assertTrue(skipped_sources)
        self.assertFalse(migrated_sources & skipped_sources)

    def test_r11_reference_blockers_are_recorded(self) -> None:
        blockers = self.manifest["reference_updates_required_before_deletion"]
        self.assertEqual(
            set(blockers),
            {
                "scripts/bench_coro_ablation.py",
                "tests/dwu/024/run_tests.py",
                "tools/kova_web/kova_route_size_cpu_shaker.py",
            },
        )
        candidates = self.manifest["r11_core_deletion_candidates"]
        self.assertGreater(len(candidates), 0)
        self.assertTrue(all(path.startswith("benchmarks/") for path in candidates))


if __name__ == "__main__":
    unittest.main()
