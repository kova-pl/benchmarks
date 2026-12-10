#!/usr/bin/env python3
"""Deterministic reference oracle for T3 C250K High-Density Idle Connections + Topic Pub/Sub Fan-Out."""

from __future__ import annotations

import argparse
import json
from typing import Dict, List, Tuple

MASK30 = (1 << 30) - 1
MASK60 = (1 << 60) - 1
NUM_TOPICS = 4


def mix60(acc: int, val: int) -> int:
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60


def compute_active_subs(conns: int) -> int:
    if conns < 8:
        raise ValueError("conns must be >= 8")
    raw = conns // 4
    aligned = (raw // NUM_TOPICS) * NUM_TOPICS
    return min(conns, max(NUM_TOPICS, min(32, aligned if aligned >= NUM_TOPICS else NUM_TOPICS)))


def compute_ping_digest(seed: int) -> int:
    return ((seed * 257) + 13) & MASK30


def compute_pub_message(seq: int) -> Tuple[int, int, int]:
    topic = seq & 3
    seed = ((seq * 1103515245 + 12345) >> 16) & 0x7FFF
    digest = ((topic * 131071) + (seq * 40503) + ((seed * 6789) & MASK30) + 29) & MASK30
    return topic, seed, digest


def compute_oracle(conns: int = 256, fanout_msgs: int = 32) -> Dict[str, object]:
    if conns < 8:
        raise ValueError("conns must be >= 8")
    if fanout_msgs < 4:
        raise ValueError("fanout_msgs must be >= 4")

    active_subs = compute_active_subs(conns)
    subs_per_topic = active_subs // NUM_TOPICS
    idle_conns = conns - active_subs

    ping_probes = min(4, idle_conns)
    ping_acc = 0
    for k in range(ping_probes):
        seed = 1000 + k
        ping_acc = mix60(ping_acc, compute_ping_digest(seed))

    pub_acc = 0
    for seq in range(fanout_msgs):
        topic, _, dg = compute_pub_message(seq)
        pub_acc = mix60(pub_acc, (dg << 4) | topic)

    total_deliveries = fanout_msgs * subs_per_topic

    acc = 0
    for v in (
        conns,
        active_subs,
        idle_conns,
        fanout_msgs,
        total_deliveries,
        ping_acc,
        pub_acc,
    ):
        acc = mix60(acc, v)

    return {
        "conns": conns,
        "active_subs": active_subs,
        "subs_per_topic": subs_per_topic,
        "idle_conns": idle_conns,
        "fanout_msgs": fanout_msgs,
        "total_deliveries": total_deliveries,
        "ping_acc": ping_acc,
        "pub_acc": pub_acc,
        "checksum": acc,
    }



def verify_negative_input() -> bool:
    r1 = compute_oracle(conns=64, fanout_msgs=8)
    r2 = compute_oracle(conns=64, fanout_msgs=9)
    if r1["checksum"] == r2["checksum"]:
        return False
    return compute_ping_digest(1) != compute_ping_digest(2)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T3 C250K fan-out reference oracle.")
    parser.add_argument("--conns", type=int, default=256)
    parser.add_argument("--fanout-msgs", type=int, default=32)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    res = compute_oracle(args.conns, args.fanout_msgs)
    if args.json:
        print(json.dumps(res, sort_keys=True))
    else:
        print(res["checksum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
