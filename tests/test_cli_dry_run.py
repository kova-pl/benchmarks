import json
from pathlib import Path
import tempfile
import unittest

import pytest

from kova_bench.cli import main as cli_main


@pytest.mark.parametrize(
    ("rows", "expected_error"),
    [([], "Zero comparisons"),
     ([{"shard": "test", "target": "kova:HEAD", "wall_ns": 1}], "Missing comparison pair")],
)
def test_analyze_rejects_incomplete_run(tmp_path, capsys, rows, expected_error):
    out = tmp_path / "out"
    if rows:
        (tmp_path / "shard.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert cli_main(["analyze", "--run-id", "run-test", "--input-dir", str(tmp_path),
                     "--output-dir", str(out)]) != 0
    assert expected_error in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("latest", [[], ["--latest"], ["--latest", "--run-id", "run-test"]])
def test_analyze_requires_only_explicit_run_id(tmp_path, capsys, latest):
    assert cli_main(["analyze", "--input-dir", str(tmp_path), *latest]) != 0
    assert "requires an explicit --run-id" in capsys.readouterr().err


def test_cloud_analysis_only_uses_the_requested_run(tmp_path, capsys, monkeypatch):
    old_shards = tmp_path / "shards"
    old_shards.mkdir()
    (old_shards / "old.jsonl").write_text("stale shard", encoding="utf-8")

    def download(command, *, check):
        assert check
        assert command[:-1] == ["gcloud", "storage", "cp", "gs://bucket/runs/run-test/shards/*.jsonl"]
        assert Path(command[-1]) != old_shards

    monkeypatch.setattr("kova_bench.cli.subprocess.run", download)
    assert cli_main(["analyze", "--run-id", "run-test", "--bucket", "bucket",
                     "--output-dir", str(tmp_path)]) != 0
    assert "Zero comparisons" in capsys.readouterr().err
    assert not (tmp_path / "report.json").exists()


class TestCliDryRun(unittest.TestCase):
    def test_dry_run_all_phases_and_analyze_pipeline(self) -> None:
        rc = cli_main(
            [
                "run",
                "--project",
                "demo-proj",
                "--bucket",
                "demo-kova-bench",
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
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kova:v0.4.6",
                            "wall_ns": 10000 + (i % 3) * 20,
                            "alloc_bytes": 1024,
                        }
                    )
                )
                rows.append(
                    json.dumps(
                        {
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
                    "run-test",
                    "--input-dir",
                    str(in_dir),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc_an, 0)
            report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(report), 1)
            self.assertEqual(report[0]["status"], "improved")


if __name__ == "__main__":
    unittest.main()
