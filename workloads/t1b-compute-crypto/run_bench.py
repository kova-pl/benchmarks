#!/usr/bin/env python3
"""Cross-platform T1-B build/run driver for Kova, Rust, Go, Zig, and Node.js."""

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
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SCALES = ("small", "default")
PHASES = ("all", "numeric", "sort", "hash", "vm")
LANGS = ("kova", "rust", "go", "zig", "node")


def executable(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def cache_root() -> Path:
    candidates = []
    if os.environ.get("KOVA_BENCH_EXEC_CACHE"):
        candidates.append(Path(os.environ["KOVA_BENCH_EXEC_CACHE"]))
    if os.environ.get("XDG_CACHE_HOME"):
        candidates.append(Path(os.environ["XDG_CACHE_HOME"]) / "kova-bench" / "t1b")
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "kova-bench" / "t1b")
    if os.environ.get("HOME"):
        candidates.append(Path(os.environ["HOME"]) / ".cache" / "kova-bench" / "t1b")
    candidates.append(Path(tempfile.gettempdir()) / f"kova-bench-t1b-{os.getuid() if hasattr(os, 'getuid') else 0}")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / f".probe-{os.getpid()}"
            probe.write_text("#!/bin/sh\nexit 0\n" if os.name != "nt" else "exit 0\n", encoding="utf-8")
            if os.name != "nt":
                probe.chmod(0o755)
            result = subprocess.run([str(probe)], capture_output=True) if os.name != "nt" else None
            probe.unlink(missing_ok=True)
            if os.name == "nt" or result.returncode == 0:
                return candidate
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix="kova-bench-t1b-"))


def find_kova() -> Optional[str]:
    explicit = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if explicit and Path(explicit).is_file():
        return explicit
    for name in ("kova", "keelc"):
        found = shutil.which(name)
        if found:
            return found
    return None


def tool_path(name: str) -> Optional[str]:
    home = Path(os.environ.get("HOME", ""))
    if name == "zig" and home:
        desired = os.environ.get("KOVA_BENCH_ZIG")
        if desired and Path(desired).is_file():
            return desired
        candidates = [
            candidate
            for candidate in sorted((home / ".local/share/mise/installs/zig").glob("*/zig"), reverse=True)
            if candidate.is_file()
        ]
        for candidate in candidates:
            version = run([str(candidate), "version"])
            if version.returncode == 0 and version.stdout.strip().startswith("0.15"):
                return str(candidate)
        if candidates:
            return str(candidates[0])
    found = shutil.which(name)
    if found:
        return found
    return None


def native_target() -> Optional[str]:
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
        return f"{arch}-macos"
    if sys.platform.startswith("linux"):
        arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
        return f"{arch}-linux-gnu"
    if os.name == "nt":
        return "x86_64-windows-gnu"
    return None


def run(cmd: Sequence[str], *, cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        cwd=str(cwd) if cwd else None,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        shell=False,
    )


