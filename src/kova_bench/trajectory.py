"""Stateful multi-step edit trajectory replay engine and Session-Block Bootstrap analyzer."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .stats import compare_resource_samples, evaluate_deterministic_alerts, filter_numeric_samples
from .telemetry import measure_directory_footprint, run_sampled_command

DEFAULT_TRAJECTORY_SEED = 20261210
DEFAULT_BOOTSTRAP_ITERATIONS = 2000
MIN_TAIL_SAMPLES = 20
MIN_TAIL_SESSION_BLOCKS = 10
PREEMPTED_EXIT_CODE = 75


class SpotPreemptedError(RuntimeError):
    """Raised when Spot VM preemption marker is detected mid-session."""


@dataclass(frozen=True)
class TrajectoryStep:
    step_id: str
    step_index: int = 0
    action: str = ""
    edit_cmd: Optional[Tuple[str, ...]] = None
    file_edits: Optional[Dict[str, str]] = None
    env: Optional[Dict[str, str]] = None
    expected_checksum: Optional[str] = None
    description: str = ""


@dataclass
class TrajectorySessionRecord:
    shard: str
    target: str
    track: str
    session_id: str
    session_round: int
    step_id: str
    step_index: int
    wall_ns: int
    max_rss_kib: int
    is_warmup: bool = False
    pair_index: int = 0
    leg: str = "trajectory"
    alloc_count: Optional[int] = None
    alloc_bytes: Optional[int] = None
    text_bytes: Optional[int] = None
    bss_bytes: Optional[int] = None
    simultaneous_tree_peak_rss_kib: Optional[Union[int, str]] = None
    simultaneous_tree_peak_pss_kib: Optional[Union[int, str]] = None
    os_read_bytes: Optional[Union[int, str]] = None
    os_write_bytes: Optional[Union[int, str]] = None
    allocated_disk_bytes: Optional[Union[int, str]] = None
    unique_inode_count: Optional[int] = None
    checksum: str = ""
    run_id: Optional[str] = None


@dataclass(frozen=True)
class BootstrapComparison:
    shard: str
    baseline_target: str
    experiment_target: str
    n_base: int
    n_exp: int
    sessions_base: int
    sessions_exp: int
    iterations: int
    seed: int
    median_base_ns: float
    median_exp_ns: float
    normalized_speedup: float
    mean_delta_pct: float
    median_delta_pct: float
    ci95_low_pct: float
    ci95_high_pct: float
    p_one_sided: float
    p95_base_ns: float
    p95_exp_ns: float
    p99_base_ns: float
    p99_exp_ns: float
    p95_ns: float
    p99_ns: float
    tail_delta_p99_pct: float
    tail_quantiles_descriptive_only: bool
    tail_guard_reason: Optional[str] = None
    p_adjusted: float = 1.0
    deterministic_alerts: Tuple[str, ...] = ()
    resource_alerts: Tuple[str, ...] = ()
    status: str = "ok"


def _resolve_workload_dir(workloads_root: Path, shard: str) -> Path:
    direct = workloads_root / shard
    if direct.is_dir():
        return direct
    stripped = re.sub(r"-(x86_64|aarch64|arm64|amd64)$", "", shard)
    return workloads_root / stripped


def _sanitize_token(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def load_trajectory_steps(
    spec_path: Path,
) -> Tuple[List[TrajectoryStep], Dict[str, Any]]:
    """Parse trajectory.json into ordered TrajectoryStep items and top-level metadata."""
    raw = json.loads(spec_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        step_entries = raw
        meta: Dict[str, Any] = {}
    elif isinstance(raw, dict):
        step_entries = list(raw.get("steps", []))
        meta = {k: v for k, v in raw.items() if k != "steps"}
    else:
        raise ValueError(f"Invalid trajectory specification in {spec_path}")

    if not step_entries:
        raise ValueError(f"Trajectory specification {spec_path} contains zero steps")

    steps: List[TrajectoryStep] = []
    for idx, item in enumerate(step_entries):
        if isinstance(item, str):
            steps.append(TrajectoryStep(step_id=item, step_index=idx, action=item))
            continue
        step_id = str(item.get("step_id") or item.get("id") or f"step_{idx}")
        edit_cmd_raw = item.get("edit_cmd")
        edit_cmd = tuple(str(x) for x in edit_cmd_raw) if edit_cmd_raw else None
        file_edits = (
            {str(k): str(v) for k, v in item["file_edits"].items()}
            if item.get("file_edits")
            else None
        )
        env_map = (
            {str(k): str(v) for k, v in item["env"].items()}
            if item.get("env")
            else None
        )
        exp_chk = str(item["expected_checksum"]) if item.get("expected_checksum") is not None else None
        steps.append(
            TrajectoryStep(
                step_id=step_id,
                step_index=int(item.get("step_index", idx)),
                action=str(item.get("action", step_id)),
                edit_cmd=edit_cmd,
                file_edits=file_edits,
                env=env_map,
                expected_checksum=exp_chk,
                description=str(item.get("description", "")),
            )
        )
    return steps, meta


def generate_interleaved_session_schedule(
    candidates: Sequence[str],
    sessions: int,
    *,
    seed: int = DEFAULT_TRAJECTORY_SEED,
    warmup_sessions: int = 1,
) -> List[Tuple[bool, int, str, str]]:
    """Build deterministic PRNG-interleaved session tuples: (is_warmup, round_idx, session_id, target).

    Each tuple represents an entire multi-step session (step_0..step_k) executed atomically
    for a single target before switching to the next target.
    """
    if not candidates:
        raise ValueError("candidates must not be empty")
    if sessions < 1:
        raise ValueError("sessions must be >= 1")
    if warmup_sessions < 0:
        raise ValueError("warmup_sessions must be >= 0")

    rng = random.Random(seed)
    schedule: List[Tuple[bool, int, str, str]] = []

    for w_idx in range(warmup_sessions):
        for target in candidates:
            sid = f"warmup-{w_idx:02d}-{_sanitize_token(target)}"
            schedule.append((True, -1 - w_idx, sid, target))

    for r_idx in range(sessions):
        order = list(candidates)
        rng.shuffle(order)
        for target in order:
            sid = f"s{r_idx:04d}-{_sanitize_token(target)}"
            schedule.append((False, r_idx, sid, target))

    return schedule


def _load_committed_sessions(
    output_path: Path,
    expected_steps_per_session: int,
) -> Set[Tuple[str, str]]:
    """Inspect existing committed JSONL and return completed (target, session_id) keys.

    If any corrupt or incomplete session tail exists, rewrites output_path cleanly
    with only verified complete non-warmup sessions.
    """
    if not output_path.is_file():
        return set()

    by_session: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    order_keys: List[Tuple[str, str]] = []

    for raw_line in output_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip():
            continue
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if rec.get("is_warmup"):
            continue
        key = (str(rec.get("target", "")), str(rec.get("session_id", "")))
        if not key[0] or not key[1]:
            continue
        if key not in by_session:
            order_keys.append(key)
        by_session[key].append(json.dumps(rec, sort_keys=True))

    completed: Set[Tuple[str, str]] = set()
    clean_lines: List[str] = []
    needs_rewrite = False

    for key in order_keys:
        lines = by_session[key]
        if len(lines) == expected_steps_per_session:
            completed.add(key)
            clean_lines.extend(lines)
        else:
            needs_rewrite = True

    if needs_rewrite:
        content = ("\n".join(clean_lines) + "\n") if clean_lines else ""
        output_path.write_text(content, encoding="utf-8")

    return completed


def _is_preempted(work_root: Path) -> bool:
    return (work_root / "PREEMPTED").exists()


def replay_trajectory_sessions(
    *,
    work_root: Path,
    shard: str,
    candidates: Sequence[str],
    sessions: int,
    output_path: Path,
    track: str = "idiomatic",
    loadgen_ip: str = "",
    steps: Optional[Sequence[TrajectoryStep]] = None,
    seed: int = DEFAULT_TRAJECTORY_SEED,
    warmup_sessions: Optional[int] = None,
    interval_ms: float = 2.0,
    run_id: Optional[str] = None,
) -> int:
    """Execute stateful multi-step edit sessions with atomic per-session commit & preemption rollback.

    Returns 0 when all scheduled sessions are committed, or PREEMPTED_EXIT_CODE (75) if
    Spot preemption was detected mid-run (leaving zero partial session records in output_path).
    """
    wdir = _resolve_workload_dir(work_root / "suite" / "workloads", shard)
    if not wdir.is_dir():
        raise FileNotFoundError(f"Workload directory does not exist for shard {shard!r}: {wdir}")
    for cand in candidates:
        c_lang, _, _ = cand.partition(":")
        c_runner = wdir / f"run_{c_lang}.sh"
        if not c_runner.is_file():
            raise FileNotFoundError(
                f"Runner script missing for target {cand!r} in shard {shard!r}: {c_runner}"
            )

    spec_meta: Dict[str, Any] = {}
    if steps is None:
        spec_file = wdir / "trajectory.json"
        if spec_file.is_file():
            loaded_steps, spec_meta = load_trajectory_steps(spec_file)
            step_list = loaded_steps
        else:
            step_list = [TrajectoryStep(step_id="step_0", step_index=0, action="default")]
    else:
        step_list = list(steps)

    if not step_list:
        raise ValueError("steps must not be empty")

    eff_run_id: Optional[str] = run_id if run_id else None
    eff_seed = int(spec_meta.get("seed", seed)) if seed == DEFAULT_TRAJECTORY_SEED and "seed" in spec_meta else int(seed)
    eff_warmup = (
        int(spec_meta.get("warmup_sessions", 1))
        if warmup_sessions is None
        else int(warmup_sessions)
    )

    staging_path = Path(f"{output_path}.session.tmp")
    staging_path.unlink(missing_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if _is_preempted(work_root):
        return PREEMPTED_EXIT_CODE

    completed_keys = _load_committed_sessions(output_path, expected_steps_per_session=len(step_list))
    # Skip redundant warmup rounds when resuming an already partially committed shard.
    active_warmup = 0 if completed_keys else eff_warmup
    schedule = generate_interleaved_session_schedule(
        candidates,
        sessions,
        seed=eff_seed,
        warmup_sessions=active_warmup,
    )

    setup_cmd = spec_meta.get("setup_cmd")
    template_subdir = wdir / "workspace"

    for is_warmup, round_idx, session_id, target in schedule:
        if not is_warmup and (target, session_id) in completed_keys:
            continue

        if _is_preempted(work_root):
            staging_path.unlink(missing_ok=True)
            return PREEMPTED_EXIT_CODE

        lang, _, tag = target.partition(":")
        runner_script = wdir / f"run_{lang}.sh"
        if not runner_script.is_file():
            raise FileNotFoundError(
                f"Runner script missing for target {target!r} in shard {shard!r}: {runner_script}"
            )

        session_root = work_root / "work" / "trajectory" / f"{_sanitize_token(shard)}_{session_id}"
        session_ws = session_root / "ws"
        session_cache = session_root / "cache"
        shutil.rmtree(session_root, ignore_errors=True)
        session_ws.mkdir(parents=True, exist_ok=True)
        session_cache.mkdir(parents=True, exist_ok=True)

        if template_subdir.is_dir():
            shutil.copytree(template_subdir, session_ws, dirs_exist_ok=True)

        base_env = os.environ.copy()
        base_env.update(
            {
                "BENCH_WORK_ROOT": str(work_root),
                "BENCH_SHARD": shard,
                "BENCH_LANG": lang,
                "BENCH_TAG": tag or "pinned",
                "BENCH_TRACK": track,
                "BENCH_LOADGEN_IP": loadgen_ip,
                "BENCH_MODE": "trajectory",
                "BENCH_SESSION_ID": session_id,
                "BENCH_SESSION_ROUND": str(round_idx),
                "BENCH_SESSION_WORKSPACE": str(session_ws),
                "BENCH_SESSION_CACHE_DIR": str(session_cache),
                "BENCH_CACHE_DIR": str(session_cache),
                "KOVA_CACHE_DIR": str(session_cache),
                "KEEL_CACHE_DIR": str(session_cache),
                "KEEL_GLOBAL_CACHE_DIR": str(session_cache),
                "BENCH_IS_WARMUP": "1" if is_warmup else "0",
            }
        )
        if eff_run_id:
            base_env["BENCH_RUN_ID"] = eff_run_id

        preempted_mid_session = False
        try:
            if setup_cmd:
                subprocess.run(
                    [str(x) for x in setup_cmd],
                    cwd=str(session_ws),
                    env=base_env,
                    check=True,
                    capture_output=True,
                    text=True,
                )

            staged_lines: List[str] = []
            staging_fh = None if is_warmup else staging_path.open("w", encoding="utf-8")
            try:
                for step in step_list:
                    if _is_preempted(work_root):
                        preempted_mid_session = True
                        break

                    if step.file_edits:
                        for rel_path, content in step.file_edits.items():
                            dest_file = session_ws / rel_path
                            dest_file.parent.mkdir(parents=True, exist_ok=True)
                            dest_file.write_text(content, encoding="utf-8")

                    step_env = dict(base_env)
                    if step.env:
                        step_env.update(step.env)

                    metrics_file = session_root / f"metrics_{step.step_index}_{_sanitize_token(step.step_id)}.json"
                    metrics_file.unlink(missing_ok=True)
                    step_env.update(
                        {
                            "BENCH_STEP_ID": step.step_id,
                            "BENCH_STEP_INDEX": str(step.step_index),
                            "BENCH_STEP_ACTION": step.action,
                            "KOVA_BENCH_METRICS_JSON": str(metrics_file),
                        }
                    )

                    if step.edit_cmd:
                        subprocess.run(
                            list(step.edit_cmd),
                            cwd=str(session_ws),
                            env=step_env,
                            check=True,
                            capture_output=True,
                            text=True,
                        )

                    cmd = ["/usr/bin/env", "bash", str(runner_script)]

                    sampled = run_sampled_command(
                        cmd,
                        cwd=str(wdir),
                        env=step_env,
                        interval_ms=interval_ms,
                        footprint_paths=[session_cache, session_ws],
                        capture_stdout=True,
                        capture_stderr=True,
                        check=True,
                    )

                    if _is_preempted(work_root):
                        preempted_mid_session = True
                        break

                    det: Dict[str, Any] = {}
                    if metrics_file.is_file():
                        det = json.loads(metrics_file.read_text(encoding="utf-8"))
                        metrics_file.unlink(missing_ok=True)

                    wall_ns = int(det.get("wall_ns", sampled.wall_ns))
                    max_rss_kib = int(det.get("max_rss_kib", sampled.max_rss_kib))
                    footprint = measure_directory_footprint([session_cache, session_ws])

                    stdout_lines = [ln.strip() for ln in sampled.stdout.splitlines() if ln.strip()]
                    if not stdout_lines:
                        raise RuntimeError(
                            f"Runner script {runner_script} exited 0 with empty stdout (missing checksum line) "
                            f"at {shard}/{target}/{session_id}/{step.step_id}"
                        )
                    checksum = stdout_lines[-1]
                    if step.expected_checksum is not None and checksum != step.expected_checksum:
                        raise RuntimeError(
                            f"Trajectory checksum mismatch at {shard}/{target}/{session_id}/{step.step_id}: "
                            f"got {checksum!r}, expected {step.expected_checksum!r}"
                        )

                    rec = TrajectorySessionRecord(
                        shard=shard,
                        target=target,
                        track=track,
                        session_id=session_id,
                        session_round=round_idx,
                        step_id=step.step_id,
                        step_index=step.step_index,
                        wall_ns=wall_ns,
                        max_rss_kib=max_rss_kib,
                        is_warmup=is_warmup,
                        pair_index=max(0, round_idx),
                        leg=step.step_id,
                        alloc_count=det.get("alloc_count"),
                        alloc_bytes=det.get("alloc_bytes"),
                        text_bytes=det.get("text_bytes"),
                        bss_bytes=det.get("bss_bytes"),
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
                        allocated_disk_bytes=det.get(
                            "allocated_disk_bytes",
                            footprint.allocated_disk_bytes,
                        ),
                        unique_inode_count=det.get(
                            "unique_inode_count",
                            footprint.unique_inode_count,
                        ),
                        checksum=checksum,
                        run_id=eff_run_id,
                    )

                    if not is_warmup and staging_fh is not None:
                        line = json.dumps(asdict(rec), sort_keys=True)
                        staged_lines.append(line)
                        staging_fh.write(line + "\n")
                        staging_fh.flush()
            finally:
                if staging_fh is not None:
                    staging_fh.close()

            if preempted_mid_session or _is_preempted(work_root):
                staging_path.unlink(missing_ok=True)
                return PREEMPTED_EXIT_CODE

            if not is_warmup and len(staged_lines) == len(step_list):
                with output_path.open("a", encoding="utf-8") as committed_fh:
                    for line in staged_lines:
                        committed_fh.write(line + "\n")
                    committed_fh.flush()
                    os.fsync(committed_fh.fileno())
                staging_path.unlink(missing_ok=True)
                completed_keys.add((target, session_id))
        finally:
            shutil.rmtree(session_root, ignore_errors=True)

    staging_path.unlink(missing_ok=True)
    return 0


def _quantile_linear(sorted_vals: Sequence[float], q: float) -> float:
    """Compute linear-interpolated quantile for 0 <= q <= 1 on pre-sorted values."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _extract_session_blocks(
    records: Sequence[Union[TrajectorySessionRecord, Mapping[str, Any]]],
    target: Optional[str] = None,
) -> Tuple[List[List[float]], Dict[str, List[object]], Dict[str, List[object]]]:
    """Group non-warmup wall_ns observations by session_id for a target."""
    blocks_by_id: Dict[str, List[float]] = defaultdict(list)
    det_lists: Dict[str, List[object]] = defaultdict(list)
    res_lists: Dict[str, List[object]] = defaultdict(list)

    for idx, item in enumerate(records):
        data = asdict(item) if hasattr(item, "__dataclass_fields__") else dict(item)
        if data.get("is_warmup"):
            continue
        if target is not None and data.get("target") != target:
            continue
        sid = str(data.get("session_id") or f"pair_{data.get('pair_index', idx)}")
        blocks_by_id[sid].append(float(data["wall_ns"]))

        for dkey in (
            "alloc_count",
            "alloc_bytes",
            "text_bytes",
            "bss_bytes",
            "allocated_disk_bytes",
            "unique_inode_count",
        ):
            if data.get(dkey) is not None:
                det_lists[dkey].append(data[dkey])
        for rkey in (
            "simultaneous_tree_peak_rss_kib",
            "simultaneous_tree_peak_pss_kib",
            "os_write_bytes",
        ):
            if data.get(rkey) is not None:
                res_lists[rkey].append(data[rkey])

    ordered_blocks = [blocks_by_id[k] for k in sorted(blocks_by_id)]
    return ordered_blocks, det_lists, res_lists


