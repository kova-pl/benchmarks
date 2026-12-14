#!/usr/bin/env python3
"""Deterministic oracle for T0-D Parallel Worktrees & 2nd-Build Incremental Trajectory.

Models a multi-package diamond DAG workspace across N = 4 isolated worktrees
executing a 10-step incremental edit-check trajectory:
  1 cold_check + 5 private_body_edit + 2 public_sig_edit + 2 warm_noop.
"""

from __future__ import annotations

import argparse
from functools import lru_cache
import json
import sys
from typing import Dict, List, Sequence, Tuple

MASK60 = (1 << 60) - 1
DEFAULT_PACKAGES = 12
DEFAULT_WORKTREES = 4

TRAJECTORY_STEPS: Tuple[str, ...] = (
    "cold_check",
    "private_body_edit",
    "private_body_edit",
    "warm_noop",
    "public_sig_edit",
    "private_body_edit",
    "private_body_edit",
    "public_sig_edit",
    "private_body_edit",
    "warm_noop",
)

INITIAL_PRIVATE_BIAS = 3
PRIVATE_EDIT_BIASES: Tuple[int, ...] = (7, 13, 19, 29, 41)
INITIAL_PUBLIC_OFFSET = 17
PUBLIC_EDIT_OFFSETS: Tuple[int, ...] = (23, 31)
PUBLIC_WEIGHT = 7
HASH_WEIGHT_BASE = 1_000_003
HASH_WEIGHT_STRIDE = 19


def mix60(acc: int, val: int) -> int:
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60


