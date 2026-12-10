"""5-language fairness charter auditor, oracle preflight verifier, and receipt exporter."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
import contextlib
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .stats import (
    DETERMINISTIC_METRIC_KEYS,
    NOISY_RESOURCE_METRIC_KEYS,
    WelchComparison,
    apply_holm_bonferroni_gate,
    filter_numeric_samples,
    welch_compare_samples,
)
from .trajectory import (
    BootstrapComparison,
    DEFAULT_BOOTSTRAP_ITERATIONS,
    DEFAULT_TRAJECTORY_SEED,
    MIN_TAIL_SAMPLES,
    session_block_bootstrap,
)

FIVE_LANGUAGES: Tuple[str, ...] = ("kova", "rust", "go", "zig", "node")

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_NON_IDIOMATIC_GATE_RE = re.compile(
    r"(?:kova-bench:\s*non-idiomatic|#\s*\[\s*cfg\s*\([^\]]*non[_-]?idiomatic[^\]]*\)\s*\])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CharterViolation:
    workload: str
    language: str
    file: str
    line: int
    pattern: str
    snippet: str


@dataclass(frozen=True)
class FairnessAuditResult:
    track: str
    passed: bool
    checked_workloads: Tuple[str, ...]
    checked_files: int
    violations: Tuple[CharterViolation, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "track": self.track,
            "passed": self.passed,
            "checked_workloads": list(self.checked_workloads),
            "checked_files": self.checked_files,
            "violations": [asdict(v) for v in self.violations],
        }


@dataclass(frozen=True)
class OracleCheckItem:
    workload: str
    oracle_file: str
    passed: bool
    deterministic_checksum: str
    negative_input_intercepted: bool
    reason: str = "ok"


@dataclass(frozen=True)
class OracleVerificationResult:
    passed: bool
    checked_oracles: int
    results: Tuple[OracleCheckItem, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_oracles": self.checked_oracles,
            "results": [asdict(r) for r in self.results],
        }


def validate_toolchain_lock_digests(lock_data: Mapping[str, Any]) -> None:
    """Ensure every pinned toolchain defines valid 64-hex SHA-256 digests for x86_64 and aarch64."""
    toolchains = lock_data.get("toolchains")
    if not isinstance(toolchains, Mapping) or not toolchains:
        raise ValueError("toolchains.lock.json must define a non-empty 'toolchains' mapping")

    for tool_name, info in toolchains.items():
        if not isinstance(info, Mapping):
            raise ValueError(f"Toolchain entry {tool_name!r} must be a JSON object")
        sha_map = info.get("sha256")
        if not isinstance(sha_map, Mapping):
            raise ValueError(f"Toolchain {tool_name!r} is missing required 'sha256' digest mapping")
        for arch in ("x86_64", "aarch64"):
            digest = sha_map.get(arch)
            if not isinstance(digest, str) or not _SHA256_HEX_RE.match(digest) or set(digest) == {"0"}:
                raise ValueError(
                    f"Toolchain {tool_name!r} is missing a valid 64-hex SHA-256 digest for {arch!r}"
                )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _is_five_language_workload(wdir: Path) -> bool:
    for lang in FIVE_LANGUAGES:
        if not ((wdir / f"run_{lang}.sh").is_file() or (wdir / lang).is_dir()):
            return False
    return True


def _discover_audit_workloads(
    workloads_root: Path,
    shards: Optional[Sequence[str]] = None,
) -> List[Path]:
    if not workloads_root.is_dir():
        return []

    if shards:
        resolved: List[Path] = []
        for s in shards:
            cand = workloads_root / s
            if not cand.is_dir():
                cand = workloads_root / re.sub(r"-(x86_64|aarch64|arm64|amd64)$", "", s)
            if cand.is_dir() and cand not in resolved:
                resolved.append(cand)
        return sorted(resolved, key=lambda p: p.name)

    candidates = [
        d
        for d in sorted(workloads_root.iterdir(), key=lambda p: p.name)
        if d.is_dir() and not d.name.startswith("_") and not d.name.startswith(".")
    ]
    five_lang = [d for d in candidates if _is_five_language_workload(d)]
    if five_lang:
        return five_lang
    return candidates


def _strip_comments_preserve_lines(source: str) -> List[str]:
    """Remove /* ... */ block comments (preserving newlines) and // line comments."""
    without_blocks = _BLOCK_COMMENT_RE.sub(
        lambda m: "\n" * m.group(0).count("\n"),
        source,
    )
    cleaned: List[str] = []
    for line in without_blocks.splitlines():
        idx = line.find("//")
        if idx >= 0:
            prefix = line[:idx]
            if prefix.count('"') % 2 == 0:
                line = prefix
        cleaned.append(line)
    return cleaned


