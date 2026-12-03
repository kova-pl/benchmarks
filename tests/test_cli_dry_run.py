import json
from pathlib import Path
import tempfile
import unittest

from kovar_bench.cli import main as cli_main


class TestCliDryRun(unittest.TestCase):
    def test_dry_run_all_phases_and_analyze_pipeline(self) -> None:
        rc = cli_main(
            [
                "run",
                "--project",
                "demo-proj",
                "--bucket",
                "demo-kovar-bench",
                "--phase",
                "all",
                "--arch",
                "x86_64",
                "--langs",
                "kovar,rust,go,zig,node",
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
                            "target": "kovar:v0.4.3",
                            "wall_ns": 10000 + (i % 3) * 20,
                            "alloc_bytes": 1024,
                        }
                    )
                )
                rows.append(
                    json.dumps(
                        {
                            "shard": "t1a-modal-alloc-x86_64",
                            "target": "kovar:HEAD",
                            "wall_ns": 9400 + (i % 3) * 20,
                            "alloc_bytes": 1024,
                        }
                    )
                )
            shard_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

            rc_an = cli_main(
                [
                    "analyze",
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
