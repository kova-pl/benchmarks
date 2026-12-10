import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kova_bench.cli import (
    analyze_jsonl_files,
    build_parser,
    cmd_run,
    load_matrix,
    main as cli_main,
    validate_matrix_integrity,
)


class TestCliDryRun(unittest.TestCase):
    def test_dry_run_all_phases_and_analyze_pipeline(self) -> None:
        rc = cli_main(
            [
                "run",
                "--project",
                "demo-proj",
                "--bucket",
                "demo-kova-bench",
                "--run-id",
                "gha-101-1",
                "--phase",
                "all",
                "--arch",
                "x86_64",
                "--langs",
                "kova,rust,go,zig,node",
                "--rounds",
                "6",
                "--regions",
                "us-central1",
                "--dry-run",
            ]
        )
        self.assertEqual(rc, 0)

        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()
            shard_file = in_dir / "t1a-modal-alloc-x86_64.jsonl"
            rows = []
            for i in range(6):
                rows.append(
                    json.dumps(
                        {
                            "run_id": "gha-101-1",
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kova:v0.4.3",
                            "wall_ns": 10000 + (i % 3) * 20,
                            "alloc_bytes": 1024,
                        }
                    )
                )
                rows.append(
                    json.dumps(
                        {
                            "run_id": "gha-101-1",
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kova:HEAD",
                            "wall_ns": 9400 + (i % 3) * 20,
                            "alloc_bytes": 1024,
                        }
                    )
                )
            shard_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

            rc_an = cli_main(
                [
                    "analyze",
                    "--run-id",
                    "gha-101-1",
                    "--input-dir",
                    str(in_dir),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc_an, 0)
            report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["run_id"], "gha-101-1")
            self.assertEqual(report["baseline_target"], "kova:v0.4.3")
            self.assertEqual(report["experiment_target"], "kova:HEAD")
            self.assertEqual(len(report["comparisons"]), 1)
            self.assertEqual(report["comparisons"][0]["status"], "improved")

    def test_matrix_integrity_rejects_empty_ghost_dir_and_missing_runner(self) -> None:
        # Repository matrix.json must pass strict integrity validation.
        repo_shards = load_matrix(validate=True)
        self.assertGreaterEqual(len(repo_shards), 5)

        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp) / "workloads"
            wroot.mkdir()
            with self.assertRaises(ValueError):
                validate_matrix_integrity([], workloads_root=wroot)

            # Ghost shard directory missing -> FileNotFoundError.
            with self.assertRaises(FileNotFoundError):
                validate_matrix_integrity(
                    [{"id": "t9-ghost-shard", "languages": ["kova"]}],
                    workloads_root=wroot,
                )

            # Directory present, but run_rust.sh missing -> FileNotFoundError.
            sdir = wroot / "t9-incomplete"
            sdir.mkdir()
            (sdir / "run_kova.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                validate_matrix_integrity(
                    [{"id": "t9-incomplete", "languages": ["kova", "rust"]}],
                    workloads_root=wroot,
                )

    def test_paid_spot_freeze_rejects_unconfirmed_and_automated_ci_events(self) -> None:
        parser = build_parser()

        # 1. Missing --confirm-paid-spot without --dry-run -> PermissionError (exit code 2 via cli_main).
        args_unconfirmed = parser.parse_args(
            ["run", "--project", "demo-proj", "--bucket", "demo-bkt"]
        )
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": ""}, clear=False):
            with self.assertRaises(PermissionError):
                cmd_run(args_unconfirmed)
            self.assertEqual(
                cli_main(["run", "--project", "demo-proj", "--bucket", "demo-bkt"]),
                2,
            )

        # 2. Automated CI triggers (push, release, schedule, pull_request) rejected even with --confirm-paid-spot.
        args_confirmed = parser.parse_args(
            ["run", "--project", "demo-proj", "--bucket", "demo-bkt", "--confirm-paid-spot"]
        )
        for bad_event in ("push", "release", "schedule", "pull_request"):
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": bad_event}, clear=False):
                with self.assertRaises(PermissionError):
                    cmd_run(args_confirmed)
                self.assertEqual(
                    cli_main(
                        [
                            "run",
                            "--project",
                            "demo-proj",
                            "--bucket",
                            "demo-bkt",
                            "--confirm-paid-spot",
                        ]
                    ),
                    2,
                )

        # 3. Zero matching shards in filter_shards -> ValueError (exit code 2 via cli_main).
        self.assertEqual(
            cli_main(
                [
                    "run",
                    "--project",
                    "demo-proj",
                    "--bucket",
                    "demo-bkt",
                    "--langs",
                    "nonexistent-lang",
                    "--dry-run",
                ]
            ),
            2,
        )

    def test_analyze_rejects_latest_flag_and_bucket_without_run_id(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            cli_main(["analyze", "--bucket", "demo-bkt", "--latest"])
        self.assertEqual(ctx.exception.code, 2)

        self.assertEqual(cli_main(["analyze", "--bucket", "demo-bkt"]), 2)

    def test_analyze_fail_closed_on_empty_missing_pair_and_run_id_contamination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()

            # 1. 0 JSONL files -> ValueError & exit code 2.
            with self.assertRaises(ValueError):
                analyze_jsonl_files([], "kova:v0.4.3", "kova:HEAD")
            self.assertEqual(
                cli_main(["analyze", "--input-dir", str(empty_dir), "--output-dir", str(Path(tmp) / "o1")]),
                2,
            )

            # 2. Identical baseline and experiment targets -> ValueError.
            jfile = Path(tmp) / "sample.jsonl"
            jfile.write_text(
                json.dumps({"shard": "s1", "target": "kova:HEAD", "wall_ns": 1000}) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                analyze_jsonl_files([jfile], "kova:HEAD", "kova:HEAD")

            # 3. Missing comparison pair (e.g. kova:nightly emitted, but analyzing kova:v0.4.3 vs kova:HEAD) -> ValueError & exit code 2.
            mismatch_dir = Path(tmp) / "mismatch"
            mismatch_dir.mkdir()
            (mismatch_dir / "s1.jsonl").write_text(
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
                analyze_jsonl_files(
                    sorted(mismatch_dir.glob("*.jsonl")),
                    "kova:v0.4.3",
                    "kova:HEAD",
                )
            self.assertEqual(
                cli_main(
                    [
                        "analyze",
                        "--input-dir",
                        str(mismatch_dir),
                        "--baseline-target",
                        "kova:v0.4.3",
                        "--experiment-target",
                        "kova:HEAD",
                        "--output-dir",
                        str(Path(tmp) / "o2"),
                    ]
                ),
                2,
            )

            # 4. Run ID contamination across records -> ValueError & exit code 2.
            contam_dir = Path(tmp) / "contaminated"
            contam_dir.mkdir()
            (contam_dir / "s1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "run_id": "gha-200-1",
                                "shard": "s1",
                                "target": "kova:v0.4.3",
                                "wall_ns": 10000,
                            }
                        ),
                        json.dumps(
                            {
                                "run_id": "gha-200-1",
                                "shard": "s1",
                                "target": "kova:v0.4.3",
                                "wall_ns": 10100,
                            }
                        ),
                        json.dumps(
                            {
                                "run_id": "gha-999-stale",
                                "shard": "s1",
                                "target": "kova:HEAD",
                                "wall_ns": 9500,
                            }
                        ),
                        json.dumps(
                            {
                                "run_id": "gha-200-1",
                                "shard": "s1",
                                "target": "kova:HEAD",
                                "wall_ns": 9550,
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                analyze_jsonl_files(
                    sorted(contam_dir.glob("*.jsonl")),
                    "kova:v0.4.3",
                    "kova:HEAD",
                    expected_run_id="gha-200-1",
                )
            self.assertEqual(
                cli_main(
                    [
                        "analyze",
                        "--run-id",
                        "gha-200-1",
                        "--input-dir",
                        str(contam_dir),
                        "--output-dir",
                        str(Path(tmp) / "o3"),
                    ]
                ),
                2,
            )


if __name__ == "__main__":
    unittest.main()