def audit_fairness_charter(
    workloads_root: Union[Path, str],
    lock_data: Mapping[str, Any],
    track: str = "idiomatic",
    *,
    shards: Optional[Sequence[str]] = None,
) -> FairnessAuditResult:
    """Scan active 5-language workload sources for forbidden unsafe or runtime-safety bypasses."""
    wroot = Path(workloads_root)
    tracks_cfg = lock_data.get("tracks", {})
    if track not in tracks_cfg:
        raise ValueError(f"Track {track!r} is not defined in toolchains.lock.json")

    lang_rules = tracks_cfg[track].get("languages", {})
    ext_to_lang_and_patterns: Dict[str, Tuple[str, List[Tuple[str, re.Pattern[str]]]]] = {}
    for lang, rule in lang_rules.items():
        compiled = [
            (pat_str, re.compile(pat_str))
            for pat_str in rule.get("forbidden_patterns", [])
        ]
        for ext in rule.get("extensions", []):
            ext_to_lang_and_patterns[str(ext)] = (lang, compiled)

    target_dirs = _discover_audit_workloads(wroot, shards=shards)
    e01_frozen_rel: set[str] = set()
    e01_manifest = wroot / "e01-migration.json"
    if e01_manifest.is_file():
        try:
            e01_data = json.loads(e01_manifest.read_text(encoding="utf-8"))
            for item in e01_data.get("migrated", []):
                dest_rel = str(item.get("destination", ""))
                if dest_rel.startswith("workloads/"):
                    e01_frozen_rel.add(dest_rel[len("workloads/"):])
        except (OSError, ValueError, TypeError):
            pass
    violations: List[CharterViolation] = []
    checked_files = 0

    for wdir in target_dirs:
        for src_file in sorted(wdir.rglob("*")):
            if not src_file.is_file():
                continue
            if str(src_file.relative_to(wroot)).replace("\\", "/") in e01_frozen_rel:
                continue
            rel_parts = src_file.relative_to(wdir).parts
            if any(p.startswith(".") or p == "__pycache__" or p == "target" for p in rel_parts):
                continue
            if track == "idiomatic" and any(p in {"non-idiomatic", "unsafe-track"} for p in rel_parts):
                continue

            entry = ext_to_lang_and_patterns.get(src_file.suffix)
            if entry is None:
                continue

            lang, patterns = entry
            raw_text = src_file.read_text(encoding="utf-8", errors="replace")
            raw_lines = raw_text.splitlines()
            clean_lines = _strip_comments_preserve_lines(raw_text)
            checked_files += 1

            gated_next_line = False
            for line_no, code_line in enumerate(clean_lines, start=1):
                orig_line = raw_lines[line_no - 1] if line_no - 1 < len(raw_lines) else code_line
                if track == "idiomatic" and _NON_IDIOMATIC_GATE_RE.search(orig_line):
                    if code_line.strip().startswith("#["):
                        gated_next_line = True
                    continue
                if gated_next_line:
                    gated_next_line = False
                    continue

                for pat_str, pat_re in patterns:
                    if pat_re.search(code_line):
                        violations.append(
                            CharterViolation(
                                workload=wdir.name,
                                language=lang,
                                file=str(src_file.relative_to(wroot)),
                                line=line_no,
                                pattern=pat_str,
                                snippet=orig_line.strip(),
                            )
                        )

    return FairnessAuditResult(
        track=track,
        passed=(len(violations) == 0),
        checked_workloads=tuple(d.name for d in target_dirs),
        checked_files=checked_files,
        violations=tuple(violations),
    )


