"""Build standalone programs and compare isolated, interleaved samples."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile

import oracle

HERE = Path(__file__).resolve().parent
LIB = HERE.parent / "_common" / "bench_lib.sh"
TOOLS = {"kova": "kova", "c": "clang", "rust": "rustc", "go": "go", "zig": "zig"}
PHASES = ("binary_trees", "fannkuch", "nbody", "spectral", "lz4")


def command(*args, env=None):
    result = subprocess.run(args, capture_output=True, text=True, timeout=300, env=env)
    if result.returncode:
        detail = (result.stdout + result.stderr).splitlines()[-80:]
        raise RuntimeError(f"{args[0]} exited {result.returncode}\n" + "\n".join(detail))
    return result.stdout.strip()


def shell(script, *args):
    return command("bash", "-c", 'source "$0"\n' + script, LIB, *args)


def discover(lang):
    if lang == "zig" and os.getenv("KOVA_BENCH_ZIG"):
        tool = os.environ["KOVA_BENCH_ZIG"]
    elif lang == "zig":
        try:
            tool = shell('resolve_tool_bin zig zig')
            return tool, command(tool, "version")
        except RuntimeError:
            # An inactive mise shim can hide an installed compiler.
            installs = Path.home() / ".local/share/mise/installs/zig"
            candidates = sorted(installs.glob("0.1[56].*/zig"))
            if not candidates:
                raise
            tool = str(candidates[-1])
    elif lang == "kova":
        tool = os.getenv("KOVA_BIN") or shell("resolve_kova_bin")
    else:
        tool = shell('resolve_tool_bin "$1" "$2"', lang, TOOLS[lang])
    # PATH can contain inactive toolchain shims.
    flag = {"go": "version", "zig": "version", "rust": "-V"}.get(lang, "--version")
    return tool, command(tool, flag).splitlines()[0]


def build(lang, tool, directory):
    out = directory / lang
    source = HERE / lang
    env = os.environ.copy()
    if lang == "kova":
        env["KOVA_CACHE_DIR"] = str(directory.parent / "compiler-cache")
        args = ["build", source / "main.kova", "-O3", "-o", out]
    elif lang == "rust":
        args = ["--edition=2021", "-O", source / "main.rs", "-o", out]
    elif lang == "c":
        args = ["-O3", "-Wall", "-Wextra", "-ffp-contract=off", source / "main.c",
                "-lm", "-o", out]
    elif lang == "go":
        args = ["build", "-trimpath", "-o", out, source / "main.go"]
    else:
        args = ["build-exe", "-O", "ReleaseFast", "-lc", source / "main.zig",
                f"-femit-bin={out}"]
        if sys.platform == "darwin":
            arch = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())
            args.extend(["-target", arch + "-macos"])
    command(tool, *args, env=env)
    sections = json.loads(shell('strip_copy_and_measure_sections "$1"', out))
    return out, sections


def measure(binary, scale, expected):
    output = shell("""
run_measured_target "$1" --scale "$2"
echo "$MEASURED_WALL_NS $MEASURED_RSS_KIB"
echo "$MEASURED_METRICS_LINE"
echo "$MEASURED_CHECKSUM"
""", binary, scale)
    resources, metrics, checksum = output.splitlines()
    wall, rss = map(int, resources.split())
    row = json.loads(metrics)
    row["checksum"] = int(checksum)
    for name, value in expected.items():
        if type(row.get(name)) is not int or row[name] != value:
            raise ValueError(f"{binary.name} {name} got {row.get(name)}, expected {value}")
    for key in ["wall_ns", "lz4_mib_s"] + [p + "_ns" for p in PHASES]:
        if not math.isfinite(row[key]) or row[key] <= 0:
            raise ValueError(f"{binary.name} invalid {key}")
    return dict(row, proc_wall_ns=wall, max_rss_kib=rss)


def reports(directory, report):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    scale = report["scale"]
    markdown = [
        f"# T1E · {scale}", "",
        f'Checksum `{report["expected"]["checksum"]}` · {report["rounds"]} rounds', "",
        "| Language | Median ms | Peak KiB | .text B | .bss B | LZ4 MiB/s |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    bench = []
    for lang in report["compilers"]:
        rows = [r for r in report["results"] if r["language"] == lang]
        ms = median(r["wall_ns"] for r in rows) / 1e6
        rss = max(r["max_rss_kib"] for r in rows)
        rate = median(r["lz4_mib_s"] for r in rows)
        markdown.append(f'| {lang} | {ms:.3f} | {rss} | {rows[0]["text_bytes"]} | '
                        f'{rows[0]["bss_bytes"]} | {rate:.2f} |')
        for r in rows:
            for phase in ("wall", *PHASES):
                bench.append(f'BenchmarkT1E/{scale}/{lang}/{phase} 1 {r[phase+"_ns"]} ns/op')
    (directory / "results.md").write_text("\n".join(markdown) + "\n")
    (directory / "benchstat.txt").write_text("\n".join(bench) + "\n")
    print("\n".join(markdown))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", choices=oracle.REFERENCE, default="default")
    parser.add_argument("--langs", help="comma-separated required languages (default: available)")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args()
    langs = [s.strip() for s in args.langs.split(",")] if args.langs is not None else list(TOOLS)
    if args.rounds < 1 or len(set(langs)) != len(langs) or set(langs) - TOOLS.keys():
        parser.error("choose positive rounds and unique languages from " + ",".join(TOOLS))
    expected = oracle.expected(args.scale)
    cache = Path(shell("resolve_exec_cache_dir")) / "t1e-clbg-codegen"
    cache.mkdir(exist_ok=True)
    report = dict(scale=args.scale, rounds=args.rounds, expected=expected,
                  platform=platform.platform(), compilers={}, results=[])
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        builds = {}
        for lang in langs:
            try:
                tool, version = discover(lang)
            except (OSError, RuntimeError) as error:
                if args.langs is not None:
                    raise
                print(f"Skipping {lang} ({error})", file=sys.stderr)
                continue
            builds[lang] = build(lang, tool, Path(tmp))
            report["compilers"][lang] = version
        if not builds:
            parser.error("no available compilers")
        for i in range(args.rounds):
            for lang in (reversed(builds) if i % 2 else builds):
                binary, sections = builds[lang]
                sample = measure(binary, args.scale, expected)
                report["results"].append(dict(sample, **sections, language=lang, round=i+1))
    directory = args.out_dir or cache / args.scale
    reports(directory, report)
    print(f"Reports in {directory}")
    if len(builds) == 1:
        row = report["results"][0]
        if path := os.getenv("KOVA_BENCH_METRICS_JSON"):
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(row) + "\n")
        print("METRICS", json.dumps(row))
    print(expected["checksum"])


if __name__ == "__main__":
    main()
