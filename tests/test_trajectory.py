import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import textwrap
import unittest

from kova_bench.abba import main as abba_main
from kova_bench.trajectory import (
    PREEMPTED_EXIT_CODE,
    TrajectorySessionRecord,
    naive_iid_bootstrap_ci,
    replay_trajectory_sessions,
    session_block_bootstrap,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_SCRIPT = REPO_ROOT / "scripts" / "vm_worker_shard.sh"


class TestTrajectory(unittest.TestCase):
    def test_session_block_bootstrap_calibrates_wider_ci_under_positive_autocorrelation(self) -> None:
        # 14 sessions x 8 steps per session with strong intra-session random effects
        # (e.g. persistent daemon/JIT/page-cache warmth shared across steps within a session).
        rng = random.Random(20261210)
        num_sessions = 14
        steps_per_session = 8

        base_blocks = []
        exp_blocks = []
        records = []
        for s_idx in range(num_sessions):
            b_session_offset = rng.gauss(0.0, 140.0)
            e_session_offset = rng.gauss(0.0, 140.0)
            b_steps = []
            e_steps = []
            for k in range(steps_per_session):
                b_val = max(100.0, 1000.0 + b_session_offset + rng.gauss(0.0, 12.0))
                e_val = max(100.0, 1060.0 + e_session_offset + rng.gauss(0.0, 12.0))
                b_steps.append(b_val)
                e_steps.append(e_val)
                records.append(
                    TrajectorySessionRecord(
                        shard="t0b-incremental-x86_64",
                        target="kova:v0.4.3",
                        track="idiomatic",
                        session_id=f"s{s_idx:03d}-base",
                        session_round=s_idx,
                        step_id=f"step_{k}",
                        step_index=k,
                        wall_ns=int(b_val),
                        max_rss_kib=1024,
                    )
                )
                records.append(
                    TrajectorySessionRecord(
                        shard="t0b-incremental-x86_64",
                        target="kova:HEAD",
                        track="idiomatic",
                        session_id=f"s{s_idx:03d}-exp",
                        session_round=s_idx,
                        step_id=f"step_{k}",
                        step_index=k,
                        wall_ns=int(e_val),
                        max_rss_kib=1024,
                    )
                )
            base_blocks.append(b_steps)
            exp_blocks.append(e_steps)

        flat_base = [x for blk in base_blocks for x in blk]
        flat_exp = [x for blk in exp_blocks for x in blk]
        iid_low, iid_high = naive_iid_bootstrap_ci(
            flat_base,
            flat_exp,
            iterations=2000,
            seed=20261210,
        )
        block_comp = session_block_bootstrap(
            records,
            shard="t0b-incremental-x86_64",
            baseline_target="kova:v0.4.3",
            experiment_target="kova:HEAD",
            iterations=2000,
            seed=20261210,
        )

        iid_width = iid_high - iid_low
        block_width = block_comp.ci95_high_pct - block_comp.ci95_low_pct
        self.assertEqual(block_comp.iterations, 2000)
        self.assertEqual(block_comp.sessions_base, num_sessions)
        self.assertEqual(block_comp.n_base, num_sessions * steps_per_session)
        self.assertFalse(block_comp.tail_quantiles_descriptive_only)
        self.assertIsNone(block_comp.tail_guard_reason)
        # With 8 positively correlated steps per session, block bootstrap 95% CI must be
        # substantially wider (~sqrt(8)x) than naive i.i.d. resampling.
        self.assertGreater(block_width, iid_width * 2.0)

    def test_low_sample_tail_latency_guard_prevents_false_circuit_breaking(self) -> None:
        # Case A: n < 20 (6 sessions x 2 steps = 12 samples) with a huge single-step p99 spike,
        # while median/mean stay healthy -> tail_quantiles_descriptive_only=True ("low_sample_count")
        # and status must NOT become "regression".
        low_n_base = [[1000.0, 1005.0] for _ in range(6)]
        low_n_exp = [[995.0, 1002.0] for _ in range(5)] + [[998.0, 4200.0]]
        comp_low_n = session_block_bootstrap(
            base_blocks=low_n_base,
            exp_blocks=low_n_exp,
            iterations=2000,
            seed=20261210,
        )
        self.assertTrue(comp_low_n.tail_quantiles_descriptive_only)
        self.assertEqual(comp_low_n.tail_guard_reason, "low_sample_count")
        self.assertGreater(comp_low_n.p99_ns, 3000.0)
        self.assertNotEqual(comp_low_n.status, "regression")

        # Case B: n >= 20 (5 sessions x 5 steps = 25 samples), but distinct sessions < 10
        # -> tail_quantiles_descriptive_only=True ("low_session_blocks") and no tail circuit-break.
        low_sess_base = [[1000.0, 1002.0, 998.0, 1001.0, 999.0] for _ in range(5)]
        low_sess_exp = [[999.0, 1001.0, 997.0, 1000.0, 998.0] for _ in range(4)] + [
            [1000.0, 1001.0, 999.0, 1000.0, 3900.0]
        ]
        comp_low_sess = session_block_bootstrap(
            base_blocks=low_sess_base,
            exp_blocks=low_sess_exp,
            iterations=2000,
            seed=20261210,
        )
        self.assertTrue(comp_low_sess.tail_quantiles_descriptive_only)
        self.assertEqual(comp_low_sess.tail_guard_reason, "low_session_blocks")
        self.assertNotEqual(comp_low_sess.status, "regression")

    def test_spot_preemption_mid_session_discards_half_session_and_resumes_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wroot = Path(tmp)
            (wroot / "BOOTSTRAP_READY").write_text("ok\n", encoding="utf-8")
            (wroot / "suite" / "src").mkdir(parents=True)
            (wroot / "suite" / "src" / "kova_bench").symlink_to(REPO_ROOT / "src" / "kova_bench")
            shard_dir = wroot / "suite" / "workloads" / "t0b-edit-traj"
            shard_dir.mkdir(parents=True)

            # 4-step stateful trajectory where workspace state persists from step_0 -> step_3.
            traj_spec = {
                "seed": 20261210,
                "warmup_sessions": 1,
                "steps": [
                    {"step_id": "step_0_cold", "action": "cold"},
                    {"step_id": "step_1_leaf", "action": "leaf"},
                    {"step_id": "step_2_sig", "action": "sig"},
                    {"step_id": "step_3_noop", "action": "noop"},
                ],
            }
            (shard_dir / "trajectory.json").write_text(json.dumps(traj_spec, indent=2), encoding="utf-8")

            # Runner verifies stateful workspace carryover across steps 0..3 AND triggers PREEMPTED
            # during session round 1 at step index 2 (step 2 of 4, 0-based index 1 or 2).
            trigger_once_flag = wroot / "TRIGGER_PREEMPT_ONCE"
            trigger_once_flag.write_text("arm\n", encoding="utf-8")

            runner_sh = textwrap.dedent(
                """\
                #!/usr/bin/env bash
                set -euo pipefail
                STATE_FILE="${BENCH_SESSION_WORKSPACE}/history.txt"
                printf '%s\\n' "${BENCH_STEP_ID}" >> "${STATE_FILE}"
                LINE_COUNT="$(wc -l < "${STATE_FILE}" | tr -d ' ')"
                EXPECTED_LINES=$((BENCH_STEP_INDEX + 1))
                if [[ "${LINE_COUNT}" -ne "${EXPECTED_LINES}" ]]; then
                  echo "Stateful workspace mismatch: got ${LINE_COUNT}, expected ${EXPECTED_LINES}" >&2
                  exit 1
                fi

                # Trigger Spot preemption mid-session during measured round 1, step 2 of 4 (step_index == 1).
                if [[ "${BENCH_IS_WARMUP}" == "0" && "${BENCH_SESSION_ROUND}" == "1" && "${BENCH_STEP_INDEX}" == "1" ]]; then
                  if [[ -f "${BENCH_WORK_ROOT}/TRIGGER_PREEMPT_ONCE" ]]; then
                    rm -f "${BENCH_WORK_ROOT}/TRIGGER_PREEMPT_ONCE"
                    touch "${BENCH_WORK_ROOT}/PREEMPTED"
                  fi
                fi

                printf '{"wall_ns": %d, "alloc_count": 2, "alloc_bytes": 128}\\n' "$((100000 + BENCH_STEP_INDEX * 5000))" > "${KOVA_BENCH_METRICS_JSON}"
                printf 'chk-%s-%s\\n' "${BENCH_LANG}" "${BENCH_STEP_INDEX}"
                """
            )
            for lang in ("kova", "rust"):
                p = shard_dir / f"run_{lang}.sh"
                p.write_text(runner_sh, encoding="utf-8")
                p.chmod(0o755)

            out_jsonl = wroot / "out" / "t0b-edit-traj-x86_64.jsonl"

            # Attempt 1 via vm_worker_shard.sh (auto-detects trajectory.json): preempts during round 1!
            proc1 = subprocess.run(
                [
                    "/bin/bash",
                    str(WORKER_SCRIPT),
                    "--work-root",
                    str(wroot),
                    "--shard",
                    "t0b-edit-traj-x86_64",
                    "--rounds",
                    "3",
                    "--langs",
                    "kova,rust",
                    "--anchor-base",
                    "v0.4.3",
                    "--head",
                    "HEAD",
                    "--seed",
                    "20261210",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc1.returncode, PREEMPTED_EXIT_CODE, msg=proc1.stderr)
            self.assertFalse(Path(f"{out_jsonl}.session.tmp").exists())

            # Inspect committed records after preemption:
            # Round 0 had 3 targets (kova:v0.4.3, kova:HEAD, rust), each 4 steps = 12 records.
            # Round 1 may have 0, 1, or 2 complete 4-step target sessions committed BEFORE the
            # target that hit PREEMPTED at step_index==1, and ZERO partial (<4 step) sessions!
            committed_after_preempt = [
                json.loads(line) for line in out_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()
            ]
            self.assertTrue(all(not r["is_warmup"] for r in committed_after_preempt))
            self.assertGreaterEqual(len(committed_after_preempt), 12)
            self.assertEqual(len(committed_after_preempt) % 4, 0)

            by_sess_partial = {}
            for r in committed_after_preempt:
                by_sess_partial.setdefault((r["target"], r["session_id"]), []).append(r["step_index"])
            for steps_seen in by_sess_partial.values():
                self.assertEqual(steps_seen, [0, 1, 2, 3])

            # Clear PREEMPTED marker (replacement Spot VM retry) and resume via abba_main / worker script!
            (wroot / "PREEMPTED").unlink()
            rc_resume = abba_main(
                [
                    "--work-root",
                    str(wroot),
                    "--shard",
                    "t0b-edit-traj-x86_64",
                    "--rounds",
                    "3",
                    "--langs",
                    "kova,rust",
                    "--anchor-base",
                    "v0.4.3",
                    "--head",
                    "HEAD",
                    "--seed",
                    "20261210",
                    "--output",
                    str(out_jsonl),
                ]
            )
            self.assertEqual(rc_resume, 0)

            final_rows = [
                json.loads(line) for line in out_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()
            ]
            # 3 targets (kova:v0.4.3, kova:HEAD, rust) * 3 rounds * 4 steps = 36 exact records, zero duplicates!
            self.assertEqual(len(final_rows), 36)
            final_by_sess = {}
            for r in final_rows:
                final_by_sess.setdefault((r["target"], r["session_id"]), []).append(r["step_index"])
            self.assertEqual(len(final_by_sess), 9)
            for steps_seen in final_by_sess.values():
                self.assertEqual(steps_seen, [0, 1, 2, 3])

            # Idempotent re-run on already complete output adds zero duplicate rows.
            rc_idem = replay_trajectory_sessions(
                work_root=wroot,
                shard="t0b-edit-traj-x86_64",
                candidates=["kova:v0.4.3", "kova:HEAD", "rust"],
                sessions=3,
                output_path=out_jsonl,
                seed=20261210,
            )
            self.assertEqual(rc_idem, 0)
            self.assertEqual(len(out_jsonl.read_text(encoding="utf-8").splitlines()), 36)


if __name__ == "__main__":
    unittest.main()
