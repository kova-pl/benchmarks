#!/usr/bin/env python3
"""Run a command as the profiled root and retain its combined output in a log."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: measure_command.py <log> <command>...", file=sys.stderr)
        return 2
    path = Path(argv[1])
    with path.open("w", encoding="utf-8", newline="") as log:
        process = subprocess.Popen(
            argv[2:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True,
        )
        if process.stdout is None:
            return 2
        for line in process.stdout:
            log.write(line)
            log.flush()
            if sys.stderr is not None:
                sys.stderr.write(line)
                sys.stderr.flush()
        return process.wait()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
