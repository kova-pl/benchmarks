from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

import pytest

from kova_bench.abba import build_candidates, generate_abba_schedule, main as abba_main


@pytest.mark.parametrize("has_directory", [False, True])
def test_missing_workload_or_runner_fails_closed(tmp_path, capsys, has_directory):
    if has_directory:
        (tmp_path / "suite/workloads/test").mkdir(parents=True)
    output = tmp_path / "result.jsonl"
    assert abba_main(["--work-root", str(tmp_path), "--shard", "test",
                      "--output", str(output)]) != 0
    assert not output.exists()
    missing = "runner" if has_directory else "workload"
    assert f"Missing {missing} entry" in capsys.readouterr().err


def test_missing_abba_comparison_pair_fails_closed(tmp_path, capsys):
    assert abba_main(["--work-root", str(tmp_path), "--shard", "test",
                      "--output", str(tmp_path / "result.jsonl"),
                      "--head", "v0.4.6"]) != 0
    assert "Missing comparison pair" in capsys.readouterr().err


def test_cloud_sample_rejects_missing_staged_compiler(tmp_path, capsys, monkeypatch):
    directory = tmp_path / "suite/workloads/test"
    directory.mkdir(parents=True)
    (directory / "run_kova.sh").write_text("echo fake\n", encoding="utf-8")
    monkeypatch.setenv("BENCH_REQUIRE_STAGED_KOVA", "1")
    output = tmp_path / "result.jsonl"
    assert abba_main(["--work-root", str(tmp_path), "--shard", "test",
                      "--output", str(output)]) != 0
    assert "Missing staged Kova compiler for kova:v0.4.6" in capsys.readouterr().err
    assert not output.exists()


def test_late_runner_failure_leaves_no_partial_result(tmp_path, capsys):
    directory = tmp_path / "suite/workloads/test"
    directory.mkdir(parents=True)
    (directory / "run_kova.sh").write_text(
        'case "$KOVA_BENCH_METRICS_JSON" in\n'
        '  *_1_B_*) echo "late runner failure" >&2; exit 1 ;;\n'
        'esac\n'
        'echo checksum\n',
        encoding="utf-8",
    )
    output = tmp_path / "out/result.jsonl"
    assert abba_main(["--work-root", str(tmp_path), "--shard", "test",
                      "--rounds", "4", "--output", str(output)]) != 0
    assert "late runner failure" in capsys.readouterr().err
    assert list(output.parent.iterdir()) == []


class TestAbba(unittest.TestCase):
    def test_build_candidates_deduplicates_anchors(self) -> None:
        cands = build_candidates(["kova", "rust", "zig"], "v0.4.3", "v0.4.3", "HEAD")
        self.assertEqual(cands, ["kova:v0.4.3", "kova:HEAD", "rust", "zig"])

    def test_mirror_symmetry_cancels_linear_drift(self) -> None:
        cands = ["kova:v0.4.3", "kova:v0.4.4", "kova:HEAD"]
        sched = generate_abba_schedule(cands, rounds=6)
        counts = Counter(target for _, _, target in sched)
        self.assertEqual(counts["kova:v0.4.3"], 6)
        self.assertEqual(counts["kova:v0.4.4"], 6)
        self.assertEqual(counts["kova:HEAD"], 6)

        # Under a purely linear time drift t = step_index, every target in an even-round
        # ABBA schedule has the exact same mean execution position!
        positions = {c: [] for c in cands}
        for idx, (_, _, target) in enumerate(sched):
            positions[target].append(idx)
        means = {c: sum(pos) / len(pos) for c, pos in positions.items()}
        self.assertAlmostEqual(means["kova:v0.4.3"], means["kova:HEAD"], places=9)
        self.assertAlmostEqual(means["kova:v0.4.4"], means["kova:HEAD"], places=9)

    def test_end_to_end_abba_custom_workload_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            shard_dir = wroot / "suite" / "workloads" / "t1a-modal-alloc-x86_64"
            shard_dir.mkdir(parents=True)
            script = shard_dir / "run_kova.sh"
            script.write_text(
                '#!/usr/bin/env bash\n'
                'printf \'{"wall_ns": 100000, "alloc_count": 8, "alloc_bytes": 512}\\n\' > "${KOVA_BENCH_METRICS_JSON}"\n'
                'echo "chk-42"\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            out_jsonl = wroot / "out" / "t1a.jsonl"

            rc = abba_main(
                [
                    "--work-root",
                    str(wroot),
                    "--shard",
                    "t1a-modal-alloc-x86_64",
                    "--rounds",
                    "4",
                    "--langs",
                    "kova",
                    "--anchor-base",
                    "v0.4.3",
                    "--head",
                    "HEAD",
                    "--output",
                    str(out_jsonl),
                ]
            )
            self.assertEqual(rc, 0)
            rows = [json.loads(line) for line in out_jsonl.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 8)
            self.assertTrue(all(r["alloc_bytes"] == 512 and r["checksum"] == "chk-42" for r in rows))


if __name__ == "__main__":
    unittest.main()
