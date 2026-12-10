import copy
import hashlib
import json
from pathlib import Path
import tempfile
import textwrap
import unittest

from kova_bench.cli import main as cli_main
from kova_bench.report import (
    audit_fairness_charter,
    generate_receipt_report,
    validate_toolchain_lock_digests,
    verify_workload_oracles,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = REPO_ROOT / "configs" / "toolchains.lock.json"
WORKLOADS_ROOT = REPO_ROOT / "workloads"


class TestReportContract(unittest.TestCase):
    def setUp(self) -> None:
        self.lock_data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))

    def test_toolchains_lock_preserves_legacy_keys_sha256_digests_and_five_lang_tracks(self) -> None:
        self.assertEqual(self.lock_data["schema_version"], 1)
        self.assertEqual(self.lock_data["zstd_level"], 3)
        validate_toolchain_lock_digests(self.lock_data)
        for tool in ("rust", "go", "zig", "node", "oha"):
            self.assertIn(tool, self.lock_data["toolchains"])
            sha_map = self.lock_data["toolchains"][tool]["sha256"]
            self.assertEqual(len(sha_map["x86_64"]), 64)
            self.assertEqual(len(sha_map["aarch64"]), 64)
        self.assertIn("apt_packages", self.lock_data)

        tracks = self.lock_data["tracks"]
        for track_name in ("idiomatic", "safe-tuned"):
            self.assertIn(track_name, tracks)
            self.assertFalse(tracks[track_name]["allow_unsafe"])
            langs = tracks[track_name]["languages"]
            for lang in ("kova", "rust", "go", "zig", "node"):
                self.assertIn(lang, langs)
                self.assertGreater(len(langs[lang]["forbidden_patterns"]), 0)

    def test_report_fail_closed_on_missing_lock_sha256_zero_records_and_missing_pair(self) -> None:
        bad_lock = copy.deepcopy(self.lock_data)
        del bad_lock["toolchains"]["zig"]["sha256"]["aarch64"]
        with self.assertRaises(ValueError):
            validate_toolchain_lock_digests(bad_lock)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            bad_lock_path = tdir / "bad_lock.json"
            bad_lock_path.write_text(json.dumps(bad_lock), encoding="utf-8")

            empty_shards = tdir / "empty_shards"
            empty_shards.mkdir()
            out_dir = tdir / "out"

            # 1. Missing SHA-256 digest in toolchains.lock.json -> ValueError & exit code 2.
            valid_shards = tdir / "valid_shards"
            valid_shards.mkdir()
            (valid_shards / "s1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"shard": "s1", "target": "kova:v0.4.3", "wall_ns": 10000}),
                        json.dumps({"shard": "s1", "target": "kova:v0.4.3", "wall_ns": 10100}),
                        json.dumps({"shard": "s1", "target": "kova:HEAD", "wall_ns": 9500}),
                        json.dumps({"shard": "s1", "target": "kova:HEAD", "wall_ns": 9600}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                generate_receipt_report(
                    input_dir=valid_shards,
                    output_dir=out_dir,
                    lock_path=bad_lock_path,
                    audit_workloads=False,
                )
            self.assertEqual(
                cli_main(
                    [
                        "report",
                        "--input-dir",
                        str(valid_shards),
                        "--output-dir",
                        str(out_dir),
                        "--lock-file",
                        str(bad_lock_path),
                    ]
                ),
                2,
            )

            # 2. Zero JSONL files -> ValueError.
            with self.assertRaises(ValueError):
                generate_receipt_report(
                    input_dir=empty_shards,
                    output_dir=out_dir,
                    audit_workloads=False,
                )

            # 3. Missing comparison pair in shard -> ValueError.
            unpaired_shards = tdir / "unpaired_shards"
            unpaired_shards.mkdir()
            (unpaired_shards / "s1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"shard": "s1", "target": "kova:v0.4.3", "wall_ns": 10000}),
                        json.dumps({"shard": "s1", "target": "kova:nightly", "wall_ns": 9500}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                generate_receipt_report(
                    input_dir=unpaired_shards,
                    output_dir=out_dir,
                    baseline_target="kova:v0.4.3",
                    experiment_target="kova:HEAD",
                    audit_workloads=False,
                )

    def test_fairness_charter_passes_repo_five_lang_workloads_and_catches_synthetic_violations(self) -> None:
        clean_idiom = audit_fairness_charter(WORKLOADS_ROOT, self.lock_data, track="idiomatic")
        clean_tuned = audit_fairness_charter(WORKLOADS_ROOT, self.lock_data, track="safe-tuned")
        self.assertTrue(clean_idiom.passed, msg=str(clean_idiom.violations))
        self.assertTrue(clean_tuned.passed, msg=str(clean_tuned.violations))
        self.assertGreaterEqual(len(clean_idiom.checked_workloads), 4)

        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            good_dir = wroot / "t1x-clean-suite"
            for lang, fname, body in (
                ("kova", "main.kova", "package main\nfn main() -> i32 { return 0 }\n"),
                ("rust", "main.rs", "#![forbid(unsafe_code)]\nfn main() { let v = vec![1, 2, 3]; println!(\"{}\", v.len()); }\n"),
                ("go", "main.go", "package main\nfunc main() {}\n"),
                ("zig", "main.zig", "pub fn main() void {}\n"),
                ("node", "main.mjs", "const buf = new BigInt64Array(8);\nconsole.log(buf.length);\n"),
            ):
                d = good_dir / lang
                d.mkdir(parents=True)
                (d / fname).write_text(body, encoding="utf-8")

            res_clean = audit_fairness_charter(wroot, self.lock_data, track="idiomatic")
            self.assertTrue(res_clean.passed)

            # Inject unsafe violations across Rust, Go, Zig, Kova, and Node.
            (good_dir / "rust" / "main.rs").write_text(
                "fn main() { unsafe { core::ptr::null::<u8>().read(); } }\n",
                encoding="utf-8",
            )
            (good_dir / "go" / "main.go").write_text(
                'package main\nimport "unsafe"\nfunc main() { var x int; _ = unsafe.Pointer(&x) }\n',
                encoding="utf-8",
            )
            (good_dir / "zig" / "main.zig").write_text(
                "pub fn main() void { @setRuntimeSafety(false); }\n",
                encoding="utf-8",
            )
            (good_dir / "kova" / "main.kova").write_text(
                "package main\nfn main() -> i32 { let x = unsafe { 1 }; return x }\n",
                encoding="utf-8",
            )
            (good_dir / "node" / "main.mjs").write_text(
                "process.dlopen(module, 'native_cheat.node');\n",
                encoding="utf-8",
            )

            res_bad = audit_fairness_charter(wroot, self.lock_data, track="idiomatic")
            self.assertFalse(res_bad.passed)
            flagged_langs = {v.language for v in res_bad.violations}
            self.assertEqual(flagged_langs, {"kova", "rust", "go", "zig", "node"})

    def test_oracle_preflight_verifier_validates_repo_and_rejects_cheating_stub(self) -> None:
        repo_oracles = verify_workload_oracles(WORKLOADS_ROOT)
        self.assertTrue(repo_oracles.passed, msg=str(repo_oracles.to_dict()))
        self.assertGreaterEqual(repo_oracles.checked_oracles, 5)

        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            ok_suite = wroot / "t9-good"
            ok_suite.mkdir()
            (ok_suite / "oracle.py").write_text(
                textwrap.dedent(
                    """\
                    import sys
                    def parse_frame(payload: str) -> int:
                        if not payload.startswith("KOV:"):
                            raise ValueError("corrupt header")
                        return sum( payload.encode("utf-8") )
                    def verify_negative_input() -> bool:
                        try:
                            parse_frame("CORRUPT")
                            return False
                        except ValueError:
                            return True
                    if __name__ == "__main__":
                        if "--verify-negative" in sys.argv:
                            raise SystemExit(0 if verify_negative_input() else 1)
                        print(parse_frame("KOV:hello"))
                    """
                ),
                encoding="utf-8",
            )
            res_ok = verify_workload_oracles(wroot)
            self.assertTrue(res_ok.passed)

            cheat_suite = wroot / "t9-constant-fold-cheat"
            cheat_suite.mkdir()
            (cheat_suite / "oracle.py").write_text(
                "print('42424242')\n",
                encoding="utf-8",
            )
            res_cheat = verify_workload_oracles(wroot)
            self.assertFalse(res_cheat.passed)

    def test_benchctl_report_end_to_end_multi_shard_abba_and_trajectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "shards"
            out_dir = Path(tmp) / "receipt_out"
            in_dir.mkdir()

            # Shard 1: ABBA records (6 pairs -> n=6 < 20 triggers low-sample tail disclaimer; HEAD is 8% faster).
            abba_file = in_dir / "t1a-modal-alloc-x86_64.jsonl"
            abba_lines = []
            for i in range(6):
                abba_lines.append(
                    json.dumps(
                        {
                            "run_id": "run-20261210-h3",
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kova:v0.4.3",
                            "track": "idiomatic",
                            "pair_index": i,
                            "leg": "A",
                            "wall_ns": 100000 + i * 150,
                            "max_rss_kib": 16384,
                            "simultaneous_tree_peak_rss_kib": 16200 + i * 20,
                            "simultaneous_tree_peak_pss_kib": 14100 + i * 15,
                            "os_write_bytes": 4096,
                            "allocated_disk_bytes": 65536,
                            "unique_inode_count": 4,
                            "alloc_count": 100,
                            "alloc_bytes": 8192,
                            "checksum": "632472800206892017",
                        }
                    )
                )
                abba_lines.append(
                    json.dumps(
                        {
                            "run_id": "run-20261210-h3",
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kova:HEAD",
                            "track": "idiomatic",
                            "pair_index": i,
                            "leg": "B",
                            "wall_ns": 91500 + i * 140,
                            "max_rss_kib": 15800,
                            "simultaneous_tree_peak_rss_kib": 15600 + i * 20,
                            "simultaneous_tree_peak_pss_kib": 13600 + i * 15,
                            "os_write_bytes": 4096,
                            "allocated_disk_bytes": 65536,
                            "unique_inode_count": 4,
                            "alloc_count": 100,
                            "alloc_bytes": 8192,
                            "checksum": "632472800206892017",
                        }
                    )
                )
            abba_file.write_text("\n".join(abba_lines) + "\n", encoding="utf-8")

            # Shard 2: Trajectory records (10 sessions x 3 steps = 30 samples per target -> full session-block bootstrap).
            traj_file = in_dir / "t0-compiler-build-x86_64.jsonl"
            traj_lines = []
            for s in range(10):
                for k in range(3):
                    traj_lines.append(
                        json.dumps(
                            {
                                "run_id": "run-20261210-h3",
                                "shard": "t0-compiler-build-x86_64",
                                "target": "kova:v0.4.3",
                                "track": "idiomatic",
                                "session_id": f"s{s:03d}-base",
                                "session_round": s,
                                "step_id": f"step_{k}",
                                "step_index": k,
                                "leg": "trajectory",
                                "wall_ns": 500000 + s * 1200 + k * 5000,
                                "max_rss_kib": 32768,
                                "simultaneous_tree_peak_rss_kib": 32000,
                                "simultaneous_tree_peak_pss_kib": "unsupported",
                                "os_write_bytes": 131072,
                                "allocated_disk_bytes": 262144,
                                "unique_inode_count": 12,
                                "text_bytes": 49152,
                                "bss_bytes": 4096,
                            }
                        )
                    )
                    traj_lines.append(
                        json.dumps(
                            {
                                "run_id": "run-20261210-h3",
                                "shard": "t0-compiler-build-x86_64",
                                "target": "kova:HEAD",
                                "track": "idiomatic",
                                "session_id": f"s{s:03d}-exp",
                                "session_round": s,
                                "step_id": f"step_{k}",
                                "step_index": k,
                                "leg": "trajectory",
                                "wall_ns": 470000 + s * 1100 + k * 4800,
                                "max_rss_kib": 31000,
                                "simultaneous_tree_peak_rss_kib": 30500,
                                "simultaneous_tree_peak_pss_kib": "unsupported",
                                "os_write_bytes": 131072,
                                "allocated_disk_bytes": 262144,
                                "unique_inode_count": 12,
                                "text_bytes": 49152,
                                "bss_bytes": 4096,
                            }
                        )
                    )
            traj_file.write_text("\n".join(traj_lines) + "\n", encoding="utf-8")

            rc = cli_main(
                [
                    "report",
                    "--input-dir",
                    str(in_dir),
                    "--output-dir",
                    str(out_dir),
                    "--track",
                    "idiomatic",
                    "--machine-profile",
                    "c4d-standard-4",
                    "--cache-state",
                    "warm-gcs",
                    "--run-id",
                    "run-20261210-h3",
                    "--audit-workloads",
                    "--verify-oracles",
                ]
            )
            self.assertEqual(rc, 0)

            receipt_json = out_dir / "receipt.json"
            receipt_md = out_dir / "receipt.md"
            self.assertTrue(receipt_json.is_file())
            self.assertTrue(receipt_md.is_file())

            payload = json.loads(receipt_json.read_text(encoding="utf-8"))
            expected_lock_sha = hashlib.sha256(LOCK_PATH.read_bytes()).hexdigest()
            self.assertEqual(payload["toolchain_lock"]["sha256"], expected_lock_sha)
            self.assertEqual(payload["machine_profile"], "c4d-standard-4")
            self.assertEqual(payload["cache_state"], "warm-gcs")
            self.assertEqual(payload["track"], "idiomatic")
            self.assertTrue(payload["fairness_audit"]["passed"])
            self.assertTrue(payload["oracle_verification"]["passed"])
            self.assertEqual(len(payload["evidence"]["files"]), 2)

            by_shard = {c["shard"]: c for c in payload["comparisons"]}
            self.assertEqual(by_shard["t1a-modal-alloc-x86_64"]["method"], "welch")
            self.assertTrue(by_shard["t1a-modal-alloc-x86_64"]["tail_quantiles_descriptive_only"])
            self.assertEqual(by_shard["t0-compiler-build-x86_64"]["method"], "session_block_bootstrap")
            self.assertFalse(by_shard["t0-compiler-build-x86_64"]["tail_quantiles_descriptive_only"])
            self.assertLess(by_shard["t0-compiler-build-x86_64"]["ci95_high_pct"], 0.0)

            md = receipt_md.read_text(encoding="utf-8")
            self.assertIn(expected_lock_sha, md)
            self.assertIn("c4d-standard-4", md)
            self.assertIn("warm-gcs", md)
            self.assertIn("95% CI", md)
            self.assertIn("descriptive only", md)


if __name__ == "__main__":
    unittest.main()