def build_binary(lang: str, scale: str) -> Tuple[Optional[Path], str]:
    cache = cache_root()
    build_dir = cache / lang
    build_dir.mkdir(parents=True, exist_ok=True)
    out = build_dir / (executable(f"t1b_{lang}_{scale}"))

    if lang == "rust":
        rustc = tool_path("rustc")
        if not rustc:
            return None, "rustc not found"
        proc = run([rustc, "--edition=2021", "-C", "opt-level=3", str(HERE / "rust" / "main.rs"), "-o", str(out)])
        return (out, proc.stderr.strip()) if proc.returncode == 0 else (None, proc.stderr.strip())

    if lang == "go":
        go = tool_path("go")
        if not go:
            return None, "go not found"
        env = os.environ.copy()
        env.setdefault("GOCACHE", str(cache / "go-cache"))
        env.setdefault("GOFLAGS", "-trimpath")
        proc = run([go, "build", "-trimpath", "-o", str(out), str(HERE / "go" / "main.go")], env=env)
        return (out, proc.stderr.strip()) if proc.returncode == 0 else (None, proc.stderr.strip())

    if lang == "zig":
        zig = tool_path("zig")
        if not zig:
            return None, "zig not found"
        cmd = [zig, "build-exe", "-O", "ReleaseFast", "-lc"]
        target = native_target()
        if target:
            cmd.append("-target")
            cmd.append(target)
        cmd.extend(["-femit-bin=" + str(out), str(HERE / "zig" / "main.zig")])
        proc = run(cmd)
        return (out, proc.stderr.strip()) if proc.returncode == 0 else (None, proc.stderr.strip())

    if lang == "node":
        node = tool_path("node")
        if not node:
            return None, "node not found"
        return HERE / "node" / "main.mjs", ""

    if lang == "kova":
        kova = find_kova()
        if not kova:
            return None, "kova compiler not found (set KOVA_BIN)"
        env = os.environ.copy()
        for key in ("KEEL_CACHE_DIR", "KEEL_GLOBAL_CACHE_DIR", "KOVA_CACHE_DIR"):
            env[key] = str(cache / "kova-compiler-cache")
        proc = run([kova, "build", str(HERE / "kova" / "main.keel"), "-O3", "-o", str(out)], env=env)
        return (out, proc.stderr.strip()) if proc.returncode == 0 else (None, proc.stderr.strip())

    return None, f"unknown language: {lang}"


def target_command(lang: str, binary: Path, scale: str, phase: str) -> List[str]:
    if lang == "node":
        return [tool_path("node") or "node", str(binary), "--scale", scale, "--phase", phase]
    return [str(binary), "--scale", scale, "--phase", phase]


def oracle_expected(scale: str, phase: str) -> Tuple[int, Dict[str, int]]:
    sys.path.insert(0, str(HERE))
    import oracle

    known = oracle.KNOWN_CHECKSUMS[scale]
    assert known is not None
    phases, total = known
    return (total if phase == "all" else phases[phase]), phases


def parse_result(lang: str, output: str, phase: str) -> Tuple[str, Dict[str, object]]:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("target produced no output")
    if phase == "all" or lang in ("rust", "go", "node", "zig", "kova") and lines[-1].startswith("{"):
        return lines[-1], json.loads(lines[-1])
    fields = lines[-1].split()
    return fields[0], {"checksum": fields[0], "elapsed_ns": int(fields[1]) if len(fields) > 1 else 0}


def run_once(lang: str, binary: Path, scale: str, phase: str) -> Dict[str, object]:
    cmd = target_command(lang, binary, scale, phase)
    started = time.perf_counter_ns()
    proc = run(cmd)
    wall_ns = time.perf_counter_ns() - started
    if proc.returncode != 0:
        raise RuntimeError(f"{lang} exited {proc.returncode}: {proc.stderr.strip()}")
    checksum, payload = parse_result(lang, proc.stdout, phase)
    payload.setdefault("checksum", checksum)
    payload.setdefault("wall_ns", wall_ns)
    payload["language"] = lang
    payload["rss_kib"] = max_rss_kib(proc)
    if "phases" not in payload:
        payload["phases"] = {phase: checksum}
    return payload


