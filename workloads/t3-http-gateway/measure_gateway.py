"""Measure verified HTTP/1.1 keep-alive requests on a local server."""

import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys


def measure(server, loadgen, width, requests=10_000):
    env = {**os.environ, "BENCH_HTTP_WORKERS": str(width)}
    with subprocess.Popen([server], stdout=subprocess.PIPE, text=True, env=env) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=15):
                    raise ValueError("Gateway server readiness timed out")
                ready = proc.stdout.readline()
            match = re.fullmatch(r"ready (\d+)\n", ready)
            if not match or not 1 <= int(match[1]) <= 65535:
                raise ValueError(f"Invalid gateway readiness message: {ready!r}")
            output = subprocess.check_output(
                [loadgen, "-port", match[1], "-workers", str(width), "-requests", str(requests)],
                text=True, timeout=120,
            )
            if proc.poll() is not None:
                raise ValueError(f"Gateway server exited during load with code {proc.returncode}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    row = json.loads(output)
    if (row["requests"] != requests or row["workers"] != width or row["elapsed_ns"] <= 0
            or row["errors"] != 0 or row["new_connections"] != 0):
        raise ValueError(f"Invalid gateway measurement: {row}")
    return row


if __name__ == "__main__":
    server, loadgen = sys.argv[1:]
    rows = [measure(server, loadgen, width) for width in (32, 64)]
    elapsed = sum(row["elapsed_ns"] for row in rows)
    if output := os.environ.get("KOVA_BENCH_METRICS_JSON"):
        Path(output).write_text(json.dumps({"wall_ns": elapsed}), encoding="utf-8")
    print("orders:" + ":".join(str(row["requests"]) for row in rows))
