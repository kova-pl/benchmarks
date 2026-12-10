#!/usr/bin/env python3
"""Deterministic reference oracle for T1-B Dispatch, Context & Value-Error Suite."""

from __future__ import annotations

import argparse
import sys
from typing import Dict, List, Tuple

MASK30 = 0x3FFFFFFF
MASK60 = 0x0FFFFFFFFFFFFFFF
INITIAL_SEED = 20261210
INIT_ACC = 17777
TABLE_LEN = 4096
TABLE_MASK = 4095
CTX_SALT = 97
CTX_EPOCH = 2026
ERR_1PCT_THRESHOLD = 655
ERR_50PCT_THRESHOLD = 32768

SALTS = (19, 43, 71, 109)
MULTS = (33, 37, 41, 45)


def next_rng(state: int) -> int:
    return ((state * 1103515245) + 12345) & MASK30


def mix60(acc: int, val: int) -> int:
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60


def step_variant(kind: int, val: int, i: int) -> int:
    if kind < 0 or kind > 3:
        raise ValueError(f"invalid dispatch variant tag: {kind}")
    return (((val ^ (val >> 7)) * MULTS[kind]) + (i & MASK30) + SALTS[kind]) & MASK30


def build_receiver_tables() -> Tuple[List[int], List[int]]:
    pred = [k & 3 for k in range(TABLE_LEN)]
    shuf = [k & 3 for k in range(TABLE_LEN)]
    rng = INITIAL_SEED
    for idx in range(TABLE_LEN - 1, 0, -1):
        rng = next_rng(rng)
        j = rng % (idx + 1)
        shuf[idx], shuf[j] = shuf[j], shuf[idx]
    return pred, shuf


def err_slot(i: int) -> int:
    return (((i & 65535) * 40503) + ((i >> 16) * 257)) & 65535


def run_error_phase(iters: int, threshold: int) -> Tuple[int, int]:
    if threshold < 0 or threshold > 65536:
        raise ValueError(f"invalid error threshold: {threshold}")
    acc = INIT_ACC
    errs = 0
    for i in range(iters):
        slot = err_slot(i)
        if slot < threshold:
            code = (slot & 127) + 1
            errs += 1
            acc = (((acc ^ code) * 3) + 29) & MASK30
        else:
            v = (((acc ^ (acc >> 7)) * 33) + (i & MASK30) + 23) & MASK30
            w = ((v ^ 0x55) + 7) & MASK30
            acc = ((acc + w) ^ (i & 255)) & MASK30
    return acc, errs


def evaluate_phases(iters: int) -> Dict[str, int]:
    if iters < 4:
        raise ValueError(f"iters must be >= 4, got {iters}")

    pred, shuf = build_receiver_tables()

    # 1. Direct call
    acc = INIT_ACC
    for i in range(iters):
        acc = step_variant(i & 3, acc, i)
    d_direct = acc

    # 2. Monomorphized generic call across 4 quarter-segments
    q0 = iters // 4
    q1 = (iters * 2) // 4
    q2 = (iters * 3) // 4
    q3 = iters
    acc = INIT_ACC
    for i in range(0, q0):
        acc = step_variant(0, acc, i)
    for i in range(q0, q1):
        acc = step_variant(1, acc, i)
    for i in range(q1, q2):
        acc = step_variant(2, acc, i)
    for i in range(q2, q3):
        acc = step_variant(3, acc, i)
    d_mono = acc

    # 3. Open-world dyn Trait / interface dispatch (predictable receiver table)
    acc = INIT_ACC
    for i in range(iters):
        acc = step_variant(pred[i & TABLE_MASK], acc, i)
    d_dyn_pred = acc

    # 4. Open-world dyn Trait / interface dispatch (PRNG-shuffled receiver table)
    acc = INIT_ACC
    for i in range(iters):
        acc = step_variant(shuf[i & TABLE_MASK], acc, i)
    d_dyn_shuf = acc

    # 5. Closed-world tagged / devirtualized dispatch (PRNG-shuffled receiver table)
    acc = INIT_ACC
    for i in range(iters):
        acc = step_variant(shuf[i & TABLE_MASK], acc, i)
    d_closed = acc

    if d_direct != d_dyn_pred:
        raise AssertionError("direct and predictable dyn dispatch diverged")
    if d_dyn_shuf != d_closed:
        raise AssertionError("open-world and closed-world shuffled dispatch diverged")

    # 6. Synchronous stateful generator / iterator step sequence
    gen_state = INIT_ACC
    acc = INIT_ACC
    for idx in range(iters):
        gen_state = (((gen_state ^ (gen_state >> 5)) * 29) + (idx & MASK30) + 53) & MASK30
        y = gen_state
        acc = (((acc ^ (y >> 3)) * 17) + y + 11) & MASK30
    d_gen = acc

    # 7. Request context propagation across 3-level call depth
    acc = INIT_ACC
    for i in range(iters):
        acc = (((acc ^ (acc >> 6)) * 31) + ((i + CTX_EPOCH) & MASK30) + CTX_SALT) & MASK30
    d_ctx = acc

    # 8. Value-semantic error branch paths at 1% and 50% error rates
    d_err1, err1_count = run_error_phase(iters, ERR_1PCT_THRESHOLD)
    d_err50, err50_count = run_error_phase(iters, ERR_50PCT_THRESHOLD)

    chk = 0
    for v in (
        d_direct,
        d_mono,
        d_dyn_pred,
        d_dyn_shuf,
        d_closed,
        d_gen,
        d_ctx,
        d_err1,
        err1_count,
        d_err50,
        err50_count,
    ):
        chk = mix60(chk, v)

    return {
        "direct": d_direct,
        "mono": d_mono,
        "dyn_pred": d_dyn_pred,
        "dyn_shuf": d_dyn_shuf,
        "closed": d_closed,
        "generator": d_gen,
        "context": d_ctx,
        "err_1pct": d_err1,
        "err_1pct_count": err1_count,
        "err_50pct": d_err50,
        "err_50pct_count": err50_count,
        "checksum": chk,
    }


def compute_checksum(iters: int) -> int:
    return evaluate_phases(iters)["checksum"]


def verify_negative_guards() -> None:
    for bad_iters in (-5, 0, 3):
        try:
            compute_checksum(bad_iters)
        except ValueError:
            pass
        else:
            raise AssertionError(f"failed to reject invalid iters={bad_iters}")

    for bad_kind in (-1, 4, 99):
        try:
            step_variant(bad_kind, INIT_ACC, 0)
        except ValueError:
            pass
        else:
            raise AssertionError(f"failed to reject invalid variant={bad_kind}")

    for bad_thresh in (-1, 65537):
        try:
            run_error_phase(16, bad_thresh)
        except ValueError:
            pass
        else:
            raise AssertionError(f"failed to reject invalid threshold={bad_thresh}")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T1-B Dispatch & Error Oracle")
    parser.add_argument("--iters", type=int, default=2000000)
    parser.add_argument("--verify-negative", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_negative:
        verify_negative_guards()
        print("NEGATIVE_OK")
        return 0

    print(compute_checksum(args.iters))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
