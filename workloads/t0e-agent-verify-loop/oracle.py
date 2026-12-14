#!/usr/bin/env python3
"""Deterministic oracle for T0-E Agent Verification & Contract Loop.

Models the bounded power-of-two Ring-Buffer (cap=64) and 4-byte-aligned
64-byte Wire-Frame Slice Parser kernel, plus negative-input contract rejection.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

MASK30 = (1 << 30) - 1
MASK60 = (1 << 60) - 1
INITIAL_SEED = 20261214
TOTAL_WIRE_LEN = 64
RING_CAP = 64
DEFAULT_FRAMES = 200_000


def next_rng(state: int) -> int:
    return ((state * 1103515245) + 12345) & MASK30


def mix60(acc: int, val: int) -> int:
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60


def contract_wire_range_valid(total_len: int, start: int, slice_len: int) -> bool:
    if total_len < 0 or start < 0 or slice_len < 0:
        return False
    if start > total_len or slice_len > total_len - start:
        return False
    return (start % 4) == 0


def contract_slice_len_conserved(start: int, end_idx: int, out_len: int) -> bool:
    return start >= 0 and end_idx >= start and out_len == (end_idx - start) and out_len >= 0


def contract_ring_next_head(head: int, live_len: int, cap: int) -> int:
    if cap <= 0 or head < 0 or head >= cap or live_len < 0 or live_len > cap:
        raise ValueError("invalid ring buffer state")
    if live_len < cap:
        return head
    nxt = head + 1
    return 0 if nxt == cap else nxt


def build_wire_template() -> list[int]:
    return [((b * 37) + 19) & 255 for b in range(TOTAL_WIRE_LEN)]


def compute_checksum(frames: int = DEFAULT_FRAMES) -> int:
    if frames < 1 or frames > 50_000_000:
        raise ValueError(f"frames must be in 1..50_000_000, got {frames}")

    wire = build_wire_template()
    ring = [0] * RING_CAP
    head = 0
    live_len = 0
    rng = INITIAL_SEED
    rolling = 0

    for i in range(frames):
        rng = next_rng(rng)
        start = ((rng >> 4) & 7) * 4
        slice_len = ((rng >> 10) & 7) + 4
        if not contract_wire_range_valid(TOTAL_WIRE_LEN, start, slice_len):
            raise ValueError("wire frame contract failed")
        end_idx = start + slice_len
        if not contract_slice_len_conserved(start, end_idx, slice_len):
            raise ValueError("slice length conservation failed")

        tag = ((rng >> 16) ^ ((i * 73) & MASK30)) & 255
        payload_acc = tag
        for k in range(slice_len):
            payload_acc = ((payload_acc * 33) + wire[start + k] + k) & MASK30

        if live_len < RING_CAP:
            write_slot = (head + live_len) & (RING_CAP - 1)
            evicted = 0
            next_head = contract_ring_next_head(head, live_len, RING_CAP)
            next_len = live_len + 1
        else:
            write_slot = head
            evicted = ring[head]
            next_head = contract_ring_next_head(head, live_len, RING_CAP)
            next_len = RING_CAP

        ring[write_slot] = payload_acc
        head = next_head
        live_len = next_len
        rolling = ((rolling * 7) + payload_acc + (evicted * 3) + head + live_len) & MASK30

    chk = mix60(0, rolling)
    chk = mix60(chk, head)
    chk = mix60(chk, live_len)
    for m in range(live_len):
        slot = (head + m) & (RING_CAP - 1)
        chk = mix60(chk, ring[slot])
    return chk


def verify_negative_input() -> bool:
    for bad_frames in (0, -5, 100_000_000):
        try:
            compute_checksum(bad_frames)
            return False
        except ValueError:
            pass

    # Unaligned start, negative start, and overflowing slice must all fail contract_wire_range_valid
    if contract_wire_range_valid(64, 3, 8):
        return False
    if contract_wire_range_valid(64, -4, 8):
        return False
    if contract_wire_range_valid(64, 56, 12):
        return False
    if not contract_wire_range_valid(64, 12, 16):
        return False

    # Broken slice length conservation must fail
    if contract_slice_len_conserved(8, 20, 11):
        return False

    # Out-of-range ring buffer head or capacity must fail
    for bad_ring in ((0, 0, 0), (-1, 0, 64), (64, 0, 64), (0, 65, 64)):
        try:
            contract_ring_next_head(*bad_ring)
            return False
        except ValueError:
            pass

    # Distinct frame counts must yield distinct checksums
    if compute_checksum(64) == compute_checksum(65):
        return False

    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T0-E Agent Verify Loop deterministic oracle.")
    parser.add_argument("--frames", type=int, default=DEFAULT_FRAMES)
    parser.add_argument("--verify-negative", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_negative:
        if not verify_negative_input():
            return 1
        print("NEGATIVE_OK")
        return 0

    # Default fast invocation for report.py oracle preflight stays well under 50ms
    chk = compute_checksum(args.frames)
    if args.json:
        print(json.dumps({"frames": args.frames, "ring_cap": RING_CAP, "checksum": chk}, indent=2))
        return 0
    print(chk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
