#!/usr/bin/env python3
"""Automated baseline vs candidate Kova compiler benchmark comparison harness.

Designed for Stage-0 vs Stage-1 and v0.5.0 vs v0.5.1 Wave 1 comparisons both
locally and on Google Colab High-RAM VMs. Runs each workload's authoritative
``oracle.py`` checksum verification and median-of-N timings for both compilers,
then emits Markdown and optional JSON comparison reports.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKLOADS_DIR = REPO_ROOT / "workloads"

WORKLOAD_ALIASES: Dict[str, str] = {
    "t1a": "t1a-modal-alloc",
    "t1a-modal-alloc": "t1a-modal-alloc",
    "t1b": "t1b-compute-crypto",
    "t1b-compute-crypto": "t1b-compute-crypto",
    "t1c": "t1c-json-text",
    "t1c-json-text": "t1c-json-text",
    "t0e": "t0e-agent-verify-loop",
    "t0e-agent-verify-loop": "t0e-agent-verify-loop",
}

DEFAULT_WORKLOADS = ("t1a", "t1b", "t1c", "t0e")


@dataclass(frozen=True)
class WorkloadPlan:
    short_id: str
    workload_id: str
    workload_dir: Path
    oracle_path: Path
    params: Dict[str, Any]


def resolve_workloads(raw: str, profile: str, track: str, t1c_arena_mode: str) -> List[WorkloadPlan]:
    tokens = [tok.strip().lower() for tok in raw.split(",") if tok.strip()]
    if not tokens:
        raise ValueError("at least one workload must be specified")
    seen: set[str] = set()
    plans: List[WorkloadPlan] = []
    for tok in tokens:
        if tok not in WORKLOAD_ALIASES:
            valid = ", ".join(sorted(DEFAULT_WORKLOADS))
            raise ValueError(f"unknown workload '{tok}' (supported: {valid})")
        wid = WORKLOAD_ALIASES[tok]
        if wid in seen:
            continue
        seen.add(wid)
        wdir = WORKLOADS_DIR / wid
        oracle = wdir / "oracle.py"
        if wid == "t1a-modal-alloc":
            params = (
                {"nodes": 1024, "slots": 128, "requests": 500, "track": track}
                if profile == "quick"
                else {"nodes": 65536, "slots": 4096, "requests": 20000, "track": track}
            )
            short = "t1a"
        elif wid == "t1b-compute-crypto":
            params = {"scale": "small" if profile == "quick" else "default"}
            short = "t1b"
        elif wid == "t1c-json-text":
            params = (
                {"records": 200, "rounds": 2, "arena_mode": t1c_arena_mode}
                if profile == "quick"
                else {"records": 10000, "rounds": 5, "arena_mode": t1c_arena_mode}
            )
            short = "t1c"
        elif wid == "t0e-agent-verify-loop":
            params = {"frames": 2000 if profile == "quick" else 200000, "track": track}
            short = "t0e"
        else:
            raise ValueError(f"unhandled workload '{wid}'")
        plans.append(
            WorkloadPlan(
                short_id=short,
                workload_id=wid,
                workload_dir=wdir,
                oracle_path=oracle,
                params=params,
            )
        )
    return plans


def probe_compiler_version(compiler_bin: str) -> str:
    try:
        proc = subprocess.run(
            [compiler_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            line = (proc.stdout or proc.stderr).strip().splitlines()
            if line:
                return line[0].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path(compiler_bin).name


def compute_oracle_checksum(plan: WorkloadPlan) -> str:
    if plan.workload_id == "t1a-modal-alloc":
        cmd = [
            sys.executable,
            str(plan.oracle_path),
            "--nodes",
            str(plan.params["nodes"]),
            "--slots",
            str(plan.params["slots"]),
            "--requests",
            str(plan.params["requests"]),
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        return proc.stdout.strip().splitlines()[-1].strip()
    if plan.workload_id == "t1b-compute-crypto":
        cmd = [
            sys.executable,
            str(plan.oracle_path),
            "--scale",
            str(plan.params["scale"]),
            "--json",
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        data = json.loads(proc.stdout)
        return str(data["checksum_hex"])
    if plan.workload_id == "t1c-json-text":
        cmd = [
            sys.executable,
            str(plan.oracle_path),
            "--records",
            str(plan.params["records"]),
            "--rounds",
            str(plan.params["rounds"]),
            "--json",
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        data = json.loads(proc.stdout)
        return str(data["checksum"])
    if plan.workload_id == "t0e-agent-verify-loop":
        cmd = [
            sys.executable,
            str(plan.oracle_path),
            "--frames",
            str(plan.params["frames"]),
        ]
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        return proc.stdout.strip().splitlines()[-1].strip()
    raise ValueError(f"unsupported workload {plan.workload_id}")


def _make_env(base_env: Dict[str, str], compiler_bin: str, tag: str, work_root: Path, tmpdir: Optional[str]) -> Dict[str, str]:
    env = base_env.copy()
    env.pop("BENCH_KOVA_PROFILE", None)
    env["KOVA_BIN"] = compiler_bin
    env["KEEL_BIN"] = compiler_bin
    env["BENCH_TAG"] = tag
    env["BENCH_WORK_ROOT"] = str(work_root)
    env["KOVA_BENCH_EXEC_CACHE"] = str(work_root / "t1b-cache")
    if tmpdir:
        Path(tmpdir).mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = tmpdir
    return env


def run_single_sample(
    plan: WorkloadPlan,
    compiler_bin: str,
    tag: str,
    work_root: Path,
    tmpdir: Optional[str],
    timeout: float,
) -> Dict[str, Any]:
    env = _make_env(os.environ, compiler_bin, tag, work_root, tmpdir)
    metrics_dir = work_root / "sample-metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)

    if plan.workload_id == "t1a-modal-alloc":
        metrics_file = metrics_dir / f"{tag}_t1a.json"
        metrics_file.unlink(missing_ok=True)
        env["KOVA_BENCH_METRICS_JSON"] = str(metrics_file)
        env["BENCH_T1A_NODES"] = str(plan.params["nodes"])
        env["BENCH_T1A_SLOTS"] = str(plan.params["slots"])
        env["BENCH_T1A_REQUESTS"] = str(plan.params["requests"])
        env["BENCH_TRACK"] = str(plan.params["track"])
        cmd = ["bash", "--norc", str(plan.workload_dir / "run_kova.sh")]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"t1a failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        checksum = lines[-1] if lines else ""
        if not metrics_file.is_file():
            raise RuntimeError(f"t1a did not emit metrics file: {metrics_file}")
        metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
        return {
            "wall_ns": int(metrics["wall_ns"]),
            "max_rss_kib": int(metrics.get("max_rss_kib", 0)),
            "checksum": checksum,
            "extra": {k: metrics[k] for k in ("alloc_count", "alloc_bytes", "aba_rejects") if k in metrics},
        }

    if plan.workload_id == "t1b-compute-crypto":
        metrics_file = metrics_dir / f"{tag}_t1b.json"
        metrics_file.unlink(missing_ok=True)
        cmd = [
            sys.executable,
            str(plan.workload_dir / "run_bench.py"),
            "--langs",
            "kova",
            "--scale",
            str(plan.params["scale"]),
            "--repeat",
            "1",
            "--json-out",
            str(metrics_file),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"t1b failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        if not metrics_file.is_file():
            raise RuntimeError(f"t1b did not emit metrics file: {metrics_file}")
        payload = json.loads(metrics_file.read_text(encoding="utf-8"))
        row = payload["results"][0]
        return {
            "wall_ns": int(row["elapsed_ns"]),
            "max_rss_kib": int(row.get("max_rss_kib", 0)),
            "checksum": str(row["checksum"]),
            "extra": {"hash_mib_s": row.get("hash_mib_s"), "phase_ns": row.get("phase_ns")},
        }

    if plan.workload_id == "t1c-json-text":
        metrics_file = metrics_dir / f"{tag}_t1c.json"
        metrics_file.unlink(missing_ok=True)
        cmd = [
            sys.executable,
            str(plan.workload_dir / "run_bench.py"),
            "--langs",
            "kova",
            "--kova-bin",
            compiler_bin,
            "--records",
            str(plan.params["records"]),
            "--rounds",
            str(plan.params["rounds"]),
            "--arena-mode",
            str(plan.params["arena_mode"]),
            "--timeout",
            str(timeout),
            "--json",
            "--metrics-json",
            str(metrics_file),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"t1c failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        if not metrics_file.is_file():
            raise RuntimeError(f"t1c did not emit metrics file: {metrics_file}")
        payload = json.loads(metrics_file.read_text(encoding="utf-8"))
        row = payload["results"][0]
        return {
            "wall_ns": int(row["wall_ns"]),
            "max_rss_kib": int(row.get("max_rss_kib", 0)),
            "checksum": str(row["checksum"]),
            "extra": {
                "arena_mode": row.get("arena_mode", "recreate"),
                "records_per_sec": row.get("records_per_sec"),
                "mi_b_per_sec": row.get("mi_b_per_sec"),
            },
        }

    if plan.workload_id == "t0e-agent-verify-loop":
        cmd = [
            sys.executable,
            str(plan.workload_dir / "run_bench.py"),
            "--lang",
            "kova",
            "--tool-bin",
            compiler_bin,
            "--frames",
            str(plan.params["frames"]),
            "--track",
            str(plan.params["track"]),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"t0e failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        metrics: Optional[Dict[str, Any]] = None
        for ln in lines:
            if ln.startswith("METRICS "):
                metrics = json.loads(ln[len("METRICS "):])
                break
        if metrics is None or "wall_ns" not in metrics:
            raise RuntimeError(f"t0e did not emit a METRICS line: {proc.stdout.strip()}")
        checksum = str(metrics.get("checksum") or (lines[-1] if lines else ""))
        return {
            "wall_ns": int(metrics["wall_ns"]),
            "max_rss_kib": int(metrics.get("max_rss_kib", 0)),
            "checksum": checksum,
            "extra": {
                "diag_loop_ns": metrics.get("diag_loop_ns"),
                "verified_kernel_ns": metrics.get("verified_kernel_ns"),
                "contract_tax_pct": metrics.get("contract_tax_pct"),
            },
        }

    raise ValueError(f"unsupported workload {plan.workload_id}")


def measure_compiler_on_workload(
    plan: WorkloadPlan,
    compiler_bin: str,
    tag: str,
    expected_checksum: str,
    runs: int,
    warmup: int,
    work_root: Path,
    tmpdir: Optional[str],
    timeout: float,
) -> Dict[str, Any]:
    for _ in range(warmup):
        sample = run_single_sample(plan, compiler_bin, tag, work_root, tmpdir, timeout)
        if sample["checksum"] != expected_checksum:
            raise RuntimeError(
                f"{plan.workload_id} ({tag}) warmup checksum mismatch: "
                f"got {sample['checksum']}, expected {expected_checksum}"
            )

    wall_samples: List[int] = []
    rss_samples: List[int] = []
    last_extra: Dict[str, Any] = {}
    for _ in range(runs):
        sample = run_single_sample(plan, compiler_bin, tag, work_root, tmpdir, timeout)
        if sample["checksum"] != expected_checksum:
            raise RuntimeError(
                f"{plan.workload_id} ({tag}) checksum mismatch: "
                f"got {sample['checksum']}, expected {expected_checksum}"
            )
        wall_samples.append(int(sample["wall_ns"]))
        rss_samples.append(int(sample["max_rss_kib"]))
        last_extra = dict(sample.get("extra", {}))

    return {
        "status": "PASS",
        "oracle_verified": True,
        "checksum": expected_checksum,
        "runs": runs,
        "warmup": warmup,
        "wall_ns_samples": wall_samples,
        "median_wall_ns": float(statistics.median(wall_samples)),
        "min_wall_ns": int(min(wall_samples)),
        "max_wall_ns": int(max(wall_samples)),
        "median_rss_kib": float(statistics.median(rss_samples)) if rss_samples else 0.0,
        "extra": last_extra,
    }


def summarize_comparison(
    workload_id: str,
    oracle_checksum: str,
    baseline_res: Dict[str, Any],
    candidate_res: Dict[str, Any],
) -> Dict[str, Any]:
    base_med = float(baseline_res["median_wall_ns"])
    cand_med = float(candidate_res["median_wall_ns"])
    speedup = (base_med / cand_med) if cand_med > 0 else 0.0
    delta_pct = ((cand_med - base_med) / base_med * 100.0) if base_med > 0 else 0.0
    ok = baseline_res.get("status") == "PASS" and candidate_res.get("status") == "PASS"
    return {
        "workload": workload_id,
        "oracle_checksum": oracle_checksum,
        "oracle_ok": ok,
        "baseline": baseline_res,
        "candidate": candidate_res,
        "speedup": speedup,
        "delta_pct": delta_pct,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    meta = report["meta"]
    lines = [
        "# Kova Compiler Comparison Report",
        "",
        f"- **Baseline**: `{meta['baseline_label']}` (`{meta['baseline_bin']}`)",
        f"- **Candidate**: `{meta['candidate_label']}` (`{meta['candidate_bin']}`)",
        f"- **Profile**: `{meta['profile']}` | **Runs**: median of `{meta['runs']}` (warmup `{meta['warmup']}`) | **Platform**: `{meta['platform']}`",
        "",
        "| Workload | Oracle | Baseline Median (ms) | Candidate Median (ms) | Speedup | Delta |",
        "| :--- | :---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["comparisons"]:
        if row.get("error"):
            safe_err = " ".join(str(row["error"]).splitlines()).replace("|", "\\|").replace("`", "'")
            lines.append(f"| `{row['workload']}` | FAIL | - | - | - | `{safe_err}` |")
            continue
        base_ms = row["baseline"]["median_wall_ns"] / 1e6
        cand_ms = row["candidate"]["median_wall_ns"] / 1e6
        oracle_badge = "PASS" if row["oracle_ok"] else "FAIL"
        lines.append(
            f"| `{row['workload']}` | {oracle_badge} | {base_ms:.2f} | {cand_ms:.2f} | "
            f"{row['speedup']:.3f}x | {row['delta_pct']:+.2f}% |"
        )
    return "\n".join(lines) + "\n"


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare two Kova compiler binaries (e.g. Stage-0 vs Stage-1) across benchmark workloads.",
    )
    parser.add_argument("--baseline", required=True, help="Path to baseline kova compiler binary")
    parser.add_argument("--candidate", required=True, help="Path to candidate kova compiler binary")
    parser.add_argument("--baseline-label", default=None, help="Display label for baseline compiler")
    parser.add_argument("--candidate-label", default=None, help="Display label for candidate compiler")
    parser.add_argument(
        "--workloads",
        default=",".join(DEFAULT_WORKLOADS),
        help="Comma-separated workloads (default: t1a,t1b,t1c,t0e)",
    )
    parser.add_argument("--runs", type=int, default=3, help="Timed runs per compiler per workload (median-of-N)")
    parser.add_argument("--warmup", type=int, default=1, help="Untimed warmup runs per compiler per workload")
    parser.add_argument(
        "--profile",
        choices=("quick", "default"),
        default="default",
        help="Scale preset: quick (smoke/CI) or default (full benchmark scales)",
    )
    parser.add_argument("--track", choices=("idiomatic", "safe-tuned"), default="idiomatic")
    parser.add_argument(
        "--t1c-arena-mode",
        choices=("auto", "recreate", "reset"),
        default="auto",
        help="Arena mode for t1c-json-text (auto uses reset on v0.5.1 Wave 1+ and recreate on v0.5.0)",
    )
    parser.add_argument("--tmpdir", default=os.environ.get("TMPDIR"), help="Writable executable TMPDIR override")
    parser.add_argument("--timeout", type=float, default=300.0, help="Per-run timeout in seconds")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write JSON comparison report")
    parser.add_argument("--md-out", type=Path, default=None, help="Optional path to write Markdown comparison report")
    parser.add_argument("--dry-run", action="store_true", help="Validate paths and print execution plan without running")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.runs < 1:
        raise SystemExit("--runs must be >= 1")
    if args.warmup < 0:
        raise SystemExit("--warmup must be >= 0")

    plans = resolve_workloads(args.workloads, args.profile, args.track, args.t1c_arena_mode)

    for label, path_str in (("baseline", args.baseline), ("candidate", args.candidate)):
        p = Path(path_str)
        if not args.dry_run and not (p.is_file() and os.access(p, os.X_OK)):
            raise SystemExit(f"{label} compiler binary not found or not executable: {path_str}")

    baseline_label = args.baseline_label or (
        probe_compiler_version(args.baseline) if Path(args.baseline).is_file() else "baseline"
    )
    candidate_label = args.candidate_label or (
        probe_compiler_version(args.candidate) if Path(args.candidate).is_file() else "candidate"
    )

    if args.dry_run:
        plan_payload = {
            "dry_run": True,
            "baseline": {"bin": args.baseline, "label": baseline_label},
            "candidate": {"bin": args.candidate, "label": candidate_label},
            "profile": args.profile,
            "runs": args.runs,
            "warmup": args.warmup,
            "workloads": [
                {
                    "id": p.workload_id,
                    "oracle_exists": p.oracle_path.is_file(),
                    "params": p.params,
                }
                for p in plans
            ],
        }
        print(json.dumps(plan_payload, indent=2, sort_keys=True))
        return 0

    tmp_base = args.tmpdir or tempfile.gettempdir()
    Path(tmp_base).mkdir(parents=True, exist_ok=True)
    comparisons: List[Dict[str, Any]] = []
    any_failure = False

    with tempfile.TemporaryDirectory(prefix="kova_cmp_", dir=tmp_base) as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        base_work = tmp_root / "baseline"
        cand_work = tmp_root / "candidate"
        base_work.mkdir(parents=True, exist_ok=True)
        cand_work.mkdir(parents=True, exist_ok=True)

        for plan in plans:
            try:
                expected = compute_oracle_checksum(plan)
                base_res = measure_compiler_on_workload(
                    plan,
                    args.baseline,
                    "baseline",
                    expected,
                    args.runs,
                    args.warmup,
                    base_work,
                    args.tmpdir,
                    args.timeout,
                )
                cand_res = measure_compiler_on_workload(
                    plan,
                    args.candidate,
                    "candidate",
                    expected,
                    args.runs,
                    args.warmup,
                    cand_work,
                    args.tmpdir,
                    args.timeout,
                )
                comparisons.append(summarize_comparison(plan.workload_id, expected, base_res, cand_res))
            except Exception as exc:
                any_failure = True
                comparisons.append(
                    {
                        "workload": plan.workload_id,
                        "oracle_ok": False,
                        "error": str(exc),
                    }
                )

    report = {
        "meta": {
            "baseline_bin": str(Path(args.baseline).resolve()),
            "candidate_bin": str(Path(args.candidate).resolve()),
            "baseline_label": baseline_label,
            "candidate_label": candidate_label,
            "profile": args.profile,
            "runs": args.runs,
            "warmup": args.warmup,
            "track": args.track,
            "t1c_arena_mode": args.t1c_arena_mode,
            "platform": platform.platform(),
        },
        "comparisons": comparisons,
    }
    md = render_markdown(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8")
    sys.stdout.write(md)
    return 1 if any_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
