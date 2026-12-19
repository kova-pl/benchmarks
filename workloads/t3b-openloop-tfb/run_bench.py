"""Build, verify and measure local TFB servers one at a time."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile

from openloop_loadgen import load_options, measure

ROOT = Path(__file__).resolve().parent
LANGS = ("kova", "c", "rust", "go")


def build(lang, output):
    commands = {
        "kova": [os.environ.get("KOVA_BIN") or "kova", "build", ROOT / "main.kova", "-O3"],
        "c": ["clang", "-O3", "-pthread", ROOT / "main.c"],
        "rust": ["rustc", "--edition=2021", "-C", "opt-level=3", ROOT / "main.rs"],
        "go": ["go", "build", "-trimpath", "-o", output, ROOT / "main.go"],
    }
    cmd = commands[lang]
    if lang != "go":
        cmd.extend(["-o", output])
    with tempfile.TemporaryFile() as log:
        result = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=270)
        if result.returncode:
            log.seek(0)
            raise RuntimeError(f"{lang} build failed\n" + "".join(log.read().decode(errors="replace").splitlines(True)[-80:]))


@contextmanager
def server(lang, conns):
    with tempfile.TemporaryDirectory(prefix="tfb-") as tmp:
        binary = Path(tmp) / lang
        build(lang, binary)
        env = dict(os.environ, BENCH_HTTP_WORKERS=str(conns))
        with subprocess.Popen([binary], env=env, stdout=subprocess.PIPE) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    if not selector.select(15):
                        raise TimeoutError(f"{lang} did not start")
                    line = proc.stdout.readline().split()
                if len(line) != 2 or line[0] != b"ready":
                    raise RuntimeError(f"{lang} startup failed: {line!r}")
                yield proc, int(line[1])
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langs", default=",".join(LANGS))
    parser.add_argument("--scale", choices=["small", "full"], default="full")
    load_options(parser)
    parser.set_defaults(rate_rps=None, duration_sec=None)
    args = parser.parse_args()
    langs = args.langs.split(",")
    if not all(lang in LANGS for lang in langs):
        parser.error("expected comma-separated languages from " + ",".join(LANGS))
    small = args.scale == "small"
    rate = args.rate_rps if args.rate_rps is not None else (100 if small else 1000)
    seconds = args.duration_sec if args.duration_sec is not None else (1 if small else 10)
    for lang in langs:
        with server(lang, args.conns) as (proc, port):
            result = asyncio.run(measure(port, proc.pid, rate, seconds, args.conns))
        print(json.dumps(dict(lang=lang, **result)), flush=True)


if __name__ == "__main__":
    main()
