#!/usr/bin/env python3
"""Cross-platform runner for the T1-C JSON/text benchmark."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parent
ORACLE = ROOT / "oracle.py"
LANGS = ("kova", "rust", "go", "zig", "node")


def _env_path(name: str, default: str) -> str:
    return os.environ.get(name, default)


def find_binary(names: Sequence[str], probe: Sequence[str] = ("--version",)) -> Optional[str]:
    for name in names:
        explicit = os.environ.get(f"T1C_{name.upper()}_BIN")
        if explicit and Path(explicit).is_file() and _binary_runs(explicit, probe):
            return explicit
    for name in names:
        candidate = shutil.which(name)
        if candidate and _binary_runs(candidate, probe):
            return candidate
        mise_home = Path(os.environ.get("MISE_DATA_DIR", Path.home() / ".local" / "share" / "mise"))
        installs = mise_home / "installs" / name
        if installs.is_dir():
            for version in sorted(installs.iterdir(), reverse=True):
                candidate = version / name
                if candidate.is_file() and _binary_runs(str(candidate), probe):
                    return str(candidate)
    return None


def _binary_runs(candidate: str, probe: Sequence[str] = ("--version",)) -> bool:
    try:
        proc = subprocess.run(
            [candidate, *probe],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def find_kova(explicit: Optional[str]) -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    for var in ("KOVA_BIN", "KEEL_BIN"):
        value = os.environ.get(var)
        if value:
            candidates.append(value)
    candidates.extend(
        [
            str(ROOT.parent.parent / "keel" / "build" / "kova"),
            str(ROOT.parent.parent / "keel" / "build" / "keelc"),
            str(ROOT.parent.parent / "keel-v044-main" / "build" / "kova"),
            str(ROOT.parent.parent / "keel-v044-main" / "build-unified" / "kova"),
            str(ROOT.parent.parent / "keel-v044-main" / "build" / "keelc"),
        ]
    )
    for candidate in candidates:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK) and _binary_runs(candidate, ("help",)):
            return candidate
    for name in ("kova", "keelc"):
        found = shutil.which(name)
        if found:
            return found
    return None


def detect_kova_profile(compiler: str) -> tuple[str, bool]:
    """Return (profile, supports_arena_reset) by inspecting sibling std/mem/*.kova."""
    try:
        std_mem_dir = Path(compiler).resolve().parent.parent / "std" / "mem"
        mem_kova = std_mem_dir / "mem.kova"
        if mem_kova.is_file():
            text = mem_kova.read_text(encoding="utf-8", errors="ignore")
            is_v051 = "budget: ByteSize" in text
            has_reset = False
            arena_impl_start = text.find("impl ArenaMgr {")
            if arena_impl_start >= 0:
                arena_impl_end = text.find("\n}", arena_impl_start)
                arena_block = text[arena_impl_start : arena_impl_end + 2] if arena_impl_end >= 0 else text[arena_impl_start:]
                has_reset = "pub fn reset(" in arena_block
            else:
                has_reset = "pub fn reset(" in text
            if is_v051 and not has_reset:
                scope_arena_kova = std_mem_dir / "scope_arena.kova"
                if scope_arena_kova.is_file():
                    sa_text = scope_arena_kova.read_text(encoding="utf-8", errors="ignore")
                    sa_start = sa_text.find("impl ScopeArena {")
                    if sa_start >= 0:
                        sa_end = sa_text.find("\n}", sa_start)
                        sa_block = sa_text[sa_start : sa_end + 2] if sa_end >= 0 else sa_text[sa_start:]
                        has_reset = "pub fn step[" in sa_block or "pub fn step(" in sa_block
            return ("v051" if is_v051 else "v050", has_reset)
    except OSError:
        pass
    return ("v050", False)


def resolve_kova_source_and_mode(
    compiler: str,
    profile_arg: str = "auto",
    arena_mode_arg: str = "auto",
) -> tuple[Path, str, str]:
    """Select Kova source file, resolved profile, and resolved arena mode."""
    detected_profile, has_reset = detect_kova_profile(compiler)
    profile = detected_profile if profile_arg == "auto" else profile_arg

    if arena_mode_arg == "auto":
        arena_mode = "reset" if (profile == "v051" and has_reset) else "recreate"
    else:
        arena_mode = arena_mode_arg

    if arena_mode == "reset" and (profile != "v051" or not has_reset):
        raise RuntimeError(
            "Arena reuse reset mode requires a Kova v0.5.1 Wave 1+ toolchain "
            "(detected stdlib without ArenaMgr.reset() or ScopeArena.step(); "
            "pass --arena-mode recreate or use a v0.5.1 Wave 1+ compiler)"
        )

    if profile == "v051":
        source_name = "main_v051_reset.kova" if arena_mode == "reset" else "main_v051.kova"
    else:
        source_name = "main.kova"
    source = ROOT / "kova" / source_name
    return source, profile, arena_mode


def executable_cache_dir() -> Path:
    configured = os.environ.get("BENCH_WORK_ROOT")
    candidates: List[Path] = []
    if configured:
        candidates.append(Path(configured) / "work" / "bin-cache")
    candidates.append(Path.home() / ".cache" / "kova-bench" / "bin-cache")
    candidates.extend([Path(tempfile.gettempdir()) / "kova-bench-bin-cache", ROOT / ".bench-cache"])
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / f".probe_{os.getpid()}"
            probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            probe.chmod(0o755)
            if os.access(probe, os.X_OK):
                probe.unlink(missing_ok=True)
                return candidate
        except OSError:
            continue
    raise RuntimeError("No executable scratch directory available")


def needs_rebuild(source_files: Sequence[Path], output: Path) -> bool:
    if not output.is_file():
        return True
    output_mtime = output.stat().st_mtime
    return any(path.stat().st_mtime > output_mtime for path in source_files if path.is_file())


def executable_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def compile_kova(
    compiler: str,
    cache: Path,
    tag: str,
    source: Optional[Path] = None,
    profile: str = "v050",
) -> Path:
    src_path = source if source is not None else (ROOT / "kova" / "main.kova")
    comp_hash = hashlib.sha256(f"{Path(compiler).resolve()}:{src_path.name}".encode("utf-8")).hexdigest()[:8]
    output = cache / executable_name(f"t1c_kova_{tag}_{profile}_{comp_hash}")
    if not needs_rebuild([src_path, Path(compiler)], output):
        return output
    staging = cache / f"t1c_kova_ws_{tag}_{profile}_{comp_hash}"
    src_dir = staging / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (staging / "mod.kova").unlink(missing_ok=True)
    shutil.copyfile(src_path, src_dir / "main.kova")
    command = [compiler, "build", str(src_dir / "main.kova"), "-O3", "-o", str(output)]
    subprocess.run(command, check=True)
    return output


def compile_rust(rustc: str, cache: Path) -> Path:
    output = cache / executable_name("t1c_rust")
    source = ROOT / "rust" / "main.rs"
    if needs_rebuild([source, Path(rustc)], output):
        subprocess.run(
            [rustc, "--edition=2021", "-C", "opt-level=3", "-C", "debuginfo=0", str(source), "-o", str(output)],
            check=True,
        )
    return output


def compile_go(go: str, cache: Path) -> Path:
    output = cache / executable_name("t1c_go")
    source = ROOT / "go" / "main.go"
    if needs_rebuild([source, Path(go)], output):
        env = os.environ.copy()
        env.setdefault("GOCACHE", str(cache / "go-cache"))
        env["CGO_ENABLED"] = "0"
        env["GOTOOLCHAIN"] = "local"
        subprocess.run(
            [go, "build", "-trimpath", "-ldflags=-s -w", "-o", str(output), str(source)],
            check=True,
            env=env,
        )
    return output


def compile_zig(zig: str, cache: Path) -> Path:
    output = cache / executable_name("t1c_zig")
    source = ROOT / "zig" / "main.zig"
    if needs_rebuild([source, Path(zig)], output):
        env = os.environ.copy()
        env.setdefault("ZIG_LOCAL_CACHE_DIR", str(cache / "zig-cache" / "local"))
        env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(cache / "zig-cache" / "global"))
        subprocess.run(
            [zig, "build-exe", str(source), "-OReleaseFast", f"-femit-bin={output}"],
            check=True,
            env=env,
        )
    return output


def target_command(
    lang: str,
    cache: Path,
    binary: Optional[str],
    kova_profile: str = "auto",
    arena_mode: str = "auto",
) -> Optional[List[str]]:
    if lang == "node":
        node = binary or find_binary(["node"])
        if not node:
            return None
        return [node, str(ROOT / "node" / "main.mjs")]
    if lang == "kova":
        if not binary:
            return None
        source, resolved_profile, resolved_mode = resolve_kova_source_and_mode(
            binary,
            profile_arg=kova_profile,
            arena_mode_arg=arena_mode,
        )
        exe = compile_kova(
            binary,
            cache,
            os.environ.get("BENCH_TAG", "HEAD"),
            source=source,
            profile=resolved_profile,
        )
        cmd = [str(exe)]
        if resolved_profile == "v051":
            cmd.extend(["--arena-mode", resolved_mode])
        return cmd
    if lang == "rust":
        if not binary:
            return None
        return [str(compile_rust(binary, cache))]
    if lang == "go":
        if not binary:
            return None
        return [str(compile_go(binary, cache))]
    if lang == "zig":
        if not binary:
            return None
        return [str(compile_zig(binary, cache))]
    return None


def measure_windows(command: List[str], timeout: Optional[float]) -> tuple[str, int, int]:
    import ctypes
    from ctypes import wintypes
    import time

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t), ("other", ctypes.c_size_t * 7),
        ]

    get_memory = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    get_memory.restype = wintypes.BOOL
    start = time.perf_counter_ns()
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        wall_ns = time.perf_counter_ns() - start
        if proc.returncode:
            raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(command)}\n{stderr}")
        # The process handle remains open after exit, so the peak includes its full lifetime.
        counters = MemoryCounters()
        counters.size = ctypes.sizeof(counters)
        if not get_memory(int(proc._handle), ctypes.byref(counters), counters.size):
            raise ctypes.WinError(ctypes.get_last_error())
    return stdout, wall_ns, counters.peak_working_set // 1024


def measure_posix(command: List[str], timeout: Optional[float]) -> tuple[str, int, int]:
    runner = (
        "import json, resource, subprocess, sys, time\n"
        "meta = sys.argv[1]\n"
        "cmd = sys.argv[2:]\n"
        "start = time.perf_counter_ns()\n"
        "proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)\n"
        "wall = time.perf_counter_ns() - start\n"
        "rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss\n"
        "rss = rss // 1024 if sys.platform == 'darwin' else rss\n"
        "open(meta, 'w', encoding='utf-8').write(json.dumps({'wall_ns': wall, 'max_rss_kib': rss}))\n"
        "sys.stdout.write(proc.stdout)\n"
        "sys.stderr.write(proc.stderr)\n"
        "sys.exit(proc.returncode)\n"
    )
    with tempfile.NamedTemporaryFile(prefix="t1c_meta_", suffix=".json", delete=False) as handle:
        meta_path = handle.name
    try:
        proc = subprocess.run(
            [sys.executable, "-c", runner, meta_path, *command],
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"command failed ({proc.returncode}): {' '.join(command)}\n{proc.stderr}"
            )
        meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
        return proc.stdout, int(meta["wall_ns"]), int(meta["max_rss_kib"])
    finally:
        Path(meta_path).unlink(missing_ok=True)


def measure(command: List[str], timeout: Optional[float]) -> Dict[str, object]:
    collect = measure_windows if os.name == "nt" else measure_posix
    output, process_wall_ns, max_rss_kib = collect(command, timeout)
    lines = [line for line in output.splitlines() if line.strip()]
    checksum = lines[-1].strip() if lines else ""
    metrics: Dict[str, object] = {}
    if lines and lines[0].startswith("METRICS "):
        try:
            metrics = json.loads(lines[0][len("METRICS "):])
        except json.JSONDecodeError as error:
            raise RuntimeError(f"invalid METRICS line: {lines[0]}: {error}") from error

    wall_ns = int(metrics.get("wall_ns", 0) or 0)
    if wall_ns <= 0:
        wall_ns = process_wall_ns
    records = int(metrics.get("records", 0) or 0)
    rounds = int(metrics.get("rounds", 0) or 0)
    matched = int(metrics.get("matched", 0) or 0)
    input_bytes = int(metrics.get("input_bytes", 0) or 0)
    secs = wall_ns / 1_000_000_000 if wall_ns > 0 else 0
    metrics.update(
        {
            "wall_ns": wall_ns,
            "max_rss_kib": max_rss_kib,
            "records": records,
            "rounds": rounds,
            "matched": matched,
            "input_bytes": input_bytes,
            "records_per_sec": (records * rounds) / secs if secs > 0 else 0,
            "matched_per_sec": matched / secs if secs > 0 else 0,
            "mi_b_per_sec": input_bytes * rounds / (1024.0 * 1024.0) / secs if secs > 0 else 0,
            "checksum": checksum,
        }
    )
    return metrics


def oracle_result(records: int, rounds: int) -> Dict[str, object]:
    proc = subprocess.run(
        [sys.executable, str(ORACLE), "--records", str(records), "--rounds", str(rounds), "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout)


def standard_metrics(row: Dict[str, object]) -> Dict[str, object]:
    return {
        "wall_ns": int(row["wall_ns"]),
        "proc_wall_ns": int(row.get("proc_wall_ns", row["wall_ns"])),
        "max_rss_kib": int(row["max_rss_kib"]),
        "records": int(row["records"]),
        "rounds": int(row["rounds"]),
        "matched": int(row["matched"]),
        "input_bytes": int(row["input_bytes"]),
        "output_bytes": int(row["output_bytes"]),
        "records_per_sec": float(row["records_per_sec"]),
        "matched_per_sec": float(row["matched_per_sec"]),
        "mi_b_per_sec": float(row["mi_b_per_sec"]),
        "checksum": str(row["checksum"]),
        "text_bytes": 0,
        "bss_bytes": 0,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run the T1-C JSON/text benchmark across available toolchains.")
    parser.add_argument("--records", type=int, default=int(_env_path("BENCH_T1C_RECORDS", "10000")))
    parser.add_argument("--rounds", type=int, default=int(_env_path("BENCH_T1C_ROUNDS", "5")))
    parser.add_argument("--langs", default=_env_path("BENCH_T1C_LANGS", ",".join(LANGS)))
    parser.add_argument("--json", action="store_true", help="emit one JSON object instead of a table")
    parser.add_argument("--metrics-json", type=Path, help="write aggregate metrics to this path")
    parser.add_argument("--kova-bin", default=None)
    parser.add_argument(
        "--kova-profile",
        choices=("auto", "v050", "v051"),
        default=_env_path("BENCH_KOVA_PROFILE", "auto"),
        help="Kova stdlib profile (auto detects ByteSize / ArenaMgr.reset support)",
    )
    parser.add_argument(
        "--arena-mode",
        choices=("auto", "recreate", "reset"),
        default=_env_path("BENCH_T1C_ARENA_MODE", "auto"),
        help="Kova per-round arena lifecycle: reset (v0.5.1 Wave 1+ ArenaMgr.reset) vs recreate",
    )
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--keep-going", action="store_true", help="continue after a toolchain failure")
    args = parser.parse_args(argv)
    if args.records < 1 or args.rounds < 1:
        parser.error("--records and --rounds must be >= 1")

    cache = executable_cache_dir()
    tools = {
        "kova": find_kova(args.kova_bin),
        "rust": find_binary(["rustc"]),
        "go": find_binary(["go"], ("version",)),
        "zig": find_binary(["zig"], ("version",)),
        "node": find_binary(["node"]),
    }
    expected = oracle_result(args.records, args.rounds)
    expected_checksum = str(expected["checksum"])
    requested = [lang.strip() for lang in args.langs.split(",") if lang.strip()]
    unknown = [lang for lang in requested if lang not in LANGS]
    if unknown:
        parser.error(f"unknown language(s): {', '.join(unknown)}")

    rows: List[Dict[str, object]] = []
    failures: List[str] = []
    for lang in requested:
        binary = tools[lang]
        if not binary:
            failures.append(f"{lang}: toolchain not found")
            if args.keep_going:
                continue
            break
        try:
            command = target_command(
                lang,
                cache,
                binary,
                kova_profile=args.kova_profile,
                arena_mode=args.arena_mode,
            )
            if command is None:
                raise RuntimeError("could not build target command")
            metrics = measure(command + ["--records", str(args.records), "--rounds", str(args.rounds)], args.timeout)
            if metrics["checksum"] != expected_checksum:
                raise RuntimeError(f"checksum mismatch: got {metrics['checksum']}, expected {expected_checksum}")
            metrics["lang"] = lang
            metrics["toolchain"] = binary
            metrics["expected_checksum"] = expected_checksum
            metrics["triangle"] = {
                "matched": expected["matched"],
                "input_bytes": expected["input_bytes"],
                "output_bytes": expected["output_bytes"],
            }
            rows.append(metrics)
        except Exception as error:
            failures.append(f"{lang}: {error}")
            if not args.keep_going:
                break

    payload = {
        "records": args.records,
        "rounds": args.rounds,
        "expected_checksum": expected_checksum,
        "oracle": expected,
        "platform": platform.platform(),
        "results": rows,
        "failures": failures,
    }
    if args.metrics_json:
        args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_json.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    standard_path = os.environ.get("KOVA_BENCH_METRICS_JSON")
    if standard_path and len(rows) == 1:
        Path(standard_path).parent.mkdir(parents=True, exist_ok=True)
        Path(standard_path).write_text(
            json.dumps(standard_metrics(rows[0]), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    if args.json:
        print(json.dumps(payload, sort_keys=True))
    else:
        print(f"T1-C JSON/text: {args.records} records x {args.rounds} rounds, checksum {expected_checksum}")
        print(f"{'lang':<6} {'wall_ms':>9} {'rss_MiB':>9} {'rec/s':>12} {'matched/s':>11} {'MiB/s':>9}")
        for row in rows:
            print(
                f"{row['lang']:<6} {row['wall_ns'] / 1e6:9.2f} {row['max_rss_kib'] / 1024:9.2f} "
                f"{row['records_per_sec']:12.0f} {row['matched_per_sec']:11.0f} {row['mi_b_per_sec']:9.2f}"
            )
        for failure in failures:
            print(f"skip {failure}", file=sys.stderr)
        if not failures:
            print(expected_checksum)
    return 0 if rows and not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
