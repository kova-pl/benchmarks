"""Compile offline, run isolated rounds and verify every result before reporting."""
import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile

from gen_corpora import FILES, generate
from oracle import expected

ROOT = Path(__file__).resolve().parent
COMPILERS = {"kova": "kova", "c": "clang", "rust": "rustc", "go": "go", "zig": "zig"}


def compiler(lang):
    return os.environ.get(lang.upper() + "_BIN") or COMPILERS[lang]


def execute(cmd, cwd):
    with tempfile.TemporaryFile() as log:
        proc = subprocess.run(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, timeout=270)
        log.seek(0)
        output = log.read().decode(errors="replace")
    if proc.returncode:
        tail = "\n".join(output.splitlines()[-80:])
        raise RuntimeError(f"{cmd[0]} exited {proc.returncode}\n{tail}")
    return output


def build(lang, tmp):
    binary = tmp / ("bench-" + lang)
    tool = compiler(lang)
    flags = {
        "kova": ["build", "kova/main.kova", "--release", "-o", binary],
        "c": ["-O3", "c/main.c", "-lm", "-o", binary],
        "rust": ["-O", "rust/main.rs", "-o", binary],
        "go": ["build", "-o", binary, "go/main.go"],
        "zig": ["build-exe", "zig/main.zig", "-OReleaseFast", f"-femit-bin={binary}"],
    }[lang]
    if lang == "zig" and platform.system() == "Darwin":
        version = execute([tool, "version"], ROOT)
        if version.startswith("0.15.") and int(platform.mac_ver()[0].split(".")[0]) >= 14:
            arch = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())
            flags.extend(["-target", f"{arch}-macos.14.0", "-lc"])
    execute([tool, *flags], ROOT)
    return binary


def measure(binary, tmp, reference, rounds):
    samples = {key: [] for key in reference}
    for i in range(rounds):
        observed = {}
        for line in execute([binary], tmp).splitlines():
            key, digest, elapsed = line.split()
            if key not in samples or key in observed or int(elapsed) <= 0:
                raise ValueError(f"invalid result from {binary.name}: {line}")
            observed[key] = int(digest)
            samples[key].append(int(elapsed))
        if observed != reference:
            raise ValueError(f"{binary.name} round {i+1}: got {observed}, expected {reference}")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langs", default=",".join(COMPILERS))
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--scale", choices=["small", "default"], default="default")
    parser.add_argument("--corpus-dir", type=Path)
    args = parser.parse_args()
    languages = args.langs.split(",")
    if args.rounds < 1 or not set(languages) <= COMPILERS.keys():
        parser.error("provide positive rounds and comma-separated languages from " +
                     ",".join(COMPILERS))
    with tempfile.TemporaryDirectory(prefix="t1g-") as temp:
        tmp = Path(temp)
        generate(tmp, args.scale, args.corpus_dir)
        reference = expected(tmp)
        for lang in languages:
            binary = build(lang, tmp)
            timings = measure(binary, tmp, reference, args.rounds)
            for key, values in timings.items():
                ns = statistics.median(values)
                path = tmp / FILES[key]
                row = dict(lang=lang, phase=key, scale=args.scale, rounds=args.rounds,
                           checksum=reference[key], median_ns=ns, bytes=path.stat().st_size)
                if key == "ast-eval":
                    row["expressions"] = path.read_bytes().count(b"\n")
                    row["expr/s"] = row["expressions"] * 1e9 / ns
                else:
                    row["MiB/s"] = row["bytes"] * 1e9 / (2**20 * ns)
                print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
