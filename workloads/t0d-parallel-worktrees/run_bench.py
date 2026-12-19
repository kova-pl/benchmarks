#!/usr/bin/env python3
"""T0-D Parallel Worktrees & 2nd-Build Incremental Benchmark Runner.

Generates a deterministic multi-package diamond DAG workspace, creates N = 4
isolated worktrees sharing the language's global/shared build cache where
supported, and measures a 10-step incremental edit-check trajectory:
  1 cold_check + 5 private_body_edit + 2 public_sig_edit + 2 warm_noop.
Records process-tree telemetry (wall_ns, simultaneous_tree_peak_rss_kib,
os_write_bytes, allocated_disk_bytes, unique_inode_count) and verifies the
final compiled binary outputs across all worktrees against oracle.py.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

SUITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SUITE_DIR.parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(SUITE_DIR) not in sys.path:
    sys.path.insert(0, str(SUITE_DIR))

import importlib.util  # noqa: E402
from kova_bench.telemetry import measure_directory_footprint, run_sampled_command  # noqa: E402


def _load_local_oracle():
    spec = importlib.util.spec_from_file_location("t0d_local_oracle", SUITE_DIR / "oracle.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


oracle = _load_local_oracle()

LANGUAGES = ("kova", "rust", "go", "zig")
GO_MODULE = "example.com/t0d-parallel-worktrees"
KOVA_LOCK_FILE = Path("/tmp/kova_compile.lock")


def fnv1a_32(name: str) -> int:
    h = 2166136261
    for b in name.encode("utf-8"):
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def kova_mod_manifest(name: str) -> str:
    fp = (0x70D00500 << 32) | fnv1a_32(name)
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


def pkg_name(idx: int) -> str:
    return f"pkg{idx:02d}"


def resolve_safe_scratch_parent() -> Optional[str]:
    """Ensure Kova workspaces never land on /tmp overlayfs when ~/.cache/tmp is writable."""
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp and env_tmp != "/tmp":
        p = Path(env_tmp)
        p.mkdir(parents=True, exist_ok=True)
        return str(p)
    home = os.environ.get("HOME", "").strip()
    if home:
        cand = Path(home) / ".cache" / "tmp"
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return str(cand)
        except OSError:
            pass
    return None


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _render_kova_pkg(
    idx: int,
    deps: Tuple[int, ...],
    shared: int,
    private_bias: int,
    public_offset: int,
    sig_ver: int,
) -> str:
    name = pkg_name(idx)
    lines = [f"package {name}", ""]
    for dep in deps:
        dname = pkg_name(dep)
        syms = f"compute_{dname}"
        if dep == shared:
            syms += ", anchor_bias"
        lines.append(f"import {dname}.{{{syms}}}")
    if deps:
        lines.append("")

    if idx == shared:
        alias_name = f"AnchorSeedV{sig_ver}"
        lines.extend(
            [
                f"pub type {alias_name} = i64",
                f"pub const PUBLIC_OFFSET: i64 = {public_offset}",
                f"pub const SIG_EPOCH: i64 = {sig_ver}",
                "",
                f"pub fn anchor_bias(seed: {alias_name}, weight: i64) -> i64 {{",
                "    return (seed % 97) + PUBLIC_OFFSET + weight + (SIG_EPOCH * 11)",
                "}",
                "",
            ]
        )

    lines.extend(
        [
            f"fn private_bias_{name}(seed: i64) -> i64 {{",
            f"    return (seed % 89) + {private_bias}",
            "}",
            "",
            f"pub fn compute_{name}(seed: i64) -> i64 {{",
            f"    let mut val: i64 = (seed * 3) + {idx} + private_bias_{name}(seed)",
        ]
    )
    if idx == shared:
        lines.append("    val = val + PUBLIC_OFFSET")
    for offset, dep in enumerate(deps, start=1):
        dname = pkg_name(dep)
        if dep == shared:
            lines.append(f"    val = val + anchor_bias(seed + {offset}, {oracle.PUBLIC_WEIGHT})")
        lines.append(f"    val = val + compute_{dname}(seed + {offset})")
    lines.extend(["    return val", "}", ""])
    return "\n".join(lines)


def _render_rust_pkg(
    idx: int,
    deps: Tuple[int, ...],
    shared: int,
    private_bias: int,
    public_offset: int,
    sig_ver: int,
) -> str:
    lines = ["#![forbid(unsafe_code)]", ""]
    if idx == shared:
        alias_name = f"AnchorSeedV{sig_ver}"
        lines.extend(
            [
                f"pub type {alias_name} = i64;",
                f"pub const PUBLIC_OFFSET: i64 = {public_offset};",
                f"pub const SIG_EPOCH: i64 = {sig_ver};",
                "",
                f"pub fn anchor_bias(seed: {alias_name}, weight: i64) -> i64 {{",
                "    (seed % 97) + PUBLIC_OFFSET + weight + (SIG_EPOCH * 11)",
                "}",
                "",
            ]
        )
    lines.extend(
        [
            "#[inline(never)]",
            "fn private_bias(seed: i64) -> i64 {",
            f"    (seed % 89) + {private_bias}",
            "}",
            "",
            "pub fn compute(seed: i64) -> i64 {",
            f"    let mut val: i64 = (seed * 3) + {idx} + private_bias(seed);",
        ]
    )
    if idx == shared:
        lines.append("    val += PUBLIC_OFFSET;")
    for offset, dep in enumerate(deps, start=1):
        dname = pkg_name(dep)
        if dep == shared:
            lines.append(f"    val += {dname}::anchor_bias(seed + {offset}, {oracle.PUBLIC_WEIGHT});")
        lines.append(f"    val += {dname}::compute(seed + {offset});")
    lines.extend(["    val", "}", ""])
    return "\n".join(lines)


def _render_go_pkg(
    idx: int,
    deps: Tuple[int, ...],
    shared: int,
    private_bias: int,
    public_offset: int,
    sig_ver: int,
) -> str:
    name = pkg_name(idx)
    lines = [f"package {name}", ""]
    for dep in deps:
        lines.append(f'import "{GO_MODULE}/internal/{pkg_name(dep)}"')
    if deps:
        lines.append("")
    if idx == shared:
        alias_name = f"AnchorSeedV{sig_ver}"
        lines.extend(
            [
                f"type {alias_name} = int64",
                f"const PublicOffset int64 = {public_offset}",
                f"const SigEpoch int64 = {sig_ver}",
                "",
                f"func AnchorBias(seed {alias_name}, weight int64) int64 {{",
                "\treturn (seed % 97) + PublicOffset + weight + (SigEpoch * 11)",
                "}",
                "",
            ]
        )
    lines.extend(
        [
            "//go:noinline",
            "func privateBias(seed int64) int64 {",
            f"\treturn (seed % 89) + {private_bias}",
            "}",
            "",
            "func Compute(seed int64) int64 {",
            f"\tval := (seed * 3) + {idx} + privateBias(seed)",
        ]
    )
    if idx == shared:
        lines.append("\tval += PublicOffset")
    for offset, dep in enumerate(deps, start=1):
        dname = pkg_name(dep)
        if dep == shared:
            lines.append(f"\tval += {dname}.AnchorBias(seed+{offset}, {oracle.PUBLIC_WEIGHT})")
        lines.append(f"\tval += {dname}.Compute(seed + {offset})")
    lines.extend(["\treturn val", "}", ""])
    return "\n".join(lines)


def _render_zig_pkg(
    idx: int,
    deps: Tuple[int, ...],
    shared: int,
    private_bias: int,
    public_offset: int,
    sig_ver: int,
) -> str:
    lines = [f'const {pkg_name(dep)} = @import("{pkg_name(dep)}.zig");' for dep in deps]
    if deps:
        lines.append("")
    if idx == shared:
        alias_name = f"AnchorSeedV{sig_ver}"
        lines.extend(
            [
                f"pub const {alias_name} = i64;",
                f"pub const public_offset: i64 = {public_offset};",
                f"pub const sig_epoch: i64 = {sig_ver};",
                "",
                f"pub fn anchorBias(seed: {alias_name}, weight: i64) i64 {{",
                "    return @rem(seed, 97) + public_offset + weight + (sig_epoch * 11);",
                "}",
                "",
            ]
        )
    binding = "var" if idx == shared or deps else "const"
    lines.extend(
        [
            "noinline fn privateBias(seed: i64) i64 {",
            f"    return @rem(seed, 89) + {private_bias};",
            "}",
            "",
            "pub fn compute(seed: i64) i64 {",
            f"    {binding} val: i64 = (seed * 3) + {idx} + privateBias(seed);",
        ]
    )
    if idx == shared:
        lines.append("    val += public_offset;")
    for offset, dep in enumerate(deps, start=1):
        dname = pkg_name(dep)
        if dep == shared:
            lines.append(f"    val += {dname}.anchorBias(seed + {offset}, {oracle.PUBLIC_WEIGHT});")
        lines.append(f"    val += {dname}.compute(seed + {offset});")
    lines.extend(["    return val;", "}", ""])
    return "\n".join(lines)


def package_file(wt_root: Path, lang: str, idx: int) -> Path:
    name = pkg_name(idx)
    if lang == "kova":
        return wt_root / "src" / name / f"{name}.kova"
    if lang == "rust":
        return wt_root / "crates" / name / "src" / "lib.rs"
    if lang == "go":
        return wt_root / "internal" / name / f"{name}.go"
    if lang == "zig":
        return wt_root / "src" / f"{name}.zig"
    raise ValueError(f"Unsupported language {lang!r}")


def write_worktree(wt_root: Path, lang: str, packages: int, wt_index: int, track: str = "idiomatic") -> None:
    dag = oracle.build_dag(packages)
    shared = oracle.shared_package(packages)
    wt_root.mkdir(parents=True, exist_ok=True)

    for idx, deps in enumerate(dag):
        pfile = package_file(wt_root, lang, idx)
        if lang == "kova":
            _write_text(
                pfile,
                _render_kova_pkg(idx, deps, shared, oracle.INITIAL_PRIVATE_BIAS, oracle.INITIAL_PUBLIC_OFFSET, 0),
            )
        elif lang == "rust":
            dep_lines = "".join(f'{pkg_name(d)} = {{ path = "../{pkg_name(d)}" }}\n' for d in deps)
            _write_text(
                pfile.parents[1] / "Cargo.toml",
                f'[package]\nname = "{pkg_name(idx)}"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{dep_lines}',
            )
            _write_text(
                pfile,
                _render_rust_pkg(idx, deps, shared, oracle.INITIAL_PRIVATE_BIAS, oracle.INITIAL_PUBLIC_OFFSET, 0),
            )
        elif lang == "go":
            _write_text(
                pfile,
                _render_go_pkg(idx, deps, shared, oracle.INITIAL_PRIVATE_BIAS, oracle.INITIAL_PUBLIC_OFFSET, 0),
            )
        elif lang == "zig":
            _write_text(
                pfile,
                _render_zig_pkg(idx, deps, shared, oracle.INITIAL_PRIVATE_BIAS, oracle.INITIAL_PUBLIC_OFFSET, 0),
            )

    names = [pkg_name(i) for i in range(packages)]
    if lang == "kova":
        _write_text(wt_root / "mod.kova", kova_mod_manifest("t0d_parallel_worktrees"))
        mlines = ["package main", "", "import std.fmt.{fmt_i64}"]
        for n in names:
            mlines.append(f"import {n}.{{compute_{n}}}")
        mlines.extend(["", "@io", "pub fn main() -> i64 {", "    let mut total: i64 = 0"])
        for i, n in enumerate(names):
            w = oracle.HASH_WEIGHT_BASE + oracle.HASH_WEIGHT_STRIDE * i
            mlines.append(f"    total = total + compute_{n}({i + 1 + wt_index}) * {w}")
        mlines.extend(["    println(fmt_i64(total))", "    return 0", "}", ""])
        _write_text(wt_root / "src" / "main.kova", "\n".join(mlines))
    elif lang == "rust":
        members = ", ".join(f'"crates/{n}"' for n in [*names, "app"])
        dev_profile = "[profile.dev]\ndebug = 0\nincremental = true\n\n" if track == "safe-tuned" else ""
        _write_text(
            wt_root / "Cargo.toml",
            f'[workspace]\nresolver = "2"\nmembers = [{members}]\n\n{dev_profile}[profile.release]\nstrip = true\n',
        )
        dep_lines = "".join(f'{n} = {{ path = "../{n}" }}\n' for n in names)
        _write_text(
            wt_root / "crates" / "app" / "Cargo.toml",
            f'[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{dep_lines}',
        )
        mlines = ["#![forbid(unsafe_code)]", "", "fn main() {", "    let mut total: i64 = 0;"]
        for i, n in enumerate(names):
            w = oracle.HASH_WEIGHT_BASE + oracle.HASH_WEIGHT_STRIDE * i
            mlines.append(f"    total += {n}::compute({i + 1 + wt_index}) * {w};")
        mlines.extend(['    println!("{total}");', "}", ""])
        _write_text(wt_root / "crates" / "app" / "src" / "main.rs", "\n".join(mlines))
    elif lang == "go":
        _write_text(wt_root / "go.mod", f"module {GO_MODULE}\n\ngo 1.22\n")
        mlines = ["package main", "", "import (", '\t"fmt"']
        for n in names:
            mlines.append(f'\t"{GO_MODULE}/internal/{n}"')
        mlines.extend([")", "", "func main() {", "\tvar total int64"])
        for i, n in enumerate(names):
            w = oracle.HASH_WEIGHT_BASE + oracle.HASH_WEIGHT_STRIDE * i
            mlines.append(f"\ttotal += {n}.Compute({i + 1 + wt_index}) * {w}")
        mlines.extend(["\tfmt.Println(total)", "}", ""])
        _write_text(wt_root / "cmd" / "app" / "main.go", "\n".join(mlines))
    elif lang == "zig":
        mlines = ['const std = @import("std");']
        for n in names:
            mlines.append(f'const {n} = @import("{n}.zig");')
        mlines.extend(["", "pub fn main() !void {", "    var total: i64 = 0;"])
        for i, n in enumerate(names):
            w = oracle.HASH_WEIGHT_BASE + oracle.HASH_WEIGHT_STRIDE * i
            mlines.append(f"    total += {n}.compute({i + 1 + wt_index}) * {w};")
        mlines.extend(
            [
                "    var buf: [64]u8 = undefined;",
                '    const text = try std.fmt.bufPrint(&buf, "{d}\\n", .{total});',
                "    try std.fs.File.stdout().writeAll(text);",
                "}",
                "",
            ]
        )
        _write_text(wt_root / "src" / "main.zig", "\n".join(mlines))


def apply_worktree_step(wt_root: Path, lang: str, packages: int, wt_index: int, step_index: int) -> None:
    kind = oracle.TRAJECTORY_STEPS[step_index]
    if kind in ("cold_check", "warm_noop"):
        return
    dag = oracle.build_dag(packages)
    shared = oracle.shared_package(packages)
    leaf = oracle.worktree_leaf(packages, wt_index)
    private_bias, public_offset, sig_ver = oracle.state_after_step(wt_index, step_index)

    target_idx = leaf if kind == "private_body_edit" else shared
    deps = dag[target_idx]
    bias_for_target = private_bias if target_idx == leaf else oracle.INITIAL_PRIVATE_BIAS
    pfile = package_file(wt_root, lang, target_idx)

    render_fn = {
        "kova": _render_kova_pkg,
        "rust": _render_rust_pkg,
        "go": _render_go_pkg,
        "zig": _render_zig_pkg,
    }[lang]
    _write_text(pfile, render_fn(target_idx, deps, shared, bias_for_target, public_offset, sig_ver))


def _run_kova_locked(cmd: Sequence[str], *, cwd: Path, env: Dict[str, str]) -> Tuple[subprocess.CompletedProcess[str], int]:
    if env.get("KOVA_COMPILE_LOCK_HELD") == "1":
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
        return proc, time.perf_counter_ns() - t0
    KOVA_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with KOVA_LOCK_FILE.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            child_env = dict(env, KOVA_COMPILE_LOCK_HELD="1")
            t0 = time.perf_counter_ns()
            proc = subprocess.run(cmd, cwd=cwd, env=child_env, capture_output=True, text=True, timeout=180)
            return proc, time.perf_counter_ns() - t0
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _check_worktree(
    lang: str,
    tool_bin: str,
    cargo_bin: str,
    wt_root: Path,
    shared_cache: Path,
    scratch_dir: Path,
    track: str,
    wt_index: int,
) -> int:
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch_dir)
    if lang == "kova":
        for legacy_var in ("KOVA_CACHE_DIR", "KEEL_CACHE_DIR", "KEEL_LOCAL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR"):
            env.pop(legacy_var, None)
        if track == "safe-tuned":
            env["KEEL_CACHE_ACCEL"] = "1"
            env["KEEL_FRONTEND_CACHE"] = "1"
            env["KEEL_CGU_CACHE"] = "1"
            fmt_flag = "--format=agent"
        else:
            fmt_flag = "--format=json"
        cmd = [tool_bin, "check", str(wt_root), "--global-cache-dir", str(shared_cache / "kova"), fmt_flag]
        proc, elapsed = _run_kova_locked(cmd, cwd=wt_root, env=env)
    elif lang == "go":
        env["CGO_ENABLED"] = "0"
        env["GOPROXY"] = "off"
        env["GOSUMDB"] = "off"
        env["GOTOOLCHAIN"] = "local"
        env["GOCACHE"] = str(shared_cache / "go-build")
        env["GOMODCACHE"] = str(shared_cache / "go-mod")
        if track == "safe-tuned":
            env["GOGC"] = "200"
            cmd = [tool_bin, "build", "-trimpath", "./internal/..."]
        else:
            cmd = [tool_bin, "vet", "./..."]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
        elapsed = time.perf_counter_ns() - t0
    elif lang == "rust":
        env["CARGO_TARGET_DIR"] = str(wt_root / "target")
        env["CARGO_INCREMENTAL"] = "1"
        sccache = shutil.which("sccache") if track == "safe-tuned" else None
        if sccache:
            env["RUSTC_WRAPPER"] = sccache
            env["SCCACHE_DIR"] = str(shared_cache / "rust-sccache")
        cmd = [cargo_bin, "check", "--offline", "--quiet", "--manifest-path", str(wt_root / "Cargo.toml")]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
        elapsed = time.perf_counter_ns() - t0
    elif lang == "zig":
        env["ZIG_GLOBAL_CACHE_DIR"] = str(shared_cache / "zig-global")
        env["ZIG_LOCAL_CACHE_DIR"] = str(wt_root / ".zig-cache")
        cmd = [tool_bin, "build-exe", "src/main.zig", "-fno-emit-bin"]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
        elapsed = time.perf_counter_ns() - t0
    else:
        raise ValueError(f"Unsupported language {lang!r}")

    if proc.returncode != 0:
        raise RuntimeError(
            f"t0d check failed for {lang} wt{wt_index} (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    return elapsed


def _build_and_verify_worktree_binary(
    lang: str,
    tool_bin: str,
    cargo_bin: str,
    wt_root: Path,
    shared_cache: Path,
    scratch_dir: Path,
    track: str,
    wt_index: int,
    packages: int,
) -> int:
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch_dir)
    out_bin = scratch_dir / f"wt_{wt_index}_app"

    if lang == "kova":
        for legacy_var in ("KOVA_CACHE_DIR", "KEEL_CACHE_DIR", "KEEL_LOCAL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR"):
            env.pop(legacy_var, None)
        cmd = [
            tool_bin,
            "build",
            str(wt_root),
            "--global-cache-dir",
            str(shared_cache / "kova"),
            "--release",
            "-o",
            str(out_bin),
        ]
        proc, _ = _run_kova_locked(cmd, cwd=wt_root, env=env)
    elif lang == "go":
        env.update(
            CGO_ENABLED="0",
            GOPROXY="off",
            GOSUMDB="off",
            GOTOOLCHAIN="local",
            GOCACHE=str(shared_cache / "go-build"),
            GOMODCACHE=str(shared_cache / "go-mod"),
        )
        ldflags = ["-ldflags=-s -w"] if track == "safe-tuned" else []
        cmd = [tool_bin, "build", "-trimpath", *ldflags, "-o", str(out_bin), "./cmd/app"]
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
    elif lang == "rust":
        target_dir = wt_root / "target"
        env["CARGO_TARGET_DIR"] = str(target_dir)
        cmd = [cargo_bin, "build", "--release", "--offline", "--quiet", "--manifest-path", str(wt_root / "Cargo.toml"), "-p", "app"]
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
        out_bin = target_dir / "release" / "app"
    elif lang == "zig":
        env["ZIG_GLOBAL_CACHE_DIR"] = str(shared_cache / "zig-global")
        env["ZIG_LOCAL_CACHE_DIR"] = str(wt_root / ".zig-cache")
        cmd = [tool_bin, "build-exe", "src/main.zig", "-O", "ReleaseSafe", f"-femit-bin={out_bin}"]
        proc = subprocess.run(cmd, cwd=wt_root, env=env, capture_output=True, text=True, timeout=180)
    else:
        raise ValueError(f"Unsupported language {lang!r}")

    if proc.returncode != 0:
        raise RuntimeError(
            f"t0d final verification build failed for {lang} wt{wt_index}:\n{proc.stdout}\n{proc.stderr}"
        )

    run_proc = subprocess.run([str(out_bin)], cwd=wt_root, env=env, capture_output=True, text=True, timeout=60)
    if run_proc.returncode != 0:
        raise RuntimeError(f"t0d binary execution failed for {lang} wt{wt_index}: {run_proc.stderr}")

    val = int(run_proc.stdout.strip().splitlines()[-1])
    expected_wt = oracle.expected_worktree_checksum(packages, wt_index, len(oracle.TRAJECTORY_STEPS) - 1)
    if val != expected_wt:
        raise RuntimeError(
            f"t0d worktree {wt_index} checksum mismatch for {lang}: got {val}, expected {expected_wt}"
        )
    return val



def _read_self_proc_io() -> Dict[str, int]:
    out: Dict[str, int] = {}
    io_path = Path("/proc/self/io")
    if not io_path.is_file():
        return out
    try:
        for line in io_path.read_text(encoding="ascii", errors="replace").splitlines():
            key, sep, val = line.partition(":")
            if sep:
                out[key.strip()] = int(val.strip())
    except (OSError, ValueError):
        return {}
    return out


def execute_worker_loop(
    *,
    sandbox_dir: Path,
    lang: str,
    tool_bin: str,
    cargo_bin: str,
    packages: int,
    worktrees: int,
    track: str,
) -> Dict[str, Any]:
    wt_parent = sandbox_dir / "worktrees"
    shared_cache = sandbox_dir / "shared_cache"
    scratch_dir = sandbox_dir / "tmp"
    wt_parent.mkdir(parents=True, exist_ok=True)
    shared_cache.mkdir(parents=True, exist_ok=True)
    scratch_dir.mkdir(parents=True, exist_ok=True)

    wt_roots = [wt_parent / f"wt_{w}" for w in range(worktrees)]
    for w, wt_root in enumerate(wt_roots):
        write_worktree(wt_root, lang, packages, w, track=track)

    io_before = _read_self_proc_io()
    loop_start_ns = time.perf_counter_ns()

    # Step 0 (cold_check): wt_0 populates shared/global cache, followed by wt_1..wt_{N-1} 2nd-build checks concurrently.
    cold_wt0_ns = _check_worktree(lang, tool_bin, cargo_bin, wt_roots[0], shared_cache, scratch_dir, track, 0)
    second_wt_ns_list: List[int] = []
    if worktrees > 1:
        with ThreadPoolExecutor(max_workers=worktrees - 1) as pool:
            futs = [
                pool.submit(_check_worktree, lang, tool_bin, cargo_bin, wt_roots[w], shared_cache, scratch_dir, track, w)
                for w in range(1, worktrees)
            ]
            second_wt_ns_list = [f.result() for f in futs]

    # Steps 1..9: 5 private_body_edit + 2 public_sig_edit + 2 warm_noop across all N concurrent worktrees.
    incr_step_wall_ns: List[int] = []
    for step_idx in range(1, len(oracle.TRAJECTORY_STEPS)):
        for w, wt_root in enumerate(wt_roots):
            apply_worktree_step(wt_root, lang, packages, w, step_idx)
        s_t0 = time.perf_counter_ns()
        with ThreadPoolExecutor(max_workers=worktrees) as pool:
            futs = [
                pool.submit(_check_worktree, lang, tool_bin, cargo_bin, wt_roots[w], shared_cache, scratch_dir, track, w)
                for w in range(worktrees)
            ]
            for f in futs:
                f.result()
        incr_step_wall_ns.append(time.perf_counter_ns() - s_t0)

    loop_wall_ns = time.perf_counter_ns() - loop_start_ns
    io_after = _read_self_proc_io()
    footprint = measure_directory_footprint([wt_parent, shared_cache])
    proc_write_bytes = max(0, io_after['write_bytes'] - io_before['write_bytes']) if ('write_bytes' in io_before and 'write_bytes' in io_after) else None
    proc_read_bytes = max(0, io_after['read_bytes'] - io_before['read_bytes']) if ('read_bytes' in io_before and 'read_bytes' in io_after) else None

    return {
        "loop_wall_ns": loop_wall_ns,
        "cold_wt0_ns": cold_wt0_ns,
        "second_worktree_ns": int(statistics.median(second_wt_ns_list)) if second_wt_ns_list else cold_wt0_ns,
        "median_incr_step_ns": int(statistics.median(incr_step_wall_ns)) if incr_step_wall_ns else 0,
        "allocated_disk_bytes": footprint.allocated_disk_bytes,
        "unique_inode_count": footprint.unique_inode_count,
        "logical_disk_bytes": footprint.logical_bytes,
        "proc_os_write_bytes": proc_write_bytes,
        "proc_os_read_bytes": proc_read_bytes,
    }


def resolve_toolchain(lang: str, explicit_bin: str = "") -> Tuple[str, str]:
    if lang == "kova":
        cand = explicit_bin or os.environ.get("KOVA_BIN") or shutil.which("kova") or ""
        if not cand or not Path(cand).is_file():
            raise FileNotFoundError("Kova compiler binary not found")
        return str(Path(cand).resolve()), ""
    if lang == "go":
        cand = explicit_bin or os.environ.get("GO_BIN") or shutil.which("go") or ""
        if not cand or not Path(cand).is_file():
            raise FileNotFoundError("Go toolchain binary not found")
        return str(Path(cand).resolve()), ""
    if lang == "rust":
        rustc = explicit_bin or shutil.which("rustc") or ""
        cargo = os.environ.get("CARGO_BIN") or shutil.which("cargo") or ""
        if not rustc or not cargo:
            raise FileNotFoundError("Rust (rustc + cargo) toolchain not found")
        return str(Path(rustc).resolve()), str(Path(cargo).resolve())
    if lang == "zig":
        cand = explicit_bin or os.environ.get("ZIG_BIN") or shutil.which("zig") or ""
        if not cand or not Path(cand).is_file():
            raise FileNotFoundError("Zig toolchain binary not found")
        return str(Path(cand).resolve()), ""
    raise ValueError(f"Unsupported language {lang!r}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T0-D Parallel Worktrees benchmark runner.")
    parser.add_argument("--lang", choices=LANGUAGES, required=True)
    parser.add_argument("--tool-bin", default="")
    parser.add_argument("--packages", type=int, default=int(os.environ.get("BENCH_T0D_PACKAGES", str(oracle.DEFAULT_PACKAGES))))
    parser.add_argument("--worktrees", type=int, default=int(os.environ.get("BENCH_T0D_WORKTREES", str(oracle.DEFAULT_WORKTREES))))
    parser.add_argument("--track", choices=["idiomatic", "safe-tuned"], default=os.environ.get("BENCH_TRACK", "idiomatic"))
    parser.add_argument("--worker-sandbox", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if not oracle.verify_negative_input():
        raise RuntimeError("t0d oracle negative-input preflight check failed")

    tool_bin, cargo_bin = resolve_toolchain(args.lang, args.tool_bin)

    if args.worker_sandbox:
        res = execute_worker_loop(
            sandbox_dir=Path(args.worker_sandbox),
            lang=args.lang,
            tool_bin=tool_bin,
            cargo_bin=cargo_bin,
            packages=args.packages,
            worktrees=args.worktrees,
            track=args.track,
        )
        print(json.dumps(res))
        return 0

    scratch_parent = resolve_safe_scratch_parent()
    with tempfile.TemporaryDirectory(prefix=f"t0d-{args.lang}-", dir=scratch_parent) as tmp_dir:
        sandbox = Path(tmp_dir).resolve()
        worker_cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--lang",
            args.lang,
            "--tool-bin",
            tool_bin,
            "--packages",
            str(args.packages),
            "--worktrees",
            str(args.worktrees),
            "--track",
            args.track,
            "--worker-sandbox",
            str(sandbox),
        ]
        sampled = run_sampled_command(
            worker_cmd,
            env=dict(os.environ, TMPDIR=str(sandbox)),
            footprint_paths=[sandbox / "worktrees", sandbox / "shared_cache"],
            capture_stdout=True,
            capture_stderr=True,
            check=True,
        )
        inner = json.loads(sampled.stdout.strip().splitlines()[-1])

        # Verify every mutated worktree compiles and executes to its exact oracle value, folding the N=4 outputs.
        acc = 0
        for w in range(args.worktrees):
            wt_val = _build_and_verify_worktree_binary(
                lang=args.lang,
                tool_bin=tool_bin,
                cargo_bin=cargo_bin,
                wt_root=sandbox / "worktrees" / f"wt_{w}",
                shared_cache=sandbox / "shared_cache",
                scratch_dir=sandbox / "tmp",
                track=args.track,
                wt_index=w,
                packages=args.packages,
            )
            acc = oracle.mix60(acc, wt_val)
        acc = oracle.mix60(acc, args.packages * 100 + args.worktrees * 10 + len(oracle.TRAJECTORY_STEPS))
        expected = oracle.compute_checksum(args.packages, args.worktrees)
        if acc != expected:
            raise RuntimeError(f"t0d combined checksum mismatch: got {acc}, expected {expected}")

        metrics_payload: Dict[str, Any] = {
            "shard": "t0d-parallel-worktrees",
            "language": args.lang,
            "track": args.track,
            "packages": args.packages,
            "worktrees": args.worktrees,
            "steps_per_worktree": len(oracle.TRAJECTORY_STEPS),
            "total_edit_check_ops": args.worktrees * len(oracle.TRAJECTORY_STEPS),
            "wall_ns": int(inner["loop_wall_ns"]),
            "proc_wall_ns": int(sampled.wall_ns),
            "cold_wt0_ns": int(inner["cold_wt0_ns"]),
            "second_worktree_ns": int(inner["second_worktree_ns"]),
            "median_incr_step_ns": int(inner["median_incr_step_ns"]),
            "max_rss_kib": int(sampled.max_rss_kib),
            "simultaneous_tree_peak_rss_kib": sampled.simultaneous_tree_peak_rss_kib,
            "simultaneous_tree_peak_pss_kib": sampled.simultaneous_tree_peak_pss_kib,
            "os_read_bytes": inner["proc_os_read_bytes"] if inner.get("proc_os_read_bytes") is not None else sampled.os_read_bytes,
            "os_write_bytes": inner["proc_os_write_bytes"] if inner.get("proc_os_write_bytes") is not None else sampled.os_write_bytes,
            "allocated_disk_bytes": inner["allocated_disk_bytes"],
            "unique_inode_count": int(inner["unique_inode_count"]),
            "logical_disk_bytes": int(inner["logical_disk_bytes"]),
            "checksum": str(acc),
        }

        metrics_dest = os.environ.get("KOVA_BENCH_METRICS_JSON") or os.environ.get("KOVAR_BENCH_METRICS_JSON") or ""
        if metrics_dest.strip():
            mpath = Path(metrics_dest.strip())
            mpath.parent.mkdir(parents=True, exist_ok=True)
            mpath.write_text(json.dumps(metrics_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        print(acc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
