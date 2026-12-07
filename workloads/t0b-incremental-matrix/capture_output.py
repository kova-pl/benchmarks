#!/usr/bin/env python3
"""Run a command and persist its combined stdout/stderr without breaking streams."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: capture_output.py <log> <command>...", file=sys.stderr)
        return 2
    path = Path(argv[1])
    process = subprocess.Popen(argv[2:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if process.stdout is None:
        return 2
    with path.open("w", encoding="utf-8", newline="") as log:
        for line in process.stdout:
            log.write(line)
            log.flush()
            sys.stderr.write(line)
            sys.stderr.flush()
    return process.wait()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
