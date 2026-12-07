#!/usr/bin/env python3
"""Cross-platform T2-B Wasm32 build, footprint, instantiate, and execution benchmark."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import tempfile
import time
from typing import Any, Optional, Sequence

try:
    import resource
except ImportError:  # Windows has no resource module.
    resource = None  # type: ignore[assignment]

SUITE = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = SUITE / "node" / "harness.mjs"
JS_BASELINE = SUITE / "js" / "baseline.mjs"
KOVA_SOURCE = SUITE / "kova" / "main.keel"
RUST_SOURCE = SUITE / "rust" / "main.rs"
ZIG_SOURCE = SUITE / "zig" / "main.zig"

KOVA_TARGET = "wasm32-unknown-unknown"
RUST_TARGETS = ("wasm32-unknown-unknown", "wasm32-wasip1", "wasm32-wasip2")
BUFFER_BYTES = 1_048_576
PASSES = 16
EXPECTED_CHECKSUM = 4534571369389734676


def run_capture(
    args: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    env: Optional[dict[str, str]] = None,
    timeout: int = 300,
) -> str:
    try:
        proc = subprocess.run(
            list(args),
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise ValueError(f"cannot execute {args[0]}: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"command timed out after {timeout}s: {' '.join(args)}") from error
    if proc.returncode != 0:
        raise ValueError(
            f"{' '.join(args)} exited {proc.returncode}\n"
            f"{proc.stdout[-4000:]}{proc.stderr[-8000:]}"
        )
    return proc.stdout


def parse_json(output: str, args: Sequence[str]) -> dict[str, Any]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON from {' '.join(args)}: {output[-2000:]}") from error
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object from {' '.join(args)}")
    return value


def run_json(
    args: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    env: Optional[dict[str, str]] = None,
    timeout: int = 300,
) -> dict[str, Any]:
    return parse_json(run_capture(args, cwd=cwd, env=env, timeout=timeout), args)


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def compiler_candidates() -> tuple[Path, ...]:
    candidates: list[Path] = []
    explicit = os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if explicit:
        candidates.append(Path(explicit).expanduser())
    roots: list[Path] = []
    for variable in ("KOVA_ROOT", "KEEL_ROOT"):
        value = os.environ.get(variable)
        if value:
            roots.append(Path(value).expanduser())
    roots.extend([REPO_ROOT, REPO_ROOT.parent, Path.home() / "code"])
    for root in roots:
        for name in ("kova", "kova.exe", "keelc", "keelc.exe"):
            candidates.extend(
                (
                    root / "build" / name,
                    root / "build" / "macos-arm64-release" / name,
                )
            )
    code_root = Path.home() / "code"
    if code_root.is_dir():
        for pattern in (
            "keel*/build/kova",
            "keel*/build/keelc",
            "kova*/build/kova",
            "kova*/build/keelc",
        ):
            candidates.extend(sorted(code_root.glob(pattern), reverse=True))
    return tuple(candidates)


def default_compiler() -> Path:
    for candidate in compiler_candidates():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    found = shutil.which("kova") or shutil.which("keelc")
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(
        "Kova compiler not found; pass --compiler, set KOVA_BIN, or build it under "
        "build/kova or build/macos-arm64-release/kova"
    )


def default_node() -> Optional[Path]:
    explicit = os.environ.get("NODE_BIN")
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return candidate.resolve()
    found = shutil.which("node") or shutil.which("node.exe")
    if not found:
        return None
    if "mise" in str(Path(found).resolve()) or Path(found).name == "node":
        try:
            resolved = run_capture(["mise", "which", "node"], timeout=30).strip()
            if resolved and Path(resolved).is_file():
                return Path(resolved).resolve()
        except ValueError:
            pass
    return Path(found).resolve()


def default_rustc() -> Optional[Path]:
    explicit = os.environ.get("RUSTC_BIN")
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return candidate.absolute()
    found = shutil.which("rustc")
    if not found:
        return None
    if Path(found).stem.lower() == "rustc":
        try:
            resolved = run_capture(["rustup", "which", "rustc"], timeout=30).strip()
            if resolved and Path(resolved).is_file():
                return Path(resolved).resolve()
        except ValueError:
            pass
    # rustup proxies dispatch on the executable name, including when symlinked.
    return Path(found).absolute()


def rust_target_available(rustc: Path) -> Optional[str]:
    for target in RUST_TARGETS:
        try:
            libdir = run_capture(
                [str(rustc), "--print", "target-libdir", "--target", target],
                timeout=30,
            ).strip()
        except ValueError:
            continue
        if libdir and Path(libdir).is_dir():
            return target
    return None


def default_zig() -> Optional[Path]:
    explicit = os.environ.get("ZIG_BIN")
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return candidate.resolve()
    found = shutil.which("zig")
    installs = Path.home() / ".local" / "share" / "mise" / "installs" / "zig"
    if installs.is_dir():
        for candidate in sorted(installs.iterdir(), reverse=True):
            binary = candidate / "zig"
            if binary.is_file() and os.access(binary, os.X_OK):
                return binary.resolve()
    if found:
        return Path(found).resolve()
    return None


def nested_env(work: Path, compiler: Optional[Path] = None) -> dict[str, str]:
    env = {
        **os.environ,
        "LC_ALL": "C",
        "TMPDIR": str(work),
        "TMP": str(work),
        "TEMP": str(work),
        "KOVA_CACHE_DIR": str(work / "kova-cache"),
        "KOVA_GLOBAL_CACHE_DIR": str(work / "kova-global-cache"),
        "KEEL_CACHE_DIR": str(work / "keel-cache"),
        "KEEL_GLOBAL_CACHE_DIR": str(work / "keel-global-cache"),
        "KEEL_LOCAL_CACHE_DIR": str(work / "keel-local-cache"),
    }
    if compiler is not None:
        build_dir = compiler.parent
        library_paths = [str(build_dir), str(build_dir.parent / "lib")]
        existing = env.get("DYLD_FALLBACK_LIBRARY_PATH") or env.get("LD_LIBRARY_PATH")
        if existing:
            library_paths.append(existing)
        env["DYLD_FALLBACK_LIBRARY_PATH"] = os.pathsep.join(library_paths)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(library_paths)
        env["PATH"] = os.pathsep.join(
            [str(compiler.parent), env.get("PATH", "")]
        ).strip(os.pathsep)
    return env


def node_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in ("NODE_V8_COVERAGE", "NODE_COMPILE_CACHE"):
        env.pop(name, None)
    return env


def tree_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return total
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            try:
                total += (Path(dirpath) / filename).stat().st_size
            except OSError:
                continue
    return total


def block_writes_bytes() -> int:
    if resource is None:
        return 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    blocks = getattr(usage, "ru_oublock", 0)
    return int(blocks) * 512


def measure_build(
    command: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
) -> dict[str, Any]:
    before_bytes = tree_bytes(cwd)
    before_blocks = block_writes_bytes()
    started = time.perf_counter_ns()
    run_capture(command, cwd=cwd, env=env, timeout=timeout)
    elapsed_ns = time.perf_counter_ns() - started
    after_bytes = tree_bytes(cwd)
    after_blocks = block_writes_bytes()
    net_bytes = max(0, after_bytes - before_bytes)
    block_delta = max(0, after_blocks - before_blocks)
    return {
        "build_ms": elapsed_ns / 1_000_000.0,
        "build_ns": elapsed_ns,
        "disk_write_bytes": max(net_bytes, block_delta),
        "disk_workspace_growth_bytes": net_bytes,
        "disk_block_write_bytes": block_delta,
        "command": list(command),
    }


def metric(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        raise ValueError("metric requires at least one sample")
    ordered = sorted(float(value) for value in values)
    return {
        "median": statistics.median(ordered),
        "min": ordered[0],
        "max": ordered[-1],
        "samples": ordered,
    }


def build_commands(
    compiler: Optional[Path],
    rustc: Optional[Path],
    rust_target: Optional[str],
    zig: Optional[Path],
) -> dict[str, list[str]]:
    commands: dict[str, list[str]] = {}
    if compiler is not None:
        commands["kova"] = [
            str(compiler),
            "build",
            str(KOVA_SOURCE),
            f"--target={KOVA_TARGET}",
            "--wasm-chunks=single",
            "-O3",
            "-o",
            "{output}",
        ]
    if rustc is not None and rust_target is not None:
        commands["rust"] = [
            str(rustc),
            "--target",
            rust_target,
            "-C",
            "opt-level=3",
            "-C",
            "strip=symbols",
            "--crate-type=cdylib",
            "-C",
            "panic=abort",
            "-C",
            "link-arg=--no-entry",
            str(RUST_SOURCE),
            "-o",
            "{output}",
        ]
    if zig is not None:
        commands["zig"] = [
            str(zig),
            "build-exe",
            str(ZIG_SOURCE),
            "-target",
            "wasm32-freestanding",
            "-O",
            "ReleaseFast",
            "-fno-entry",
            "--export-memory",
            "-fstrip",
            "--export=buffer_ptr",
            "--export=buffer_len",
            "--export=compute",
            "-femit-bin={output}",
        ]
    return commands


def display_command(command: Sequence[str]) -> list[str]:
    rendered: list[str] = []
    cwd = Path.cwd().resolve()
    for part in command:
        if part.startswith("-femit-bin="):
            rendered.append("-femit-bin=" + Path(part.split("=", 1)[1]).name)
            continue
        try:
            path = Path(part).resolve()
        except OSError:
            rendered.append(part)
            continue
        if path.is_relative_to(cwd):
            rendered.append(str(path.relative_to(cwd)))
        else:
            rendered.append(Path(part).name)
    return rendered


def artifact_label(name: str) -> str:
    return f"artifacts/{name}.wasm"


def build_backend(
    name: str,
    command_template: Sequence[str],
    *,
    work_root: Path,
    artifact_dir: Path,
    compiler: Optional[Path],
    cold_rounds: int,
    warm_rounds: int,
    timeout: int,
) -> dict[str, Any]:
    cold_samples: list[dict[str, Any]] = []
    cold_artifacts: list[Path] = []
    for index in range(max(1, cold_rounds)):
        run_dir = work_root / f"{name}-cold-{index}"
        run_dir.mkdir(parents=True, exist_ok=True)
        output = run_dir / f"{name}.wasm"
        command = [part.format(output=output) for part in command_template]
        sample = measure_build(
            command,
            cwd=run_dir,
            env=nested_env(run_dir, compiler),
            timeout=timeout,
        )
        if not output.is_file() or output.stat().st_size <= 0:
            raise ValueError(f"{name} build produced no Wasm artifact")
        sample["output_bytes"] = output.stat().st_size
        cold_samples.append(sample)
        cold_artifacts.append(output)

    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact = artifact_dir / f"{name}.wasm"
    shutil.copy2(cold_artifacts[0], artifact)

    warm_dir = work_root / f"{name}-warm"
    warm_dir.mkdir(parents=True, exist_ok=True)
    output = warm_dir / f"{name}.wasm"
    command = [part.format(output=output) for part in command_template]
    run_capture(command, cwd=warm_dir, env=nested_env(warm_dir, compiler), timeout=timeout)
    warm_samples: list[dict[str, Any]] = []
    for _ in range(max(1, warm_rounds)):
        output.unlink(missing_ok=True)
        warm_samples.append(
            measure_build(
                command,
                cwd=warm_dir,
                env=nested_env(warm_dir, compiler),
                timeout=timeout,
            )
        )
    if not output.is_file():
        raise ValueError(f"{name} warm build did not produce a Wasm artifact")

    return {
        "name": name,
        "status": "ok",
        "artifact": artifact_label(name),
        "artifact_path": str(artifact),
        "build": {
            "cold_ms": metric([sample["build_ms"] for sample in cold_samples]),
            "warm_ms": metric([sample["build_ms"] for sample in warm_samples]),
            "cold_disk_write_bytes": int(
                statistics.median([sample["disk_write_bytes"] for sample in cold_samples])
            ),
            "warm_disk_write_bytes": int(
                statistics.median([sample["disk_write_bytes"] for sample in warm_samples])
            ),
            "cold_disk_workspace_growth_bytes": int(
                statistics.median(
                    [sample["disk_workspace_growth_bytes"] for sample in cold_samples]
                )
            ),
            "cold_disk_block_write_bytes": int(
                statistics.median([sample["disk_block_write_bytes"] for sample in cold_samples])
            ),
            "disk_write_method": "max(workspace byte growth, child block writes)",
            "cold_samples": [
                {**sample, "command": display_command(sample["command"])}
                for sample in cold_samples
            ],
            "warm_samples": [
                {**sample, "command": display_command(sample["command"])}
                for sample in warm_samples
            ],
        },
    }


def footprint(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    compressed = gzip.compress(data, compresslevel=9, mtime=0)
    raw_bytes = len(data)
    gzip_bytes = len(compressed)
    return {
        "raw_bytes": raw_bytes,
        "gzip9_bytes": gzip_bytes,
        "gzip9_ratio": gzip_bytes / raw_bytes if raw_bytes else 0.0,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def cold_instantiate(
    node: Path,
    wasm: Path,
    *,
    rounds: int,
    bytes_count: int,
    passes: int,
) -> dict[str, Any]:
    samples = []
    for _ in range(max(1, rounds)):
        result = run_json(
            [
                str(node),
                str(HARNESS),
                "--mode",
                "cold",
                "--module",
                str(wasm),
                "--bytes",
                str(bytes_count),
                "--passes",
                str(passes),
            ],
            env=node_env(),
            timeout=180,
        )
        if result.get("imports") != []:
            raise ValueError(f"{wasm.name} imports host functions")
        if str(result.get("checksum")) != str(EXPECTED_CHECKSUM):
            raise ValueError(
                f"{wasm.name} checksum {result.get('checksum')} != {EXPECTED_CHECKSUM}"
            )
        samples.append(result)
    return {
        "instantiate_ms": metric([float(sample["instantiate_ms"]) for sample in samples]),
        "compile_ms": metric([float(sample["compile_ms"]) for sample in samples]),
        "total_ms": metric([float(sample["total_ms"]) for sample in samples]),
        "rounds": len(samples),
        "samples": samples,
    }


def execution_round(
    node: Path,
    wasm: Path,
    *,
    bytes_count: int,
    passes: int,
    rounds: int,
    warmup: int,
) -> dict[str, Any]:
    return run_json(
        [
            str(node),
            str(HARNESS),
            "--mode",
            "warm-run",
            "--module",
            str(wasm),
            "--bytes",
            str(bytes_count),
            "--passes",
            str(passes),
            "--rounds",
            str(rounds),
            "--warmup",
            str(warmup),
        ],
        env=node_env(),
        timeout=300,
    )


def js_execution(
    node: Path,
    *,
    bytes_count: int,
    passes: int,
    rounds: int,
    warmup: int,
) -> dict[str, Any]:
    return run_json(
        [
            str(node),
            str(HARNESS),
            "--mode",
            "js-baseline",
            "--module",
            str(JS_BASELINE),
            "--bytes",
            str(bytes_count),
            "--passes",
            str(passes),
            "--rounds",
            str(rounds),
            "--warmup",
            str(warmup),
        ],
        env=node_env(),
        timeout=300,
    )


def exec_metrics(result: dict[str, Any], *, bytes_count: int, passes: int) -> dict[str, Any]:
    if str(result.get("checksum")) != str(EXPECTED_CHECKSUM):
        raise ValueError(f"execution checksum {result.get('checksum')} != {EXPECTED_CHECKSUM}")
    execution_ms = metric([float(sample["execution_ms"]) for sample in result["samples"]])
    processed_bytes = bytes_count * passes
    median_seconds = execution_ms["median"] / 1000.0
    megabytes = processed_bytes / 1_000_000.0
    return {
        "execution_ms": execution_ms,
        "megabytes_per_second": megabytes / median_seconds if median_seconds else 0.0,
        "megabyte_passes_per_second": passes / median_seconds if median_seconds else 0.0,
        "processed_bytes": processed_bytes,
        "rounds": result.get("rounds"),
        "warmup": result.get("warmup"),
        "samples": [
            {"execution_ms": float(sample["execution_ms"]), "checksum": str(sample["checksum"])}
            for sample in result.get("samples", [])
        ],
    }


def cpu_name() -> str:
    if platform.system() == "Darwin":
        try:
            return run_capture(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=30).strip()
        except ValueError:
            pass
    if platform.system() == "Linux":
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine() or "unknown"


def git_value(*args: str) -> str:
    try:
        return run_capture(["git", "-C", str(REPO_ROOT), *args], timeout=30).strip()
    except ValueError:
        return ""


def node_versions(node: Path) -> dict[str, str]:
    return {
        "node": run_capture([str(node), "--version"], env=node_env(), timeout=30).strip(),
        "v8": run_capture(
            [str(node), "-e", "console.log(process.versions.v8)"],
            env=node_env(),
            timeout=30,
        ).strip(),
    }


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# T2-B Wasm32 Runtime Benchmark",
        "",
        f"- Host: `{report['host']['platform']}` / `{report['host']['machine']}`",
        f"- Node: `{report['host'].get('node_version', 'unavailable')}`",
        f"- Kova: `{report['host'].get('compiler_version', 'unavailable')}`",
        f"- Target: `{report['config']['wasm_target']}`",
        f"- Buffer: `{report['config']['buffer_bytes']}` bytes, passes: `{report['config']['passes']}`",
        f"- Expected checksum: `{report['config']['expected_checksum']}`",
        "",
        "| Backend | Status | Cold build ms | Warm build ms | Disk write B | Wasm raw B | Wasm gzip-9 B | Cold instantiate ms | Exec ms | MB/s | Checksum |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for backend in report["backends"]:
        name = backend["name"]
        if backend["status"] != "ok":
            lines.append(f"| `{name}` | `{backend['status']}` | - | - | - | - | - | - | - | - | - |")
            continue
        build = backend.get("build")
        if not isinstance(build, dict):
            build = None
        footprint_data = backend.get("footprint")
        cold = backend.get("cold_instantiate")
        execution = backend.get("execution")
        checksum = backend.get("checksum") or "-"
        if build is None:
            cold_ms = warm_ms = disk = "-"
        else:
            cold_ms = f"{build['cold_ms']['median']:.3f}"
            warm_ms = f"{build['warm_ms']['median']:.3f}"
            disk = str(build["cold_disk_write_bytes"])
        raw = f"{footprint_data['raw_bytes']}" if footprint_data else "-"
        gz = f"{footprint_data['gzip9_bytes']}" if footprint_data else "-"
        inst = f"{cold['instantiate_ms']['median']:.3f}" if cold else "-"
        exec_ms = f"{execution['execution_ms']['median']:.3f}" if execution else "-"
        mbps = f"{execution['megabytes_per_second']:.1f}" if execution else "-"
        lines.append(
            f"| `{name}` | `{backend['status']}` | {cold_ms} | {warm_ms} | {disk} | {raw} | {gz} | {inst} | {exec_ms} | {mbps} | `{checksum}` |"
        )
    skipped = [backend for backend in report["backends"] if backend["status"] != "ok"]
    if skipped:
        lines.extend(["", "## Skipped Backends", ""])
        for backend in skipped:
            lines.append(f"- `{backend['name']}`: {backend.get('reason', backend['status'])}")
    return "\n".join(lines) + "\n"


def build_report(
    *,
    compiler: Optional[Path],
    node: Optional[Path],
    rustc: Optional[Path],
    zig: Optional[Path],
    backends_requested: Sequence[str],
    bytes_count: int,
    passes: int,
    instantiate_rounds: int,
    exec_rounds: int,
    warmup: int,
    build_rounds: int,
    work_root: Path,
) -> dict[str, Any]:
    artifact_dir = work_root / "artifacts"
    rust_target = rust_target_available(rustc) if rustc is not None else None
    commands = build_commands(compiler, rustc, rust_target, zig)
    backends: list[dict[str, Any]] = []

    for requested in backends_requested:
        if requested == "kova":
            if compiler is None:
                backends.append({"name": "kova", "status": "skipped", "reason": "Kova compiler not found"})
                continue
            try:
                result = build_backend(
                    "kova",
                    commands["kova"],
                    work_root=work_root,
                    artifact_dir=artifact_dir,
                    compiler=compiler,
                    cold_rounds=build_rounds,
                    warm_rounds=build_rounds,
                    timeout=300,
                )
            except (ValueError, OSError) as error:
                backends.append({"name": "kova", "status": "error", "reason": str(error)})
                continue
            result["language"] = "Kova"
            result["target"] = KOVA_TARGET
        elif requested == "rust":
            if rustc is None:
                backends.append({"name": "rust", "status": "skipped", "reason": "rustc not found"})
                continue
            if rust_target is None:
                backends.append({"name": "rust", "status": "skipped", "reason": "no wasm32 Rust target installed"})
                continue
            try:
                result = build_backend(
                    "rust",
                    commands["rust"],
                    work_root=work_root,
                    artifact_dir=artifact_dir,
                    compiler=None,
                    cold_rounds=build_rounds,
                    warm_rounds=build_rounds,
                    timeout=300,
                )
            except (ValueError, OSError) as error:
                backends.append({"name": "rust", "status": "error", "reason": str(error)})
                continue
            result["language"] = "Rust"
            result["target"] = rust_target
        elif requested == "zig":
            if zig is None:
                backends.append({"name": "zig", "status": "skipped", "reason": "Zig not found"})
                continue
            try:
                result = build_backend(
                    "zig",
                    commands["zig"],
                    work_root=work_root,
                    artifact_dir=artifact_dir,
                    compiler=None,
                    cold_rounds=build_rounds,
                    warm_rounds=build_rounds,
                    timeout=300,
                )
            except (ValueError, OSError) as error:
                backends.append({"name": "zig", "status": "error", "reason": str(error)})
                continue
            result["language"] = "Zig"
            result["target"] = "wasm32-freestanding"
        elif requested == "js":
            if node is None:
                backends.append({"name": "js", "status": "skipped", "reason": "Node.js not found"})
                continue
            try:
                js_result = js_execution(
                    node,
                    bytes_count=bytes_count,
                    passes=passes,
                    rounds=exec_rounds,
                    warmup=warmup,
                )
            except (ValueError, OSError) as error:
                backends.append({"name": "js", "status": "error", "reason": str(error)})
                continue
            script_bytes = JS_BASELINE.read_bytes()
            backends.append(
                {
                    "name": "js",
                    "language": "JavaScript",
                    "status": "ok",
                    "build": None,
                    "footprint": {
                        "raw_bytes": len(script_bytes),
                        "gzip9_bytes": len(gzip.compress(script_bytes, compresslevel=9, mtime=0)),
                        "script_bytes": len(script_bytes),
                    },
                    "cold_instantiate": None,
                    "execution": exec_metrics(js_result, bytes_count=bytes_count, passes=passes),
                    "checksum": str(js_result["checksum"]),
                }
            )
            continue
        else:
            backends.append({"name": requested, "status": "skipped", "reason": "unknown backend"})
            continue

        artifact = Path(result.pop("artifact_path"))
        try:
            result["footprint"] = footprint(Path(artifact))
            if node is None:
                result["cold_instantiate"] = None
                result["execution"] = None
                result["checksum"] = None
                backends.append(result)
                continue
            result["cold_instantiate"] = cold_instantiate(
                node,
                artifact,
                rounds=instantiate_rounds,
                bytes_count=bytes_count,
                passes=passes,
            )
            execution = execution_round(
                node,
                artifact,
                bytes_count=bytes_count,
                passes=passes,
                rounds=exec_rounds,
                warmup=warmup,
            )
            result["execution"] = exec_metrics(execution, bytes_count=bytes_count, passes=passes)
            result["checksum"] = str(execution["checksum"])
            backends.append(result)
        except (ValueError, OSError) as error:
            error_result = {
                "name": result["name"],
                "language": result["language"],
                "status": "error",
                "reason": str(error),
                "build": result["build"],
                "footprint": result["footprint"],
            }
            backends.append(error_result)

    node_details = node_versions(node) if node is not None else {}
    compiler_version = ""
    if compiler is not None:
        try:
            compiler_version = run_capture([str(compiler), "--version"], timeout=30).strip()
        except ValueError:
            compiler_version = "version command unavailable"
    return {
        "schema": "kova.t2b-wasm-runtime.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config": {
            "wasm_target": KOVA_TARGET,
            "buffer_bytes": bytes_count,
            "passes": passes,
            "expected_checksum": str(EXPECTED_CHECKSUM),
            "build_rounds": build_rounds,
            "instantiate_rounds": instantiate_rounds,
            "exec_rounds": exec_rounds,
            "warmup": warmup,
            "backends_requested": list(backends_requested),
        },
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine() or "unknown",
            "cpu": cpu_name(),
            "logical_cpus": os.cpu_count() or 1,
            "node_version": node_details.get("node", ""),
            "v8": node_details.get("v8", ""),
            "node_path": Path(node).name if node else "",
            "compiler_path": Path(compiler).name if compiler else "",
            "compiler_sha256": sha256_file(compiler) if compiler else "",
            "compiler_version": compiler_version,
            "git_head": git_value("rev-parse", "HEAD"),
            "git_branch": git_value("rev-parse", "--abbrev-ref", "HEAD"),
        },
        "backends": backends,
    }


def validate_requested(backends: Sequence[str]) -> None:
    allowed = {"kova", "rust", "zig", "js"}
    unknown = sorted(set(backends) - allowed)
    if unknown:
        raise ValueError(f"unknown backend(s): {', '.join(unknown)}")
    if not backends:
        raise ValueError("at least one backend is required")


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="T2-B Wasm32 runtime benchmark.")
    parser.add_argument("--compiler", type=Path, default=None, help="Kova compiler binary")
    parser.add_argument("--node", type=Path, default=None, help="Node.js binary")
    parser.add_argument("--rustc", type=Path, default=None, help="Rust compiler (optional)")
    parser.add_argument("--zig", type=Path, default=None, help="Zig compiler (optional)")
    parser.add_argument("--backends", default="kova,rust,zig,js", help="comma-separated backends")
    parser.add_argument("--bytes", type=int, default=BUFFER_BYTES)
    parser.add_argument("--passes", type=int, default=PASSES)
    parser.add_argument("--build-rounds", type=int, default=2)
    parser.add_argument("--instantiate-rounds", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--markdown-out", type=Path, default=None)
    parser.add_argument("--no-json", action="store_true", help="Do not print JSON to stdout")
    parser.add_argument("--keep-work", action="store_true")
    parser.add_argument("--work-dir", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.bytes < 1:
        raise SystemExit("--bytes must be positive")
    if args.bytes > BUFFER_BYTES:
        raise SystemExit(f"--bytes must be <= {BUFFER_BYTES}")
    if args.passes < 0:
        raise SystemExit("--passes must be non-negative")
    if args.rounds < 1 or args.warmup < 0 or args.build_rounds < 1:
        raise SystemExit("invalid round count")

    backends = [part.strip() for part in args.backends.split(",") if part.strip()]
    validate_requested(backends)
    try:
        compiler = args.compiler.resolve() if args.compiler else default_compiler()
    except FileNotFoundError:
        compiler = None
    node = args.node.resolve() if args.node else default_node()
    rustc = args.rustc.absolute() if args.rustc else default_rustc()
    zig = args.zig.resolve() if args.zig else default_zig()

    work_context = (
        tempfile.TemporaryDirectory(prefix="t2b-wasm-")
        if not args.keep_work
        else None
    )
    work_root = (
        Path(work_context.name)
        if work_context is not None
        else (args.work_dir or Path(tempfile.mkdtemp(prefix="t2b-wasm-")))
    )
    try:
        report = build_report(
            compiler=compiler,
            node=node,
            rustc=rustc,
            zig=zig,
            backends_requested=backends,
            bytes_count=args.bytes,
            passes=args.passes,
            instantiate_rounds=args.instantiate_rounds,
            exec_rounds=args.rounds,
            warmup=args.warmup,
            build_rounds=args.build_rounds,
            work_root=work_root,
        )
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(
                json.dumps(report, indent=2, sort_keys=True, default=str) + "\n",
                encoding="utf-8",
            )
        if args.markdown_out:
            args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_out.write_text(markdown_report(report), encoding="utf-8")
        if not args.no_json:
            print(json.dumps(report, indent=2, sort_keys=True, default=str))
        return 1 if any(backend["status"] == "error" for backend in report["backends"]) else 0
    finally:
        if work_context is not None:
            work_context.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