def shared_package(packages: int) -> int:
    if packages < 6:
        raise ValueError(f"packages must be >= 6, got {packages}")
    return max(2, packages // 4)


def build_dag(packages: int) -> Tuple[Tuple[int, ...], ...]:
    if packages < 6:
        raise ValueError(f"packages must be >= 6, got {packages}")
    shared = shared_package(packages)
    dag: List[Tuple[int, ...]] = []
    for idx in range(packages):
        if idx == 0:
            dag.append(())
            continue
        deps = {(idx - 1) // 2}
        if idx > shared and idx % 3 == 0:
            deps.add(shared)
        if idx > 2 and idx % 5 == 0:
            deps.add(idx - 2)
        dag.append(tuple(sorted(deps)))
    return tuple(dag)


def leaf_packages(packages: int) -> Tuple[int, ...]:
    dag = build_dag(packages)
    imported = {dep for deps in dag for dep in deps}
    leaves = tuple(i for i in range(packages) if i not in imported)
    if not leaves:
        return (packages - 1,)
    return leaves


def worktree_leaf(packages: int, wt_index: int) -> int:
    if wt_index < 0:
        raise ValueError(f"wt_index must be >= 0, got {wt_index}")
    leaves = leaf_packages(packages)
    return leaves[wt_index % len(leaves)]


def state_after_step(wt_index: int, step_index: int, steps: Sequence[str] = TRAJECTORY_STEPS) -> Tuple[int, int, int]:
    """Return (private_bias, public_offset, sig_version) for worktree wt_index after step_index."""
    if wt_index < 0:
        raise ValueError("wt_index must be >= 0")
    if not steps or step_index < 0 or step_index >= len(steps):
        raise ValueError(f"step_index {step_index} out of range for {len(steps)} steps")

    priv_count = 0
    pub_count = 0
    for idx in range(step_index + 1):
        kind = steps[idx]
        if kind == "cold_check":
            if idx != 0:
                raise ValueError("cold_check is only valid at step 0")
        elif kind == "warm_noop":
            pass
        elif kind == "private_body_edit":
            priv_count += 1
        elif kind == "public_sig_edit":
            pub_count += 1
        else:
            raise ValueError(f"unknown trajectory step {kind!r}")

    if priv_count == 0:
        private_bias = INITIAL_PRIVATE_BIAS
    else:
        base_bias = PRIVATE_EDIT_BIASES[min(priv_count, len(PRIVATE_EDIT_BIASES)) - 1]
        private_bias = base_bias + (wt_index * 3) + priv_count

    if pub_count == 0:
        public_offset = INITIAL_PUBLIC_OFFSET
    else:
        public_offset = PUBLIC_EDIT_OFFSETS[min(pub_count, len(PUBLIC_EDIT_OFFSETS)) - 1] + wt_index

    return private_bias, public_offset, pub_count


def expected_worktree_checksum(
    packages: int = DEFAULT_PACKAGES,
    wt_index: int = 0,
    step_index: int = len(TRAJECTORY_STEPS) - 1,
) -> int:
    dag = build_dag(packages)
    shared = shared_package(packages)
    target_leaf = worktree_leaf(packages, wt_index)
    private_bias, public_offset, sig_ver = state_after_step(wt_index, step_index)

    @lru_cache(maxsize=None)
    def anchor_bias(seed: int, weight: int) -> int:
        extra = sig_ver * 11
        return (seed % 97) + public_offset + weight + extra

    @lru_cache(maxsize=None)
    def eval_pkg(idx: int, seed: int) -> int:
        bias = private_bias if idx == target_leaf else INITIAL_PRIVATE_BIAS
        val = (seed * 3) + idx + (seed % 89) + bias
        if idx == shared:
            val += public_offset
        for offset, dep in enumerate(dag[idx], start=1):
            if dep == shared:
                val += anchor_bias(seed + offset, PUBLIC_WEIGHT)
            val += eval_pkg(dep, seed + offset)
        return val

    return sum(
        eval_pkg(i, i + 1 + wt_index) * (HASH_WEIGHT_BASE + HASH_WEIGHT_STRIDE * i)
        for i in range(packages)
    )


def compute_checksum(
    packages: int = DEFAULT_PACKAGES,
    worktrees: int = DEFAULT_WORKTREES,
) -> int:
    if packages < 6:
        raise ValueError(f"packages must be >= 6, got {packages}")
    if worktrees < 1 or worktrees > 64:
        raise ValueError(f"worktrees must be in 1..64, got {worktrees}")

    acc = 0
    final_step = len(TRAJECTORY_STEPS) - 1
    for wt in range(worktrees):
        wt_val = expected_worktree_checksum(packages, wt, final_step)
        acc = mix60(acc, wt_val)
    acc = mix60(acc, packages * 100 + worktrees * 10 + len(TRAJECTORY_STEPS))
    return acc


def verify_negative_input() -> bool:
    for bad_pkgs, bad_wts in ((0, 4), (5, 4), (12, 0), (12, -1), (12, 99)):
        try:
            compute_checksum(bad_pkgs, bad_wts)
            return False
        except ValueError:
            pass

    try:
        state_after_step(0, 0, ("bogus_step",))
        return False
    except ValueError:
        pass

    # Verify trajectory step composition (1 cold + 5 private + 2 public + 2 warm_noop = 10)
    counts: Dict[str, int] = {}
    for s in TRAJECTORY_STEPS:
        counts[s] = counts.get(s, 0) + 1
    if counts != {
        "cold_check": 1,
        "private_body_edit": 5,
        "public_sig_edit": 2,
        "warm_noop": 2,
    }:
        return False

    # Verify sensitivity to missing edits across worktrees
    cold_wt0 = expected_worktree_checksum(DEFAULT_PACKAGES, 0, 0)
    final_wt0 = expected_worktree_checksum(DEFAULT_PACKAGES, 0, len(TRAJECTORY_STEPS) - 1)
    final_wt1 = expected_worktree_checksum(DEFAULT_PACKAGES, 1, len(TRAJECTORY_STEPS) - 1)
    if cold_wt0 == final_wt0 or final_wt0 == final_wt1:
        return False

    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T0-D Parallel Worktrees deterministic oracle.")
    parser.add_argument("--packages", type=int, default=DEFAULT_PACKAGES)
    parser.add_argument("--worktrees", type=int, default=DEFAULT_WORKTREES)
    parser.add_argument("--verify-negative", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_negative:
        if not verify_negative_input():
            return 1
        print("NEGATIVE_OK")
        return 0

    chk = compute_checksum(args.packages, args.worktrees)
    if args.json:
        payload = {
            "packages": args.packages,
            "worktrees": args.worktrees,
            "steps": list(TRAJECTORY_STEPS),
            "worktree_checksums": [
                expected_worktree_checksum(args.packages, w) for w in range(args.worktrees)
            ],
            "checksum": chk,
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(chk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
