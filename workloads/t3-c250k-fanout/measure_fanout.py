"""Run one verified ABBA sample using the fanout workload's existing oracles."""

import json
import os
from pathlib import Path
import signal
import sys
import tempfile

from run import WIDTHS, descriptor_budget, handle_sigterm, measure_connections, measure_spawn, require


def main():
    server, spawn, loadgen = map(Path, sys.argv[1:])
    signal.signal(signal.SIGTERM, handle_sigterm)
    budget = descriptor_budget()["max_supported_connections"]
    require(max(WIDTHS) <= budget,
            f"RLIMIT_NOFILE supports {budget} connections per process; fanout requires {max(WIDTHS)}")
    env = {**os.environ, "LC_ALL": "C"}
    with tempfile.TemporaryDirectory(prefix="fanout-") as tmp:
        rows = [measure_connections(server, loadgen, width, Path(tmp), env) for width in WIDTHS]
        batch = measure_spawn(spawn, 10_000, Path(tmp), env)
    if output := os.environ.get("KOVA_BENCH_METRICS_JSON"):
        Path(output).write_text(json.dumps({
            "wall_ns": sum(row["elapsed_ns"] for row in rows),
            "max_rss_kib": max(row["server_peak_rss_bytes"] for row in rows) // 1024,
        }), encoding="utf-8")
    print("fanout:" + ":".join(str(row["response_checksum"]) for row in rows)
          + f":{batch['checksum']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(f"Fanout error: {exc}")
