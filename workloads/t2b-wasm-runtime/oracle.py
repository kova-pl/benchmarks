#!/usr/bin/env python3
"""Exact deterministic checksum oracle for the T2-B Wasm32 runtime benchmark."""

from __future__ import annotations

import argparse
import hashlib
from typing import Optional, Sequence

MASK64 = (1 << 64) - 1
BUFFER_BYTES = 1_048_576
WORKLOAD_PASSES = 16
MIX_MUL = 6364136223846793005
MIX_ADD = 1442695040888963407
FNV_MUL = 1099511628211
INITIAL_STATE = 0x13198A2E03707344
CRC_POLY = 0xEDB88320


def _signed64(value: int) -> int:
    value &= MASK64
    return value - (1 << 64) if value >= (1 << 63) else value


def fill_buffer(buffer: bytearray) -> None:
    """Fill the canonical 1 MiB input deterministically."""
    for i in range(len(buffer)):
        buffer[i] = ((i * 31 + 90) ^ (i >> 3) ^ (i >> 11)) & 0xFF


def _crc_table() -> list[int]:
    table = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (CRC_POLY ^ (c >> 1)) if (c & 1) else (c >> 1)
        table.append(c)
    return table

CRC_TABLE = _crc_table()


def compute_checksum(buffer: bytes | bytearray | memoryview, passes: int = WORKLOAD_PASSES) -> int:
    """Return the exact signed 64-bit checksum for a deterministic buffer."""
    view = memoryview(buffer).cast("B")
    if len(view) < 1:
        raise ValueError("buffer must not be empty")
    if passes < 0:
        raise ValueError("passes must be non-negative")

    crc = 0xFFFFFFFF
    state = INITIAL_STATE
    checksum = 0
    length = len(view)
    for p in range(passes):
        for i, byte in enumerate(view):
            crc = CRC_TABLE[(crc ^ byte) & 0xFF] ^ (crc >> 8)
            state = (
                state * MIX_MUL
                + MIX_ADD
                + p * length
                + i
            ) & MASK64
            checksum ^= state
            checksum = (
                checksum * FNV_MUL
                + (crc ^ (byte << 32))
            ) & MASK64
    return _signed64(checksum ^ state ^ crc ^ (passes * length))


def checksum_hex(buffer: bytes | bytearray | memoryview, passes: int = WORKLOAD_PASSES) -> str:
    return f"{compute_checksum(buffer, passes) & MASK64:016x}"


def buffer_sha256(buffer: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(buffer)).hexdigest()


def expected_canonical() -> int:
    buffer = bytearray(BUFFER_BYTES)
    fill_buffer(buffer)
    return compute_checksum(buffer)


DEFAULT_CHECKSUM: Optional[int] = 4534571369389734676


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T2-B Wasm32 checksum oracle.")
    parser.add_argument("--passes", type=int, default=WORKLOAD_PASSES)
    parser.add_argument("--bytes", type=int, default=BUFFER_BYTES)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    buffer = bytearray(args.bytes)
    fill_buffer(buffer)
    checksum = compute_checksum(buffer, args.passes)
    if args.json:
        import json

        print(json.dumps({
            "bytes": args.bytes,
            "passes": args.passes,
            "checksum": str(checksum),
            "checksum_hex": f"{checksum & MASK64:016x}",
            "sha256": buffer_sha256(buffer),
        }, sort_keys=True))
    else:
        print(checksum)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
