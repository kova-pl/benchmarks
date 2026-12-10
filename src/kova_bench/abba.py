"""Co-scheduled mirror-symmetric ABBA schedule generator and isolated runner."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Union

from .telemetry import run_sampled_command
from .trajectory import (
    DEFAULT_TRAJECTORY_SEED,
    PREEMPTED_EXIT_CODE,
    replay_trajectory_sessions,
)


@dataclass
class SampleRecord:
    shard: str
    target: str
    track: str
    pair_index: int
    leg: str
    wall_ns: int
    max_rss_kib: int
    alloc_count: Optional[int] = None
    alloc_bytes: Optional[int] = None
    text_bytes: Optional[int] = None
    bss_bytes: Optional[int] = None
    checksum: str = ""
    simultaneous_tree_peak_rss_kib: Optional[Union[int, str]] = None
    simultaneous_tree_peak_pss_kib: Optional[Union[int, str]] = None
    os_read_bytes: Optional[Union[int, str]] = None
    os_write_bytes: Optional[Union[int, str]] = None
    allocated_disk_bytes: Optional[Union[int, str]] = None
    unique_inode_count: Optional[int] = None
    session_id: Optional[str] = None
    step_id: Optional[str] = None
    run_id: Optional[str] = None


def resolve_workload_dir(workloads_root: Path, shard: str) -> Path:
    """Map an arch-qualified shard ID (e.g. t0-compiler-build-x86_64) to its workload directory."""
    direct = workloads_root / shard
    if direct.is_dir():
        return direct
    stripped = re.sub(r"-(x86_64|aarch64|arm64|amd64)$", "", shard)
    return workloads_root / stripped


def build_candidates(
    langs: Sequence[str],
    anchor_base: str,
    anchor_prev: str,
    head_tag: str,
) -> List[str]:
    """Expand requested languages into distinct benchmark targets including Kova anchors."""
    seen: List[str] = []

    def add(item: str) -> None:
        if item and item not in seen:
            seen.append(item)

    if "kova" in langs:
        add(f"kova:{anchor_base}")
        if anchor_prev and anchor_prev != anchor_base:
            add(f"kova:{anchor_prev}")
        add(f"kova:{head_tag}")

    for lang in langs:
        if lang != "kova":
            add(lang)
    return seen


def generate_abba_schedule(candidates: Sequence[str], rounds: int) -> List[tuple[int, str, str]]:
    """Generate mirror-symmetric ABBA execution tuples (pair_index, leg, target)."""
    if not candidates:
        raise ValueError("Candidate target list must not be empty")
    if rounds < 1:
        raise ValueError("rounds must be >= 1")

    n = len(candidates)
    schedule: List[tuple[int, str, str]] = []
    full_pairs = rounds // 2

    for p in range(full_pairs):
        shift = p % n
        forward = list(candidates[shift:]) + list(candidates[:shift])
        backward = list(reversed(forward))
        for target in forward:
            schedule.append((p, "A", target))
        for target in backward:
            schedule.append((p, "B", target))

    if rounds % 2 == 1:
        shift = full_pairs % n
        tail = list(candidates[shift:]) + list(candidates[:shift])
        for target in tail:
            schedule.append((full_pairs, "A", target))

    return schedule


def _validate_candidate_entrypoints(wdir: Path, shard: str, candidates: Sequence[str]) -> None:
    if not wdir.is_dir():
        raise FileNotFoundError(f"Workload directory does not exist for shard {shard!r}: {wdir}")
    for target in candidates:
        lang, _, _ = target.partition(":")
        runner_script = wdir / f"run_{lang}.sh"
        if not runner_script.is_file():
            raise FileNotFoundError(
                f"Runner script missing for target {target!r} in shard {shard!r}: {runner_script}"
            )


def run_isolated_target(
    *,
    work_root: Path,
    shard: str,
    target: str,
    track: str,
    pair_index: int,
    leg: str,
    loadgen_ip: str = "",
    run_id: Optional[str] = None,
) -> SampleRecord:
    """Invoke a single target in a fresh child process and collect timing + tree telemetry."""
    lang, _, tag = target.partition(":")
    wdir = resolve_workload_dir(work_root / "suite" / "workloads", shard)
    if not wdir.is_dir():
        raise FileNotFoundError(f"Workload directory does not exist for shard {shard!r}: {wdir}")
    runner_script = wdir / f"run_{lang}.sh"
    if not runner_script.is_file():
        raise FileNotFoundError(
            f"Runner script missing for target {target!r} in shard {shard!r}: {runner_script}"
        )

    metrics_file = work_root / "work" / f"metrics_{shard}_{pair_index}_{leg}_{lang}.json"
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.unlink(missing_ok=True)

    env = os.environ.copy()
    env.update(
        {
            "BENCH_WORK_ROOT": str(work_root),
            "BENCH_SHARD": shard,
            "BENCH_LANG": lang,
            "BENCH_TAG": tag or "pinned",
            "BENCH_TRACK": track,
            "BENCH_LOADGEN_IP": loadgen_ip,
            "KOVA_BENCH_METRICS_JSON": str(metrics_file),
        }
    )
    if run_id:
        env["BENCH_RUN_ID"] = run_id

    cmd = ["/usr/bin/env", "bash", str(runner_script)]

    sampled = run_sampled_command(
        cmd,
        env=env,
        capture_stdout=True,
        capture_stderr=True,
        check=True,
    )
    wall_ns = sampled.wall_ns
    max_rss_kib = sampled.max_rss_kib

    det: Dict[str, Any] = {}
    if metrics_file.is_file():
        det = json.loads(metrics_file.read_text(encoding="utf-8"))
        wall_ns = int(det.get("wall_ns", wall_ns))
        max_rss_kib = int(det.get("max_rss_kib", max_rss_kib))
        metrics_file.unlink(missing_ok=True)

    stdout_lines = [ln.strip() for ln in sampled.stdout.splitlines() if ln.strip()]
    if not stdout_lines:
        raise RuntimeError(
            f"Runner script {runner_script} exited 0 with empty stdout (missing checksum line) for {shard}/{target}"
        )
    checksum = stdout_lines[-1]

    return SampleRecord(
        shard=shard,
        target=target,
        track=track,
        pair_index=pair_index,
        leg=leg,
        wall_ns=wall_ns,
        max_rss_kib=max_rss_kib,
        alloc_count=det.get("alloc_count"),
        alloc_bytes=det.get("alloc_bytes"),
        text_bytes=det.get("text_bytes"),
        bss_bytes=det.get("bss_bytes"),
        checksum=checksum,
        simultaneous_tree_peak_rss_kib=det.get(
            "simultaneous_tree_peak_rss_kib",
            sampled.simultaneous_tree_peak_rss_kib,
        ),
        simultaneous_tree_peak_pss_kib=det.get(
            "simultaneous_tree_peak_pss_kib",
            sampled.simultaneous_tree_peak_pss_kib,
        ),
        os_read_bytes=det.get("os_read_bytes", sampled.os_read_bytes),
        os_write_bytes=det.get("os_write_bytes", sampled.os_write_bytes),
        allocated_disk_bytes=det.get("allocated_disk_bytes", sampled.allocated_disk_bytes),
        unique_inode_count=det.get("unique_inode_count", sampled.unique_inode_count),
        run_id=run_id or None,
    )


def _load_completed_abba_pairs(
    output_path: Path,
    expected_counts_by_pair: Dict[int, int],
) -> Set[int]:
    if not output_path.is_file():
        return set()

    by_pair: Dict[int, List[str]] = defaultdict(list)
    pair_order: List[int] = []
    for raw_line in output_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip():
            continue
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        pidx = int(rec.get("pair_index", -1))
        if pidx < 0:
            continue
        if pidx not in by_pair:
            pair_order.append(pidx)
        by_pair[pidx].append(json.dumps(rec, sort_keys=True))

    completed: Set[int] = set()
    clean_lines: List[str] = []
    rewrite = False
    for pidx in pair_order:
        lines = by_pair[pidx]
        if len(lines) == expected_counts_by_pair.get(pidx, -1):
            completed.add(pidx)
            clean_lines.extend(lines)
        else:
            rewrite = True

    if rewrite:
        output_path.write_text(("\n".join(clean_lines) + "\n") if clean_lines else "", encoding="utf-8")
    return completed


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Execute ABBA or stateful trajectory shard samples.")
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--shard", required=True)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--langs", default="kova")
    parser.add_argument("--anchor-base", default="v0.4.3")
    parser.add_argument("--anchor-prev", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--track", default="idiomatic")
    parser.add_argument("--loadgen-ip", default="")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--mode", choices=["auto", "abba", "trajectory"], default="auto")
    parser.add_argument("--seed", type=int, default=DEFAULT_TRAJECTORY_SEED)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    eff_run_id: Optional[str] = args.run_id if args.run_id else None
    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    candidates = build_candidates(langs, args.anchor_base, args.anchor_prev, args.head)
    wdir = resolve_workload_dir(args.work_root / "suite" / "workloads", args.shard)
    _validate_candidate_entrypoints(wdir, args.shard, candidates)

    mode = args.mode
    if mode == "auto":
        mode = "trajectory" if (wdir / "trajectory.json").is_file() else "abba"

    if mode == "trajectory":
        return replay_trajectory_sessions(
            work_root=args.work_root,
            shard=args.shard,
            candidates=candidates,
            sessions=args.rounds,
            output_path=args.output,
            track=args.track,
            loadgen_ip=args.loadgen_ip,
            seed=args.seed,
            run_id=eff_run_id,
        )

    preempted_marker = args.work_root / "PREEMPTED"
    staging_pair = Path(f"{args.output}.pair.tmp")
    staging_pair.unlink(missing_ok=True)
    if preempted_marker.exists():
        return PREEMPTED_EXIT_CODE

    schedule = generate_abba_schedule(candidates, args.rounds)
    grouped_pairs: Dict[int, List[tuple[str, str]]] = defaultdict(list)
    pair_indices: List[int] = []
    for pair_idx, leg, target in schedule:
        if pair_idx not in grouped_pairs:
            pair_indices.append(pair_idx)
        grouped_pairs[pair_idx].append((leg, target))

    expected_counts = {p: len(items) for p, items in grouped_pairs.items()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    completed_pairs = _load_completed_abba_pairs(args.output, expected_counts)

    if not completed_pairs:
        for target in candidates:
            if preempted_marker.exists():
                return PREEMPTED_EXIT_CODE
            run_isolated_target(
                work_root=args.work_root,
                shard=args.shard,
                target=target,
                track=args.track,
                pair_index=-1,
                leg="warmup",
                loadgen_ip=args.loadgen_ip,
                run_id=eff_run_id,
            )

    for pair_idx in pair_indices:
        if pair_idx in completed_pairs:
            continue
        if preempted_marker.exists():
            staging_pair.unlink(missing_ok=True)
            return PREEMPTED_EXIT_CODE

        staged_lines: List[str] = []
        with staging_pair.open("w", encoding="utf-8") as st_fh:
            for leg, target in grouped_pairs[pair_idx]:
                if preempted_marker.exists():
                    break
                rec = run_isolated_target(
                    work_root=args.work_root,
                    shard=args.shard,
                    target=target,
                    track=args.track,
                    pair_index=pair_idx,
                    leg=leg,
                    loadgen_ip=args.loadgen_ip,
                    run_id=eff_run_id,
                )
                if preempted_marker.exists():
                    break
                line = json.dumps(asdict(rec), sort_keys=True)
                staged_lines.append(line)
                st_fh.write(line + "\n")
                st_fh.flush()

        if preempted_marker.exists() or len(staged_lines) != len(grouped_pairs[pair_idx]):
            staging_pair.unlink(missing_ok=True)
            return PREEMPTED_EXIT_CODE

        with args.output.open("a", encoding="utf-8") as out:
            for line in staged_lines:
                out.write(line + "\n")
            out.flush()
            os.fsync(out.fileno())
        staging_pair.unlink(missing_ok=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
