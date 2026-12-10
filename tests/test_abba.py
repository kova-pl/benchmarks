from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

from kova_bench.abba import (
    build_candidates,
    generate_abba_schedule,
    main as abba_main,
    run_isolated_target,
)
from kova_bench.trajectory import TrajectoryStep, replay_trajectory_sessions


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
        # ABBA schedule has the exact same mean execution position.
        positions = {c: [] for c in cands}
        for idx, (_, _, target) in enumerate(sched):
            positions[target].append(idx)
        means = {c: sum(pos) / len(pos) for c, pos in positions.items()}
        self.assertAlmostEqual(means["kova:v0.4.3"], means["kova:HEAD"], places=9)
        self.assertAlmostEqual(means["kova:v0.4.4"], means["kova:HEAD"], places=9)

    def test_end_to_end_abba_custom_workload_script_and_run_id(self) -> None:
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
                    "--run-id",
                    "gha-999-1",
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
            self.assertTrue(
                all(
                    r["alloc_bytes"] == 512
                    and r["checksum"] == "chk-42"
                    and r["run_id"] == "gha-999-1"
                    for r in rows
                )
            )

    def test_fail_closed_on_ghost_shard_and_missing_runner_in_abba_and_trajectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            (wroot / "suite" / "workloads").mkdir(parents=True)
            out_jsonl = wroot / "out" / "ghost.jsonl"

            # 1. Ghost shard directory does not exist -> FileNotFoundError in ABBA & trajectory.
            with self.assertRaises(FileNotFoundError):
                abba_main(
                    [
                        "--work-root",
                        str(wroot),
                        "--shard",
                        "t2z-ghost-shard-x86_64",
                        "--rounds",
                        "2",
                        "--langs",
                        "kova",
                        "--output",
                        str(out_jsonl),
                    ]
                )

            with self.assertRaises(FileNotFoundError):
                replay_trajectory_sessions(
                    work_root=wroot,
                    shard="t2z-ghost-shard-x86_64",
                    candidates=["kova:HEAD"],
                    sessions=1,
                    output_path=out_jsonl,
                )

            # 2. Workload directory exists, run_kova.sh exists, but run_rust.sh is missing -> FileNotFoundError.
            partial_dir = wroot / "suite" / "workloads" / "t1x-partial"
            partial_dir.mkdir(parents=True)
            kova_sh = partial_dir / "run_kova.sh"
            kova_sh.write_text("#!/usr/bin/env bash\necho chk-ok\n", encoding="utf-8")
            kova_sh.chmod(0o755)

            with self.assertRaises(FileNotFoundError):
                abba_main(
                    [
                        "--work-root",
                        str(wroot),
                        "--shard",
                        "t1x-partial-x86_64",
                        "--rounds",
                        "2",
                        "--langs",
                        "kova,rust",
                        "--mode",
                        "abba",
                        "--output",
                        str(out_jsonl),
                    ]
                )

            with self.assertRaises(FileNotFoundError):
                replay_trajectory_sessions(
                    work_root=wroot,
                    shard="t1x-partial-x86_64",
                    candidates=["kova:HEAD", "rust"],
                    sessions=1,
                    output_path=out_jsonl,
                    steps=[TrajectoryStep(step_id="step_0", step_index=0)],
                )

    def test_fail_closed_on_empty_stdout_checksum_in_abba_and_trajectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            silent_dir = wroot / "suite" / "workloads" / "t1x-silent"
            silent_dir.mkdir(parents=True)
            silent_sh = silent_dir / "run_kova.sh"
            silent_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            silent_sh.chmod(0o755)
            out_jsonl = wroot / "out" / "silent.jsonl"

            with self.assertRaises(RuntimeError):
                run_isolated_target(
                    work_root=wroot,
                    shard="t1x-silent",
                    target="kova:HEAD",
                    track="idiomatic",
                    pair_index=0,
                    leg="A",
                )

            with self.assertRaises(RuntimeError):
                replay_trajectory_sessions(
                    work_root=wroot,
                    shard="t1x-silent",
                    candidates=["kova:HEAD"],
                    sessions=1,
                    output_path=out_jsonl,
                    warmup_sessions=0,
                )


if __name__ == "__main__":
    unittest.main()
