#!/usr/bin/env python3
"""T0-E Agent Verification & Contract Loop Runner (5-language suite).

Measures:
  (a) Structured machine-readable diagnostic check latency & output byte/token
      compactness on a seeded contract violation -> automated fix -> re-check loop.
  (b) Progressive contract verification runtime tax on a deterministic bounded
      Ring-Buffer & 4-byte-aligned Wire-Frame Slice Parser kernel (--release -O3),
      verifying exact checksum parity against oracle.py.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Optional, Sequence, Tuple

SUITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SUITE_DIR.parents[1]
SRC_DIR = REPO_ROOT / "src"
COMMON_DIR = SUITE_DIR.parent / "_common"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(SUITE_DIR) not in sys.path:
    sys.path.insert(0, str(SUITE_DIR))
if str(COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(COMMON_DIR))

import importlib.util  # noqa: E402
from kova_bench.telemetry import run_sampled_command  # noqa: E402
import elf_sections  # noqa: E402


def _load_local_oracle():
    spec = importlib.util.spec_from_file_location("t0e_local_oracle", SUITE_DIR / "oracle.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


oracle = _load_local_oracle()

LANGUAGES = ("kova", "rust", "go", "zig", "node")
KOVA_LOCK_FILE = Path("/tmp/kova_compile.lock")

SEED_MUTATIONS: Dict[str, Tuple[str, str]] = {
    "kova": (
        "return if next == cap { 0 } else { next } // T0E_SEED_SITE",
        'return "contract_violation_seed" // T0E_SEED_SITE',
    ),
    "rust": (
        "if next == cap { 0 } else { next } // T0E_SEED_SITE",
        '"contract_violation_seed" // T0E_SEED_SITE',
    ),
    "go": (
        "return next // T0E_SEED_SITE",
        'return "contract_violation_seed" // T0E_SEED_SITE',
    ),
    "zig": (
        "return if (next == cap) 0 else next; // T0E_SEED_SITE",
        'return "contract_violation_seed"; // T0E_SEED_SITE',
    ),
    "node": (
        "return next === cap ? 0 : next; // T0E_SEED_SITE",
        "return const broken_contract = ; // T0E_SEED_SITE",
    ),
}


def resolve_safe_scratch_parent() -> Optional[str]:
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


def _run_kova_locked(cmd: Sequence[str], *, cwd: Path, env: Dict[str, str]) -> subprocess.CompletedProcess[str]:
    if env.get("KOVA_COMPILE_LOCK_HELD") == "1":
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
    KOVA_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with KOVA_LOCK_FILE.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            child_env = dict(env, KOVA_COMPILE_LOCK_HELD="1")
            return subprocess.run(cmd, cwd=cwd, env=child_env, capture_output=True, text=True, timeout=180)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def resolve_tool(lang: str, explicit_bin: str = "") -> str:
    default_bin = {"kova": "kova", "rust": "rustc", "go": "go", "zig": "zig", "node": "node"}[lang]
    env_var = f"{lang.upper()}_BIN"
    cand = explicit_bin or os.environ.get(env_var) or shutil.which(default_bin) or ""
    if not cand or not Path(cand).is_file():
        raise FileNotFoundError(f"Toolchain binary not found for {lang!r}")
    return str(Path(cand).resolve())


def stage_workspace(lang: str, sandbox: Path) -> Tuple[Path, Path]:
    ws = sandbox / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    if lang == "kova":
        (ws / "src").mkdir(parents=True, exist_ok=True)
        shutil.copy2(SUITE_DIR / "kova" / "mod.kova", ws / "mod.kova")
        src_file = ws / "src" / "main.kova"
        shutil.copy2(SUITE_DIR / "kova" / "src" / "main.kova", src_file)
        return ws, src_file
    if lang == "rust":
        src_file = ws / "main.rs"
        shutil.copy2(SUITE_DIR / "rust" / "main.rs", src_file)
        return ws, src_file
    if lang == "go":
        (ws / "go.mod").write_text("module example.com/t0e-agent-verify\n\ngo 1.22\n", encoding="utf-8")
        src_file = ws / "main.go"
        shutil.copy2(SUITE_DIR / "go" / "main.go", src_file)
        return ws, src_file
    if lang == "zig":
        src_file = ws / "main.zig"
        shutil.copy2(SUITE_DIR / "zig" / "main.zig", src_file)
        return ws, src_file
    if lang == "node":
        src_file = ws / "main.mjs"
        shutil.copy2(SUITE_DIR / "node" / "main.mjs", src_file)
        return ws, src_file
    raise ValueError(f"Unsupported language {lang!r}")


def _run_diag_check(
    lang: str,
    tool_bin: str,
    ws: Path,
    src_file: Path,
    cache_dir: Path,
    scratch_dir: Path,
    track: str,
) -> Tuple[int, str, int, bool]:
    """Run diagnostic check and return (returncode, combined_output, elapsed_ns, is_structured_json)."""
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch_dir)

    if lang == "kova":
        for v in ("KOVA_CACHE_DIR", "KEEL_CACHE_DIR", "KEEL_LOCAL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR"):
            env.pop(v, None)
        if track == "safe-tuned":
            env["KEEL_CACHE_ACCEL"] = "1"
            fmt_flag = "--format=agent"
        else:
            fmt_flag = "--format=json"
        cmd = [tool_bin, "check", str(ws), "--global-cache-dir", str(cache_dir / "kova"), fmt_flag]
        t0 = time.perf_counter_ns()
        proc = _run_kova_locked(cmd, cwd=ws, env=env)
        elapsed = time.perf_counter_ns() - t0
        out = (proc.stdout.strip() or proc.stderr.strip())
        return proc.returncode, out, elapsed, True

    if lang == "rust":
        rmeta = scratch_dir / "check.rmeta"
        cmd = [tool_bin, "--edition=2021", "--emit=metadata", "--error-format=json", str(src_file), "-o", str(rmeta)]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=120)
        elapsed = time.perf_counter_ns() - t0
        out = (proc.stderr.strip() or proc.stdout.strip())
        return proc.returncode, out, elapsed, True

    if lang == "go":
        env.update(
            CGO_ENABLED="0",
            GOPROXY="off",
            GOSUMDB="off",
            GOTOOLCHAIN="local",
            GOCACHE=str(cache_dir / "go-build"),
            GOMODCACHE=str(cache_dir / "go-mod"),
        )
        cmd = [tool_bin, "vet", "./..."] if track == "idiomatic" else [tool_bin, "build", "-o", os.devnull, "."]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=120)
        elapsed = time.perf_counter_ns() - t0
        out = (proc.stderr.strip() or proc.stdout.strip())
        return proc.returncode, out, elapsed, False

    if lang == "zig":
        env["ZIG_GLOBAL_CACHE_DIR"] = str(cache_dir / "zig-global")
        env["ZIG_LOCAL_CACHE_DIR"] = str(ws / ".zig-cache")
        cmd = [tool_bin, "build-exe", str(src_file), "-fno-emit-bin"]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=120)
        elapsed = time.perf_counter_ns() - t0
        out = (proc.stderr.strip() or proc.stdout.strip())
        return proc.returncode, out, elapsed, False

    if lang == "node":
        cmd = [tool_bin, "--check", str(src_file)]
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=60)
        elapsed = time.perf_counter_ns() - t0
        out = (proc.stderr.strip() or proc.stdout.strip())
        return proc.returncode, out, elapsed, False

    raise ValueError(f"Unsupported language {lang!r}")


def _build_release_kernel(
    lang: str,
    tool_bin: str,
    ws: Path,
    src_file: Path,
    cache_dir: Path,
    scratch_dir: Path,
    track: str,
) -> Tuple[Sequence[str], Optional[Path]]:
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch_dir)
    out_bin = scratch_dir / f"t0e_{lang}_bin"

    if lang == "node":
        return [tool_bin, str(src_file)], None

    if lang == "kova":
        for v in ("KOVA_CACHE_DIR", "KEEL_CACHE_DIR", "KEEL_LOCAL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR"):
            env.pop(v, None)
        cmd = [tool_bin, "build", str(ws), "--global-cache-dir", str(cache_dir / "kova"), "--release", "-O3", "-o", str(out_bin)]
        proc = _run_kova_locked(cmd, cwd=ws, env=env)
    elif lang == "rust":
        extras = ["-C", "codegen-units=1"] if track == "safe-tuned" else []
        cmd = [tool_bin, "--edition=2021", "-C", "opt-level=3", "-C", "lto=thin", *extras, str(src_file), "-o", str(out_bin)]
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=180)
    elif lang == "go":
        env.update(
            CGO_ENABLED="0",
            GOPROXY="off",
            GOSUMDB="off",
            GOTOOLCHAIN="local",
            GOCACHE=str(cache_dir / "go-build"),
            GOMODCACHE=str(cache_dir / "go-mod"),
        )
        ldflags = ["-ldflags=-s -w"] if track == "safe-tuned" else []
        cmd = [tool_bin, "build", "-trimpath", *ldflags, "-o", str(out_bin), "."]
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=180)
    elif lang == "zig":
        env["ZIG_GLOBAL_CACHE_DIR"] = str(cache_dir / "zig-global")
        env["ZIG_LOCAL_CACHE_DIR"] = str(ws / ".zig-cache")
        cmd = [tool_bin, "build-exe", str(src_file), "-O", "ReleaseSafe", f"-femit-bin={out_bin}"]
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=180)
    else:
        raise ValueError(f"Unsupported language {lang!r}")

    if proc.returncode != 0:
        raise RuntimeError(f"t0e release build failed for {lang}:\n{proc.stdout}\n{proc.stderr}")
    return [str(out_bin)], out_bin


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T0-E Agent Verify Loop runner.")
    parser.add_argument("--lang", choices=LANGUAGES, required=True)
    parser.add_argument("--tool-bin", default="")
    parser.add_argument("--frames", type=int, default=int(os.environ.get("BENCH_T0E_FRAMES", str(oracle.DEFAULT_FRAMES))))
    parser.add_argument("--track", choices=["idiomatic", "safe-tuned"], default=os.environ.get("BENCH_TRACK", "idiomatic"))
    args = parser.parse_args(argv)

    if not oracle.verify_negative_input():
        raise RuntimeError("t0e oracle negative-input preflight failed")

    tool_bin = resolve_tool(args.lang, args.tool_bin)
    expected_chk = str(oracle.compute_checksum(args.frames))

    scratch_parent = resolve_safe_scratch_parent()
    with tempfile.TemporaryDirectory(prefix=f"t0e-{args.lang}-", dir=scratch_parent) as tmp_dir:
        sandbox = Path(tmp_dir).resolve()
        cache_dir = sandbox / "cache"
        scratch_dir = sandbox / "tmp"
        cache_dir.mkdir(parents=True, exist_ok=True)
        scratch_dir.mkdir(parents=True, exist_ok=True)

        ws, src_file = stage_workspace(args.lang, sandbox)
        clean_src = src_file.read_text(encoding="utf-8")
        good_line, broken_line = SEED_MUTATIONS[args.lang]
        if clean_src.count(good_line) != 1:
            raise RuntimeError(f"Expected exactly 1 T0E_SEED_SITE in {src_file}")

        # Seed warm check cache once so Part (a) measures incremental agent edit-diagnose-fix loop.
        rc_warm, out_warm, _, _ = _run_diag_check(args.lang, tool_bin, ws, src_file, cache_dir, scratch_dir, args.track)
        if rc_warm != 0:
            raise RuntimeError(f"t0e initial warm check failed for {args.lang}:\n{out_warm}")

        # Part (a) Step 1: Inject seeded contract/type violation and measure structured diagnostic check.
        src_file.write_text(clean_src.replace(good_line, broken_line, 1), encoding="utf-8")
        rc_broken, diag_out, broken_check_ns, is_structured = _run_diag_check(
            args.lang, tool_bin, ws, src_file, cache_dir, scratch_dir, args.track
        )
        if rc_broken == 0 or not diag_out.strip():
            raise RuntimeError(f"t0e seeded violation was not caught by {args.lang} checker!")

        if is_structured:
            # Verify every JSON line in structured output parses cleanly as machine-readable JSON.
            json_lines = [ln for ln in diag_out.splitlines() if ln.strip().startswith("{")]
            if not json_lines:
                raise RuntimeError(f"Expected JSON diagnostic lines for {args.lang}, got:\n{diag_out}")
            for jln in json_lines:
                json.loads(jln)

        diag_bytes = len(diag_out.encode("utf-8"))
        diag_est_tokens = max(1, int(math.ceil(diag_bytes / 4.0)))

        # Part (a) Step 2: Apply deterministic fix and measure clean verification re-check.
        src_file.write_text(clean_src, encoding="utf-8")
        rc_fixed, out_fixed, fix_recheck_ns, _ = _run_diag_check(
            args.lang, tool_bin, ws, src_file, cache_dir, scratch_dir, args.track
        )
        if rc_fixed != 0:
            raise RuntimeError(f"t0e post-fix re-check failed for {args.lang}:\n{out_fixed}")

        diag_loop_ns = broken_check_ns + fix_recheck_ns

        # Part (b): Build --release -O3 kernel and measure progressive contract verification runtime tax.
        exec_cmd, bin_path = _build_release_kernel(args.lang, tool_bin, ws, src_file, cache_dir, scratch_dir, args.track)
        sampled = run_sampled_command(
            [*exec_cmd, str(args.frames), args.track],
            cwd=ws,
            env=dict(os.environ, TMPDIR=str(scratch_dir)),
            footprint_paths=[ws, cache_dir],
            capture_stdout=True,
            capture_stderr=True,
            check=True,
        )

        out_lines = [ln.strip() for ln in sampled.stdout.splitlines() if ln.strip()]
        if len(out_lines) < 2 or not out_lines[0].startswith("METRICS "):
            raise RuntimeError(f"Unexpected kernel output for {args.lang}:\n{sampled.stdout}")
        inner_metrics = json.loads(out_lines[0][len("METRICS "):])
        actual_chk = out_lines[-1]
        if actual_chk != expected_chk:
            raise RuntimeError(f"t0e checksum mismatch for {args.lang}: got {actual_chk}, expected {expected_chk}")

        base_k_ns = max(1, int(inner_metrics["baseline_kernel_ns"]))
        ver_k_ns = max(1, int(inner_metrics["verified_kernel_ns"]))
        contract_tax_pct = round(((ver_k_ns - base_k_ns) / float(base_k_ns)) * 100.0, 2)

        text_bytes = 0
        bss_bytes = 0
        if bin_path is not None and bin_path.is_file():
            sec = elf_sections.measure_binary(bin_path)
            text_bytes = int(sec.get("text_bytes", 0))
            bss_bytes = int(sec.get("bss_bytes", 0))
        else:
            text_bytes = int(src_file.stat().st_size)

        total_wall_ns = int(diag_loop_ns + ver_k_ns)
        metrics_payload: Dict[str, Any] = {
            "shard": "t0e-agent-verify-loop",
            "language": args.lang,
            "track": args.track,
            "frames": args.frames,
            "wall_ns": total_wall_ns,
            "proc_wall_ns": int(sampled.wall_ns),
            "diag_loop_ns": int(diag_loop_ns),
            "broken_check_ns": int(broken_check_ns),
            "fix_recheck_ns": int(fix_recheck_ns),
            "diag_bytes": int(diag_bytes),
            "diag_est_tokens": int(diag_est_tokens),
            "diag_structured": bool(is_structured),
            "baseline_kernel_ns": base_k_ns,
            "verified_kernel_ns": ver_k_ns,
            "contract_tax_pct": contract_tax_pct,
            "max_rss_kib": int(sampled.max_rss_kib),
            "simultaneous_tree_peak_rss_kib": sampled.simultaneous_tree_peak_rss_kib,
            "simultaneous_tree_peak_pss_kib": sampled.simultaneous_tree_peak_pss_kib,
            "os_read_bytes": sampled.os_read_bytes,
            "os_write_bytes": sampled.os_write_bytes,
            "allocated_disk_bytes": sampled.allocated_disk_bytes,
            "unique_inode_count": sampled.unique_inode_count,
            "text_bytes": text_bytes,
            "bss_bytes": bss_bytes,
            "checksum": actual_chk,
        }

        metrics_dest = os.environ.get("KOVA_BENCH_METRICS_JSON") or os.environ.get("KOVAR_BENCH_METRICS_JSON") or ""
        if metrics_dest.strip():
            mpath = Path(metrics_dest.strip())
            mpath.parent.mkdir(parents=True, exist_ok=True)
            mpath.write_text(json.dumps(metrics_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        print(f"METRICS {json.dumps(metrics_payload, sort_keys=True)}")
        print(actual_chk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