def _load_python_module(module_path: Path, unique_name: str) -> Any:
    spec = importlib.util.spec_from_file_location(unique_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Python module {module_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[unique_name] = mod
    with contextlib.redirect_stdout(io.StringIO()):
        spec.loader.exec_module(mod)
    return mod


def _invoke_oracle_cli_checksum(oracle_path: Path, source_text: str) -> Tuple[int, str, str]:
    """Execute oracle.py with fast deterministic arguments and return (returncode, stdout, stderr)."""
    if '"fan-out"' in source_text and '"pipeline"' in source_text:
        cmd = [sys.executable, str(oracle_path), "fan-out", "64"]
    elif '"--records"' in source_text and '"--rounds"' in source_text:
        cmd = [sys.executable, str(oracle_path), "--records", "32", "--rounds", "1"]
    elif '"--bytes"' in source_text and '"--passes"' in source_text:
        cmd = [sys.executable, str(oracle_path), "--bytes", "256", "--passes", "2"]
    else:
        cmd = [sys.executable, str(oracle_path)]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _verify_single_oracle(wroot: Path, wdir: Path, oracle_path: Path) -> OracleCheckItem:
    rel_oracle = str(oracle_path.relative_to(wroot))
    source_text = oracle_path.read_text(encoding="utf-8", errors="replace")

    try:
        rc1, out1, err1 = _invoke_oracle_cli_checksum(oracle_path, source_text)
        rc2, out2, _ = _invoke_oracle_cli_checksum(oracle_path, source_text)
    except Exception as exc:
        return OracleCheckItem(
            workload=wdir.name,
            oracle_file=rel_oracle,
            passed=False,
            deterministic_checksum="",
            negative_input_intercepted=False,
            reason=f"oracle_execution_error: {exc}",
        )

    if rc1 != 0 or rc2 != 0:
        return OracleCheckItem(
            workload=wdir.name,
            oracle_file=rel_oracle,
            passed=False,
            deterministic_checksum="",
            negative_input_intercepted=False,
            reason=f"nonzero_exit({rc1}): {err1[:120]}",
        )

    chk1 = out1.splitlines()[-1].strip() if out1 else ""
    chk2 = out2.splitlines()[-1].strip() if out2 else ""
    if not chk1:
        return OracleCheckItem(
            workload=wdir.name,
            oracle_file=rel_oracle,
            passed=False,
            deterministic_checksum="",
            negative_input_intercepted=False,
            reason="empty_checksum",
        )
    if chk1 != chk2:
        return OracleCheckItem(
            workload=wdir.name,
            oracle_file=rel_oracle,
            passed=False,
            deterministic_checksum=chk1,
            negative_input_intercepted=False,
            reason="nondeterministic_checksum",
        )

    mod_name = f"_kova_oracle_audit_{re.sub(r'[^A-Za-z0-9_]', '_', wdir.name)}"
    try:
        mod = _load_python_module(oracle_path, mod_name)
    except Exception as exc:
        return OracleCheckItem(
            workload=wdir.name,
            oracle_file=rel_oracle,
            passed=False,
            deterministic_checksum=chk1,
            negative_input_intercepted=False,
            reason=f"module_import_failed: {exc}",
        )

    intercepted = False
    neg_reason = "missing_negative_input_preflight"

    if hasattr(mod, "verify_negative_input") and callable(mod.verify_negative_input):
        try:
            ok = bool(mod.verify_negative_input())
            intercepted = ok
            neg_reason = "ok" if ok else "verify_negative_input_returned_false"
        except Exception as exc:
            intercepted = False
            neg_reason = f"verify_negative_input_failed: {exc}"
    elif "--verify-negative" in source_text:
        neg_proc = subprocess.run(
            [sys.executable, str(oracle_path), "--verify-negative"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        intercepted = neg_proc.returncode == 0
        neg_reason = "ok" if intercepted else "cli_verify_negative_failed"
    elif hasattr(mod, "validate_frame") and callable(mod.validate_frame):
        bad_truncated = bool(mod.validate_frame(32, 12))
        bad_empty = bool(mod.validate_frame(0, 0))
        intercepted = (not bad_truncated) and (not bad_empty)
        neg_reason = "ok" if intercepted else "validate_frame_accepted_malformed_frame"
    elif hasattr(mod, "evaluate_payload") and callable(mod.evaluate_payload):
        try:
            mod.evaluate_payload("{corrupted-ndjson-payload\n", 1, 1)
            intercepted = False
            neg_reason = "evaluate_payload_accepted_corrupt_json"
        except (ValueError, KeyError, TypeError):
            intercepted = True
            neg_reason = "ok"
    elif hasattr(mod, "expected_checksum") and callable(mod.expected_checksum):
        try:
            mod.expected_checksum("fan-out", -1)
            intercepted = False
            neg_reason = "expected_checksum_accepted_negative_count"
        except (ValueError, KeyError, TypeError):
            intercepted = True
            neg_reason = "ok"
    elif "--selftest" in source_text:
        st_proc = subprocess.run(
            [sys.executable, str(oracle_path), "--selftest"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        bad_proc = subprocess.run(
            [sys.executable, str(oracle_path), "--scale", "__invalid_corrupt_scale__"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        intercepted = st_proc.returncode == 0 and bad_proc.returncode != 0
        neg_reason = "ok" if intercepted else "selftest_or_invalid_scale_failed"
    elif hasattr(mod, "compute_checksum") and callable(mod.compute_checksum):
        rejected_invalid = False
        for bad_args in ((b"", 1), (0, 2, 1), (-1,)):
            try:
                mod.compute_checksum(*bad_args)
            except (ValueError, TypeError, RuntimeError):
                rejected_invalid = True
                break
        mutation_sensitive = True
        try:
            buf_a = bytearray(b"A" * 64)
            buf_b = bytearray(b"A" * 63 + b"B")
            c_a = mod.compute_checksum(buf_a, 1)
            c_b = mod.compute_checksum(buf_b, 1)
            mutation_sensitive = c_a != c_b
        except TypeError:
            pass
        intercepted = rejected_invalid and mutation_sensitive
        neg_reason = "ok" if intercepted else "compute_checksum_failed_negative_or_mutation_guard"

    return OracleCheckItem(
        workload=wdir.name,
        oracle_file=rel_oracle,
        passed=intercepted,
        deterministic_checksum=chk1,
        negative_input_intercepted=intercepted,
        reason=neg_reason,
    )


def verify_workload_oracles(
    workloads_root: Union[Path, str],
    shards: Optional[Sequence[str]] = None,
) -> OracleVerificationResult:
    """Verify deterministic non-empty checksums and negative-input interception across oracle.py files."""
    wroot = Path(workloads_root)
    if not wroot.is_dir():
        return OracleVerificationResult(passed=True, checked_oracles=0, results=())

    if shards:
        dirs: List[Path] = []
        for s in shards:
            d = wroot / s
            if not d.is_dir():
                d = wroot / re.sub(r"-(x86_64|aarch64|arm64|amd64)$", "", s)
            if d.is_dir() and d not in dirs:
                dirs.append(d)
    else:
        dirs = [
            d
            for d in sorted(wroot.iterdir(), key=lambda p: p.name)
            if d.is_dir() and not d.name.startswith("_") and not d.name.startswith(".")
        ]

    items: List[OracleCheckItem] = []
    for wdir in dirs:
        oracle_path = wdir / "oracle.py"
        if not oracle_path.is_file():
            continue
        items.append(_verify_single_oracle(wroot, wdir, oracle_path))

    all_passed = all(item.passed for item in items)
    return OracleVerificationResult(
        passed=all_passed,
        checked_oracles=len(items),
        results=tuple(items),
    )


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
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


def _is_trajectory_shard(records: Sequence[Mapping[str, Any]]) -> bool:
    for r in records:
        if r.get("leg") == "trajectory":
            return True
        if r.get("session_id") and r.get("step_id"):
            return True
    return False


def _summarize_target_records(records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    walls = sorted(float(r["wall_ns"]) for r in records if r.get("wall_ns") is not None)
    summary: Dict[str, Any] = {
        "samples": len(walls),
        "median_wall_ns": round(statistics.median(walls), 3) if walls else 0.0,
        "p95_wall_ns": round(_quantile(walls, 0.95), 3) if walls else 0.0,
        "p99_wall_ns": round(_quantile(walls, 0.99), 3) if walls else 0.0,
    }
    for key in (*DETERMINISTIC_METRIC_KEYS, *NOISY_RESOURCE_METRIC_KEYS):
        if key == "wall_ns":
            continue
        raw_vals = [r.get(key) for r in records if r.get(key) is not None]
        if not raw_vals:
            continue
        nums = filter_numeric_samples(raw_vals)
        if nums:
            summary[key] = round(statistics.median(nums), 3)
        elif any(str(v).lower() == "unsupported" for v in raw_vals):
            summary[key] = "unsupported"
    return summary


def generate_receipt_report(
    input_dir: Union[Path, str],
    output_dir: Union[Path, str],
    lock_path: Optional[Union[Path, str]] = None,
    matrix_path: Optional[Union[Path, str]] = None,
    cache_state: str = "warm-gcs",
    machine_profile: str = "local-dev",
    *,
    track: str = "idiomatic",
    baseline_target: str = "kova:v0.4.3",
    experiment_target: str = "kova:HEAD",
    run_id: str = "local",
    workloads_root: Optional[Union[Path, str]] = None,
    audit_workloads: bool = True,
    verify_oracles: bool = False,
    bootstrap_iterations: int = DEFAULT_BOOTSTRAP_ITERATIONS,
    seed: int = DEFAULT_TRAJECTORY_SEED,
    alpha: float = 0.01,
    min_regression_pct: float = 3.0,
) -> Dict[str, Any]:
    """Export machine-verifiable receipt.json and human-auditable receipt.md from shard JSONLs."""
    if baseline_target == experiment_target:
        raise ValueError(f"baseline_target and experiment_target must differ (got {baseline_target!r})")

    repo = Path(__file__).resolve().parents[2]
    in_path = Path(input_dir)
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    resolved_lock = Path(lock_path) if lock_path is not None else (repo / "configs" / "toolchains.lock.json")
    resolved_matrix = Path(matrix_path) if matrix_path is not None else (repo / "configs" / "matrix.json")
    resolved_workloads = Path(workloads_root) if workloads_root is not None else (repo / "workloads")

    lock_data = json.loads(resolved_lock.read_text(encoding="utf-8"))
    validate_toolchain_lock_digests(lock_data)
    lock_sha256 = _sha256_file(resolved_lock)

    matrix_shards: Dict[str, Dict[str, Any]] = {}
    if resolved_matrix.is_file():
        mdata = json.loads(resolved_matrix.read_text(encoding="utf-8"))
        for item in mdata.get("shards", []):
            matrix_shards[str(item["id"])] = item

    jsonl_files = sorted(in_path.glob("*.jsonl"))
    if not jsonl_files:
        raise ValueError(f"No shard JSONL files found in {in_path}")

    evidence_entries: List[Dict[str, Any]] = []
    combined_hasher = hashlib.sha256()
    records_by_shard: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    all_shard_records: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    total_non_warmup = 0

    for jfile in jsonl_files:
        f_sha = _sha256_file(jfile)
        f_bytes = jfile.stat().st_size
        combined_hasher.update(f"{jfile.name}:{f_sha}\n".encode("utf-8"))
        line_count = 0
        for raw_line in jfile.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            rec = json.loads(raw_line)
            if rec.get("is_warmup"):
                continue
            rec_run_id = rec.get("run_id")
            if run_id and run_id != "local" and rec_run_id and str(rec_run_id) != run_id:
                raise ValueError(
                    f"Run ID contamination in {jfile.name}: record has run_id={rec_run_id!r}, expected {run_id!r}"
                )
            line_count += 1
            total_non_warmup += 1
            shard = str(rec["shard"])
            target = str(rec["target"])
            records_by_shard[shard][target].append(rec)
            all_shard_records[shard].append(rec)
        evidence_entries.append(
            {
                "file": jfile.name,
                "sha256": f_sha,
                "bytes": f_bytes,
                "records": line_count,
            }
        )

    if total_non_warmup == 0:
        raise ValueError(f"Zero non-warmup benchmark records found across {len(jsonl_files)} JSONL files")

    combined_evidence_sha256 = combined_hasher.hexdigest()

    # Evaluate per-shard statistical comparisons (Welch for ABBA, Session-Block Bootstrap for Trajectory).
    raw_entries: List[Dict[str, Any]] = []
    for shard in sorted(records_by_shard):
        target_map = records_by_shard[shard]
        missing = [t for t in (baseline_target, experiment_target) if t not in target_map]
        if missing:
            raise ValueError(
                f"Shard {shard!r} is missing required comparison target(s) {missing} "
                f"(present targets: {sorted(target_map)})"
            )

        base_recs = target_map[baseline_target]
        exp_recs = target_map[experiment_target]
        is_traj = _is_trajectory_shard(base_recs) or _is_trajectory_shard(exp_recs)

        if is_traj:
            bcomp: BootstrapComparison = session_block_bootstrap(
                [*base_recs, *exp_recs],
                shard=shard,
                baseline_target=baseline_target,
                experiment_target=experiment_target,
                iterations=bootstrap_iterations,
                seed=seed,
                alpha=alpha,
                min_regression_pct=min_regression_pct,
            )
            raw_entries.append(
                {
                    "shard": shard,
                    "method": "session_block_bootstrap",
                    "baseline_target": baseline_target,
                    "experiment_target": experiment_target,
                    "n_base": bcomp.n_base,
                    "n_exp": bcomp.n_exp,
                    "sessions_base": bcomp.sessions_base,
                    "sessions_exp": bcomp.sessions_exp,
                    "median_base_ns": bcomp.median_base_ns,
                    "median_exp_ns": bcomp.median_exp_ns,
                    "normalized_speedup": bcomp.normalized_speedup,
                    "mean_delta_pct": bcomp.mean_delta_pct,
                    "ci95_low_pct": bcomp.ci95_low_pct,
                    "ci95_high_pct": bcomp.ci95_high_pct,
                    "p_one_sided": bcomp.p_one_sided,
                    "p_adjusted": bcomp.p_adjusted,
                    "p95_base_ns": bcomp.p95_base_ns,
                    "p95_exp_ns": bcomp.p95_exp_ns,
                    "p99_base_ns": bcomp.p99_base_ns,
                    "p99_exp_ns": bcomp.p99_exp_ns,
                    "tail_quantiles_descriptive_only": bcomp.tail_quantiles_descriptive_only,
                    "tail_guard_reason": bcomp.tail_guard_reason,
                    "deterministic_alerts": list(bcomp.deterministic_alerts),
                    "resource_alerts": list(bcomp.resource_alerts),
                    "raw_status": bcomp.status,
                }
            )
        else:
            base_walls = sorted(float(r["wall_ns"]) for r in base_recs)
            exp_walls = sorted(float(r["wall_ns"]) for r in exp_recs)
            det_b: Dict[str, object] = {}
            det_e: Dict[str, object] = {}
            for dkey in DETERMINISTIC_METRIC_KEYS:
                b_nums = filter_numeric_samples([r.get(dkey) for r in base_recs if r.get(dkey) is not None])
                e_nums = filter_numeric_samples([r.get(dkey) for r in exp_recs if r.get(dkey) is not None])
                if b_nums:
                    det_b[dkey] = sum(b_nums) / len(b_nums)
                if e_nums:
                    det_e[dkey] = sum(e_nums) / len(e_nums)

            res_b = {
                rkey: [r.get(rkey) for r in base_recs if r.get(rkey) is not None]
                for rkey in ("simultaneous_tree_peak_rss_kib", "simultaneous_tree_peak_pss_kib", "os_write_bytes")
            }
            res_e = {
                rkey: [r.get(rkey) for r in exp_recs if r.get(rkey) is not None]
                for rkey in ("simultaneous_tree_peak_rss_kib", "simultaneous_tree_peak_pss_kib", "os_write_bytes")
            }

            wcomp: WelchComparison = welch_compare_samples(
                shard=shard,
                baseline_target=baseline_target,
                experiment_target=experiment_target,
                base_ns=base_walls,
                exp_ns=exp_walls,
                det_base=det_b,
                det_exp=det_e,
                resource_base=res_b,
                resource_exp=res_e,
                resource_alpha=alpha,
                resource_min_regression_pct=min_regression_pct,
            )
            low_tail = min(len(base_walls), len(exp_walls)) < MIN_TAIL_SAMPLES
            raw_entries.append(
                {
                    "shard": shard,
                    "method": "welch",
                    "baseline_target": baseline_target,
                    "experiment_target": experiment_target,
                    "n_base": wcomp.n_base,
                    "n_exp": wcomp.n_exp,
                    "sessions_base": wcomp.n_base,
                    "sessions_exp": wcomp.n_exp,
                    "median_base_ns": round(wcomp.median_base_ns, 3),
                    "median_exp_ns": round(wcomp.median_exp_ns, 3),
                    "normalized_speedup": wcomp.normalized_speedup,
                    "mean_delta_pct": wcomp.mean_delta_pct,
                    "ci95_low_pct": wcomp.ci95_low_pct,
                    "ci95_high_pct": wcomp.ci95_high_pct,
                    "p_one_sided": wcomp.p_one_sided,
                    "p_adjusted": 1.0,
                    "p95_base_ns": round(_quantile(base_walls, 0.95), 3),
                    "p95_exp_ns": round(_quantile(exp_walls, 0.95), 3),
                    "p99_base_ns": round(_quantile(base_walls, 0.99), 3),
                    "p99_exp_ns": round(_quantile(exp_walls, 0.99), 3),
                    "tail_quantiles_descriptive_only": low_tail,
                    "tail_guard_reason": "low_sample_count" if low_tail else None,
                    "deterministic_alerts": list(wcomp.deterministic_alerts),
                    "resource_alerts": list(wcomp.resource_alerts),
                    "raw_status": wcomp.status,
                }
            )

    if not raw_entries:
        raise ValueError("Zero valid shard comparisons were produced")

    # Apply Holm-Bonferroni step-down adjustment across all shard comparisons uniformly.
    proxy_comps = [
        WelchComparison(
            shard=e["shard"],
            baseline_target=e["baseline_target"],
            experiment_target=e["experiment_target"],
            n_base=e["n_base"],
            n_exp=e["n_exp"],
            median_base_ns=e["median_base_ns"],
            median_exp_ns=e["median_exp_ns"],
            normalized_speedup=e["normalized_speedup"],
            mean_delta_pct=e["mean_delta_pct"],
            ci95_low_pct=e["ci95_low_pct"],
            ci95_high_pct=e["ci95_high_pct"],
            t_stat=0.0,
            df=float(max(1, e["n_base"] + e["n_exp"] - 2)),
            p_one_sided=float(e["p_one_sided"]),
            deterministic_alerts=tuple(e["deterministic_alerts"]),
            resource_alerts=tuple(e["resource_alerts"]),
        )
        for e in raw_entries
    ]
    gated_proxies = apply_holm_bonferroni_gate(proxy_comps, alpha=alpha, min_regression_pct=min_regression_pct)

    comparisons_out: List[Dict[str, Any]] = []
    for entry, gated in zip(raw_entries, gated_proxies):
        merged = dict(entry)
        merged.pop("raw_status", None)
        merged["p_adjusted"] = gated.p_adjusted
        merged["status"] = gated.status
        comparisons_out.append(merged)

    target_summaries: Dict[str, Dict[str, Any]] = {}
    for shard in sorted(records_by_shard):
        target_summaries[shard] = {
            target: _summarize_target_records(recs)
            for target, recs in sorted(records_by_shard[shard].items())
        }

    fairness_result: Optional[FairnessAuditResult] = None
    if audit_workloads and resolved_workloads.is_dir():
        fairness_result = audit_fairness_charter(resolved_workloads, lock_data, track=track)

    oracle_result: Optional[OracleVerificationResult] = None
    if verify_oracles and resolved_workloads.is_dir():
        oracle_result = verify_workload_oracles(resolved_workloads)

    toolchain_versions = {
        name: str(info.get("version", ""))
        for name, info in lock_data.get("toolchains", {}).items()
    }
    toolchain_digests = {
        name: dict(info.get("sha256", {}))
        for name, info in lock_data.get("toolchains", {}).items()
    }
    track_charter = lock_data.get("tracks", {}).get(track, {})

    tail_disclaimers: List[str] = []
    for comp in comparisons_out:
        if comp["tail_quantiles_descriptive_only"]:
            tail_disclaimers.append(
                f"Shard `{comp['shard']}` (`n_base={comp['n_base']}`, `n_exp={comp['n_exp']}`, "
                f"`sessions_base={comp['sessions_base']}`, `sessions_exp={comp['sessions_exp']}`): "
                f"p95/p99 tail quantiles are **descriptive only** (`{comp['tail_guard_reason']}`) "
                f"and excluded from automatic regression circuit-breaking."
            )

    receipt_payload: Dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "track": track,
        "machine_profile": machine_profile,
        "cache_state": cache_state,
        "baseline_target": baseline_target,
        "experiment_target": experiment_target,
        "toolchain_lock": {
            "path": resolved_lock.name,
            "sha256": lock_sha256,
            "schema_version": lock_data.get("schema_version", 1),
            "versions": toolchain_versions,
            "digests": toolchain_digests,
            "track_charter": track_charter,
        },
        "matrix_shard_count": len(matrix_shards),
        "evidence": {
            "combined_sha256": combined_evidence_sha256,
            "files": evidence_entries,
        },
        "fairness_audit": fairness_result.to_dict() if fairness_result is not None else None,
        "oracle_verification": oracle_result.to_dict() if oracle_result is not None else None,
        "comparisons": comparisons_out,
        "target_summaries": target_summaries,
        "tail_latency_disclaimers": tail_disclaimers,
    }

    md_text = render_receipt_markdown(receipt_payload)
    (out_path / "receipt.json").write_text(
        json.dumps(receipt_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (out_path / "receipt.md").write_text(md_text, encoding="utf-8")
    return receipt_payload


def render_receipt_markdown(receipt: Mapping[str, Any]) -> str:
    """Render a human-auditable Markdown benchmark receipt from structured receipt payload."""
    tlock = receipt["toolchain_lock"]
    versions_inline = ", ".join(f"{k}={v}" for k, v in sorted(tlock["versions"].items()))
    audit = receipt.get("fairness_audit")
    audit_badge = (
        "PASS (0 violations)"
        if audit and audit.get("passed")
        else ("FAIL" if audit else "SKIPPED")
    )

    lines: List[str] = [
        f"# Kova Benchmark Evidence Receipt (`{receipt['run_id']}`)",
        "",
        "## Provenance & Environment Metadata",
        "",
        f"- **Track**: `{receipt['track']}`",
        f"- **Machine Profile**: `{receipt['machine_profile']}`",
        f"- **Cache State**: `{receipt['cache_state']}`",
        f"- **Toolchain Lock SHA-256**: `{tlock['sha256']}`",
        f"- **Pinned Toolchains**: `{versions_inline}`",
        f"- **Combined JSONL Evidence SHA-256**: `{receipt['evidence']['combined_sha256']}`",
        f"- **Fairness Charter Audit**: **{audit_badge}**",
    ]

    oracle = receipt.get("oracle_verification")
    if oracle is not None:
        o_badge = "PASS" if oracle.get("passed") else "FAIL"
        lines.append(
            f"- **Oracle Preflight Verification**: **{o_badge}** ({oracle.get('checked_oracles', 0)} oracles checked)"
        )

    lines.extend(
        [
            "",
            "## Shard Comparison Gates (95% Confidence Intervals)",
            "",
            "| Shard | Method | Baseline | Experiment | Speedup | Mean Delta | 95% CI | Adj p-val | Det / Resource Alerts | Tail Guard | Status |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | :--- | ---: | :--- | :--- | :--- |",
        ]
    )

    for comp in receipt.get("comparisons", []):
        all_alerts = [*comp.get("deterministic_alerts", []), *comp.get("resource_alerts", [])]
        alert_cell = "; ".join(all_alerts) if all_alerts else "-"
        tail_cell = (
            f"descriptive-only (`{comp['tail_guard_reason']}`)"
            if comp.get("tail_quantiles_descriptive_only")
            else "active"
        )
        lines.append(
            f"| `{comp['shard']}` | `{comp['method']}` | `{comp['baseline_target']}` | "
            f"`{comp['experiment_target']}` | `{comp['normalized_speedup']:.3f}x` | "
            f"`{comp['mean_delta_pct']:+.2f}%` | "
            f"`[{comp['ci95_low_pct']:+.2f}%, {comp['ci95_high_pct']:+.2f}%]` | "
            f"`{comp['p_adjusted']:.4f}` | {alert_cell} | {tail_cell} | **{comp['status']}** |"
        )

    disclaimers = receipt.get("tail_latency_disclaimers", [])
    if disclaimers:
        lines.extend(["", "## Low-Sample Tail-Latency Disclaimers", ""])
        for note in disclaimers:
            lines.append(f"- {note}")

    lines.extend(["", "## Evidence Digests", ""])
    for ev in receipt["evidence"]["files"]:
        lines.append(
            f"- `{ev['file']}`: `sha256:{ev['sha256']}` ({ev['records']} records, {ev['bytes']} bytes)"
        )

    if audit and not audit.get("passed"):
        lines.extend(["", "## Fairness Charter Violations", ""])
        for v in audit.get("violations", []):
            lines.append(
                f"- `{v['file']}:{v['line']}` (`{v['language']}`): matched `{v['pattern']}` in `{v['snippet']}`"
            )

    return "\n".join(lines) + "\n"
