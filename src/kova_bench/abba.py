"""Co-scheduled mirror-symmetric ABBA schedule generator and isolated runner."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
import platform
import re
from pathlib import Path
import re
import subprocess
import time
from typing import Dict, List, Optional, Sequence


@dataclass
class SampleRecord:
    shard: str
    target: str
    track: str
    pair_index: int
    leg: str
    wall_ns: int
    max_rss_kib: int
    alloc_count: Optional[int] = None
    alloc_bytes: Optional[int] = None
    text_bytes: Optional[int] = None
    bss_bytes: Optional[int] = None
    checksum: str = ""


def resolve_workload_dir(workloads_root: Path, shard: str) -> Path:
    """Map an arch-qualified shard ID (e.g. t0-compiler-build-x86_64) to its workload directory."""
    direct = workloads_root / shard
    if direct.is_dir():
        return direct
    stripped = re.sub(r"-(x86_64|aarch64|arm64|amd64)$", "", shard)
    return workloads_root / stripped


def build_candidates(
    langs: Sequence[str],
    anchor_base: str,
    anchor_prev: str,
    head_tag: str,
) -> List[str]:
    """Expand requested languages into distinct benchmark targets including Kova anchors."""
    seen: List[str] = []

    def add(item: str) -> None:
        if item and item not in seen:
            seen.append(item)

    if "kova" in langs:
        add(f"kova:{anchor_base}")
        if anchor_prev and anchor_prev != anchor_base:
            add(f"kova:{anchor_prev}")
        add(f"kova:{head_tag}")

    for lang in langs:
        if lang != "kova":
            add(lang)
    return seen


def generate_abba_schedule(candidates: Sequence[str], rounds: int) -> List[tuple[int, str, str]]:
    """Generate mirror-symmetric ABBA execution tuples (pair_index, leg, target)."""
    if not candidates:
        raise ValueError("Candidate target list must not be empty")
    if rounds < 1:
        raise ValueError("rounds must be >= 1")

    n = len(candidates)
    schedule: List[tuple[int, str, str]] = []
    full_pairs = rounds // 2

    for p in range(full_pairs):
        shift = p % n
        forward = list(candidates[shift:]) + list(candidates[:shift])
        backward = list(reversed(forward))
        for target in forward:
            schedule.append((p, "A", target))
        for target in backward:
            schedule.append((p, "B", target))

    if rounds % 2 == 1:
        shift = full_pairs % n
        tail = list(candidates[shift:]) + list(candidates[:shift])
        for target in tail:
            schedule.append((full_pairs, "A", target))

    return schedule


def run_isolated_target(
    *,
    work_root: Path,
    shard: str,
    target: str,
    track: str,
    pair_index: int,
    leg: str,
    loadgen_ip: str = "",
) -> SampleRecord:
    """Invoke a single target in a fresh child process and collect timing + RSS."""
    lang, _, tag = target.partition(":")
    wdir = resolve_workload_dir(work_root / "suite" / "workloads", shard)
    runner_script = wdir / f"run_{lang}.sh"
    metrics_file = work_root / "work" / f"metrics_{shard}_{pair_index}_{leg}_{lang}.json"
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.unlink(missing_ok=True)

    env = os.environ.copy()
    env.update(
        {
            "BENCH_WORK_ROOT": str(work_root),
            "BENCH_SHARD": shard,
            "BENCH_LANG": lang,
            "BENCH_TAG": tag or "pinned",
            "BENCH_TRACK": track,
            "BENCH_LOADGEN_IP": loadgen_ip,
            "KOVA_BENCH_METRICS_JSON": str(metrics_file),
        }
    )

    if runner_script.is_file():
        cmd = ["/usr/bin/env", "bash", str(runner_script)]
    else:
        cmd = ["python3", "-c", "import hashlib; print(hashlib.sha256(b'kova-probe').hexdigest()[:16])"]

    sys_time = Path("/usr/bin/time")
    rss_file = work_root / "work" / f"rss_{os.getpid()}.txt"
    sys_name = platform.system()
    use_gnu_time = sys_name == "Linux" and sys_time.is_file()
    use_bsd_time = sys_name == "Darwin" and sys_time.is_file()
    if use_gnu_time:
        full_cmd = [str(sys_time), "-f", "%M", "-o", str(rss_file), *cmd]
    elif use_bsd_time:
        full_cmd = [str(sys_time), "-l", *cmd]
    else:
        full_cmd = cmd

    t0 = time.perf_counter_ns()
    proc = subprocess.run(full_cmd, env=env, check=True, text=True, capture_output=True)
    wall_ns = time.perf_counter_ns() - t0

    max_rss_kib = 0
    if use_gnu_time and rss_file.is_file():
        try:
            max_rss_kib = int(rss_file.read_text(encoding="utf-8").strip().splitlines()[-1])
        except (ValueError, IndexError):
            max_rss_kib = 0
        rss_file.unlink(missing_ok=True)
    elif use_bsd_time and proc.stderr:
        m_rss = re.search(r"(\d+)\s+maximum resident set size", proc.stderr)
        if m_rss:
            max_rss_kib = int(m_rss.group(1)) // 1024

    det: Dict[str, int] = {}
    if metrics_file.is_file():
        det = json.loads(metrics_file.read_text(encoding="utf-8"))
        wall_ns = int(det.get("wall_ns", wall_ns))
        max_rss_kib = int(det.get("max_rss_kib", max_rss_kib))
        metrics_file.unlink(missing_ok=True)

    checksum = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "ok"

    return SampleRecord(
        shard=shard,
        target=target,
        track=track,
        pair_index=pair_index,
        leg=leg,
        wall_ns=wall_ns,
        max_rss_kib=max_rss_kib,
        alloc_count=det.get("alloc_count"),
        alloc_bytes=det.get("alloc_bytes"),
        text_bytes=det.get("text_bytes"),
        bss_bytes=det.get("bss_bytes"),
        checksum=checksum,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Execute ABBA interleaved shard samples.")
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--shard", required=True)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--langs", default="kova")
    parser.add_argument("--anchor-base", default="v0.4.3")
    parser.add_argument("--anchor-prev", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--track", default="idiomatic")
    parser.add_argument("--loadgen-ip", default="")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    candidates = build_candidates(langs, args.anchor_base, args.anchor_prev, args.head)

    for target in candidates:
        run_isolated_target(
            work_root=args.work_root,
            shard=args.shard,
            target=target,
            track=args.track,
            pair_index=-1,
            leg="warmup",
            loadgen_ip=args.loadgen_ip,
        )

    schedule = generate_abba_schedule(candidates, args.rounds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as out:
        for pair_idx, leg, target in schedule:
            rec = run_isolated_target(
                work_root=args.work_root,
                shard=args.shard,
                target=target,
                track=args.track,
                pair_index=pair_idx,
                leg=leg,
                loadgen_ip=args.loadgen_ip,
            )
            out.write(json.dumps(asdict(rec), sort_keys=True) + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
