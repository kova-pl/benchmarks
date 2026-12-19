#!/usr/bin/env python3
"""Build once per language, sample each child, and validate before reporting."""
import argparse
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

from oracle import KERNELS, checksum

ROOT = Path(__file__).resolve().parent
LANGS = ("kova", "c", "rust", "go", "zig")
PHASES = ("warm", "spike", "post", "ring", "retained", "handoff")
TIMEOUT = 270


def compile_command(command, env=None):
    with tempfile.TemporaryFile() as log:
        result = subprocess.run(command, cwd=ROOT, stdout=log, stderr=log,
                                timeout=TIMEOUT, env=env)
        if result.returncode:
            log.seek(0)
            raise RuntimeError(b"".join(log.readlines()[-80:]).decode(errors="replace"))


def build(lang, directory):
    binary = directory / lang
    meter = directory / "libb4meter.a"
    if not meter.exists():
        obj = directory / "meter.o"
        compile_command(["clang", "-O3", "-c", "meter.c", "-o", obj])
        compile_command(["ar", "rcs", meter, obj])
    if lang == "kova":
        compiler = os.environ.get("KOVA_BIN", "kova")
        if "/" in compiler:
            compiler = Path(compiler).resolve()
        compile_command([compiler, "build", "kova/main.kova", "-O3",
                         f"--link-lib={meter}", "-o", binary])
    elif lang == "c":
        compile_command(["clang", "-O3", "c/main.c", meter, "-o", binary])
    elif lang == "rust":
        compile_command(["rustc", "-O", "rust/main.rs", "-L", directory,
                         "-l", "static=b4meter", "-o", binary])
    elif lang == "go":
        compile_command(["go", "build", "-o", binary, "go/main.go"],
                        dict(os.environ, CGO_ENABLED="1", CGO_LDFLAGS=f'"{meter}"'))
    elif lang == "zig":
        obj = directory / "zig.o"
        compile_command([os.environ.get("ZIG_BIN", "zig"), "build-obj", "zig/main.zig",
                         "-lc", "-O", "ReleaseFast", f"-femit-bin={obj}"])
        compile_command(["clang", obj, meter, "-o", binary])
    return binary


def child_rss(pid):
    try:
        if sys.platform.startswith("linux"):
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
        else:
            output = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)],
                                             stderr=subprocess.DEVNULL, timeout=2)
            return int(output.strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        pass  # The child may already have exited.
    return None


def sample_child(pid, start, channel, timeline):
    requested = False
    while True:
        tick = time.monotonic_ns()
        rss = child_rss(pid)
        if rss:
            timeline.append([(tick - start) // 1000, rss])
        try:
            if requested:
                channel.sendall(struct.pack("=q", rss or -1))
            delay = .010 - (time.monotonic_ns() - tick) / 1e9
            channel.settimeout(max(.0001, delay))
            if not channel.recv(1):
                return
            requested = True
        except socket.timeout:
            requested = False
        except ConnectionError:
            return


def validate(metrics, n):
    counts = (4*n + n//32, 16*n, n, n)
    for name, count in zip(KERNELS, counts):
        row = metrics["kernels"][name]
        values = [row[f"p{q}_ns"] for q in (50, 95, 99, 999)]
        if (row["requests"] != count or row["wall_ns"] <= 0 or
                values != sorted(values) or values[0] < 0):
            raise ValueError(f"invalid metrics for {name}: {row}")


def run(binary, scale, policy, expected):
    command = [binary, "--scale", scale]
    if binary.name == "kova":
        command.extend(["--kova-policy", policy])
    timeline = []
    parent, peer = socket.socketpair()
    start = time.monotonic_ns()
    env = dict(os.environ, T1F_RSS_FD=str(peer.fileno()))
    with parent, peer, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=env, pass_fds=(peer.fileno(),)
    ) as child:
        peer.close()
        sampler = threading.Thread(target=sample_child,
                                   args=(child.pid, start, parent, timeline))
        sampler.start()
        try:
            stdout, stderr = child.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        finally:
            sampler.join()
    if child.returncode:
        raise RuntimeError(f"{binary.name} failed ({child.returncode}): {stderr[-4000:]}")
    lines = stdout.strip().splitlines()
    if not lines or lines[-1] != str(expected):
        raise ValueError(f"{binary.name} expected {expected}, got {lines[-1:]}")
    markers = [line.split()[1] for line in stderr.splitlines() if line.startswith("PHASE ")]
    if tuple(markers) != PHASES:
        raise ValueError(f"missing phase markers: {markers}")
    metrics, = [json.loads(line[8:]) for line in lines if line.startswith("METRICS ")]
    validate(metrics, 256 if scale == "small" else 4096)
    if any(int(line.split()[2]) <= 0 for line in stderr.splitlines()
           if line.startswith("PHASE ")):
        raise RuntimeError("phase RSS unavailable from both child and sampler")
    metrics["rss_timeline_us_kib"] = timeline
    metrics["external_peak_rss_kib"] = max((p[1] for p in timeline), default=None)
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", choices=("small", "default"), default="default")
    parser.add_argument("--langs", default="kova,c,rust,go")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--kova-policy", choices=("adaptive", "first-chunk", "keep-all"),
                        default="adaptive")
    args = parser.parse_args()
    languages = args.langs.split(",")
    if args.rounds < 1 or not set(languages) <= set(LANGS):
        parser.error(f"expected positive rounds and comma-separated languages from {LANGS}")
    expected = checksum(args.scale)
    with tempfile.TemporaryDirectory(prefix="t1f-") as tmp:
        for language in languages:
            binary = build(language, Path(tmp))
            for number in range(1, args.rounds + 1):
                metrics = run(binary, args.scale, args.kova_policy, expected)
                metrics.update(lang=language, scale=args.scale, round=number)
                if language == "kova":
                    metrics["kova_policy"] = args.kova_policy
                print("METRICS", json.dumps(metrics, separators=(",", ":")))
                print(expected, flush=True)


if __name__ == "__main__":
    main()
