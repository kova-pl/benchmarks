#!/usr/bin/env python3
"""Build isolated compiler specimens and verify every executable."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from gen_specimens import EXT, generate
from oracle import SCALES, SIZES, checksum

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_common"))
from elf_sections import measure_binary

SCENARIOS = {"cold-release": "none", "cold-check": "none",
             "incr-body": "body", "incr-sig": "sig"}


def discover(langs):
    available = {}
    for lang in langs:
        name = {"kova": os.environ.get("KOVA_BIN") or "kova", "c": "clang",
                "rust": "rustc"}.get(lang, lang)
        path = shutil.which(name)
        if not path:
            continue
        flag = "version" if lang in ("go", "zig") else "--version"
        probe = subprocess.run([path, flag], capture_output=True, timeout=30)
        if probe.returncode == 0:
            available[lang] = os.path.abspath(path)
    return available


def commands(lang, compiler, root, check):
    env = os.environ.copy()
    if lang == "kova":
        args = ["check", "."] if check else ["build", ".", "--release", "-o", "app"]
        args += ["--global-cache-dir", str(root / "cache")]
    elif lang == "rust":
        args = ["main.rs", "-C", "incremental=cache"]
        args += ["--emit=metadata"] if check else ["-O", "-o", "app"]
    elif lang == "go":
        env["GOCACHE"] = str(root / "cache")
        args = ["build", "-o", os.devnull if check else "app"]
        env["GOWORK"] = "off"
        args += ["."] if (root / "go.mod").exists() else ["main.go"]
    elif lang == "zig":
        env["ZIG_GLOBAL_CACHE_DIR"] = str(root / "cache")
        if check:
            return [[compiler, "ast-check", p.name] for p in sorted(root.glob("*.zig"))], env
        flags = ["main.zig", "-lc", "-OReleaseFast"]
        if sys.platform == "darwin":
            # Some Zig linkers cannot resolve libSystem from newer SDK stubs.
            return [[compiler, "build-obj", *flags, "-femit-bin=main.o"],
                    ["clang", "main.o", "-o", "app"]], env
        args = ["build-exe", *flags, "-femit-bin=app"]
    else:
        args = ["-fsyntax-only"] if check else ["-O3", "-o", "app"]
        args += sorted(p.name for p in root.glob("*.c"))
    return [[compiler, *args]], env


def timed(command, root, env):
    # wait4 reports this child only. RUSAGE_CHILDREN would retain earlier peaks.
    def expired(*_):
        raise TimeoutError(command)

    with tempfile.TemporaryFile() as log:
        start = time.perf_counter_ns()
        with subprocess.Popen(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                              start_new_session=True) as proc:
            old = signal.signal(signal.SIGALRM, expired)
            signal.alarm(300)
            try:
                _, status, usage = os.wait4(proc.pid, 0)
                proc.returncode = os.waitstatus_to_exitcode(status)
            except TimeoutError:
                os.killpg(proc.pid, signal.SIGKILL)
                raise
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, old)
        elapsed = time.perf_counter_ns() - start
        if proc.returncode:
            log.seek(max(0, log.tell() - 16000))
            tail = log.read().decode(errors="replace").splitlines()[-80:]
            raise RuntimeError(f"{command} exited {proc.returncode}\n" + "\n".join(tail))
    return elapsed, usage.ru_maxrss // (1024 if sys.platform == "darwin" else 1)


def build(root, lang, compiler, specimen, scale, mutation, check=False):
    loc = generate(root, lang, specimen, scale, mutation)
    steps, env = commands(lang, compiler, root, check)
    samples = [timed(step, root, env) for step in steps]
    ns = sum(t for t, _ in samples)
    peak = max(r for _, r in samples)
    row = dict(loc=loc, wall_ns=ns, wall_ms=ns / 1e6, loc_per_sec=loc * 1e9 / ns,
               max_rss_kib=peak, rss_mib=peak / 1024, rss_mib_per_100k_loc=peak / 1024 * 100000 / loc,
               checksum=None, text_bytes=None, bss_bytes=None, stripped_bytes=None)
    if not check:
        binary = root / "app"
        actual = subprocess.check_output([binary], cwd=root, timeout=300, text=True).strip()
        expected = str(checksum(specimen, scale, mutation))
        if actual != expected:
            raise ValueError(f"{lang}/{specimen}/{mutation}: got {actual!r}, expected {expected}")
        row.update(measure_binary(binary), checksum=actual)
    return row


def sample(lang, compiler, specimen, scale, scenario):
    with tempfile.TemporaryDirectory(prefix="t0d-") as directory:
        root = Path(directory).resolve()
        mutation = SCENARIOS[scenario]
        if mutation != "none":
            build(root, lang, compiler, specimen, scale, "none")
        row = build(root, lang, compiler, specimen, scale, mutation, scenario == "cold-check")
        return dict(lang=lang, specimen=specimen, scale=scale, scenario=scenario, **row)


def selection(values, allowed):
    items = values.split(",")
    if set(items) - set(allowed):
        raise argparse.ArgumentTypeError(f"choose from {', '.join(allowed)}")
    return list(dict.fromkeys(items))


def write(path, content):
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n")


def markdown(rows):
    lines = ["| round | scale | specimen | scenario | lang | LOC | ms | LOC/s | MiB | MiB/100k LOC | text B | bss B | checksum |",
             "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        fields = [r[k] for k in ("round", "scale", "specimen", "scenario", "lang", "loc")]
        fields += [f"{r[k]:.2f}" for k in ("wall_ms", "loc_per_sec", "rss_mib", "rss_mib_per_100k_loc")]
        fields += [r[k] for k in ("text_bytes", "bss_bytes", "checksum")]
        lines.append("| " + " | ".join("-" if v is None else str(v) for v in fields) + " |")
    return "\n".join(lines)


def benchstat(rows):
    lines = []
    for r in rows:
        name = "BenchmarkCompiler/{scale}/{specimen}/{scenario}/{lang}".format(**r)
        stats = "{wall_ns} ns/op {loc_per_sec:.3f} LOC/s {max_rss_kib} KiB".format(**r)
        if r["checksum"] is not None:
            stats += " {text_bytes} text-B {bss_bytes} bss-B".format(**r)
        lines.append(f"{name} 1 {stats}")
    return "\n".join(lines)


def aggregate(rows):
    combined = 0
    for r in rows:
        if r["checksum"] is not None:
            combined = (combined * 131 + int(r["checksum"])) % (1 << 64)
    ns = sum(r["wall_ns"] for r in rows)
    return dict(wall_ns=ns, proc_wall_ns=ns, max_rss_kib=max(r["max_rss_kib"] for r in rows),
                text_bytes=sum(r["text_bytes"] or 0 for r in rows),
                bss_bytes=sum(r["bss_bytes"] or 0 for r in rows),
                checksum=str(combined))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langs", type=lambda s: selection(s, EXT))
    parser.add_argument("--specimens", type=lambda s: selection(s, SIZES), default=list(SIZES))
    parser.add_argument("--scenarios", type=lambda s: selection(s, SCENARIOS), default=list(SCENARIOS))
    parser.add_argument("--scale", choices=SCALES, default="default")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--out-json", type=Path)
    parser.add_argument("--out-md", type=Path)
    parser.add_argument("--benchstat-out", type=Path)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    compilers = discover(args.langs or EXT)
    missing = set(args.langs or EXT) - compilers.keys()
    if not compilers or (args.langs and missing):
        parser.error(f"unavailable compilers: {sorted(missing)}")
    if missing:
        print(f"skipping unavailable compilers: {sorted(missing)}", file=sys.stderr)
    rows = []
    for number in range(1, args.rounds + 1):
        for specimen in args.specimens:
            for scenario in args.scenarios:
                for lang, compiler in compilers.items():
                    row = sample(lang, compiler, specimen, args.scale, scenario)
                    rows.append(dict(round=number, **row))
    report = markdown(rows)
    metrics = aggregate(rows)
    write(args.out_json, json.dumps(dict(rows=rows, **metrics), indent=2))
    write(args.out_md, report)
    write(args.benchstat_out, benchstat(rows))
    standard = os.environ.get("KOVA_BENCH_METRICS_JSON")
    if standard:
        write(Path(standard), json.dumps(metrics))
    print(report)
    print(metrics["checksum"])


if __name__ == "__main__":
    main()
