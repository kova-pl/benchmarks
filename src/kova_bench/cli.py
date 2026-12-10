"""Command-line orchestrator for right-sized GCP Spot benchmarks and GCS caching."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Set

from .abba import (
    DEFAULT_ANCHOR,
    DEFAULT_HEAD,
    build_candidates,
    comparison_candidates,
    resolve_runner,
    run_isolated_target,
)
from .gcloud import GCloudRunner
from .gcs_cache import (
    build_deterministic_bundle,
    gcs_suite_cache_uris,
)
from .run_manifest import MANIFEST_NAME, MANIFEST_VERSION, load_run_manifest, validate_shard_files
from .stats import WelchComparison, apply_holm_bonferroni_gate, welch_compare_samples
from .zones import (
    MACHINE_CATALOG,
    estimate_stage_cost_usd,
    required_machines_for_stage,
    select_cheapest_zone,
)

STAGES = ("t0-t2", "t3-net", "t3-bigmem")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def validate_run_id(run_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", run_id):
        raise ValueError("Run ID must contain only lowercase letters, numbers and hyphens")
    return run_id


def load_matrix() -> List[Dict[str, Any]]:
    matrix_path = repo_root() / "configs" / "matrix.json"
    data = json.loads(matrix_path.read_text(encoding="utf-8"))
    return list(data["shards"])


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
    if any(s["id"] in {"t3-http-gateway", "t3-c250k-fanout"} for s in pending):
        all_langs = sorted({*all_langs, "go"})
    all_corpora = sorted({c for s in pending for c in s.get("corpora", [])})
    kova_tags = [target.partition(":")[2] for target in
                 build_candidates(["kova"], anchor_base, anchor_prev, head_tag)] if "kova" in all_langs else []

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
                "bench_kova_tags": ",".join(kova_tags),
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
                remote_cmd = shlex.join([
                    "/mnt/bench/suite/scripts/vm_worker_shard.sh",
                    "--bucket", runner.clean_bucket,
                    "--run-id", run_id,
                    "--shard", shard_key,
                    "--rounds", str(rounds),
                    "--langs", langs_csv,
                    "--anchor-base", anchor_base,
                    "--anchor-prev", anchor_prev,
                    "--head", head_tag,
                    "--track", track,
                    "--loadgen-ip", loadgen_ip,
                ])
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


def _plan_run(args: argparse.Namespace) -> tuple[dict, dict]:
    root = repo_root()
    langs = list(dict.fromkeys(x.strip() for x in args.langs.split(",") if x.strip()))
    archs = ["x86_64", "aarch64"] if args.arch == "both" else [args.arch]
    for tag in (args.anchor_base, args.anchor_prev, args.head):
        if tag and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", tag):
            raise ValueError(f"Invalid Kova version tag {tag!r}")
    all_shards = filter_shards(load_matrix(), args.phase, langs)
    if not all_shards:
        raise ValueError("No workload entries match the selected phase and languages")
    groups = defaultdict(list)
    expected = {}
    for arch in archs:
        for stage in STAGES:
            if stage == "t3-bigmem" and arch != "x86_64":
                continue
            for shard in (s for s in all_shards if s["phase"] == stage):
                shard_id = f"{shard['id']}-{arch}"
                active_languages = shard["active_languages"]
                try:
                    candidates = comparison_candidates(active_languages, args.anchor_base,
                                                      args.anchor_prev, args.head, args.rounds)
                    for target in candidates:
                        resolve_runner(root / "workloads", shard_id, target)
                except ValueError as exc:
                    raise ValueError(f"Shard {shard_id}: {exc}") from exc
                if f"{shard_id}.jsonl" in expected:
                    raise ValueError(f"Duplicate scheduled shard {shard_id}")
                expected[f"{shard_id}.jsonl"] = {
                    "id": shard_id, "languages": active_languages, "targets": candidates,
                }
                groups[arch, stage].append(shard)
    if not expected:
        raise ValueError("No workload entries match the selected architectures")
    config = {
        "phase": args.phase, "track": args.track, "languages": langs, "architectures": archs,
        "rounds": args.rounds, "anchor_base": args.anchor_base, "anchor_prev": args.anchor_prev,
        "head": args.head, "shards": expected,
    }
    _comparison_pair(config)
    return config, groups


def _kova_targets_by_arch(config: dict) -> dict[str, list[str]]:
    return {
        arch: list(dict.fromkeys(
            target for shard in config["shards"].values() if shard["id"].endswith(f"-{arch}")
            for target in shard["targets"] if target.startswith("kova:")
        ))
        for arch in config["architectures"]
    }


def _check_kova_archives(runner: GCloudRunner, config: dict) -> None:
    helper = str(repo_root() / "scripts" / "cache_integrity.sh")
    for arch, targets in _kova_targets_by_arch(config).items():
        for target in targets:
            tag = target.partition(":")[2]
            res = runner.exec(
                ["env", f"CLOUDSDK_CORE_PROJECT={runner.project}", "bash", "-euc",
                 'source "$1"; check_kova_anchor "$2" "$3" "$4"', "bash",
                 helper, runner.clean_bucket, arch, tag],
                check=False,
            )
            if res.returncode:
                raise ValueError(f"Kova archive preflight failed for {arch}/{tag}: {res.stderr.strip()}")


def cmd_verify_builds(args: argparse.Namespace) -> int:
    config, _ = _plan_run(args)
    if args.arch == "both" or platform.system() != "Linux" or platform.machine() != args.arch:
        raise ValueError("verify-builds requires a native Linux runner for the requested architecture")
    targets = _kova_targets_by_arch(config)[args.arch]
    root = repo_root()
    with tempfile.TemporaryDirectory(prefix="kova-bench-build-") as tmp:
        work = Path(tmp)
        (work / "suite").mkdir()
        (work / "suite" / "workloads").symlink_to(root / "workloads", target_is_directory=True)
        for target in targets:
            tag = target.partition(":")[2]
            print(f"[build gate] fetching {args.arch}/{tag}", flush=True)
            subprocess.run(
                ["bash", "-euc", 'source "$1"; fetch_kova_anchor "$2" "$3" "$4" "$5"', "bash",
                 str(root / "scripts" / "cache_integrity.sh"), args.bucket, args.arch, tag,
                 str(work / "kova" / tag)],
                check=True,
            )
        for shard in config["shards"].values():
            for target in shard["targets"]:
                if target in targets:
                    print(f"[build gate] verifying {shard['id']} with {target}", flush=True)
                    run_isolated_target(
                        work_root=work, shard=shard["id"], target=target, track=args.track,
                        pair_index=-1, leg="preflight", require_staged_kova=True,
                    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    root = repo_root()
    run_id = validate_run_id(args.run_id or datetime.now(timezone.utc).strftime("run-%Y%m%d-%H%M%S"))
    config, groups = _plan_run(args)
    runner = GCloudRunner(project=args.project, bucket=args.bucket, dry_run=args.dry_run)
    _check_kova_archives(runner, config)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        digest, bundle_path, suite_ext = build_deterministic_bundle(
            root,
            ["configs", "scripts", "src", "workloads"],
            work,
        )
        manifest = {
            **config,
            "schema_version": MANIFEST_VERSION, "run_id": run_id,
            "suite_sha256": digest,
        }
        completed = _prepare_checkpoints(runner, run_id, manifest, work)
        cache_uri, run_uri = gcs_suite_cache_uris(args.bucket, run_id, digest, suite_ext)
        runner.stage_suite_bundle(bundle_path, cache_uri, run_uri)

    allowed_regions = {r.strip() for r in args.regions.split(",") if r.strip()} if args.regions else None

    total_est_usd = 0.0
    for (arch, stage), stage_shards in groups.items():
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


def _prepare_checkpoints(runner: GCloudRunner, run_id: str, manifest: dict, work: Path) -> Set[str]:
    prefix = runner.run_prefix(run_id)
    manifest_uri = f"{prefix}/{MANIFEST_NAME}"
    project = f"--project={runner.project}"
    objects = runner.list_run_objects(run_id)
    shard_prefix = f"{prefix}/shards/"
    shards = {uri for uri in objects if uri.startswith(shard_prefix) and uri.endswith(".jsonl")}
    manifest_path = work / MANIFEST_NAME

    if manifest_uri not in objects:
        if shards:
            raise ValueError(f"Run {run_id} has checkpoints without a run manifest")
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        upload = runner.exec(["gcloud", "storage", "cp", str(manifest_path), manifest_uri,
                              "--if-generation-match=0", project], check=False)
        if upload.returncode == 0:
            return set()
        # Another controller may have created the manifest since the listing.
        objects = runner.list_run_objects(run_id)
        shards = {uri for uri in objects if uri.startswith(shard_prefix) and uri.endswith(".jsonl")}

    runner.exec(["gcloud", "storage", "cp", manifest_uri, str(manifest_path), project])
    if load_run_manifest(manifest_path, run_id) != manifest:
        raise ValueError(f"Run configuration mismatch for {run_id}")
    unexpected = shards - {f"{shard_prefix}{name}" for name in manifest["shards"]}
    if unexpected:
        raise ValueError(f"Unexpected checkpoint objects for {run_id}: {', '.join(sorted(unexpected))}")
    paths = []
    for uri in sorted(shards):
        path = work / uri.rsplit("/", 1)[-1]
        runner.exec(["gcloud", "storage", "cp", uri, str(path), project])
        paths.append(path)
    validate_shard_files(paths, manifest, complete=False)
    return {path.stem for path in paths}


def analyze_jsonl_files(
    jsonl_files: Sequence[Path],
    baseline_target: str,
    experiment_target: str,
) -> List[WelchComparison]:
    if baseline_target == experiment_target:
        raise ValueError("Missing comparison pair: baseline and experiment must be distinct")
    grouped_wall: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    grouped_det: Dict[str, Dict[str, Dict[str, List[float]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )

    for jpath in sorted(jsonl_files):
        seen_shards = set()
        for line in jpath.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            shard = rec["shard"]
            seen_shards.add(shard)
            target = rec["target"]
            grouped_wall[shard][target].append(float(rec["wall_ns"]))
            for dkey in ("alloc_count", "alloc_bytes", "text_bytes", "bss_bytes"):
                if rec.get(dkey) is not None:
                    grouped_det[shard][target][dkey].append(float(rec[dkey]))
        if not seen_shards:
            raise ValueError(f"Zero comparisons: no samples in {jpath}")

    raw_comps: List[WelchComparison] = []
    for shard in sorted(grouped_wall):
        targets = grouped_wall[shard]
        if len(targets.get(baseline_target, [])) < 2 or len(targets.get(experiment_target, [])) < 2:
            raise ValueError(f"Missing comparison pair for shard {shard}: "
                             f"need at least two samples each for {baseline_target} and {experiment_target}")
        det_b = {k: sum(v) / len(v) for k, v in grouped_det[shard][baseline_target].items() if v}
        det_e = {k: sum(v) / len(v) for k, v in grouped_det[shard][experiment_target].items() if v}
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
        raise ValueError("Zero comparisons: no shard JSONL samples found")
    return apply_holm_bonferroni_gate(raw_comps)


def _comparison_pair(manifest: dict, baseline: str = "", experiment: str = "") -> tuple[str, str]:
    common = set.intersection(*(set(shard["targets"]) for shard in manifest["shards"].values()))
    kova_pair = [f"kova:{manifest['anchor_base']}", f"kova:{manifest['head']}"]
    defaults = kova_pair if set(kova_pair) <= common else [
        lang for lang in manifest["languages"] if lang in common
    ]
    if len(defaults) < 2:
        raise ValueError("Missing comparison pair shared by every scheduled shard")
    pair = baseline or defaults[0], experiment or defaults[1]
    if len(set(pair)) != 2 or not set(pair) <= common:
        raise ValueError(f"Missing comparison pair in run manifest for {manifest['run_id']}: "
                         f"{pair[0]} and {pair[1]} must be distinct scheduled targets in every shard")
    return pair


def _analyze_run_directory(args: argparse.Namespace, manifest: dict, directory: Path) -> List[WelchComparison]:
    paths = list(directory.glob("*.jsonl"))
    validate_shard_files(paths, manifest, complete=True)
    pair = _comparison_pair(manifest, args.baseline_target, args.experiment_target)
    return analyze_jsonl_files(paths, *pair)


def render_markdown_report(run_id: str, results: Sequence[WelchComparison]) -> str:
    lines = [
        f"# Kova Benchmark Report (`{run_id}`)",
        "",
        "| Shard | Baseline | Experiment | Norm Speedup | Mean Delta | 95% CI | Adj p-val | Det Alerts | Status |",
        "| :--- | :--- | :--- | ---: | ---: | :--- | ---: | :--- | :--- |",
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
    if args.latest:
        raise ValueError("--latest is unsupported; analyze requires an explicit --run-id")
    if not args.run_id:
        raise ValueError("analyze requires an explicit --run-id")
    run_id = validate_run_id(args.run_id)
    if args.bucket:
        clean = args.bucket.removeprefix("gs://").strip("/")
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / MANIFEST_NAME
            subprocess.run(
                ["gcloud", "storage", "cp", f"gs://{clean}/runs/{run_id}/{MANIFEST_NAME}", str(manifest_path)],
                check=True,
            )
            manifest = load_run_manifest(manifest_path, run_id)
            subprocess.run(
                ["gcloud", "storage", "cp", f"gs://{clean}/runs/{run_id}/shards/*.jsonl", tmp],
                check=True,
            )
            results = _analyze_run_directory(args, manifest, Path(tmp))
    else:
        work = Path(args.input_dir)
        manifest = load_run_manifest(work / MANIFEST_NAME, run_id)
        results = _analyze_run_directory(args, manifest, work)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md = render_markdown_report(run_id, results)
    (out_dir / "report.md").write_text(md, encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps([r.__dict__ for r in results], indent=2),
        encoding="utf-8",
    )
    print(md)
    return 1 if any(r.status == "regression" for r in results) else 0


def _add_schedule_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--phase", choices=["t0-t2", "t3", "all"], default="t0-t2")
    parser.add_argument("--arch", choices=["x86_64", "aarch64", "both"], default="x86_64")
    parser.add_argument("--langs", default="kova")
    parser.add_argument("--anchor-base", default=DEFAULT_ANCHOR)
    parser.add_argument("--anchor-prev", default="")
    parser.add_argument("--head", default=DEFAULT_HEAD)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--track", choices=["idiomatic", "safe-tuned"], default="idiomatic")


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
    _add_schedule_arguments(p_run)
    p_run.add_argument("--project", required=True)
    p_run.add_argument("--regions", default="")
    p_run.add_argument("--run-id", "--resume-run", default="")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_verify = sub.add_parser("verify-builds", help="Build and verify scheduled Kova workloads on a native runner.")
    _add_schedule_arguments(p_verify)
    p_verify.set_defaults(func=cmd_verify_builds)

    p_an = sub.add_parser("analyze", help="Run Welch + Holm-Bonferroni analysis on shard JSONL files.")
    source = p_an.add_mutually_exclusive_group(required=True)
    source.add_argument("--bucket", default="")
    source.add_argument("--input-dir", default="")
    p_an.add_argument("--run-id", default="")
    p_an.add_argument("--latest", action="store_true", help=argparse.SUPPRESS)
    p_an.add_argument("--output-dir", default=".bench-local-out")
    p_an.add_argument("--baseline-target", default="", help="Override the manifest-derived baseline")
    p_an.add_argument("--experiment-target", default="", help="Override the manifest-derived experiment")
    p_an.set_defaults(func=cmd_analyze)

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"benchctl error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
