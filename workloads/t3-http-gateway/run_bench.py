#!/usr/bin/env python3
"""Cross-language runner, open-loop driver, and I-2 observability tax evaluator for T3 HTTP Gateway."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent
COMMON = ROOT.parent / "_common"
LANGS = ("kova", "rust", "go", "zig", "node")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import open_loop_loadgen as loadgen  # noqa: E402
import oracle as gw_oracle  # noqa: E402


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ELF_MOD = _load_mod(COMMON / "elf_sections.py", "t3_gw_elf_sections")


def exec_cache_dir() -> Path:
    cands: List[Path] = []
    if wroot := os.environ.get("BENCH_WORK_ROOT"):
        cands.append(Path(wroot) / "work" / "bin-cache")
    if os.environ.get("HOME"):
        cands.append(Path.home() / ".cache" / "kova-bench" / "bin-cache")
    cands.append(Path(tempfile.gettempdir()) / f"kova-bench-bin-cache-{os.getuid() if hasattr(os, 'getuid') else 0}")
    for c in cands:
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / f".probe_{os.getpid()}"
            probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            probe.chmod(0o755)
            ok = os.access(probe, os.X_OK)
            probe.unlink(missing_ok=True)
            if ok:
                return c
        except OSError:
            continue
    raise RuntimeError("No executable cache directory available")


def resolve_kova() -> Optional[str]:
    tag = os.environ.get("BENCH_TAG", "HEAD")
    wroot = os.environ.get("BENCH_WORK_ROOT")
    cands: List[str] = []
    if wroot:
        cands.extend([f"{wroot}/kova/{tag}/bin/kova", f"{wroot}/kova/{tag}/kova"])
    for var in ("KOVA_BIN", "KEEL_BIN"):
        if val := os.environ.get(var):
            cands.append(val)
    for c in cands:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return shutil.which("kova") or shutil.which("keelc")


def resolve_tool(lang: str, name: str) -> Optional[str]:
    if wroot := os.environ.get("BENCH_WORK_ROOT"):
        for p in (Path(wroot) / "toolchains" / lang / "bin" / name, Path(wroot) / "toolchains" / lang / name):
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    return shutil.which(name)


def build_target(lang: str, cache: Path, track: str) -> Tuple[List[str], Optional[Path]]:
    tag = os.environ.get("BENCH_TAG", "HEAD")
    if lang == "kova":
        kova = resolve_kova()
        if not kova:
            raise FileNotFoundError("kova compiler unavailable")
        src = ROOT / "kova" / "main.kova"
        out = cache / f"t3_http_gw_kova_{tag}"
        if not out.is_file() or src.stat().st_mtime > out.stat().st_mtime:
            kcache = cache / f"kova_cache_t3_gw_{tag}"
            kcache.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env["KOVA_CACHE_DIR"] = str(kcache)
            if env.get("TMPDIR", "/tmp") == "/tmp":
                env["TMPDIR"] = str(kcache)
            subprocess.run([kova, "build", str(src), "-O3", "-o", str(out)], env=env, check=True)
        return [str(out)], out
    if lang == "rust":
        rustc = resolve_tool("rust", "rustc")
        if not rustc:
            raise FileNotFoundError("rustc unavailable")
        src = ROOT / "rust" / "main.rs"
        out = cache / f"t3_http_gw_rust_{track}"
        if not out.is_file() or src.stat().st_mtime > out.stat().st_mtime:
            flags = ["--edition=2021", "-C", "opt-level=3"]
            if track == "safe-tuned":
                flags.extend(["-C", "codegen-units=1", "-C", "lto=thin"])
            subprocess.run([rustc, *flags, str(src), "-o", str(out)], check=True)
        return [str(out)], out
    if lang == "go":
        go = resolve_tool("go", "go")
        if not go:
            raise FileNotFoundError("go toolchain unavailable")
        src = ROOT / "go" / "main.go"
        out = cache / f"t3_http_gw_go_{track}"
        if not out.is_file() or src.stat().st_mtime > out.stat().st_mtime:
            env = os.environ.copy()
            env.update(CGO_ENABLED="0")
            flags = ["build", "-trimpath"]
            if track == "safe-tuned":
                flags.append("-ldflags=-s -w")
            subprocess.run([go, *flags, "-o", str(out), str(src)], env=env, check=True)
        return [str(out)], out
    if lang == "zig":
        zig = resolve_tool("zig", "zig")
        if not zig:
            raise FileNotFoundError("zig toolchain unavailable")
        src = ROOT / "zig" / "main.zig"
        out = cache / f"t3_http_gw_zig_{track}"
        if not out.is_file() or src.stat().st_mtime > out.stat().st_mtime:
            opt = "-OReleaseSmall" if track == "safe-tuned" else "-OReleaseFast"
            subprocess.run([zig, "build-exe", str(src), opt, f"-femit-bin={out}"], check=True)
        return [str(out)], out
    if lang == "node":
        node = resolve_tool("node", "node")
        if not node:
            raise FileNotFoundError("node unavailable")
        return [node, str(ROOT / "node" / "main.mjs")], None
    raise ValueError(f"unsupported language: {lang}")


def _wait_ready_port(port_file: Path, proc: subprocess.Popen[str], timeout_sec: float = 15.0) -> int:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if port_file.is_file():
            txt = port_file.read_text(encoding="utf-8").strip()
            if txt.isdigit() and int(txt) > 0:
                return int(txt)
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"gateway exited early ({proc.returncode}): {out}\n{err}")
        time.sleep(0.01)
    proc.kill()
    raise TimeoutError("timed out waiting for gateway ready.port")


def _run_server_phase(
    base_cmd: List[str],
    cache: Path,
    bind_host: str,
    connect_host: str,
    obs_mode: str,
    requests: int,
    conns: int,
    target_rps: int,
) -> Dict[str, object]:
    with tempfile.TemporaryDirectory(dir=str(cache)) as port_dir:
        port_file = Path(port_dir) / "ready.port"
        srv_cmd = [
            *base_cmd,
            "--host",
            bind_host,
            "--port",
            "0",
            "--obs",
            obs_mode,
            "--port-dir",
            port_dir,
        ]
        proc = subprocess.Popen(srv_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            port = _wait_ready_port(port_file, proc)
            stats = loadgen.run_open_loop_phase(
                host=connect_host,
                port=port,
                requests=requests,
                conns=conns,
                target_rps=target_rps,
                expected_obs_mode=obs_mode,
            )
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=2.0)
            return stats
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)


def run_ab_benchmark(
    lang: str,
    requests: int,
    conns: int,
    target_rps: int,
    track: str,
) -> Dict[str, object]:
    cache = exec_cache_dir()
    base_cmd, bin_path = build_target(lang, cache, track)

    # Support Stage B cross-VM COLLOCATED gVNIC topology when BENCH_GATEWAY_BIND_IP / BENCH_LOADGEN_IP is configured
    loadgen_ip = os.environ.get("BENCH_LOADGEN_IP", "").strip()
    bind_host = os.environ.get("BENCH_GATEWAY_BIND_IP", "0.0.0.0" if loadgen_ip else "127.0.0.1")
    connect_host = os.environ.get("BENCH_GATEWAY_TARGET_IP", "127.0.0.1")
    topology = "collocated-gvnic-2vm" if loadgen_ip else "loopback-single-vm"

    t_proc0 = time.perf_counter_ns()
    off_stats = _run_server_phase(base_cmd, cache, bind_host, connect_host, "off", requests, conns, target_rps)
    prod_stats = _run_server_phase(
        base_cmd, cache, bind_host, connect_host, "prod-standard", requests, conns, target_rps
    )
    proc_wall_ns = time.perf_counter_ns() - t_proc0

    if off_stats["checksum"] != prod_stats["checksum"]:
        raise RuntimeError(
            f"A/B checksum drift between obs=off ({off_stats['checksum']}) and obs=prod-standard ({prod_stats['checksum']})"
        )

    i2_eval = gw_oracle.evaluate_i2_observability_budget(
        obs_off_rps=float(off_stats["rps"]),
        obs_prod_rps=float(prod_stats["rps"]),
        obs_off_p99_us=float(off_stats["p99_us"]),
        obs_prod_p99_us=float(prod_stats["p99_us"]),
        max_rps_drop_pct=float(os.environ.get("BENCH_I2_MAX_RPS_DROP_PCT", "15.0")),
        max_p99_delta_us=float(os.environ.get("BENCH_I2_MAX_P99_DELTA_US", "2000.0")),
    )

    ru = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    rss_kib = int(ru // 1024) if platform.system() == "Darwin" else int(ru)
    sec = ELF_MOD.measure_binary(bin_path) if bin_path and bin_path.is_file() else {"text_bytes": 0, "bss_bytes": 0}

    checksum_str = str(off_stats["checksum"])
    return {
        "language": lang,
        "track": track,
        "impl_origin": "pure_native",
        "topology": topology,
        "driver": str(off_stats["driver"]),
        "requests_per_phase": requests,
        "conns": conns,
        "target_rps": target_rps,
        "wall_ns": int(off_stats["wall_ns"]) + int(prod_stats["wall_ns"]),
        "proc_wall_ns": proc_wall_ns,
        "max_rss_kib": rss_kib,
        "text_bytes": int(sec.get("text_bytes", 0)),
        "bss_bytes": int(sec.get("bss_bytes", 0)),
        "p50_us": float(prod_stats["p50_us"]),
        "p99_us": float(prod_stats["p99_us"]),
        "p999_us": float(prod_stats["p999_us"]),
        "obs_off": off_stats,
        "obs_prod_standard": prod_stats,
        **i2_eval,
        "checksum": checksum_str,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run T3 HTTP Gateway open-loop & I-2 observability tax benchmark.")
    parser.add_argument("--lang", choices=LANGS, required=True)
    parser.add_argument("--requests", type=int, default=int(os.environ.get("BENCH_T3_GW_REQUESTS", "192")))
    parser.add_argument("--conns", type=int, default=int(os.environ.get("BENCH_T3_GW_CONNS", "8")))
    parser.add_argument("--target-rps", type=int, default=int(os.environ.get("BENCH_T3_GW_RPS", "4000")))
    parser.add_argument("--track", default=os.environ.get("BENCH_TRACK", "idiomatic"))
    args = parser.parse_args(argv)

    oracle = gw_oracle.compute_oracle(args.requests)
    expected = str(oracle["checksum"])
    metrics = run_ab_benchmark(args.lang, args.requests, args.conns, args.target_rps, args.track)
    if metrics["checksum"] != expected:
        raise RuntimeError(f"T3 HTTP Gateway {args.lang} checksum mismatch: got {metrics['checksum']}, expected {expected}")

    if dest := os.environ.get("KOVA_BENCH_METRICS_JSON"):
        p = Path(dest)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print("METRICS " + json.dumps(metrics, sort_keys=True))
    print(metrics["checksum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