def naive_iid_bootstrap_ci(
    base_ns: Sequence[float],
    exp_ns: Sequence[float],
    *,
    iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    seed: int = DEFAULT_TRAJECTORY_SEED,
) -> Tuple[float, float]:
    """Reference i.i.d. sample-level bootstrap 95% CI (ignores intra-session autocorrelation)."""
    if not base_ns or not exp_ns:
        raise ValueError("base_ns and exp_ns must be non-empty")
    rng = random.Random(seed)
    n1, n2 = len(base_ns), len(exp_ns)
    deltas: List[float] = []
    for _ in range(iterations):
        mb = statistics.fmean(rng.choices(base_ns, k=n1))
        me = statistics.fmean(rng.choices(exp_ns, k=n2))
        deltas.append(((me - mb) / mb) * 100.0 if mb > 0 else 0.0)
    deltas.sort()
    return round(_quantile_linear(deltas, 0.025), 3), round(_quantile_linear(deltas, 0.975), 3)


def session_block_bootstrap(
    records: Optional[Sequence[Union[TrajectorySessionRecord, Mapping[str, Any]]]] = None,
    *,
    shard: str = "trajectory",
    baseline_target: str = "kova:v0.4.3",
    experiment_target: str = "kova:HEAD",
    base_blocks: Optional[Sequence[Sequence[float]]] = None,
    exp_blocks: Optional[Sequence[Sequence[float]]] = None,
    iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    seed: int = DEFAULT_TRAJECTORY_SEED,
    alpha: float = 0.01,
    min_regression_pct: float = 3.0,
    det_threshold_pct: float = 0.5,
    tail_regression_threshold_pct: Optional[float] = 25.0,
) -> BootstrapComparison:
    """Resample entire session_id blocks with replacement to preserve intra-session step correlation."""
    if iterations < 100:
        raise ValueError("iterations must be >= 100")

    det_base_avg: Dict[str, object] = {}
    det_exp_avg: Dict[str, object] = {}
    res_base: Dict[str, List[object]] = {}
    res_exp: Dict[str, List[object]] = {}

    if base_blocks is not None and exp_blocks is not None:
        b_blocks = [list(map(float, blk)) for blk in base_blocks if blk]
        e_blocks = [list(map(float, blk)) for blk in exp_blocks if blk]
    elif records is not None:
        b_blocks, det_b_lists, res_base = _extract_session_blocks(records, target=baseline_target)
        e_blocks, det_e_lists, res_exp = _extract_session_blocks(records, target=experiment_target)
        for k, vals in det_b_lists.items():
            nums = filter_numeric_samples(vals)
            det_base_avg[k] = (sum(nums) / len(nums)) if nums else "unsupported"
        for k, vals in det_e_lists.items():
            nums = filter_numeric_samples(vals)
            det_exp_avg[k] = (sum(nums) / len(nums)) if nums else "unsupported"
    else:
        raise ValueError("Provide either records or both base_blocks and exp_blocks")

    if len(b_blocks) < 2 or len(e_blocks) < 2:
        raise ValueError("Session-block bootstrap requires at least 2 session blocks per target")

    flat_base = [x for blk in b_blocks for x in blk]
    flat_exp = [x for blk in e_blocks for x in blk]
    n_base = len(flat_base)
    n_exp = len(flat_exp)
    s_base = len(b_blocks)
    s_exp = len(e_blocks)

    mean_base = statistics.fmean(flat_base)
    mean_exp = statistics.fmean(flat_exp)
    med_base = statistics.median(flat_base)
    med_exp = statistics.median(flat_exp)

    mean_delta_pct = ((mean_exp - mean_base) / mean_base) * 100.0 if mean_base > 0 else 0.0
    median_delta_pct = ((med_exp - med_base) / med_base) * 100.0 if med_base > 0 else 0.0
    speedup = (med_base / med_exp) if med_exp > 0 else 1.0

    sorted_base = sorted(flat_base)
    sorted_exp = sorted(flat_exp)
    p95_base = _quantile_linear(sorted_base, 0.95)
    p95_exp = _quantile_linear(sorted_exp, 0.95)
    p99_base = _quantile_linear(sorted_base, 0.99)
    p99_exp = _quantile_linear(sorted_exp, 0.99)
    tail_delta_p99_pct = ((p99_exp - p99_base) / p99_base) * 100.0 if p99_base > 0 else 0.0

    # Low-sample tail-latency guard: prevent unreliable p95/p99 circuit-breaking.
    if min(n_base, n_exp) < MIN_TAIL_SAMPLES:
        tail_descriptive_only = True
        tail_guard_reason: Optional[str] = "low_sample_count"
    elif min(s_base, s_exp) < MIN_TAIL_SESSION_BLOCKS:
        tail_descriptive_only = True
        tail_guard_reason = "low_session_blocks"
    else:
        tail_descriptive_only = False
        tail_guard_reason = None

    # Precompute per-block sums and lengths for fast 2000-iteration mean resampling,
    # while keeping full blocks for tail/median verification when needed.
    b_sums = [(sum(blk), len(blk)) for blk in b_blocks]
    e_sums = [(sum(blk), len(blk)) for blk in e_blocks]

    rng = random.Random(seed)
    boot_mean_deltas: List[float] = []
    boot_tail_deltas: List[float] = []
    non_positive_count = 0

    for _ in range(iterations):
        picked_b_idx = [rng.randrange(s_base) for _ in range(s_base)]
        picked_e_idx = [rng.randrange(s_exp) for _ in range(s_exp)]

        sum_b = sum(b_sums[i][0] for i in picked_b_idx)
        cnt_b = sum(b_sums[i][1] for i in picked_b_idx)
        sum_e = sum(e_sums[i][0] for i in picked_e_idx)
        cnt_e = sum(e_sums[i][1] for i in picked_e_idx)

        rep_mb = sum_b / cnt_b if cnt_b > 0 else 0.0
        rep_me = sum_e / cnt_e if cnt_e > 0 else 0.0
        d_pct = ((rep_me - rep_mb) / rep_mb) * 100.0 if rep_mb > 0 else 0.0
        boot_mean_deltas.append(d_pct)
        if d_pct <= 0.0:
            non_positive_count += 1

        if not tail_descriptive_only and tail_regression_threshold_pct is not None:
            rep_b_vals = sorted(x for i in picked_b_idx for x in b_blocks[i])
            rep_e_vals = sorted(x for i in picked_e_idx for x in e_blocks[i])
            rep_p99_b = _quantile_linear(rep_b_vals, 0.99)
            rep_p99_e = _quantile_linear(rep_e_vals, 0.99)
            boot_tail_deltas.append(
                ((rep_p99_e - rep_p99_b) / rep_p99_b) * 100.0 if rep_p99_b > 0 else 0.0
            )

    boot_mean_deltas.sort()
    ci_low = _quantile_linear(boot_mean_deltas, 0.025)
    ci_high = _quantile_linear(boot_mean_deltas, 0.975)
    p_one_sided = (1.0 + non_positive_count) / (iterations + 1.0)

    det_alerts = evaluate_deterministic_alerts(
        det_base_avg,
        det_exp_avg,
        det_threshold_pct=det_threshold_pct,
    )
    res_comps = compare_resource_samples(
        res_base,
        res_exp,
        alpha=alpha,
        min_regression_pct=min_regression_pct,
        metrics=("simultaneous_tree_peak_rss_kib", "simultaneous_tree_peak_pss_kib", "os_write_bytes"),
    )
    res_alerts = tuple(
        f"{name} +{comp.mean_delta_pct:.2f}% (95% CI [{comp.ci95_low_pct:+.2f}%, {comp.ci95_high_pct:+.2f}%])"
        for name, comp in res_comps.items()
        if comp.regressed
    )

    tail_regressed = False
    if not tail_descriptive_only and tail_regression_threshold_pct is not None and boot_tail_deltas:
        boot_tail_deltas.sort()
        tail_ci_low = _quantile_linear(boot_tail_deltas, 0.025)
        tail_regressed = tail_ci_low >= tail_regression_threshold_pct

    mean_regressed = p_one_sided <= alpha and ci_low >= min_regression_pct
    if mean_regressed or len(det_alerts) > 0 or len(res_alerts) > 0 or tail_regressed:
        status = "regression"
    elif p_one_sided <= alpha and mean_delta_pct >= min_regression_pct:
        status = "warning"
    elif ci_high <= -min_regression_pct:
        status = "improved"
    else:
        status = "ok"

    return BootstrapComparison(
        shard=shard,
        baseline_target=baseline_target,
        experiment_target=experiment_target,
        n_base=n_base,
        n_exp=n_exp,
        sessions_base=s_base,
        sessions_exp=s_exp,
        iterations=iterations,
        seed=seed,
        median_base_ns=round(med_base, 3),
        median_exp_ns=round(med_exp, 3),
        normalized_speedup=round(speedup, 4),
        mean_delta_pct=round(mean_delta_pct, 3),
        median_delta_pct=round(median_delta_pct, 3),
        ci95_low_pct=round(ci_low, 3),
        ci95_high_pct=round(ci_high, 3),
        p_one_sided=round(p_one_sided, 6),
        p95_base_ns=round(p95_base, 3),
        p95_exp_ns=round(p95_exp, 3),
        p99_base_ns=round(p99_base, 3),
        p99_exp_ns=round(p99_exp, 3),
        p95_ns=round(p95_exp, 3),
        p99_ns=round(p99_exp, 3),
        tail_delta_p99_pct=round(tail_delta_p99_pct, 3),
        tail_quantiles_descriptive_only=tail_descriptive_only,
        tail_guard_reason=tail_guard_reason,
        p_adjusted=round(p_one_sided, 6),
        deterministic_alerts=det_alerts,
        resource_alerts=res_alerts,
        status=status,
    )
