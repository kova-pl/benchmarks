#!/usr/bin/env python3
"""Measure Kova compile costs across cache-acceleration and CGU matrices."""

from __future__ import annotations

import argparse
from contextlib import suppress
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE = Path(__file__).resolve().parent
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kova_bench.profiler import profile_command  # noqa: E402

SCHEMA_VERSION = 1
PACKAGE_TIERS = (20, 50)
SCENARIOS = (
    "cold",
    "warm_noop",
    "warm_restore",
    "private_body_edit",
    "public_sig_edit",
)
CACHE_ACCEL_VALUES = (0, 1)
CGU_COUNTS = (1, 2, 4)
OPT_LEVEL = "0"
MIB = 1024 ** 2
KIB = 1024
DEFAULT_ROUNDS = 3
PRIVATE_BIAS = 3
EDITED_PRIVATE_BIAS = 11
PUBLIC_OFFSET = 17
PUBLIC_WEIGHT = 7
HASH_WEIGHT_BASE = 1_000_000_007
HASH_WEIGHT_STRIDE = 2


def shared_package(count: int) -> int:
    if count not in PACKAGE_TIERS:
        raise ValueError(f"expected a package tier from {PACKAGE_TIERS}, got {count}")
    return max(4, count // 4)


def private_leaf(count: int) -> int:
    return count - 1


def package_name(index: int) -> str:
    return f"pkg{index:03d}"


def build_dag(count: int) -> tuple[tuple[int, ...], ...]:
    """A private chain plus fan-in from the shared package at every fifth node."""
    if count not in PACKAGE_TIERS:
        raise ValueError(f"expected a package tier from {PACKAGE_TIERS}, got {count}")
    shared = shared_package(count)
    dag: list[tuple[int, ...]] = []
    for index in range(count):
        if index == 0:
            deps: tuple[int, ...] = ()
        else:
            deps = (index - 1,)
            if index > shared and index % 5 == 0:
                deps = tuple(sorted({index - 1, shared}))
        dag.append(deps)
    return tuple(dag)


def fnv1a_32(name: str) -> int:
    h = 2166136261
    for byte in name.encode("utf-8"):
        h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
    return h


def kova_mod_manifest(name: str) -> str:
    fp = (0x70C04210 << 32) | fnv1a_32(name)
    return (
        "pub const mod_info = Mod {\n"
        f'    name: "{name}",\n'
        f"    fingerprint: 0x{fp:016x},\n"
        '    version: "0.1.0",\n'
        '    kova: "0.5.0",\n'
        "    capabilities: [],\n"
        "    deps: .{},\n"
        "}\n"
    )


def package_path(root: Path, index: int) -> Path:
    name = package_name(index)
    return root / "src" / name / f"{name}.kova"


def write_source(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(source)


def private_bias_source(bias: int) -> str:
    return f"return seed % 97 + {bias}"


@lru_cache(maxsize=None)
def expected_checksum(count: int, scenario: str) -> int:
    """Return the exact signed 64-bit executable checksum for a scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario}")
    shared = shared_package(count)
    dag = build_dag(count)
    private_edited = scenario == "private_body_edit"

    @lru_cache(maxsize=None)
    def anchor_bias(seed: int, weight: int) -> int:
        total = seed % 97 + PUBLIC_OFFSET
        if weight > 0:
            total += weight
        return total

    @lru_cache(maxsize=None)
    def package_value(index: int, seed: int) -> int:
        bias = EDITED_PRIVATE_BIAS if private_edited and index == private_leaf(count) else PRIVATE_BIAS
        total = seed * 3 + index + (seed % 97 + bias)
        for offset_index, dependency in enumerate(dag[index], 1):
            if dependency == shared:
                total += anchor_bias(seed + offset_index, PUBLIC_WEIGHT)
            total += package_value(dependency, seed + offset_index)
        return total

    return sum(
        package_value(index, index + 1)
        * (HASH_WEIGHT_BASE + HASH_WEIGHT_STRIDE * index)
        for index in range(count)
    )


def _package_source(index: int, deps: tuple[int, ...], count: int) -> str:
    shared = shared_package(count)
    name = package_name(index)
    lines = [f"package {name}", ""]
    for dependency in deps:
        dependency_name = package_name(dependency)
        symbols = f"compute_{dependency_name}"
        if dependency == shared:
            symbols += ", anchor_bias"
        lines.append(f"import {dependency_name}.{{{symbols}}}")
    lines.append("")
    if index == shared:
        lines.extend([
            "pub type BiasInput = i64",
            "pub type BiasWideInput = i64",
            f"pub const PUBLIC_OFFSET: i64 = {PUBLIC_OFFSET}",
            "",
            "pub fn anchor_bias(seed: BiasInput, weight: BiasInput) -> BiasInput {",
            f"    let mut total: i64 = seed % 97 + PUBLIC_OFFSET",
            "    if weight > 0 { total = total + weight }",
            "    return total",
            "}",
            "",
        ])
    lines.extend([
        f"fn private_bias_{name}(seed: i64) -> i64 {{",
        f"    {private_bias_source(PRIVATE_BIAS)}",
        "}",
        "",
        f"pub fn compute_{name}(seed: i64) -> i64 {{",
        f"    let mut total: i64 = seed * 3 + {index} + private_bias_{name}(seed)",
    ])
    for offset, dependency in enumerate(deps, 1):
        if dependency == shared:
            lines.append(f"    total = total + anchor_bias(seed + {offset}, {PUBLIC_WEIGHT})")
        lines.append(f"    total = total + compute_{package_name(dependency)}(seed + {offset})")
    lines.extend(["    return total", "}", ""])
    return "\n".join(lines)


def generate_workspace(root: Path, count: int) -> None:
    """Write a deterministic Kova monorepo with one executable entry."""
    if count not in PACKAGE_TIERS:
        raise ValueError(f"expected a package tier from {PACKAGE_TIERS}, got {count}")
    root.mkdir(parents=True, exist_ok=True)
    write_source(root / "mod.kova", kova_mod_manifest("t0b_incremental_matrix"))
    dag = build_dag(count)
    for index, deps in enumerate(dag):
        write_source(package_path(root, index), _package_source(index, deps, count))
    lines = ["package main", "", "import std.fmt.{fmt_i64}"]
    lines.extend(
        f"import {package_name(index)}.{{compute_{package_name(index)}}}"
        for index in range(count)
    )
    lines.extend(["", "@io", "pub fn main() -> i64 {", "    let mut total: i64 = 0"])
    lines.extend(
        f"    total = total + compute_{package_name(index)}({index + 1})"
        f" * {HASH_WEIGHT_BASE + HASH_WEIGHT_STRIDE * index}"
        for index in range(count)
    )
    lines.extend(["    println(fmt_i64(total))", "    return 0", "}", ""])
    write_source(root / "src" / "main.kova", "\n".join(lines))


def apply_edit(root: Path, count: int, scenario: str) -> None:
    """Apply exactly one deterministic edit, leaving the tree ready for the build."""
    if scenario == "private_body_edit":
        path = package_path(root, private_leaf(count))
        before = private_bias_source(PRIVATE_BIAS)
        after = private_bias_source(EDITED_PRIVATE_BIAS)
    elif scenario == "public_sig_edit":
        path = package_path(root, shared_package(count))
        before = "pub fn anchor_bias(seed: BiasInput, weight: BiasInput) -> BiasInput {"
        after = "pub fn anchor_bias(seed: BiasWideInput, weight: BiasInput) -> BiasInput {"
    else:
        raise ValueError(f"scenario {scenario} has no edit")
    source = path.read_text(encoding="utf-8")
    if source.count(before) != 1:
        raise ValueError(f"{path}: expected exactly one edit target {before!r}")
    write_source(path, source.replace(before, after, 1))


def normalize_kova_version(text: str) -> str:
    return " ".join(text.split())


def compiler_candidates(explicit: str | None = None) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    for value in (os.environ.get("KOVA_BIN"), os.environ.get("KEEL_BIN")):
        if value:
            candidates.append(Path(value).expanduser())
    for root in (REPO_ROOT, REPO_ROOT.parent):
        for name in ("kova", "keelc"):
            candidates.extend((
                root / "build" / name,
                root / "build" / "macos-arm64-release" / name,
                root / "build-unified" / name,
            ))
    for name in ("kova", "keelc"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    return tuple(candidates)


def resolve_kova(explicit: str | None = None) -> Path:
    for candidate in compiler_candidates(explicit):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    raise FileNotFoundError(
        "Kova compiler not found; pass --kova, set KOVA_BIN, or build "
        "build-unified/kova under this repository or its parent"
    )


def tool_version(executable: Path) -> str:
    result = subprocess.run(
        [str(executable), "--version"], capture_output=True, text=True, timeout=30,
    )
    if result.returncode:
        raise ValueError(f"{executable}: --version exited {result.returncode}\n{result.stderr.strip()}")
    return normalize_kova_version(result.stdout.strip() or result.stderr.strip())


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def cache_root(round_dir: Path) -> Path:
    return round_dir / "cache"


def workspace_root(round_dir: Path) -> Path:
    return round_dir / "workspace"


def binary_path(round_dir: Path) -> Path:
    return round_dir / "app"


def build_environment(
    round_dir: Path, cache_accel: int, cgu_count: int, kova: Path,
) -> dict[str, str]:
    cache = cache_root(round_dir)
    temporary = round_dir / "tmp"
    cache.mkdir(parents=True, exist_ok=True)
    temporary.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for name in (
        "KEEL_CACHE_ACCEL", "KEEL_CGU_COUNT", "KEEL_CGU_CACHE", "KEEL_FRONTEND_CACHE",
        "KEEL_LOCAL_CACHE_DIR", "KEEL_GLOBAL_CACHE", "KEEL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR",
        "KOVA_CACHE_DIR", "TMPDIR", "TMP", "TEMP",
    ):
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(
        KEEL_CACHE_ACCEL=str(cache_accel),
        KEEL_CGU_COUNT=str(cgu_count),
        KEEL_CGU_CACHE="1",
        KEEL_FRONTEND_CACHE="1",
        KEEL_CACHE_DIR=str(cache / "local"),
        KEEL_GLOBAL_CACHE_DIR=str(cache / "global"),
        KOVA_CACHE_DIR=str(cache / "local"),
        TMPDIR=str(temporary),
        TMP=str(temporary),
        TEMP=str(temporary),
        LC_ALL="C",
    )
    runtime = kova.parent / "libkeel_rt.a"
    if runtime.is_file() and "KEEL_BACKEND_RSP" not in env:
        response = kova.parent / "keel_backend_libs.rsp"
        if response.is_file():
            env["KEEL_BACKEND_RSP"] = str(response)
    return env


def build_command(kova: Path, workspace: Path, binary: Path) -> list[str]:
    return [
        str(kova),
        "build",
        str(workspace),
        f"-O{OPT_LEVEL}",
        "-o",
        str(binary),
        "--timings",
        "--format=json",
    ]


def timing_command(kova: Path, workspace: Path, binary: Path, metrics_path: Path) -> list[str]:
    return [*build_command(kova, workspace, binary), "--timings-chrome", str(metrics_path)]


TIMING_KEYS = (
    "project_resolve_us",
    "load_lex_us",
    "parse_collect_us",
    "comptime_us",
    "sema_emit_kir_us",
    "kir_deserialize_us",
    "llvm_lower_us",
    "llvm_codegen_us",
    "lld_link_us",
    "cgu_total",
    "cgu_hits",
    "cgu_misses",
    "frontend_whole_hits",
    "frontend_patch_hits",
    "frontend_package_hits",
    "frontend_package_misses",
    "frontend_invalidations",
    "total_us",
)

CHROME_CATEGORY_TO_TIMING = {
    "parse": "parse_collect_us",
    "sema": "sema_emit_kir_us",
    "hir": "comptime_us",
    "ir_lower": "llvm_lower_us",
    "kir_deserialize": "kir_deserialize_us",
    "llvm_lower": "llvm_lower_us",
    "llvm_codegen": "llvm_codegen_us",
    "lld_link": "lld_link_us",
}


def _parse_json_records(text: str) -> list[dict]:
    records = []
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def parse_timings(stdout: str) -> dict[str, int]:
    for value in reversed(_parse_json_records(stdout)):
        if not isinstance(value, dict) or "project_resolve_us" not in value:
            continue
        missing = [key for key in TIMING_KEYS if type(value.get(key)) is not int or value[key] < 0]
        if missing:
            raise ValueError(f"compiler timings missing or invalid fields: {missing}")
        return {key: value[key] for key in TIMING_KEYS}
    raise ValueError("compiler did not emit a JSON timings record")


def parse_timing_trace(path: Path) -> dict[str, int]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: build timing trace is not an object")
    timings = {key: 0 for key in TIMING_KEYS}
    events = payload.get("traceEvents")
    if events is not None:
        for event in events:
            if not isinstance(event, dict):
                continue
            key = CHROME_CATEGORY_TO_TIMING.get(str(event.get("cat", "")))
            if key:
                timings[key] += int(event.get("dur_us", 0))
        timings["total_us"] = int(
            next((span.get("dur_us", 0) for span in events
                  if isinstance(span, dict) and span.get("name") in {"kova build", "keelc build"}), 0)
        )
        return timings
    timings.update({
        "project_resolve_us": int(payload.get("project_resolve_us", 0)),
        "load_lex_us": int(payload.get("load_lex_us", 0)),
        "parse_collect_us": int(payload.get("parse_collect_us", 0)),
        "comptime_us": int(payload.get("comptime_us", 0)),
        "sema_emit_kir_us": int(payload.get("sema_emit_kir_us", 0)),
        "kir_deserialize_us": int(payload.get("kir_deserialize_us", 0)),
        "llvm_lower_us": int(payload.get("llvm_lower_us", 0)),
        "llvm_codegen_us": int(payload.get("llvm_codegen_us", 0)),
        "lld_link_us": int(payload.get("lld_link_us", 0)),
        "total_us": int(payload.get("total_us", 0)),
        "cgu_total": int(payload.get("cgu_total", 0)),
        "cgu_hits": int(payload.get("cgu_hits", 0)),
        "cgu_misses": int(payload.get("cgu_misses", 0)),
        "frontend_whole_hits": int(payload.get("frontend_whole_hits", 0)),
        "frontend_patch_hits": int(payload.get("frontend_patch_hits", 0)),
        "frontend_package_hits": int(payload.get("frontend_package_hits", 0)),
        "frontend_package_misses": int(payload.get("frontend_package_misses", 0)),
        "frontend_invalidations": int(payload.get("frontend_invalidations", 0)),
    })
    return timings


def verify_binary(binary: Path, cwd: Path, env: dict[str, str], expected: int) -> int:
    result = subprocess.run(
        [str(binary)], cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        raise ValueError(f"{binary.name} exited {result.returncode}\n{result.stderr[-4000:]}")
    output = result.stdout.replace("\r\n", "\n")
    if output != f"{expected}\n":
        raise ValueError(f"checksum mismatch: expected {expected}, got {output!r}")
    return binary.stat().st_size


def _prepare_round(round_dir: Path) -> None:
    shutil.rmtree(round_dir, ignore_errors=True)
    round_dir.mkdir(parents=True)


def _measure_state(
    kova: Path,
    round_dir: Path,
    count: int,
    cache_accel: int,
    cgu_count: int,
    scenario: str,
) -> dict:
    workspace = workspace_root(round_dir)
    cache = cache_root(round_dir)
    env = build_environment(round_dir, cache_accel, cgu_count, kova)
    binary = binary_path(round_dir)
    watch_dirs = (workspace, cache, round_dir / "tmp")
    bench_env = dict(env, BENCH_CACHE_DIR=str(cache), BENCH_BINARY_PATH=str(binary))
    log_path = round_dir / f"timings-{scenario}.log"
    command = [
        sys.executable, str(SUITE / "measure_command.py"), str(log_path),
        *timing_command(kova, workspace, binary, round_dir / f"trace-{scenario}.json"),
    ]
    sample = profile_command(
        command, cwd=workspace, env=bench_env, watch_dirs=watch_dirs, timeout_sec=900,
    )
    if sample.exit_code:
        raise ValueError(f"{scenario}: compiler exited {sample.exit_code}")
    timings = parse_timings(log_path.read_text(encoding="utf-8"))
    expected = expected_checksum(count, scenario)
    binary_bytes = verify_binary(binary, workspace, env, expected)
    peak_memory_kib = max(
        sample.max_rss_kib, sample.peak_phys_kib, sample.peak_job_commit_kib,
        sample.peak_pagefile_kib,
    )
    return {
        "scenario": scenario,
        "cache_accel": cache_accel,
        "cgu_count": cgu_count,
        "packages": count,
        "wall_ns": sample.wall_ns,
        "cpu_user_ns": sample.cpu_user_ns,
        "cpu_sys_ns": sample.cpu_sys_ns,
        "max_rss_kib": sample.max_rss_kib,
        "peak_memory_kib": peak_memory_kib,
        "peak_phys_kib": sample.peak_phys_kib,
        "peak_job_commit_kib": sample.peak_job_commit_kib,
        "peak_pagefile_kib": sample.peak_pagefile_kib,
        "disk_read_bytes": sample.disk_read_bytes,
        "disk_write_bytes": sample.disk_write_bytes,
        "disk_write_ops": sample.io_write_ops,
        "disk_write_method": telemetry_method(sample),
        "disk_peak_bytes": sample.disk_peak_bytes,
        "cache_bytes": sample.cache_bytes,
        "cache_peak_bytes": sample.cache_peak_bytes,
        "binary_bytes": binary_bytes,
        "checksum": str(expected),
        "telemetry_source": sample.telemetry_source,
        "platform": sample.platform,
        "timings": timings,
    }


def telemetry_method(sample) -> str:
    platform_name = sample.platform.lower()
    if platform_name == "windows":
        return "win32_job_object_write_transfer"
    if platform_name == "darwin":
        return "darwin_proc_pid_rusage_write"
    if platform_name == "linux":
        return "linux_proc_io_write"
    return f"{platform_name}:unknown"


def run_build(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
) -> tuple[int, str]:
    log_path = cwd / ".t0b-build.log"
    result = subprocess.run(
        [sys.executable, str(SUITE / "capture_output.py"), str(log_path), *command],
        cwd=cwd, env=env,
    )
    text = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
    return result.returncode, text


def _prime_state(
    kova: Path, round_dir: Path, count: int, cache_accel: int, cgu_count: int,
) -> None:
    workspace = workspace_root(round_dir)
    cache = cache_root(round_dir)
    cache.mkdir(parents=True, exist_ok=True)
    env = build_environment(round_dir, cache_accel, cgu_count, kova)
    binary = binary_path(round_dir)
    command = build_command(kova, workspace, binary)
    returncode, _ = run_build(command, cwd=workspace, env=env)
    if returncode or not binary.is_file():
        raise ValueError(f"priming build did not produce {binary}")


def _copy_state(source: Path, target: Path) -> None:
    shutil.copytree(workspace_root(source), workspace_root(target), symlinks=True)
    shutil.copytree(cache_root(source), cache_root(target), symlinks=True)
    shutil.copy2(binary_path(source), binary_path(target))


def run_round_cell(
    kova: Path,
    root: Path,
    count: int,
    cache_accel: int,
    cgu_count: int,
    round_index: int,
    scenarios: tuple[str, ...],
) -> list[dict]:
    """Run one matrix cell from a baseline plus isolated edit workspaces."""
    records: list[dict] = []
    baseline = root / f"{count}-{cache_accel}-{cgu_count}-{round_index}-baseline"
    _prepare_round(baseline)
    generate_workspace(workspace_root(baseline), count)
    cache_root(baseline).mkdir(parents=True)

    if "cold" in scenarios:
        records.append(_measure_state(kova, baseline, count, cache_accel, cgu_count, "cold"))
    else:
        _prime_state(kova, baseline, count, cache_accel, cgu_count)

    if "warm_noop" in scenarios:
        if not binary_path(baseline).is_file():
            _prime_state(kova, baseline, count, cache_accel, cgu_count)
        records.append(_measure_state(kova, baseline, count, cache_accel, cgu_count, "warm_noop"))

    if "warm_restore" in scenarios:
        with suppress(FileNotFoundError):
            binary_path(baseline).unlink()
        records.append(_measure_state(kova, baseline, count, cache_accel, cgu_count, "warm_restore"))

    for edit in ("private_body_edit", "public_sig_edit"):
        if edit not in scenarios:
            continue
        if not binary_path(baseline).is_file():
            _prime_state(kova, baseline, count, cache_accel, cgu_count)
        derived = root / f"{count}-{cache_accel}-{cgu_count}-{round_index}-{edit}"
        shutil.rmtree(derived, ignore_errors=True)
        _copy_state(baseline, derived)
        apply_edit(workspace_root(derived), count, edit)
        records.append(_measure_state(kova, derived, count, cache_accel, cgu_count, edit))
    return records


def _median_int(values: list[int]) -> int:
    return int(statistics.median(values))


def summarize_samples(samples: list[dict]) -> dict:
    numeric = (
        "wall_ns", "cpu_user_ns", "cpu_sys_ns", "max_rss_kib", "peak_phys_kib",
        "peak_job_commit_kib", "peak_pagefile_kib", "peak_memory_kib",
        "disk_read_bytes", "disk_write_bytes",
        "disk_write_ops", "disk_peak_bytes", "cache_bytes", "cache_peak_bytes", "binary_bytes",
    )
    row = {key: _median_int([sample[key] for sample in samples]) for key in numeric}
    row["timings"] = {
        key: _median_int([sample["timings"][key] for sample in samples])
        for key in TIMING_KEYS
    }
    row["checksum"] = samples[0]["checksum"]
    row["telemetry_source"] = samples[0]["telemetry_source"]
    row["platform"] = samples[0]["platform"]
    row["disk_write_method"] = samples[0]["disk_write_method"]
    row["rounds"] = samples
    return row


def summarize(records: list[dict]) -> list[dict]:
    grouped: dict[tuple[int, int, int, str], list[dict]] = {}
    for record in records:
        key = (record["packages"], record["cache_accel"], record["cgu_count"], record["scenario"])
        grouped.setdefault(key, []).append(record)
    results = []
    for (count, cache_accel, cgu_count, scenario), samples in sorted(grouped.items()):
        results.append({
            "packages": count,
            "cache_accel": cache_accel,
            "cgu_count": cgu_count,
            **summarize_samples(samples),
            "scenario": scenario,
        })
    return results


def _discard_paths(value):
    if isinstance(value, dict):
        return {key: _discard_paths(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_discard_paths(item) for item in value]
    return value


def _sanitize_text(value):
    if isinstance(value, str):
        if value.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", value):
            return "<path>"
    return value


def sanitize(value):
    if isinstance(value, dict):
        return {_sanitize_text(key): sanitize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return _sanitize_text(value)


def format_bytes(value: int, unit: int, digits: int = 3) -> str:
    return f"{value / unit:.{digits}f}"


def render_markdown(report: dict) -> str:
    lines = [
        "# T0-B · Incremental compile matrix",
        "",
        report["notes"]["headline"],
        "",
        "Every row verifies the exact signed 64-bit executable checksum after the build. "
        "Wall time is the measured compiler invocation; priming builds and output checks run outside it.",
        "",
        "## Provenance",
        "",
        "| Field | Value |",
        "| --- | --- |",
    ]
    for key, value in report["provenance"].items():
        lines.append(f"| {key} | `{value}` |")
    lines.extend([
        "",
        "## Configuration",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Packages | {', '.join(map(str, report['config']['packages']))} |",
        f"| Scenarios | {', '.join(report['config']['scenarios'])} |",
        f"| Cache acceleration | {', '.join(map(str, report['config']['cache_accel']))} |",
        f"| CGU counts | {', '.join(map(str, report['config']['cgu_counts']))} |",
        f"| Rounds | {report['config']['rounds']} measured |",
        f"| Optimisation | `-O{report['config']['opt_level']}` |",
        "",
        "`auto` is not a valid `KEEL_CGU_COUNT`: the compiler accepts an integer and treats "
        "`<= 1` as single-module codegen. Smaller scalar changes can leave CGU shards hot even "
        "when the frontend cache invalidates.",
        "",
        "## Results",
        "",
        "Values are medians across measured rounds. RAM and footprint use MiB; executable size uses KiB.",
        "Peak RAM takes the larger of NSProcess/resource high-water and profiler tree observations.",
        "",
        "| Packages | Accel | CGUs | Scenario | Wall ms | Peak RAM MiB | Cache peak MiB | Cache final MiB | Write MiB | Binary KiB | CGU hit/total | Frontend hit/patch/invalidate |",
        "| ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ])
    for row in report["results"]:
        timings = row["timings"]
        cgu = f'{timings["cgu_hits"]}/{timings["cgu_total"]}'
        frontend = (
            f'{timings["frontend_package_hits"]}/{timings["frontend_patch_hits"]}/'
            f'{timings["frontend_invalidations"]}'
        )
        lines.append(
            f"| {row['packages']} | {row['cache_accel']} | {row['cgu_count']} | {row['scenario']} | "
            f"{row['wall_ns'] / 1_000_000:.3f} | {format_bytes(row['peak_memory_kib'], KIB)} | "
            f"{format_bytes(row['cache_peak_bytes'], MIB)} | {format_bytes(row['cache_bytes'], MIB)} | "
            f"{format_bytes(row['disk_write_bytes'], MIB)} | {format_bytes(row['binary_bytes'], KIB)} | "
            f"{cgu} | {frontend} |"
        )
    lines.extend([
        "",
        "## Resource accounting",
        "",
        "The runner reuses `src/kova_bench/profiler.py` without changes. "
        "On macOS, resident memory combines `wait4`/`proc_pid_rusage` lifetimes with periodic "
        "process-group sampling; disk writes come from per-process `ri_diskio_byteswritten` "
        "counters and directory footprint sampling. On Linux, `/proc/<pid>/io` adds descendant "
        "I/O before reaping and `/proc` memory supplies tree peaks. On Windows, the suspended "
        "root is assigned to a Win32 Job Object before resume; Job Object Class 8 supplies "
        "basic/I-O accounting and Class 9 supplies peak job/process commit, while exact write "
        "bytes come from the job's `WriteTransferCount`.",
        "",
        "Cache disk footprint is the apparent byte sum of the local and global cache trees. "
        "Write bytes are the profiler's native counter where present, otherwise the measured "
        "footprint growth lower bound; the per-round method is retained in `results.json`.",
        "",
    ])
    return "\n".join(lines)


def build_report(
    kova: Path,
    rounds: int,
    packages: tuple[int, ...],
    cache_accel_values: tuple[int, ...] = CACHE_ACCEL_VALUES,
    cgu_counts: tuple[int, ...] = CGU_COUNTS,
    scenarios: tuple[str, ...] = SCENARIOS,
) -> dict:
    compiler_hash = sha256_file(kova)
    version = tool_version(kova)
    started = time.monotonic()
    records: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="t0b-incremental-") as temporary:
        root = Path(temporary)
        for count in packages:
            for cache_accel in cache_accel_values:
                for cgu_count in cgu_counts:
                    for round_index in range(rounds):
                        print(
                            f"T0-B | {count} packages | accel={cache_accel} | cgus={cgu_count}"
                            f" | round {round_index + 1}/{rounds}",
                            file=sys.stderr, flush=True,
                        )
                        records.extend(run_round_cell(
                            kova, root, count, cache_accel, cgu_count, round_index + 1,
                            scenarios,
                        ))
    elapsed = time.monotonic() - started
    if sha256_file(kova) != compiler_hash:
        raise ValueError("compiler binary changed during benchmarking")
    results = summarize(records)
    return sanitize({
        "schema_version": SCHEMA_VERSION,
        "suite": SUITE.name,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "runtime_seconds": round(elapsed, 3),
        "provenance": {
            "platform": f"{platform.system()} {platform.machine()}",
            "uname": f"{platform.uname().system} {platform.uname().release}",
            "python": platform.python_version(),
            "compiler_version": version,
            "compiler_sha256": compiler_hash,
            "compiler": kova.name,
            "toolchains": {"kova": version},
        },
        "config": {
            "packages": list(packages),
            "scenarios": list(scenarios),
            "cache_accel": list(cache_accel_values),
            "cgu_counts": list(cgu_counts),
            "rounds": rounds,
            "opt_level": OPT_LEVEL,
            "auto_supported": False,
        },
        "notes": {
            "headline": (
                "Kova compile time, peak RAM, cache disk footprint, and total disk writes "
                "across cache-acceleration and codegen-unit matrices."
            ),
        },
        "results": results,
    })


def write_report(report: dict, json_path: Path | None, md_path: Path | None) -> None:
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if json_path:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(text, encoding="utf-8")
    if md_path:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown(report), encoding="utf-8")


def _parse_csv(parser: argparse.ArgumentParser, raw: str, choices: tuple[int, ...], option: str) -> tuple[int, ...]:
    try:
        values = tuple(int(item.strip()) for item in raw.split(","))
    except ValueError:
        values = ()
    if not values or len(set(values)) != len(values) or any(value not in choices for value in values):
        parser.error(f"{option} must contain unique choices from {', '.join(map(str, choices))}")
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kova", help="path to kova/keelc; defaults to KOVA_BIN or discovery")
    parser.add_argument("--packages", default=",".join(map(str, PACKAGE_TIERS)))
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--cache-accel", default=",".join(map(str, CACHE_ACCEL_VALUES)))
    parser.add_argument("--cgu-counts", default=",".join(map(str, CGU_COUNTS)))
    parser.add_argument("--out-json", type=Path)
    parser.add_argument("--out-md", type=Path)
    parser.add_argument("--print-json", action="store_true")
    args = parser.parse_args(argv)
    packages = _parse_csv(parser, args.packages, PACKAGE_TIERS, "--packages")
    cache_accel = _parse_csv(parser, args.cache_accel, CACHE_ACCEL_VALUES, "--cache-accel")
    cgu_counts = _parse_csv(parser, args.cgu_counts, CGU_COUNTS, "--cgu-counts")
    if not args.scenarios:
        parser.error("--scenarios must not be empty")
    scenarios = tuple(item.strip() for item in args.scenarios.split(","))
    if len(set(scenarios)) != len(scenarios) or any(item not in SCENARIOS for item in scenarios):
        parser.error(f"--scenarios must contain unique choices from {', '.join(SCENARIOS)}")
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    try:
        kova = resolve_kova(args.kova)
        report = build_report(kova, args.rounds, packages, cache_accel, cgu_counts, scenarios)
        write_report(report, args.out_json, args.out_md)
        if args.print_json or not args.out_json:
            print(json.dumps(report, indent=2, sort_keys=True))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"T0-B error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
