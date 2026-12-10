#!/usr/bin/env python3
"""High-density idle connection + open-loop topic pub/sub fan-out harness for T3 C250K."""

from __future__ import annotations

import math
from pathlib import Path
import socket
import subprocess
import threading
import time
from typing import Dict, List, Sequence, Tuple

import oracle as fanout_oracle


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


def sample_pid_rss_kib(pid: int) -> int:
    """Read live physical VmRSS (in KiB) of the target server process."""
    proc_status = Path(f"/proc/{pid}/status")
    if proc_status.is_file():
        for line in proc_status.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1])
    res = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=False)
    txt = res.stdout.strip()
    return int(txt) if txt.isdigit() else 0


def compute_bytes_per_conn(baseline_rss_kib: int, peak_rss_after_conns_kib: int, conns: int) -> float:
    if conns <= 0:
        return 0.0
    delta_bytes = max(0, (peak_rss_after_conns_kib - baseline_rss_kib) * 1024)
    return round(delta_bytes / float(conns), 2)


def _open_line_socket(host: str, port: int) -> Tuple[socket.socket, object]:
    sock = socket.create_connection((host, port), timeout=15.0)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    reader = sock.makefile("r", encoding="utf-8", newline="\n")
    return sock, reader


def run_fanout_session(
    *,
    host: str,
    port: int,
    server_pid: int,
    conns: int,
    fanout_msgs: int,
    target_pub_rps: int,
) -> Dict[str, object]:
    active_subs = fanout_oracle.compute_active_subs(conns)
    subs_per_topic = active_subs // fanout_oracle.NUM_TOPICS
    idle_conns = conns - active_subs

    # 1. Sample server baseline physical RSS before opening benchmark connections
    time.sleep(0.02)
    baseline_rss_kib = sample_pid_rss_kib(server_pid)

    sub_sockets: List[Tuple[int, socket.socket, object]] = []
    idle_sockets: List[Tuple[socket.socket, object]] = []
    pub_sock = None
    pub_reader = None

    try:
        # 2. Connect active topic subscribers and confirm registration before PUB
        for s in range(active_subs):
            topic = s & 3
            sock, rdr = _open_line_socket(host, port)
            sock.sendall(f"SUB {topic}\n".encode("utf-8"))
            ack = rdr.readline().strip()
            if ack != f"OK SUB {topic}":
                raise RuntimeError(f"subscriber {s} expected 'OK SUB {topic}', got {ack!r}")
            sub_sockets.append((topic, sock, rdr))

        # 3. Connect and park high-density idle sockets
        for j in range(idle_conns):
            sock, rdr = _open_line_socket(host, port)
            sock.sendall(f"IDLE {j}\n".encode("utf-8"))
            ack = rdr.readline().strip()
            if ack != f"OK IDLE {j}":
                raise RuntimeError(f"idle conn {j} expected 'OK IDLE {j}', got {ack!r}")
            idle_sockets.append((sock, rdr))

        # 4. Sample server physical RSS while all `conns` sockets are open and resident
        time.sleep(0.02)
        peak_rss_after_conns_kib = max(baseline_rss_kib, sample_pid_rss_kib(server_pid))
        bytes_per_conn = compute_bytes_per_conn(baseline_rss_kib, peak_rss_after_conns_kib, conns)

        # 5. Spot-check liveness across sampled idle sockets
        ping_probes = min(4, idle_conns)
        ping_acc = 0
        for k in range(ping_probes):
            idx = (k * 7) % idle_conns
            seed = 1000 + k
            exp_pong = fanout_oracle.compute_ping_digest(seed)
            isock, irdr = idle_sockets[idx]
            isock.sendall(f"PING {seed}\n".encode("utf-8"))
            got = irdr.readline().strip()
            if got != f"PONG {exp_pong}":
                raise RuntimeError(f"idle PING mismatch on socket {idx}: got {got!r}, expected 'PONG {exp_pong}'")
            ping_acc = fanout_oracle.mix60(ping_acc, exp_pong)

        # 6. Prepare open-loop constant-rate PUB schedule across topics 0..3
        expected_by_topic: Dict[int, List[Tuple[int, int]]] = {0: [], 1: [], 2: [], 3: []}
        pub_plan: List[Tuple[int, int, int]] = []
        for seq in range(fanout_msgs):
            topic, seed, dg = fanout_oracle.compute_pub_message(seq)
            pub_plan.append((topic, seed, dg))
            expected_by_topic[topic].append((seq, dg))

        interval_ns = max(1, int(1_000_000_000 // max(1, target_pub_rps)))
        start_ns = time.perf_counter_ns() + 3_000_000  # 3ms barrier for subscriber threads
        sched_times = [start_ns + m * interval_ns for m in range(fanout_msgs)]

        sub_latencies: List[List[int]] = [[] for _ in range(active_subs)]
        sub_errors: List[BaseException] = []
        err_lock = threading.Lock()

        def sub_worker(sub_idx: int, topic: int, rdr) -> None:
            expected_list = expected_by_topic[topic]
            local_lats: List[int] = []
            try:
                for exp_seq, exp_dg in expected_list:
                    line = rdr.readline()
                    recv_ns = time.perf_counter_ns()
                    if not line:
                        raise RuntimeError(f"sub {sub_idx} EOF waiting for seq {exp_seq}")
                    parts = line.strip().split()
                    if len(parts) != 4 or parts[0] != "MSG":
                        raise RuntimeError(f"sub {sub_idx} malformed frame: {line!r}")
                    got_t, got_seq, got_dg = int(parts[1]), int(parts[2]), int(parts[3])
                    if (got_t, got_seq, got_dg) != (topic, exp_seq, exp_dg):
                        raise RuntimeError(
                            f"sub {sub_idx} frame mismatch: got {(got_t, got_seq, got_dg)} vs {(topic, exp_seq, exp_dg)}"
                        )
                    # Open-loop delivery latency relative to scheduled PUB timestamp!
                    local_lats.append(max(1, recv_ns - sched_times[exp_seq]))
                sub_latencies[sub_idx] = local_lats
            except BaseException as exc:  # noqa: BLE001
                with err_lock:
                    sub_errors.append(exc)

        threads = [
            threading.Thread(target=sub_worker, args=(idx, top, rdr), daemon=True)
            for idx, (top, _, rdr) in enumerate(sub_sockets)
        ]
        for t in threads:
            t.start()

        pub_sock, pub_reader = _open_line_socket(host, port)
        pub_acc = 0
        t_wall0 = time.perf_counter_ns()
        for seq, (topic, seed, exp_dg) in enumerate(pub_plan):
            target_ns = sched_times[seq]
            now = time.perf_counter_ns()
            if target_ns > now:
                time.sleep((target_ns - now) / 1e9)
            pub_sock.sendall(f"PUB {topic} {seq} {seed}\n".encode("utf-8"))
            ack = pub_reader.readline().strip()
            if ack != f"ACK {seq} {exp_dg}":
                raise RuntimeError(f"PUB {seq} expected 'ACK {seq} {exp_dg}', got {ack!r}")
            pub_acc = fanout_oracle.mix60(pub_acc, (exp_dg << 4) | topic)

        for t in threads:
            t.join(timeout=15.0)
            if t.is_alive():
                raise TimeoutError("timed out waiting for fan-out subscriber delivery")
        wall_ns = max(1, time.perf_counter_ns() - t_wall0)

        if sub_errors:
            raise RuntimeError(f"subscriber fan-out verification failed: {sub_errors[0]}")

        all_delivery_lats_ns = [lat for sub_list in sub_latencies for lat in sub_list]
        total_deliveries = len(all_delivery_lats_ns)
        if total_deliveries != fanout_msgs * subs_per_topic:
            raise RuntimeError(f"expected {fanout_msgs * subs_per_topic} deliveries, got {total_deliveries}")

        # 7. Close idle sockets cleanly, then trigger server SHUTDOWN
        for sock, rdr in idle_sockets:
            try:
                rdr.close()
                sock.close()
            except OSError:
                pass
        idle_sockets.clear()

        pub_sock.sendall(b"SHUTDOWN\n")
        _ = pub_reader.readline()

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
            acc = fanout_oracle.mix60(acc, v)

        quantiles = compute_latency_quantiles_us(all_delivery_lats_ns)
        return {
            "conns": conns,
            "active_subs": active_subs,
            "idle_conns": idle_conns,
            "fanout_msgs": fanout_msgs,
            "total_deliveries": total_deliveries,
            "baseline_rss_kib": baseline_rss_kib,
            "peak_rss_after_conns_kib": peak_rss_after_conns_kib,
            "bytes_per_conn": bytes_per_conn,
            "fanout_wall_ns": wall_ns,
            "deliveries_per_sec": round((total_deliveries * 1e9) / float(wall_ns), 2),
            **quantiles,
            "checksum": acc,
        }
    finally:
        if pub_reader is not None:
            try:
                pub_reader.close()
            except OSError:
                pass
        if pub_sock is not None:
            try:
                pub_sock.close()
            except OSError:
                pass
        for _, sock, rdr in sub_sockets:
            try:
                rdr.close()
                sock.close()
            except OSError:
                pass
        for sock, rdr in idle_sockets:
            try:
                rdr.close()
                sock.close()
            except OSError:
                pass