def max_rss_kib(proc: subprocess.CompletedProcess) -> int:
    try:
        import resource
    except ImportError:
        return 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return int(usage.ru_maxrss // 1024) if sys.platform == "darwin" else int(usage.ru_maxrss)


def write_metrics(path_value: Optional[str], payload: Dict[str, object], wall_ns: int, rss_kib: int) -> None:
    if not path_value:
        return
    path = Path(path_value)
    path.parent.mkdir(parents=True, exist_ok=True)
    metrics = {
        "wall_ns": int(wall_ns),
        "max_rss_kib": int(rss_kib),
        "elapsed_ns": int(payload.get("elapsed_ns") or wall_ns),
        "hash_mib_s": payload.get("hash_mib_s"),
        "phase_ns": payload.get("phase_ns", {}),
        "checksum": payload.get("checksum"),
    }
    path.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def hex_int(value: str | int) -> int:
    if isinstance(value, int):
        return value & ((1 << 64) - 1)
    return int(value, 16) if str(value).startswith("0x") else int(value) & ((1 << 64) - 1)


def phase_mib_per_second(phase: str, payload: Dict[str, object], scale: str) -> Optional[float]:
    if phase != "hash":
        return None
    params = {
        "small": 1 << 20,
        "default": 8 << 20,
    }[scale]
    phase_ns = payload.get("phase_ns", {}).get("hash") if isinstance(payload.get("phase_ns"), dict) else None
    if phase_ns is None and phase == "hash":
        candidate = payload.get("elapsed_ns") or payload.get("wall_ns")
        phase_ns = candidate
    if not phase_ns:
        return None
    return round(params / (int(phase_ns) / 1e9) / (1024 * 1024), 3)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T1-B compute/crypto cross-language benchmark runner.")
    parser.add_argument("--scale", choices=SCALES, default="default")
    parser.add_argument("--phase", choices=PHASES, default="all")
    parser.add_argument("--langs", default=",".join(LANGS))
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--print-oracle", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--min-repeat", type=int, default=1, help="Minimum measured repetitions per language.")
    args = parser.parse_args(argv)

    langs = [lang.strip() for lang in args.langs.split(",") if lang.strip()]
    known, phase_expected = oracle_expected(args.scale, args.phase)
    expected_hex = f"0x{known:016x}"
    if args.print_oracle:
        print(expected_hex)
        return 0

    report = {
        "scale": args.scale,
        "phase": args.phase,
        "expected": expected_hex,
        "expected_phases": {name: f"0x{value:016x}" for name, value in phase_expected.items()},
        "results": [],
        "platform": {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
    }
    failures = []
    for lang in langs:
        binary, build_message = build_binary(lang, args.scale)
        if binary is None:
            failures.append({"language": lang, "error": build_message})
            continue
        if args.build_only:
            report["results"].append({"language": lang, "binary": str(binary), "built": True})
            continue
        for repeat_index in range(args.repeat):
            try:
                payload = run_once(lang, binary, args.scale, args.phase)
            except Exception as error:  # noqa: BLE001 - report tool failures uniformly
                failures.append({"language": lang, "error": str(error)})
                break
            got = hex_int(payload["checksum"])
            phase_values = payload.get("phases", {})
            if isinstance(phase_values, dict):
                for name, value in phase_expected.items():
                    if name in phase_values and hex_int(phase_values[name]) != value:
                        failures.append(
                            {
                                "language": lang,
                                "error": f"phase {name} checksum mismatch: {phase_values[name]} != 0x{value:016x}",
                            }
                        )
                        break
            if got != known:
                failures.append({"language": lang, "error": f"checksum mismatch: 0x{got:016x} != {expected_hex}"})
                break
            sample = {
                "language": lang,
                "sample": repeat_index + 1,
                "checksum": f"0x{got:016x}",
                "elapsed_ns": payload.get("elapsed_ns") or payload.get("wall_ns"),
                "phase_ns": payload.get("phase_ns", {}),
                "hash_mib_s": phase_mib_per_second("hash", payload, args.scale),
            }
            report["results"].append(sample)
            if repeat_index == 0 and args.json_out is None:
                write_metrics(
                    os.environ.get("KOVA_BENCH_METRICS_JSON"),
                    {**payload, "hash_mib_s": sample["hash_mib_s"]},
                    int(sample["elapsed_ns"] or 0),
                    int(payload.get("rss_kib", 0)),
                )

    report["failures"] = failures
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text + "\n", encoding="utf-8")
    print(text)
    if failures:
        return 1
    selected_rows = [row for row in report["results"] if row.get("checksum")]
    if selected_rows:
        unique = {row["checksum"] for row in selected_rows}
        if len(unique) == 1:
            print(next(iter(unique)))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
