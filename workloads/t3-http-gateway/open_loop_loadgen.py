#!/usr/bin/env python3
"""Open-loop Coordinated-Omission-free HTTP/1.1 + H2-frame load generator and oha 1.5.0 driver for T3 HTTP Gateway."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

import oracle as gw_oracle


def nearest_rank_quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(q * len(sorted_vals)) - 1))
    return float(sorted_vals[idx])


def compute_latency_quantiles_us(latencies_ns: Sequence[int]) -> Dict[str, float]:
    if not latencies_ns:
        return {"p50_us": 0.0, "p99_us": 0.0, "p999_us": 0.0, "max_us": 0.0}
    s = sorted(ns / 1000.0 for ns in latencies_ns)
    return {
        "p50_us": round(nearest_rank_quantile(s, 0.50), 3),
        "p99_us": round(nearest_rank_quantile(s, 0.99), 3),
        "p999_us": round(nearest_rank_quantile(s, 0.999), 3),
        "max_us": round(float(s[-1]), 3),
    }


def resolve_oha_bin() -> Optional[str]:
    if wroot := os.environ.get("BENCH_WORK_ROOT"):
        cand = Path(wroot) / "toolchains" / "oha" / "bin" / "oha"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("oha")


def run_oha_open_loop_probe(
    oha_bin: str,
    host: str,
    port: int,
    requests: int,
    conns: int,
    target_rps: int,
) -> Optional[Dict[str, float]]:
    """Drive external oha 1.5.0 with --latency-correction (open-loop Coordinated-Omission correction) when installed."""
    body, _, _ = gw_oracle.build_otlp_request(0)
    cmd = [
        oha_bin,
        "--no-tui",
        "--json",
        "-n",
        str(requests),
        "-c",
        str(conns),
        "-q",
        str(target_rps),
        "--latency-correction",
        "-m",
        "POST",
        "-H",
        f"Authorization: Bearer {gw_oracle.VALID_TOKEN}",
        "-H",
        "Content-Type: application/json",
        "-d",
        body,
        f"http://{host}:{port}/v1/otlp/traces",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    data = json.loads(proc.stdout)
    summary = data.get("summary", {})
    pcts = data.get("latencyPercentiles", {})
    return {
        "rps": float(summary.get("requestsPerSec", 0.0)),
        "p50_us": float(pcts.get("p50", 0.0)) * 1e6,
        "p99_us": float(pcts.get("p99", 0.0)) * 1e6,
        "p999_us": float(pcts.get("p99.9", pcts.get("p99", 0.0))) * 1e6,
    }


def _single_http(
    host: str,
    port: int,
    method: str,
    path: str,
    body: str = "",
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, str]:
    conn = http.client.HTTPConnection(host, port, timeout=10.0)
    try:
        conn.request(method, path, body=body.encode("utf-8") if body else None, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, raw
    finally:
        conn.close()


def build_open_loop_schedule_ns(start_ns: int, count: int, target_rps: int) -> List[int]:
    """Generate constant-rate open-loop scheduled send timestamps t_sched(i) = t_start + i * interval_ns."""
    interval_ns = max(1, int(1_000_000_000 // max(1, target_rps)))
    return [start_ns + i * interval_ns for i in range(count)]


def run_open_loop_phase(
    *,
    host: str,
    port: int,
    requests: int,
    conns: int,
    target_rps: int,
    expected_obs_mode: str,
) -> Dict[str, object]:
    """
    Execute preflight security checks + open-loop constant-rate paced gateway requests.
    Records Coordinated-Omission-free latency = completion_ns - scheduled_send_ns!
    """
    # 1. Health check
    st_h, body_h = _single_http(host, port, "GET", "/healthz")
    if st_h != 200:
        raise RuntimeError(f"healthz failed: {st_h} {body_h}")

    # 2. Preflight Auth rejection check (invalid token -> 401)
    sample_otlp, _, _ = gw_oracle.build_otlp_request(0)
    st_unauth, _ = _single_http(
        host,
        port,
        "POST",
        "/v1/otlp/traces",
        body=sample_otlp,
        headers={"Authorization": "Bearer invalid-token", "Content-Type": "application/json"},
    )
    if st_unauth != 401:
        raise RuntimeError(f"expected 401 for bad bearer token, got {st_unauth}")
    auth_rejected = 1

    # 3. Preflight malformed H2 frame rejection check (stream_id = 0 even -> 400)
    bad_h2_hex = "000004000000000000deadbeef"
    st_bad_h2, _ = _single_http(
        host,
        port,
        "POST",
        "/v1/h2-frame",
        body=bad_h2_hex,
        headers={"Authorization": f"Bearer {gw_oracle.VALID_TOKEN}", "Content-Type": "text/plain"},
    )
    if st_bad_h2 != 400:
        raise RuntimeError(f"expected 400 for malformed H2 frame, got {st_bad_h2}")
    bad_h2_rejected = 1

    # 4. Pre-build deterministic request corpus
    prepared: List[Tuple[int, str, str, int, int]] = []
    for i in range(requests):
        if (i % 3) != 2:
            body, exp_shard, exp_dg = gw_oracle.build_otlp_request(i)
            prepared.append((0, "/v1/otlp/traces", body, exp_shard, exp_dg))
        else:
            body, exp_sid, exp_dg = gw_oracle.build_h2_frame_request(i)
            prepared.append((1, "/v1/h2-frame", body, exp_sid, exp_dg))

    # 5. Open-loop constant-rate dispatch across persistent HTTP/1.1 keep-alive connections
    worker_count = max(1, min(conns, requests))
    start_ns = time.perf_counter_ns() + 2_000_000  # 2ms lead-in barrier
    schedule = build_open_loop_schedule_ns(start_ns, requests, target_rps)

    results: List[Optional[Tuple[int, int, int]]] = [None] * requests
    next_idx = 0
    idx_lock = threading.Lock()
    auth_hdr = f"Bearer {gw_oracle.VALID_TOKEN}"

    def worker() -> None:
        nonlocal next_idx
        conn = http.client.HTTPConnection(host, port, timeout=15.0)
        conn.connect()
        try:
            while True:
                with idx_lock:
                    if next_idx >= requests:
                        return
                    my_idx = next_idx
                    next_idx += 1

                sched_ns = schedule[my_idx]
                now = time.perf_counter_ns()
                if sched_ns > now:
                    time.sleep((sched_ns - now) / 1e9)

                kind, route, payload, exp_aux, exp_dg = prepared[my_idx]
                hdrs = {
                    "Authorization": auth_hdr,
                    "Connection": "keep-alive",
                    "Content-Type": "application/json" if kind == 0 else "text/plain",
                }
                conn.request("POST", route, body=payload.encode("utf-8"), headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                done_ns = time.perf_counter_ns()
                if resp.status != 200:
                    raise RuntimeError(f"request {my_idx} failed with status {resp.status}: {raw}")
                parsed = json.loads(raw)
                got_dg = int(parsed["digest"])
                got_aux = int(parsed["shard"]) if kind == 0 else int(parsed["stream"])
                if got_dg != exp_dg or got_aux != exp_aux:
                    raise RuntimeError(
                        f"response digest mismatch on req {my_idx}: got ({got_aux}, {got_dg}) vs ({exp_aux}, {exp_dg})"
                    )
                # Open-loop latency anchors to scheduled timestamp sched_ns, eliminating Coordinated Omission!
                open_loop_lat_ns = max(1, done_ns - sched_ns)
                results[my_idx] = (kind, got_aux, got_dg | (open_loop_lat_ns << 31))
        finally:
            conn.close()

    t_wall0 = time.perf_counter_ns()
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
        futs = [pool.submit(worker) for _ in range(worker_count)]
        for f in futs:
            f.result()
    wall_ns = max(1, time.perf_counter_ns() - t_wall0)

    latencies_ns: List[int] = []
    seq_digest = 0
    otlp_count = 0
    h2_count = 0
    for item in results:
        assert item is not None
        kind, aux, packed = item
        dg = packed & 0x7FFFFFFF
        lat_ns = packed >> 31
        latencies_ns.append(lat_ns)
        if kind == 0:
            otlp_count += 1
            seq_digest = gw_oracle.mix60(seq_digest, (dg << 4) | aux)
        else:
            h2_count += 1
            seq_digest = gw_oracle.mix60(seq_digest, (dg << 8) ^ aux)

    # Verify observability ring-buffer counter matches mode
    st_obs, body_obs = _single_http(host, port, "GET", "/obs/stats")
    if st_obs != 200:
        raise RuntimeError(f"GET /obs/stats failed: {st_obs}")
    obs_info = json.loads(body_obs)
    spans_recorded = int(obs_info.get("spans", 0))
    if expected_obs_mode == "off" and spans_recorded != 0:
        raise RuntimeError(f"obs=off recorded unexpected spans: {spans_recorded}")
    if expected_obs_mode == "prod-standard" and spans_recorded < requests:
        raise RuntimeError(f"obs=prod-standard recorded too few spans: {spans_recorded} < {requests}")

    # Optional external oha 1.5.0 open-loop driver pass when oha is present
    oha_bin = resolve_oha_bin()
    oha_stats = None
    if oha_bin:
        oha_stats = run_oha_open_loop_probe(oha_bin, host, port, requests, worker_count, target_rps)

    # Trigger graceful shutdown
    try:
        _single_http(host, port, "POST", "/admin/shutdown")
    except OSError:
        pass

    acc = 0
    for v in (
        requests,
        gw_oracle.EXPECTED_BEARER_MAC,
        auth_rejected,
        bad_h2_rejected,
        otlp_count,
        h2_count,
        seq_digest,
    ):
        acc = gw_oracle.mix60(acc, v)

    quantiles = compute_latency_quantiles_us(latencies_ns)
    achieved_rps = (requests * 1e9) / float(wall_ns)
    if oha_stats is not None and oha_stats["rps"] > 0:
        achieved_rps = oha_stats["rps"]
        quantiles["p50_us"] = round(oha_stats["p50_us"], 3)
        quantiles["p99_us"] = round(oha_stats["p99_us"], 3)
        quantiles["p999_us"] = round(oha_stats["p999_us"], 3)

    return {
        "obs_mode": expected_obs_mode,
        "requests": requests,
        "wall_ns": wall_ns,
        "rps": round(achieved_rps, 3),
        "spans_recorded": spans_recorded,
        "driver": "oha-1.5.0-open-loop" if oha_stats is not None else "python-open-loop-co-free",
        "checksum": acc,
        **quantiles,
    }
