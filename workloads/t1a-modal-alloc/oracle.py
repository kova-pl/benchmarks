#!/usr/bin/env python3
"""Reference specification and deterministic 60-bit checksum oracle for T1-A (t1a-modal-alloc)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import List, Optional, Sequence

MASK30 = 1073741823  # (1 << 30) - 1
MASK60 = 1152921504606846975  # (1 << 60) - 1
ITEMS_PER_REQ = 32
LANES = 28
INITIAL_SEED = 20261203


def next_rng(state: int) -> int:
    return (state * 1103515245 + 12345) & MASK30


def mix60(acc: int, val: int) -> int:
    return (acc * 5 + val + 1442695041) & MASK60


def validate_frame(declared_items: int, actual_tags_len: int) -> bool:
    return 0 < declared_items <= ITEMS_PER_REQ and declared_items == actual_tags_len


@dataclass
class CatalogNode:
    node_id: int
    category: int
    base_price: int
    weight: int
    lanes: List[int]


@dataclass
class Handle:
    index: int
    generation: int


@dataclass
class SessionEntry:
    tenant_id: int
    credit_limit: int
    rolling_hash: int


class SlotTable:
    def __init__(self, capacity: int) -> None:
        self.generations = [1] * capacity
        self.occupied = [False] * capacity
        self.entries: List[Optional[SessionEntry]] = [None] * capacity
        self.free_stack: List[int] = []
        self.next_unallocated = 0
        self.capacity = capacity

    def insert(self, entry: SessionEntry) -> Handle:
        if self.free_stack:
            idx = self.free_stack.pop()
        else:
            if self.next_unallocated >= self.capacity:
                raise RuntimeError("SlotTable capacity exhausted")
            idx = self.next_unallocated
            self.next_unallocated += 1
        self.occupied[idx] = True
        self.entries[idx] = entry
        return Handle(index=idx, generation=self.generations[idx])

    def get(self, handle: Handle) -> Optional[SessionEntry]:
        if handle.index < 0 or handle.index >= self.capacity:
            return None
        if not self.occupied[handle.index]:
            return None
        if self.generations[handle.index] != handle.generation:
            return None
        return self.entries[handle.index]

    def update_rolling_hash(self, handle: Handle, new_hash: int) -> bool:
        entry = self.get(handle)
        if entry is None:
            return False
        entry.rolling_hash = new_hash
        return True

    def remove(self, handle: Handle) -> Optional[SessionEntry]:
        if handle.index < 0 or handle.index >= self.capacity:
            return None
        if not self.occupied[handle.index]:
            return None
        if self.generations[handle.index] != handle.generation:
            return None
        entry = self.entries[handle.index]
        self.occupied[handle.index] = False
        self.entries[handle.index] = None
        self.generations[handle.index] += 1
        self.free_stack.append(handle.index)
        return entry


def compute_checksum(nodes: int, slots: int, requests: int) -> int:
    if nodes < 1 or slots < 2 or requests < 1:
        raise ValueError("Require nodes >= 1, slots >= 2, requests >= 1")
    if validate_frame(32, 12) or not validate_frame(32, 32) or validate_frame(0, 0):
        raise RuntimeError("Preflight frame guard failed")

    rng = INITIAL_SEED
    snapshot: List[CatalogNode] = []
    for i in range(nodes):
        rng = next_rng(rng)
        base_price = (rng & 65535) + 100
        category = (rng >> 16) & 63
        weight = ((rng >> 22) & 255) + 1
        lanes = [((base_price * (k + 3) + i * 7 + category * 13) & MASK30) for k in range(LANES)]
        snapshot.append(
            CatalogNode(
                node_id=i,
                category=category,
                base_price=base_price,
                weight=weight,
                lanes=lanes,
            )
        )

    half = slots // 2
    table = SlotTable(slots)
    active: List[Handle] = []
    for s in range(half):
        active.append(
            table.insert(
                SessionEntry(
                    tenant_id=s * 17 + 1,
                    credit_limit=500000 + (s & 1023) * 250,
                    rolling_hash=s + 1,
                )
            )
        )

    checksum = 0
    aba_rejects = 0
    for r in range(requests):
        c = r % half
        old_h = active[c]
        evicted = table.remove(old_h)
        if evicted is None:
            raise RuntimeError("Active handle unexpectedly missing")
        if table.get(old_h) is None:
            aba_rejects += 1
        else:
            raise RuntimeError("Removed handle was not rejected")

        init_hash = (evicted.rolling_hash * 3 + r + 1) & MASK30
        new_h = table.insert(
            SessionEntry(
                tenant_id=r * 31 + 7,
                credit_limit=400000 + ((r * 13) & 4095) * 100,
                rolling_hash=init_hash,
            )
        )
        active[c] = new_h
        if table.get(old_h) is None:
            aba_rejects += 1
        else:
            raise RuntimeError("ABA stale generation handle was not rejected")

        sess = table.get(new_h)
        if sess is None:
            raise RuntimeError("Newly inserted handle missing")

        subtotals = [0] * ITEMS_PER_REQ
        qtys = [0] * ITEMS_PER_REQ
        tags = [0] * ITEMS_PER_REQ
        for k in range(ITEMS_PER_REQ):
            rng = next_rng(rng)
            node_idx = rng % nodes
            qty = ((rng >> 10) & 15) + 1
            lane_idx = (rng >> 14) % LANES
            node = snapshot[node_idx]
            tag = (node.lanes[lane_idx] + sess.tenant_id + k * 19) & MASK30
            subtotal = (node.base_price * qty + node.weight * (lane_idx + 1) + (tag & 4095)) & MASK30
            tags[k] = tag
            qtys[k] = qty
            subtotals[k] = subtotal

        if not validate_frame(ITEMS_PER_REQ, len(tags)):
            raise RuntimeError("Valid order frame rejected")

        req_digest = 0
        for k in range(ITEMS_PER_REQ):
            mirror_idx = ITEMS_PER_REQ - 1 - k
            comb = (subtotals[k] + qtys[mirror_idx] * 97 + (tags[mirror_idx] & 8191)) & MASK30
            req_digest = (req_digest + comb) & MASK30

        approved = 1 if req_digest <= sess.credit_limit else 0
        new_rolling = (sess.rolling_hash * 7 + req_digest + approved) & MASK30
        if not table.update_rolling_hash(new_h, new_rolling):
            raise RuntimeError("Failed to update session rolling hash")
        checksum = mix60(checksum, new_rolling)

    checksum = mix60(checksum, aba_rejects)
    for s in range(half):
        sess = table.get(active[s])
        if sess is None:
            raise RuntimeError("Final active handle missing")
        checksum = mix60(checksum, sess.rolling_hash)
    return checksum


# Pre-verified checksum for default production workload parameters (65536, 4096, 20000)
# so runner verification adds < 1 ms overhead per ABBA sample.
DEFAULT_PARAMS = (65536, 4096, 20000)
DEFAULT_CHECKSUM: Optional[int] = 632472800206892017


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T1-A modal allocator checksum oracle.")
    parser.add_argument("--nodes", type=int, default=65536)
    parser.add_argument("--slots", type=int, default=4096)
    parser.add_argument("--requests", type=int, default=20000)
    parser.add_argument("--force-recompute", action="store_true")
    args = parser.parse_args(argv)

    if not args.force_recompute and (args.nodes, args.slots, args.requests) == DEFAULT_PARAMS and DEFAULT_CHECKSUM is not None:
        print(DEFAULT_CHECKSUM)
        return 0

    print(compute_checksum(args.nodes, args.slots, args.requests))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
