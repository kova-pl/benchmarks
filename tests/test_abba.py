from collections import Counter
import json
from pathlib import Path
import tempfile
import unittest

from kovar_bench.abba import build_candidates, generate_abba_schedule, main as abba_main


class TestAbba(unittest.TestCase):
    def test_build_candidates_deduplicates_anchors(self) -> None:
        cands = build_candidates(["kovar", "rust", "zig"], "v0.4.3", "v0.4.3", "HEAD")
        self.assertEqual(cands, ["kovar:v0.4.3", "kovar:HEAD", "rust", "zig"])

    def test_mirror_symmetry_cancels_linear_drift(self) -> None:
        cands = ["kovar:v0.4.3", "kovar:v0.4.4", "kovar:HEAD"]
        sched = generate_abba_schedule(cands, rounds=6)
        counts = Counter(target for _, _, target in sched)
        self.assertEqual(counts["kovar:v0.4.3"], 6)
        self.assertEqual(counts["kovar:v0.4.4"], 6)
        self.assertEqual(counts["kovar:HEAD"], 6)

        # Under a purely linear time drift t = step_index, every target in an even-round
        # ABBA schedule has the exact same mean execution position!
        positions = {c: [] for c in cands}
        for idx, (_, _, target) in enumerate(sched):
            positions[target].append(idx)
        means = {c: sum(pos) / len(pos) for c, pos in positions.items()}
        self.assertAlmostEqual(means["kovar:v0.4.3"], means["kovar:HEAD"], places=9)
        self.assertAlmostEqual(means["kovar:v0.4.4"], means["kovar:HEAD"], places=9)

    def test_end_to_end_abba_custom_workload_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            shard_dir = wroot / "suite" / "workloads" / "t1a-modal-alloc-x86_64"
            shard_dir.mkdir(parents=True)
            script = shard_dir / "run_kovar.sh"
            script.write_text(
                '#!/usr/bin/env bash\n'
                'printf \'{"wall_ns": 100000, "alloc_count": 8, "alloc_bytes": 512}\\n\' > "${KOVAR_BENCH_METRICS_JSON}"\n'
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
                    "kovar",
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
