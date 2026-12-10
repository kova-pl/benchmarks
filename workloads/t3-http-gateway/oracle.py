#!/usr/bin/env python3
"""Deterministic reference oracle for T3 HTTP Gateway (Bearer HMAC auth, OTLP JSON transform, H2 frame mux, I-2 obs tax)."""

from __future__ import annotations

import argparse
import json
from typing import Dict, List, Tuple

MASK30 = (1 << 30) - 1
MASK32 = 0xFFFF_FFFF
MASK60 = (1 << 60) - 1

HMAC_SECRET = b"kova-gw-hmac-key-2026"
VALID_TOKEN = "kova-gw-v1-prod-token-9f8e7d6c"
SERVICES = ("checkout", "payments", "inventory", "edge-auth")


def mix60(acc: int, val: int) -> int:
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60


def keyed_hmac_fnv32(secret: bytes, message: bytes) -> int:
    """Pure deterministic 2-pass HMAC-FNV32 (64-byte block ipad=0x36 / opad=0x5c)."""
    key_block = bytearray(64)
    key_block[: len(secret)] = secret[:64]

    # Inner hash: FNV1a32((K ^ 0x36) || message)
    ih = 0x811C9DC5
    for i in range(64):
        ih = ((ih ^ (key_block[i] ^ 0x36)) * 0x01000193) & MASK32
    for b in message:
        ih = ((ih ^ b) * 0x01000193) & MASK32

    inner_bytes = bytes((ih & 0xFF, (ih >> 8) & 0xFF, (ih >> 16) & 0xFF, (ih >> 24) & 0xFF))

    # Outer hash: FNV1a32((K ^ 0x5c) || inner_bytes)
    oh = 0x811C9DC5
    for i in range(64):
        oh = ((oh ^ (key_block[i] ^ 0x5C)) * 0x01000193) & MASK32
    for b in inner_bytes:
        oh = ((oh ^ b) * 0x01000193) & MASK32
    return oh


EXPECTED_BEARER_MAC = keyed_hmac_fnv32(HMAC_SECRET, VALID_TOKEN.encode("utf-8"))


def build_otlp_request(index: int) -> Tuple[str, int, int]:
    svc = SERVICES[index & 3]
    duration_us = 150 + ((index * 173 + 29) % 4800)
    attrs = 2 + (index % 11)
    trace_id = f"{(0x4bf92f3500000000 + index):016x}"
    span_id = f"{(0x00f067aa0000 + index):016x}"[:16]
    body = (
        f'{{"trace_id":"{trace_id}","span_id":"{span_id}",'
        f'"service":"{svc}","duration_us":{duration_us},"attrs":{attrs}}}'
    )
    digest = ((duration_us * 40503) + (attrs * 97) + (len(svc) * 31) + 19) & MASK30
    shard = digest & 15
    return body, shard, digest


def build_h2_frame_request(index: int) -> Tuple[str, int, int]:
    plen = 8 + (index % 24)
    ftype = index & 1  # 0x00 DATA or 0x01 HEADERS
    flags = 0x01 if ftype == 0 else 0x04
    stream_id = (index * 2) + 1  # RFC 9113 client-initiated odd stream ID
    payload = bytes(((index * 37 + k * 13 + 7) & 0xFF) for k in range(plen))
    hdr = bytes(
        (
            (plen >> 16) & 0xFF,
            (plen >> 8) & 0xFF,
            plen & 0xFF,
            ftype,
            flags,
            (stream_id >> 24) & 0x7F,
            (stream_id >> 16) & 0xFF,
            (stream_id >> 8) & 0xFF,
            stream_id & 0xFF,
        )
    )
    pxor = 0
    for b in payload:
        pxor = ((pxor * 3) ^ b) & 0xFFFF
    digest = ((stream_id * 6789) + (plen * 257) + (ftype * 53) + (pxor * 17)) & MASK30
    return (hdr + payload).hex(), stream_id, digest


def compute_oracle(requests: int = 256) -> Dict[str, object]:
    if requests < 2:
        raise ValueError("requests must be >= 2")

    auth_rejected = 1
    bad_h2_rejected = 1
    seq_digest = 0
    otlp_count = 0
    h2_count = 0

    for i in range(requests):
        if (i % 3) != 2:
            _, shard, dg = build_otlp_request(i)
            otlp_count += 1
            seq_digest = mix60(seq_digest, (dg << 4) | shard)
        else:
            _, sid, dg = build_h2_frame_request(i)
            h2_count += 1
            seq_digest = mix60(seq_digest, (dg << 8) ^ sid)

    # Fold both obs=off and obs=prod-standard identical functional parity + preflight rejections
    acc = 0
    for v in (
        requests,
        EXPECTED_BEARER_MAC,
        auth_rejected,
        bad_h2_rejected,
        otlp_count,
        h2_count,
        seq_digest,
    ):
        acc = mix60(acc, v)

    return {
        "requests": requests,
        "expected_bearer_mac": EXPECTED_BEARER_MAC,
        "auth_rejected": auth_rejected,
        "bad_h2_rejected": bad_h2_rejected,
        "otlp_count": otlp_count,
        "h2_count": h2_count,
        "seq_digest": seq_digest,
        "checksum": acc,
    }


def evaluate_i2_observability_budget(
    obs_off_rps: float,
    obs_prod_rps: float,
    obs_off_p99_us: float,
    obs_prod_p99_us: float,
    max_rps_drop_pct: float = 15.0,
    max_p99_delta_us: float = 2000.0,
) -> Dict[str, object]:
    """Compare obs=off vs obs=prod-standard against I-2 observability tax budget."""
    denom = max(obs_off_rps, 1e-9)
    rps_delta_pct = ((obs_prod_rps - obs_off_rps) / denom) * 100.0
    rps_drop_pct = max(0.0, -rps_delta_pct)
    p99_delta_us = obs_prod_p99_us - obs_off_p99_us
    within = (rps_drop_pct <= max_rps_drop_pct) and (p99_delta_us <= max_p99_delta_us)
    return {
        "obs_tax_rps_delta_pct": round(rps_delta_pct, 4),
        "obs_tax_rps_drop_pct": round(rps_drop_pct, 4),
        "obs_tax_p99_us_delta": round(p99_delta_us, 3),
        "i2_max_rps_drop_pct": max_rps_drop_pct,
        "i2_max_p99_delta_us": max_p99_delta_us,
        "i2_within_budget": within,
    }



def verify_negative_input() -> bool:
    good = keyed_hmac_fnv32(b"kova-secret", b"POST:/v1/traces")
    tampered = keyed_hmac_fnv32(b"kova-secret", b"POST:/v1/traces:tampered")
    if good == tampered:
        return False
    bad_budget = evaluate_i2_observability_budget(10000.0, 5000.0, 200.0, 8000.0)
    return bad_budget["i2_within_budget"] is False


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T3 HTTP Gateway reference oracle.")
    parser.add_argument("--requests", type=int, default=256)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    res = compute_oracle(args.requests)
    if args.json:
        print(json.dumps(res, sort_keys=True))
    else:
        print(res["checksum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
