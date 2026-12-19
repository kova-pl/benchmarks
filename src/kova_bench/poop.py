"""Run local commands in round-robin order and compare them with command 1."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import resource
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from . import benchstat


EVENTS = {"instructions:u": "instructions", "cycles:u": "cycles",
          "cache-misses": "cache_misses", "branch-misses": "branch_misses"}


def perf_command(output):
    return ["perf", "stat", "-x,", "-e", ",".join(EVENTS), "-o", output, "--"]


def perf_counts(output):
    counts = {}
    for line in Path(output).read_text().splitlines():
        fields = line.split(",")
        if len(fields) >= 3 and fields[2] in EVENTS and fields[0].strip().isdigit():
            counts[EVENTS[fields[2]]] = int(fields[0])
    return counts


def perf_available():
    if sys.platform.startswith("linux") and shutil.which("perf"):
        try:
            with tempfile.NamedTemporaryFile() as out:
                probe = subprocess.run(perf_command(out.name) + ["true"], capture_output=True)
                return probe.returncode == 0 and bool(perf_counts(out.name))
        except OSError:
            pass
    return False


def command_argv(command):
    # Avoid an extra shell for simple executables, preserve shell syntax otherwise.
    args = shlex.split(command)
    if not args:
        raise ValueError("empty command")
    if shutil.which(args[0]) and not re.search(r'[|;&<>$*?~`(){}\[\]#\n]', command):
        return args
    return ["/bin/sh", "-c", command]


def measure(command, verify, perf):
    """Run in a fresh interpreter so RUSAGE_CHILDREN has exactly one child."""
    argv = command_argv(command)
    with tempfile.TemporaryDirectory() as tmp:
        counters = os.path.join(tmp, "stat")
        if perf:
            argv = perf_command(counters) + argv
        start = time.perf_counter_ns()
        result = subprocess.run(argv, stdout=subprocess.PIPE if verify else subprocess.DEVNULL)
        elapsed = time.perf_counter_ns() - start
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        if result.returncode:
            raise ValueError(f"command exited with status {result.returncode}: {command}")
        sample = dict(wall_ns=elapsed,
                      max_rss_kib=usage.ru_maxrss / 1024 if sys.platform == "darwin" else usage.ru_maxrss,
                      minor_page_faults=usage.ru_minflt, major_page_faults=usage.ru_majflt,
                      user_ns=round(usage.ru_utime * 1e9), sys_ns=round(usage.ru_stime * 1e9))
        if perf:
            sample.update(perf_counts(counters))
        checksum = None
        if verify:
            lines = result.stdout.splitlines()
            if not lines or not lines[-1].strip():
                raise ValueError(f"missing checksum: {command}")
            checksum = lines[-1].hex()
        return sample, checksum


def run_once(command, verify, perf):
    src = Path(__file__).resolve().parents[1]
    entry = "import sys; sys.path.insert(0, sys.argv[1]); from kova_bench.poop import worker; worker()"
    wrapper = subprocess.run([sys.executable, "-c", entry, str(src)], text=True,
                             stdout=subprocess.PIPE, input=json.dumps([command, verify, perf]))
    if wrapper.returncode:
        raise ValueError(f"measurement failed for {command}")
    return json.loads(wrapper.stdout)


def binary_sections(command):
    binary = shutil.which(shlex.split(command)[0])
    if not binary:
        return {}
    helper = Path(__file__).resolve().parents[2] / "workloads/_common/elf_sections.py"
    try:
        spec = importlib.util.spec_from_file_location("elf_sections", helper)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (ImportError, OSError):
        return {}
    parsers = ([module.parse_macho_size] if sys.platform == "darwin"
               else [module.parse_elf_readelf])
    for parse in [*parsers, module.parse_sysv_size]:
        try:
            text, bss = parse(Path(binary))
            if text or bss:
                return dict(text_bytes=text, bss_bytes=bss)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return {}


def worker():
    try:
        print(json.dumps(measure(*json.load(sys.stdin))))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))


def summarize(samples):
    times = [s["wall_ns"] for s in samples]
    summary = dict(min=min(times), p50=statistics.median(times),
                   p95=benchstat.percentile(times, .95), p99=benchstat.percentile(times, .99),
                   max=max(times), mean=statistics.mean(times),
                   stddev=statistics.stdev(times) if len(times) > 1 else 0)
    return summary


def benchmark(commands, args):
    perf = perf_available()
    sizes = [binary_sections(cmd) for _, cmd in commands]
    groups = [[] for _ in commands]
    samples = []
    expected = None
    for r in range(-args.warmup, args.rounds):
        for i, (name, cmd) in enumerate(commands):
            sample, checksum = run_once(cmd, args.verify_checksum, perf)
            if args.verify_checksum:
                if expected is None:
                    expected = checksum
                elif checksum != expected:
                    raise ValueError(f"checksum mismatch for {name} relative to command 1")
            if r >= 0:
                sample.update(sizes[i])
                groups[i].append(sample)
                samples.append(dict(name=name, round=r + 1, **sample))
    results = []
    for (name, cmd), group in zip(commands, groups):
        comparisons = {}
        for metric in group[0]:
            if all(metric in s for s in groups[0] + group):
                comparisons[metric] = benchstat.compare_samples(
                    [s[metric] for s in groups[0]], [s[metric] for s in group])
        results.append(dict(name=name, command=cmd, wall_ns=summarize(group),
                            metrics=comparisons))
    return dict(suite="kova-poop", target=sys.platform, samples=samples, commands=results)


def render(report, markdown=False):
    commands = report["commands"]
    headers = ["Metric", *(c["name"] for c in commands)]
    rows = []
    for stat in commands[0]["wall_ns"]:
        rows.append([f"wall_ns {stat}", *(f"{c['wall_ns'][stat]:.7g}" for c in commands)])
    for metric in commands[0]["metrics"]:
        row = [metric + " vs #1" if metric == "wall_ns" else metric + " P50"]
        for i, command in enumerate(commands):
            result = command["metrics"].get(metric)
            if result is None:
                row.append("-")
                continue
            value = f"{result['new']:.7g}"
            if i:
                value += f" ({result['change']}, p={result['p']:.3g})"
            row.append(value)
        rows.append(row)
    legend = [f"{c['name']} = {c['command']}" for c in commands]
    return "\n".join(legend) + "\n\n" + benchstat.table(headers, rows, markdown)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--interleave", action="store_true", default=True,
                        help="run one sample per command per round (default)")
    parser.add_argument("--verify-checksum", action="store_true")
    parser.add_argument("--label", action="append", default=[], metavar="NAME=CMD")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--md", type=Path)
    parser.add_argument("--benchstat-out", type=Path)
    parser.add_argument("commands", nargs="*")
    args = parser.parse_args(argv)
    commands = []
    for label in args.label:
        name, _, cmd = label.partition("=")
        if not name or any(ch.isspace() for ch in name) or not cmd:
            parser.error("expected --label NAME=CMD with a single-word name")
        commands.append((name, cmd))
    for cmd in args.commands:
        commands.append((f"Cmd{len(commands) + 1}", cmd))
    if not commands or len(set(name for name, _ in commands)) != len(commands):
        parser.error("provide commands with distinct names")
    if args.rounds < 1 or args.warmup < 0:
        parser.error("rounds must be positive and warmup nonnegative")
    try:
        report = benchmark(commands, args)
        if args.json:
            args.json.write_text(json.dumps(report, indent=2) + "\n")
        if args.md:
            args.md.write_text(render(report, True) + "\n")
        if args.benchstat_out:
            args.benchstat_out.write_text("".join(
                benchstat.format_line(s) + "\n" for s in benchstat.json_samples(report)))
        print(render(report))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
