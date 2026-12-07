"""Run workload entry points locally and report process-tree resource usage."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from kova_bench.profiler import profile_command


_REPO = Path(__file__).resolve().parents[2]
_LANGUAGES = ("kova", "rust", "go", "zig", "node")
_NATIVE_WORKLOADS = {"t0-compiler-build", "t1a-modal-alloc"}
_TOOLS = {"rust": ("rustc",), "go": ("go",), "zig": ("zig",), "node": ("node",)}


def _runner_command(workload, lang, *, windows):
    python_runner = workload / f"run_{lang}.py"
    if python_runner.is_file():
        return [sys.executable, str(python_runner)]
    shell_runner = workload / f"run_{lang}.sh"
    if shell_runner.is_file():
        if not windows:
            bash = shutil.which("bash")
            if bash:
                return [bash, str(shell_runner)]
        elif workload.name in _NATIVE_WORKLOADS:
            return [sys.executable, str(Path(__file__).resolve()), "_workload", str(workload), lang]
    return None


def _resolve_kova(configured):
    if configured:
        return shutil.which(configured, path=os.curdir) or shutil.which(configured)
    for path in (os.environ.get("KOVA_BIN"), os.environ.get("KEEL_BIN"), "kova", "keelc"):
        if path and (binary := shutil.which(path)):
            return os.path.abspath(binary)
    return None


def _resolve_tools(workload, lang, kova):
    if lang == "kova":
        return {"kova": kova} if kova else {}
    names = _TOOLS[lang]
    if lang == "rust" and workload.name == "t0-compiler-build":
        names = (*names, "cargo")
    tools = {name: shutil.which(name) for name in names}
    return {name: os.path.abspath(path) for name, path in tools.items()} if all(tools.values()) else {}


def _node_binary(node):
    try:
        result = subprocess.check_output(
            [node, "-p", "process.execPath"], text=True, stderr=subprocess.DEVNULL, timeout=5,
        )
        binary = Path(result.strip())
        if binary.is_absolute() and binary.is_file():
            return binary
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(node)


def _load_metrics(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("workload metrics must be a JSON object")
    return data


def _run_pair(workload, lang, command, tools, args):
    row = {"workload": workload.name, "language": lang, "samples": [], "warmups": []}
    portable = command[2:3] == ["_workload"]
    node_binary = _node_binary(tools["node"]) if lang == "node" and workload.name in _NATIVE_WORKLOADS else None
    build_dirs = tuple(workload / name for name in ("build", "dist", "target", ".cache", ".zig-cache", "zig-cache"))
    with tempfile.TemporaryDirectory(prefix=f"kova-bench-{lang}-") as directory:
        pair_root = Path(directory).resolve()
        for index in range(args.warmup + args.rounds):
            iteration = pair_root / f"iteration-{index + 1}"
            scratch = iteration / "tmp"
            scratch.mkdir(parents=True)
            work = iteration / "work" if portable and workload.name == "t0-compiler-build" else pair_root / "work"
            cache = work / "cache"
            cache.mkdir(parents=True, exist_ok=True)
            metrics = iteration / "metrics.json"
            env = os.environ.copy()
            python_path = env.get("PYTHONPATH")
            env.update(
                PYTHONPATH=os.pathsep.join(filter(None, (str(_REPO / "src"), python_path))),
                BENCH_WORK_ROOT=str(work),
                BENCH_SHARD=workload.name,
                BENCH_LANG=lang,
                BENCH_CACHE_DIR=str(cache),
                KOVA_BENCH_METRICS_JSON=str(metrics),
                TMPDIR=str(scratch),
                TMP=str(scratch),
                TEMP=str(scratch),
                GOCACHE=str(cache / "go"),
                GOMODCACHE=str(cache / "go-mod"),
                CARGO_TARGET_DIR=str(cache / "target"),
                ZIG_LOCAL_CACHE_DIR=str(cache / "zig-local"),
                ZIG_GLOBAL_CACHE_DIR=str(cache / "zig-global"),
                KOVA_CACHE_DIR=str(cache / "kova"),
                KEEL_CACHE_DIR=str(cache / "kova"),
                KEEL_GLOBAL_CACHE_DIR=str(cache / "kova"),
            )
            if lang == "kova":
                env["KOVA_BIN"] = env["KEEL_BIN"] = tools["kova"]
            if node_binary is not None:
                env["BENCH_BINARY_PATH"] = str(node_binary)
            elif portable:
                env["BENCH_BINARY_PATH"] = str(_native_artifact(work, cache, workload.name, lang))

            phase = "warmup" if index < args.warmup else "round"
            ordinal = index + 1 if phase == "warmup" else index - args.warmup + 1
            print(f"{workload.name} / {lang} / {phase} {ordinal}", file=sys.stderr, flush=True)
            try:
                sample = profile_command(
                    command, cwd=workload, env=env, watch_dirs=(work, scratch, *build_dirs),
                    collect_perf=args.perf and phase == "round",
                )
                record = asdict(sample)
                record.update(
                    disk_peak_bytes=sample.disk_peak_bytes,
                    disk_final_bytes=sample.disk_final_bytes,
                    workload_metrics=_load_metrics(metrics) if sample.exit_code == 0 else {},
                )
            except (OSError, ValueError) as error:
                row["error"] = f"{phase} {ordinal}: {error}"
                break
            row["warmups" if phase == "warmup" else "samples"].append(record)
            if sample.exit_code:
                reason = "timed out" if sample.timed_out else f"exited with code {sample.exit_code}"
                row["error"] = f"{phase} {ordinal} {reason}"
                break
    return row


def _summarize(rows, workloads, baseline):
    for workload in workloads:
        group = [row for row in rows if row["workload"] == workload and "error" not in row]
        for row in group:
            samples = row["samples"]
            times = sorted(sample["wall_ns"] for sample in samples)
            row["summary"] = {
                "median_ns": statistics.median(times),
                "p95_ns": times[math.ceil(0.95 * len(times)) - 1],
                "max_rss_kib": max(sample["max_rss_kib"] for sample in samples),
                "disk_peak_bytes": max(sample["disk_peak_bytes"] for sample in samples),
                "disk_final_bytes": max(sample["disk_final_bytes"] for sample in samples),
                "cache_peak_bytes": max(sample["cache_peak_bytes"] for sample in samples),
                "binary_bytes": max(sample["binary_bytes"] for sample in samples),
                "disk_write_bytes": statistics.median(sample["disk_write_bytes"] for sample in samples),
            }
        baseline_row = next((row for row in group if row["language"] == (baseline or "kova")), None)
        if not baseline and baseline_row is None and group:
            baseline_row = group[0]
        if baseline_row is not None:
            for row in group:
                row["summary"].update(
                    baseline=baseline_row["language"],
                    speedup=baseline_row["summary"]["median_ns"] / row["summary"]["median_ns"],
                )


def _markdown(report):
    lines = [
        "# Local benchmark results",
        "",
        "Times cover the full workload command. P95 uses nearest rank. RAM and footprints are "
        "maxima across measured rounds. Disk write MB is the median total per round.",
        "",
        "| Workload | Language | Rounds | Median (ms) | P95 (ms) | Speedup vs baseline | "
        "Peak RAM (MB) | Peak disk (MB) | Final disk (MB) | Peak cache (MB) | Binary (MB) | Disk write (MB) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["results"]:
        summary = row.get("summary")
        if summary is None:
            continue
        speedup = f'{summary["speedup"]:.2f}x ({summary["baseline"]})' if "speedup" in summary else "-"
        workload_name = row["workload"].replace("|", r"\|")
        lines.append(
            f'| {workload_name} | {row["language"]} | {len(row["samples"])} | '
            f'{summary["median_ns"] / 1e6:.3f} | {summary["p95_ns"] / 1e6:.3f} | {speedup} | '
            f'{summary["max_rss_kib"] * 1024 / 1e6:.2f} | {summary["disk_peak_bytes"] / 1e6:.2f} | '
            f'{summary["disk_final_bytes"] / 1e6:.2f} | {summary["cache_peak_bytes"] / 1e6:.2f} | '
            f'{summary["binary_bytes"] / 1e6:.2f} | {summary["disk_write_bytes"] / 1e6:.2f} |'
        )
    failures = [
        f'- {row["workload"]} / {row["language"]} - {row["error"]}'
        for row in report["results"] if "error" in row
    ]
    if failures:
        lines.extend(["", "## Failed", "", *failures])
    if report["skipped"]:
        lines.extend(["", "## Skipped", ""])
        lines.extend(f'- {row["workload"]} / {row["language"]} - {row["reason"]}' for row in report["skipped"])
    return "\n".join(lines) + "\n"


def _write_report(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


def _count(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return value


def _parse_languages(text):
    languages = tuple(dict.fromkeys(lang.strip() for lang in text.split(",")))
    unknown = set(languages) - set(_LANGUAGES)
    if unknown:
        raise argparse.ArgumentTypeError(f"expected a comma-separated selection of {','.join(_LANGUAGES)}")
    return languages


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Python workload scripts are preferred. Unix also accepts Bash scripts. "
               "Windows includes native drivers for t0-compiler-build and t1a-modal-alloc.",
    )
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("workload", nargs="?", help="Workload name or directory")
    selection.add_argument("--all", action="store_true", help="Run all workload directories in this checkout")
    parser.add_argument("--kova", metavar="PATH", help="Path to the Kova compiler")
    parser.add_argument("--langs", type=_parse_languages, default=_LANGUAGES)
    parser.add_argument("--rounds", type=_count, default=3)
    parser.add_argument("--warmup", type=_count, default=1)
    parser.add_argument("--baseline", choices=_LANGUAGES, help="Default is Kova or the first measured language")
    parser.add_argument("--perf", action="store_true", help="Collect Linux perf hardware events when available")
    parser.add_argument("--out-json", type=Path, help="Write raw samples and summaries as JSON")
    parser.add_argument("--out-md", type=Path, help="Write a Markdown report instead of printing it")
    args = parser.parse_args(argv)
    if not args.rounds:
        parser.error("--rounds must be at least 1")

    root = _REPO / "workloads"
    if args.all:
        workloads = sorted(
            path for path in root.iterdir() if path.is_dir() and not path.name.startswith("_")
            and any(script.suffix in {".py", ".sh"} for script in path.glob("run_*"))
        )
    else:
        workload = Path(args.workload)
        if not workload.is_dir() and workload.name == args.workload:
            workload = root / workload
        if not workload.is_dir():
            parser.error(f"workload directory not found: {args.workload}")
        workloads = [workload.resolve()]

    kova = _resolve_kova(args.kova)
    if args.kova and not kova:
        parser.error("--kova must point to an executable compiler")
    if kova:
        kova = os.path.abspath(kova)
    report = {"rounds": args.rounds, "warmup": args.warmup, "results": [], "skipped": []}
    for workload in workloads:
        for lang in args.langs:
            command = _runner_command(workload, lang, windows=os.name == "nt")
            tools = _resolve_tools(workload, lang, kova)
            if command and tools:
                report["results"].append(_run_pair(workload, lang, command, tools, args))
                continue
            report["skipped"].append({
                "workload": workload.name,
                "language": lang,
                "reason": "no runner for this platform" if not command else "toolchain unavailable",
            })
    _summarize(report["results"], [path.name for path in workloads], args.baseline)
    if args.out_json:
        _write_report(args.out_json, json.dumps(report, indent=2) + "\n")
    markdown = _markdown(report)
    if args.out_md:
        _write_report(args.out_md, markdown)
    else:
        print(markdown, end="")
    return int(not report["results"] or any("error" in row for row in report["results"]))


def _native_artifact(work, cache, name, lang):
    suffix = ".exe" if os.name == "nt" else ""
    if name == "t0-compiler-build" and lang == "rust":
        return cache / "target" / "release" / f"app{suffix}"
    return work / f"app{suffix}"


def _native_tools(workload, lang):
    tools = _resolve_tools(workload, lang, _resolve_kova(None))
    if not tools:
        raise FileNotFoundError(f"{lang} toolchain unavailable")
    if lang == "go":
        os.environ.update(CGO_ENABLED="0", GOPROXY="off", GOSUMDB="off", GOTOOLCHAIN="local")
    return tools


def _checked_output(cmd, expected):
    start = time.perf_counter_ns()
    output = subprocess.check_output(cmd, text=True).splitlines()
    elapsed = time.perf_counter_ns() - start
    if not output or output[-1].strip() != str(expected):
        raise ValueError(f"checksum mismatch: expected {expected}, got {output[-1:]}")
    return output, elapsed


def _stage_zig_stdout(path):
    # The workload sources use a POSIX stdout descriptor. Use Zig's
    # platform-aware file API in the staged source used by the native driver.
    text = path.read_text(encoding="utf-8")
    text = text.replace(
        "_ = try std.posix.write(std.posix.STDOUT_FILENO, out);",
        "const stdout = if (@hasDecl(std.fs.File, \"stdout\")) std.fs.File.stdout() else std.io.getStdOut();\n"
        "    try stdout.writeAll(out);",
    )
    path.write_text(text, encoding="utf-8")


def _native_t0(workload, work, lang, tools, artifact, tuned):
    generator = runpy.run_path(str(workload / "gen_workspace.py"))
    packages = int(os.getenv("BENCH_T0_PACKAGES", "50"))
    workspace = work / "ws"
    generator_lang = lang
    if lang == "kova" and Path(tools["kova"]).stem.lower() == "keelc":
        generator_lang = "kova-legacy"
    generator["main"]([
        "--mode", "generate", "--lang", generator_lang, "--dir", str(workspace),
        "--packages", str(packages), "--track", "safe-tuned" if tuned else "idiomatic",
    ])
    if lang == "zig":
        _stage_zig_stdout(workspace / "src/main.zig")
    builds = {
        "go": [tools.get("go"), "build", "-trimpath", *(["-ldflags=-s -w"] if tuned else []),
               "-o", str(artifact), "./cmd/app"],
        "kova": [tools.get("kova"), "build", str(workspace), "-O3", "-o", str(artifact)],
        "rust": [tools.get("cargo"), "build", "--release", "--offline", "--quiet", "-p", "app"],
        "zig": [tools.get("zig"), "build-exe", "src/main.zig",
                "-OReleaseSmall" if tuned else "-OReleaseFast", "-fstrip", f"-femit-bin={artifact}"],
    }
    target = [tools["node"], str(workspace / "src/main.mjs")] if lang == "node" else [str(artifact)]
    times = []
    for edited in (False, True):
        if edited:
            generator["edit_leaf_body"](workspace, generator_lang, packages)
        if lang != "node":
            start = time.perf_counter_ns()
            subprocess.run(builds[lang], cwd=workspace, check=True)
            times.append(time.perf_counter_ns() - start)
        checksum = generator["expected_checksum"](packages, edited)
        _, elapsed = _checked_output(target, checksum)
        if lang == "node":
            times.append(elapsed)
    return checksum, {"wall_ns": sum(times), "cold_build_ns": times[0], "incr_leaf_ns": times[1]}


def _stage_native_t1a(workload, work, lang, tool, sizes, tuned):
    safe = str(tuned).lower()
    source = work / "src"
    source.mkdir(exist_ok=True)
    if lang == "zig":
        main = source / "main.zig"
        shutil.copyfile(workload / "zig/main.zig", main)
        _stage_zig_stdout(main)
        (source / "bench_cfg.zig").write_text(
            "".join(f"pub const {name}: usize = {value};\n" for name, value in sizes.items())
            + f"pub const safe_tuned: bool = {safe};\n", encoding="utf-8",
        )
        return main

    legacy = Path(tool).stem.lower() == "keelc"
    if legacy:
        shutil.copyfile(workload / "kova-legacy/keel.mod", work / "keel.mod")
        text = (workload / "kova-legacy/src/main.keel").read_text(encoding="utf-8")
        for (name, value), default in zip(sizes.items(), (65536, 4096, 20000)):
            text = text.replace(f"CFG_{name.upper()}: i64 = {default}", f"CFG_{name.upper()}: i64 = {value}")
        (source / "main.keel").write_text(
            text.replace("CFG_SAFE_TUNED: bool = false", f"CFG_SAFE_TUNED: bool = {safe}"),
            encoding="utf-8",
        )
    else:
        shutil.copyfile(workload / "kova/mod.kova", work / "mod.kova")
        shutil.copyfile(workload / "kova/src/main.kova", source / "main.kova")
        (source / "bench_cfg.kova").write_text(
            "package main\n\n"
            + "".join(f"pub const CFG_{name.upper()}: i64 = {value}\n" for name, value in sizes.items())
            + f"pub const CFG_SAFE_TUNED: bool = {safe}\n", encoding="utf-8",
        )
    return work


def _native_t1a(workload, work, lang, tools, artifact, tuned):
    sizes = {
        name: int(os.getenv(f"BENCH_T1A_{name.upper()}", str(default)))
        for name, default in (("nodes", 65536), ("slots", 4096), ("requests", 20000))
    }
    track = "safe-tuned" if tuned else "idiomatic"
    args = [*map(str, sizes.values()), track]
    target = [str(artifact)]
    if lang == "node":
        target = [tools["node"], str(workload / "node/main.mjs")]
    elif not artifact.is_file():
        if lang == "go":
            build = [tools["go"], "build", "-trimpath", *(["-ldflags=-s -w"] if tuned else []),
                     "-o", str(artifact), str(workload / "go/main.go")]
        elif lang == "rust":
            extras = ["-C", "codegen-units=1", "-C", "lto=thin"] if tuned else []
            build = [tools["rustc"], "--edition=2021", "-C", "opt-level=3", *extras,
                     str(workload / "rust/main.rs"), "-o", str(artifact)]
        else:
            source = _stage_native_t1a(workload, work, lang, tools[lang], sizes, tuned)
            if lang == "kova":
                build = [tools["kova"], "build", str(source), "-O3", "-o", str(artifact)]
            else:
                build = [tools["zig"], "build-exe", str(source), "-OReleaseFast", f"-femit-bin={artifact}"]
        subprocess.run(build, cwd=work, check=True)

    oracle = runpy.run_path(str(workload / "oracle.py"))
    checksum = oracle["compute_checksum"](*sizes.values())
    output, elapsed = _checked_output(target if lang in {"kova", "zig"} else [*target, *args], checksum)
    metrics = json.loads(output[0][8:]) if output[0].startswith("METRICS ") else {}
    metrics.setdefault("wall_ns", elapsed)
    metrics["proc_wall_ns"] = elapsed
    return checksum, metrics


def _native_workload(workload, lang):
    workload = Path(workload)
    work = Path(os.environ["BENCH_WORK_ROOT"])
    tools = _native_tools(workload, lang)
    artifact = Path(os.environ["BENCH_BINARY_PATH"])
    tuned = os.getenv("BENCH_TRACK") == "safe-tuned"
    run = _native_t0 if workload.name == "t0-compiler-build" else _native_t1a
    checksum, metrics = run(workload, work, lang, tools, artifact, tuned)
    _write_report(Path(os.environ["KOVA_BENCH_METRICS_JSON"]), json.dumps(metrics) + "\n")
    print(checksum)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["_workload"]:
        try:
            raise SystemExit(_native_workload(*sys.argv[2:]))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(error, file=sys.stderr)
            raise SystemExit(1) from error
    raise SystemExit(main())
