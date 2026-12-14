"""Command-line orchestrator for right-sized GCP Spot benchmarks and GCS caching."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from .abba import resolve_workload_dir
from .gcloud import GCloudRunner
from .gcs_cache import (
    build_deterministic_bundle,
    gcs_suite_cache_uris,
    parse_completed_shards,
)
from .report import generate_receipt_report
from .stats import (
    DETERMINISTIC_METRIC_KEYS,
    WelchComparison,
    apply_holm_bonferroni_gate,
    filter_numeric_samples,
    welch_compare_samples,
)
from .website_export import export_website_benchmarks
from .zones import (
    MACHINE_CATALOG,
    estimate_stage_cost_usd,
    required_machines_for_stage,
    select_cheapest_zone,
)

FORBIDDEN_PAID_SPOT_GHA_EVENTS: Set[str] = {
    "push",
    "release",
    "schedule",
    "pull_request",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def validate_matrix_integrity(
    shards: Sequence[Mapping[str, Any]],
    workloads_root: Optional[Path] = None,
) -> None:
    """Fail closed if matrix.json is empty or references any missing workload dir or run_<lang>.sh."""
    if not shards:
        raise ValueError("configs/matrix.json contains zero shards")

    wroot = Path(workloads_root) if workloads_root is not None else (repo_root() / "workloads")
    seen_ids: Set[str] = set()
    for shard in shards:
        shard_id = str(shard.get("id", "")).strip()
        if not shard_id:
            raise ValueError("Matrix shard entry is missing a non-empty 'id'")
        if shard_id in seen_ids:
            raise ValueError(f"Duplicate shard ID {shard_id!r} in configs/matrix.json")
        seen_ids.add(shard_id)

        wdir = resolve_workload_dir(wroot, shard_id)
        if not wdir.is_dir():
            raise FileNotFoundError(
                f"Matrix shard {shard_id!r} references missing workload directory: {wdir}"
            )

        langs = list(shard.get("languages", []))
        if not langs:
            raise ValueError(f"Matrix shard {shard_id!r} declares zero languages")
        for lang in langs:
            runner_sh = wdir / f"run_{lang}.sh"
            if not runner_sh.is_file():
                raise FileNotFoundError(
                    f"Matrix shard {shard_id!r} is missing entrypoint {runner_sh}"
                )


def load_matrix(
    validate: bool = True,
    *,
    matrix_path: Optional[Path] = None,
    workloads_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    resolved_matrix = Path(matrix_path) if matrix_path is not None else (repo_root() / "configs" / "matrix.json")
    data = json.loads(resolved_matrix.read_text(encoding="utf-8"))
    raw_shards = data.get("shards")
    if not isinstance(raw_shards, list) or not raw_shards:
        raise ValueError(f"Matrix configuration {resolved_matrix} contains zero shards")
    shards = [dict(s) for s in raw_shards]
    if validate:
        validate_matrix_integrity(shards, workloads_root=workloads_root)
    return shards


def filter_shards(
    shards: Sequence[Dict[str, Any]],
    phase: str,
    requested_langs: Sequence[str],
) -> List[Dict[str, Any]]:
    selected: List[Dict[str, Any]] = []
    for shard in shards:
        shard_phase = shard["phase"]
        if phase == "t0-t2" and shard_phase != "t0-t2":
            continue
        if phase == "t3" and not shard_phase.startswith("t3"):
            continue
        overlap = [lang for lang in requested_langs if lang in shard["languages"]]
        if overlap:
            copy_shard = dict(shard)
            copy_shard["active_languages"] = overlap
            selected.append(copy_shard)
    return selected


def cmd_zone_select(args: argparse.Namespace) -> int:
    machines = required_machines_for_stage(args.stage, args.arch)
    regions = {r.strip() for r in args.regions.split(",") if r.strip()} if args.regions else None
    quote = select_cheapest_zone(machines, allowed_regions=regions)
    est = estimate_stage_cost_usd(quote, machines, args.duration_seconds)
    payload = {
        "stage": args.stage,
        "arch": args.arch,
        "zone": quote.zone,
        "region": quote.region,
        "machines": machines,
        "hourly_bundle_usd": round(quote.bundle_hourly(machines), 4),
        "estimated_cost_usd": est,
    }
    print(json.dumps(payload, indent=2))
    return 0


def _execute_stage_group(
    *,
    runner: GCloudRunner,
    run_id: str,
    suite_ext: str,
    stage: str,
    arch: str,
    shards: Sequence[Dict[str, Any]],
    completed_shards: Set[str],
    rounds: int,
    anchor_base: str,
    anchor_prev: str,
    head_tag: str,
    track: str,
    allowed_regions: Optional[Set[str]],
    max_attempts: int = 3,
) -> float:
    pending = [s for s in shards if f"{s['id']}-{arch}" not in completed_shards]
    if not pending:
        return 0.0

    machines = required_machines_for_stage(stage, arch)
    avail_fn = None if runner.dry_run else runner.check_zone_supports_machines
    quote = select_cheapest_zone(machines, allowed_regions=allowed_regions, zone_availability_fn=avail_fn)

    est_seconds = sum(int(s["estimated_seconds"]) for s in pending) * max(1.0, rounds / 10.0) + 120.0
    max_ttl = max(900, int(est_seconds * 2.5))
    est_cost = estimate_stage_cost_usd(quote, machines, est_seconds)
    print(
        f"[stage={stage} arch={arch}] zone={quote.zone} machines={machines} "
        f"shards={len(pending)} est_duration={int(est_seconds)}s est_spot_cost=${est_cost:.4f}"
    )

    startup_script = repo_root() / "scripts" / "vm_bootstrap.sh"
    all_langs = sorted({lang for s in pending for lang in s["active_languages"]})
    all_corpora = sorted({c for s in pending for c in s.get("corpora", [])})

    attempt = 0
    while pending and attempt < max_attempts:
        attempt += 1
        suffix = f"{run_id[-8:]}-{stage.replace('-', '')}-{arch[:3]}-a{attempt}"
        sut_type = machines[0]
        sut_spec = MACHINE_CATALOG[sut_type]
        sut_name = f"kov-sut-{suffix}"
        loadgen_name = f"kov-lg-{suffix}" if len(machines) > 1 else ""
        policy_name = f"kov-place-{suffix}" if len(machines) > 1 else None
        created_vms: List[str] = []

        try:
            if policy_name:
                runner.create_compact_policy(policy_name, quote.region)

            common_meta = {
                "bench_bucket": runner.clean_bucket,
                "bench_run_id": run_id,
                "bench_suite_ext": suite_ext,
                "bench_langs": ",".join(all_langs),
                "bench_corpora": ",".join(all_corpora),
                "bench_anchor_base": anchor_base,
                "bench_anchor_prev": anchor_prev,
                "bench_head_tag": head_tag,
            }

            if loadgen_name:
                lg_type = machines[1]
                lg_spec = MACHINE_CATALOG[lg_type]
                runner.create_spot_vm(
                    name=loadgen_name,
                    zone=quote.zone,
                    machine_type=lg_type,
                    arch=lg_spec.arch,
                    startup_script=startup_script,
                    metadata={**common_meta, "bench_role": "loadgen"},
                    max_run_seconds=max_ttl,
                    min_cpu_platform=lg_spec.min_cpu_platform,
                    placement_policy=policy_name,
                )
                created_vms.append(loadgen_name)

            runner.create_spot_vm(
                name=sut_name,
                zone=quote.zone,
                machine_type=sut_type,
                arch=sut_spec.arch,
                startup_script=startup_script,
                metadata={**common_meta, "bench_role": "sut"},
                max_run_seconds=max_ttl,
                min_cpu_platform=sut_spec.min_cpu_platform,
                placement_policy=policy_name,
            )
            created_vms.append(sut_name)

            loadgen_ip = runner.get_internal_ip(loadgen_name, quote.zone) if loadgen_name else ""

            still_unfinished: List[Dict[str, Any]] = []
            for shard in pending:
                shard_key = f"{shard['id']}-{arch}"
                langs_csv = ",".join(shard["active_languages"])
                remote_cmd = (
                    f"/mnt/bench/suite/scripts/vm_worker_shard.sh "
                    f"--bucket {runner.clean_bucket} "
                    f"--run-id {run_id} "
                    f"--shard {shard_key} "
                    f"--rounds {rounds} "
                    f"--langs {langs_csv} "
                    f"--anchor-base {anchor_base} "
                    f"--anchor-prev '{anchor_prev}' "
                    f"--head {head_tag} "
                    f"--track {track} "
                    f"--loadgen-ip '{loadgen_ip}'"
                )
                rc = runner.run_ssh_shard(sut_name, quote.zone, remote_cmd)
                if rc == 0:
                    completed_shards.add(shard_key)
                else:
                    print(f"[warn] shard {shard_key} interrupted (rc={rc}); scheduling resume on replacement Spot VM.")
                    still_unfinished.extend(pending[pending.index(shard):])
                    break

            pending = still_unfinished
        finally:
            runner.delete_instances(created_vms, quote.zone)
            if policy_name:
                runner.delete_compact_policy(policy_name, quote.region)

    if pending:
        missing = [s["id"] for s in pending]
        raise RuntimeError(f"Unfinished shards after {max_attempts} Spot attempts: {missing}")

    return est_cost


def cmd_run(args: argparse.Namespace) -> int:
    if not args.dry_run:
        gha_event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
        if gha_event in FORBIDDEN_PAID_SPOT_GHA_EVENTS:
            raise PermissionError(
                f"Paid GCP Spot execution is prohibited on automated GitHub event {gha_event!r}"
            )
        if not getattr(args, "confirm_paid_spot", False):
            raise PermissionError(
                "Paid GCP Spot execution is frozen; pass --confirm-paid-spot explicitly (or use --dry-run)"
            )

    root = repo_root()
    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    if not langs:
        raise ValueError("--langs must specify at least one language")

    matrix_shards = load_matrix(validate=True)
    all_shards = filter_shards(matrix_shards, args.phase, langs)
    if not all_shards:
        raise ValueError(
            f"Zero shards matched phase={args.phase!r} and langs={langs!r} in configs/matrix.json"
        )

    run_id = (
        getattr(args, "run_id", "")
        or args.resume_run
        or datetime.now(timezone.utc).strftime("run-%Y%m%d-%H%M%S")
    )
    runner = GCloudRunner(project=args.project, bucket=args.bucket, dry_run=args.dry_run)

    with tempfile.TemporaryDirectory() as tmp:
        digest, bundle_path, suite_ext = build_deterministic_bundle(
            root,
            ["configs", "scripts", "src", "workloads"],
            Path(tmp),
        )
        cache_uri, run_uri = gcs_suite_cache_uris(args.bucket, run_id, digest, suite_ext)
        runner.stage_suite_bundle(bundle_path, cache_uri, run_uri)

    completed = parse_completed_shards(runner.list_completed_shards(run_id))
    archs = ["x86_64", "aarch64"] if args.arch == "both" else [args.arch]
    allowed_regions = {r.strip() for r in args.regions.split(",") if r.strip()} if args.regions else None

    by_stage: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for shard in all_shards:
        by_stage[shard["phase"]].append(shard)

    total_est_usd = 0.0
    for arch in archs:
        for stage in ("t0-t2", "t3-net", "t3-bigmem"):
            stage_shards = by_stage.get(stage, [])
            if not stage_shards:
                continue
            if stage == "t3-bigmem" and arch != "x86_64":
                continue
            total_est_usd += _execute_stage_group(
                runner=runner,
                run_id=run_id,
                suite_ext=suite_ext,
                stage=stage,
                arch=arch,
                shards=stage_shards,
                completed_shards=completed,
                rounds=args.rounds,
                anchor_base=args.anchor_base,
                anchor_prev=args.anchor_prev,
                head_tag=args.head,
                track=args.track,
                allowed_regions=allowed_regions,
            )

    print(f"[complete] run_id={run_id} total_estimated_spot_usd=${total_est_usd:.4f}")
    return 0


def analyze_jsonl_files(
    jsonl_files: Sequence[Path],
    baseline_target: str,
    experiment_target: str,
    *,
    expected_run_id: Optional[str] = None,
) -> List[WelchComparison]:
    if not jsonl_files:
        raise ValueError("Zero shard JSONL files provided for analysis")
    if baseline_target == experiment_target:
        raise ValueError(
            f"baseline_target and experiment_target must differ (got {baseline_target!r})"
        )

    grouped_wall: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    grouped_det: Dict[str, Dict[str, Dict[str, List[object]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    non_warmup_records = 0

    for jpath in sorted(jsonl_files):
        for line in jpath.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("is_warmup"):
                continue
            rec_run_id = rec.get("run_id")
            if (
                expected_run_id
                and expected_run_id != "local"
                and rec_run_id
                and str(rec_run_id) != expected_run_id
            ):
                raise ValueError(
                    f"Run ID mismatch in {jpath.name}: record has run_id={rec_run_id!r}, "
                    f"expected {expected_run_id!r}"
                )
            non_warmup_records += 1
            shard = rec["shard"]
            target = rec["target"]
            grouped_wall[shard][target].append(float(rec["wall_ns"]))
            for dkey in DETERMINISTIC_METRIC_KEYS:
                if rec.get(dkey) is not None:
                    grouped_det[shard][target][dkey].append(rec[dkey])

    if non_warmup_records == 0:
        raise ValueError("Zero non-warmup benchmark records found in JSONL files")

    raw_comps: List[WelchComparison] = []
    for shard in sorted(grouped_wall):
        targets = grouped_wall[shard]
        missing = [t for t in (baseline_target, experiment_target) if t not in targets]
        if missing:
            raise ValueError(
                f"Shard {shard!r} is missing required comparison target(s) {missing} "
                f"(present targets: {sorted(targets)})"
            )
        det_b = {}
        for k, vals in grouped_det[shard][baseline_target].items():
            nums = filter_numeric_samples(vals)
            if nums:
                det_b[k] = sum(nums) / len(nums)
        det_e = {}
        for k, vals in grouped_det[shard][experiment_target].items():
            nums = filter_numeric_samples(vals)
            if nums:
                det_e[k] = sum(nums) / len(nums)
        raw_comps.append(
            welch_compare_samples(
                shard=shard,
                baseline_target=baseline_target,
                experiment_target=experiment_target,
                base_ns=targets[baseline_target],
                exp_ns=targets[experiment_target],
                det_base=det_b,
                det_exp=det_e,
            )
        )

    if not raw_comps:
        raise ValueError("Zero valid shard comparisons produced from JSONL inputs")

    return apply_holm_bonferroni_gate(raw_comps)


def render_markdown_report(run_id: str, results: Sequence[WelchComparison]) -> str:
    lines = [
        f"# Kova Benchmark Report (`{run_id}`)",
        "",
        "| Shard | Baseline | Experiment | Norm Speedup | Mean Delta | 95% CI | Adj p-val | Det Alerts | Status |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |",
    ]
    for r in results:
        alerts = ", ".join(r.deterministic_alerts) if r.deterministic_alerts else "-"
        lines.append(
            f"| `{r.shard}` | `{r.baseline_target}` | `{r.experiment_target}` | "
            f"`{r.normalized_speedup:.3f}x` | `{r.mean_delta_pct:+.2f}%` | "
            f"`[{r.ci95_low_pct:+.2f}%, {r.ci95_high_pct:+.2f}%]` | "
            f"`{r.p_adjusted:.4f}` | {alerts} | **{r.status}** |"
        )
    return "\n".join(lines) + "\n"


def cmd_analyze(args: argparse.Namespace) -> int:
    if args.bucket and not args.input_dir and not args.run_id:
        raise ValueError("--run-id is required when --bucket is specified without --input-dir")

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    local_shards = Path(args.input_dir) if args.input_dir else out_dir / "shards"
    local_shards.mkdir(parents=True, exist_ok=True)

    run_id = args.run_id or "local"
    if args.bucket and not args.input_dir:
        clean = args.bucket.removeprefix("gs://").strip("/")
        subprocess.run(
            ["gcloud", "storage", "cp", f"gs://{clean}/runs/{run_id}/shards/*.jsonl", str(local_shards)],
            check=True,
        )

    files = sorted(local_shards.glob("*.jsonl"))
    results = analyze_jsonl_files(
        files,
        args.baseline_target,
        args.experiment_target,
        expected_run_id=run_id,
    )
    md = render_markdown_report(run_id, results)
    (out_dir / "report.md").write_text(md, encoding="utf-8")
    report_payload = {
        "run_id": run_id,
        "baseline_target": args.baseline_target,
        "experiment_target": args.experiment_target,
        "comparisons": [asdict(r) for r in results],
    }
    (out_dir / "report.json").write_text(
        json.dumps(report_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    print(md)
    return 1 if any(r.status == "regression" for r in results) else 0


def cmd_report(args: argparse.Namespace) -> int:
    root = repo_root()
    lock_path = Path(args.lock_file) if args.lock_file else (root / "configs" / "toolchains.lock.json")
    matrix_path = Path(args.matrix_file) if args.matrix_file else (root / "configs" / "matrix.json")
    wroot = Path(args.workloads_dir) if args.workloads_dir else (root / "workloads")

    receipt = generate_receipt_report(
        input_dir=Path(args.input_dir),
        output_dir=Path(args.output_dir),
        lock_path=lock_path,
        matrix_path=matrix_path,
        cache_state=args.cache_state,
        machine_profile=args.machine_profile,
        track=args.track,
        baseline_target=args.baseline_target,
        experiment_target=args.experiment_target,
        run_id=args.run_id or "local",
        workloads_root=wroot,
        audit_workloads=True,
        verify_oracles=args.verify_oracles,
    )
    md_path = Path(args.output_dir) / "receipt.md"
    print(md_path.read_text(encoding="utf-8"))

    has_regression = any(c.get("status") == "regression" for c in receipt.get("comparisons", []))
    audit_failed = bool(
        args.audit_workloads
        and receipt.get("fairness_audit") is not None
        and not receipt["fairness_audit"].get("passed", True)
    )
    oracle_failed = bool(
        args.verify_oracles
        and receipt.get("oracle_verification") is not None
        and not receipt["oracle_verification"].get("passed", True)
    )
    return 1 if (has_regression or audit_failed or oracle_failed) else 0


def cmd_export_website(args: argparse.Namespace) -> int:
    root = repo_root()
    lock_path = Path(args.lock_file) if args.lock_file else (root / "configs" / "toolchains.lock.json")
    out_path = Path(args.out)
    payload = export_website_benchmarks(
        input_path=Path(args.input),
        out_path=out_path,
        lock_path=lock_path,
        kova_version=args.kova_version,
        kova_commit=args.kova_commit,
        generated_at=args.generated_at,
        mode=args.mode,
        host=args.host,
    )
    size_bytes = out_path.stat().st_size
    measured_count = sum(
        1
        for card in payload["cards"]
        for rows in card["tracks"].values()
        for row in rows
        if row["status"] == "measured"
    )
    pending_count = sum(
        1
        for card in payload["cards"]
        for rows in card["tracks"].values()
        for row in rows
        if row["status"] == "pending_spot_run"
    )
    print(
        f"[export-website] out={out_path} bytes={size_bytes} "
        f"cards={len(payload['cards'])} measured={measured_count} pending_spot_run={pending_count}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="benchctl", description="Kova GCP Spot benchmark controller.")
    sub = p.add_subparsers(dest="subcommand", required=True)

    p_zone = sub.add_parser("zone-select", help="Select the lowest-cost Spot zone for a stage.")
    p_zone.add_argument("--stage", choices=["t0-t2", "t3-net", "t3-bigmem"], default="t0-t2")
    p_zone.add_argument("--arch", choices=["x86_64", "aarch64"], default="x86_64")
    p_zone.add_argument("--duration-seconds", type=float, default=1080.0)
    p_zone.add_argument("--regions", default="", help="Optional comma-separated allowed GCE regions")
    p_zone.set_defaults(func=cmd_zone_select)

    p_run = sub.add_parser("run", help="Stage suite to GCS and execute right-sized Spot shards.")
    p_run.add_argument("--project", required=True)
    p_run.add_argument("--bucket", required=True)
    p_run.add_argument("--phase", choices=["t0-t2", "t3", "all"], default="t0-t2")
    p_run.add_argument("--arch", choices=["x86_64", "aarch64", "both"], default="x86_64")
    p_run.add_argument("--langs", default="kova")
    p_run.add_argument("--anchor-base", default="v0.4.3")
    p_run.add_argument("--anchor-prev", default="")
    p_run.add_argument("--head", default="HEAD")
    p_run.add_argument("--rounds", type=int, default=10)
    p_run.add_argument("--track", choices=["idiomatic", "safe-tuned"], default="idiomatic")
    p_run.add_argument("--regions", default="")
    p_run.add_argument("--run-id", default="")
    p_run.add_argument("--resume-run", default="")
    p_run.add_argument("--confirm-paid-spot", action="store_true")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_an = sub.add_parser("analyze", help="Run Welch + Holm-Bonferroni analysis on shard JSONL files.")
    p_an.add_argument("--bucket", default="")
    p_an.add_argument("--run-id", default="")
    p_an.add_argument("--input-dir", default="")
    p_an.add_argument("--output-dir", default=".bench-local-out")
    p_an.add_argument("--baseline-target", default="kova:v0.4.3")
    p_an.add_argument("--experiment-target", default="kova:HEAD")
    p_an.set_defaults(func=cmd_analyze)

    p_rep = sub.add_parser(
        "report",
        help="Audit 5-language fairness charter and export receipt.json + receipt.md.",
    )
    p_rep.add_argument("--input-dir", required=True, help="Directory containing shard *.jsonl files")
    p_rep.add_argument("--output-dir", default=".bench-local-out", help="Destination directory for receipt files")
    p_rep.add_argument("--track", choices=["idiomatic", "safe-tuned"], default="idiomatic")
    p_rep.add_argument("--machine-profile", default="local-dev")
    p_rep.add_argument("--cache-state", default="warm-gcs")
    p_rep.add_argument("--run-id", default="local")
    p_rep.add_argument("--baseline-target", default="kova:v0.4.3")
    p_rep.add_argument("--experiment-target", default="kova:HEAD")
    p_rep.add_argument("--audit-workloads", action="store_true", help="Fail if fairness charter violations exist")
    p_rep.add_argument("--verify-oracles", action="store_true", help="Verify deterministic and negative oracle checks")
    p_rep.add_argument("--workloads-dir", default="", help="Optional override path to workloads directory")
    p_rep.add_argument("--lock-file", default="", help="Optional override path to toolchains.lock.json")
    p_rep.add_argument("--matrix-file", default="", help="Optional override path to matrix.json")
    p_rep.set_defaults(func=cmd_report)

    p_web = sub.add_parser(
        "export-website",
        help="Export < 8 KB static JSON conforming to kova.website_benchmarks.v1.",
    )
    p_web.add_argument("--input", required=True, help="Receipt JSON or metrics/JSONL directory")
    p_web.add_argument("--out", required=True, help="Destination website benchmark JSON file")
    p_web.add_argument("--kova-version", default="0.5.0-breaking")
    p_web.add_argument("--kova-commit", default="c553379")
    p_web.add_argument("--generated-at", default="")
    p_web.add_argument("--mode", default="sandbox-measured-preview")
    p_web.add_argument("--host", default="")
    p_web.add_argument("--lock-file", default="", help="Optional override path to toolchains.lock.json")
    p_web.set_defaults(func=cmd_export_website)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
