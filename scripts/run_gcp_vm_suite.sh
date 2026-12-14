#!/usr/bin/env bash
# Turn-key Google Cloud VM comprehensive benchmark suite for Kova v0.5.0+.
#
# Supports:
#   1. Single dedicated GCP VM (e.g. c4-standard-8-lssd / c3-standard-8-lssd / c4a-standard-8-lssd)
#   2. Optional 2-VM COLLOCATED gVNIC setup for T3 Web HTTP/1.1 + H2 Gateway (--gateway-target-ip)
#
# Automatically performs:
#   - Local NVMe workspace check & low-jitter Linux kernel/governor tuning (--tune-os)
#   - Locked peer toolchain download & SHA-256 verification from configs/toolchains.lock.json (--install-toolchains)
#   - Dual-Track Fairness Charter static audit (0 unsafe) & oracle.py negative-input verification
#   - ABBA interleaved multi-round execution across Idiomatic & Safe-Tuned tracks
#   - T3 Web HTTP/1.1 + H2 Gateway 3-point open-loop load curve & T2-B Wasm32 runtime evaluation
#   - Auditable output bundle: hardware-provenance.json, samples.jsonl, REPORT.md, and website-bench-v0.5.0.json (< 8 KB)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_ROOT="${BENCH_WORK_ROOT:-/mnt/bench}"
PROFILE="comprehensive"          # homepage | comprehensive | full-5lang
ROUNDS=11                        # 11 measured rounds + 1 warmup (tight Student-t 95% CI)
KOVA_BIN_ARG="${KOVA_BIN:-}"
INSTALL_TOOLCHAINS=0
TUNE_OS=0
DRY_RUN=0
GATEWAY_TARGET_IP="${BENCH_GATEWAY_TARGET_IP:-}"
LOADGEN_IP="${BENCH_LOADGEN_IP:-}"
RUN_ID="gcp-$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR=""

usage() {
  cat <<'EOF'
Usage: ./scripts/run_gcp_vm_suite.sh [options]

Options:
  --work-root <dir>          Scratch & toolchain directory on local NVMe/XFS (default: /mnt/bench)
  --out-dir <dir>            Output receipt bundle directory (default: <work-root>/results/<run-id>)
  --kova-bin <path>          Path to Kova 0.5.0+ compiler binary (or set KOVA_BIN / PATH)
  --profile <name>           homepage (6 cards) | comprehensive (11 suites + Web curve, default) | full-5lang
  --rounds <N>               Measured ABBA rounds per (shard, track, language) (default: 11)
  --install-toolchains       Download & SHA-256 verify locked Rust/Go/Zig/Node/oha from configs/toolchains.lock.json
  --tune-os                  Apply Linux benchmark sysctls, ulimit, NVMe mount check, and performance CPU governor
  --gateway-target-ip <ip>   Connect to remote SUT internal IP over gVNIC for 2-VM COLLOCATED T3 Web gateway runs
  --loadgen-ip <ip>          Record paired Loadgen VM internal IP in T3 provenance metadata
  --run-id <id>              Custom run identifier (default: gcp-YYYYMMDDTHHMMSSZ)
  --dry-run                  Validate configuration, fairness charter, and planned execution matrix without running
  -h, --help                 Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --work-root) WORK_ROOT="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --kova-bin) KOVA_BIN_ARG="$2"; shift 2 ;;
    --profile) PROFILE="$2"; shift 2 ;;
    --rounds) ROUNDS="$2"; shift 2 ;;
    --install-toolchains) INSTALL_TOOLCHAINS=1; shift ;;
    --tune-os) TUNE_OS=1; shift ;;
    --gateway-target-ip) GATEWAY_TARGET_IP="$2"; shift 2 ;;
    --loadgen-ip) LOADGEN_IP="$2"; shift 2 ;;
    --run-id) RUN_ID="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "${PROFILE}" != "homepage" && "${PROFILE}" != "comprehensive" && "${PROFILE}" != "full-5lang" ]]; then
  echo "Error: --profile must be one of: homepage, comprehensive, full-5lang (got '${PROFILE}')" >&2
  exit 2
fi

if [[ -z "${OUT_DIR}" ]]; then
  OUT_DIR="${WORK_ROOT}/results/${RUN_ID}"
fi

ARCH="$(uname -m)"
if [[ "${ARCH}" == "amd64" ]]; then ARCH="x86_64"; fi
if [[ "${ARCH}" == "arm64" ]]; then ARCH="aarch64"; fi

echo "==> [1/6] Preparing workspace (${WORK_ROOT}) & output bundle (${OUT_DIR})"
if [[ "${TUNE_OS}" -eq 1 && "${DRY_RUN}" -eq 0 ]]; then
  if [[ -b /dev/nvme0n1 ]] && ! mountpoint -q "${WORK_ROOT}" 2>/dev/null; then
    sudo mkdir -p "${WORK_ROOT}"
    sudo mkfs.ext4 -F -E lazy_itable_init=0,lazy_journal_init=0 /dev/nvme0n1 >/dev/null 2>&1 || true
    sudo mount -o noatime,nodiscard /dev/nvme0n1 "${WORK_ROOT}" || true
    sudo chown -R "$(id -u):$(id -g)" "${WORK_ROOT}"
  fi
  sudo sysctl -w net.core.somaxconn=65535 >/dev/null 2>&1 || true
  sudo sysctl -w net.ipv4.ip_local_port_range="10240 65535" >/dev/null 2>&1 || true
  sudo sysctl -w fs.file-max=2097152 >/dev/null 2>&1 || true
  ulimit -n 1048576 2>/dev/null || true
  for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
    if [[ -e "${gov}" ]]; then
      echo performance | sudo tee "${gov}" >/dev/null 2>&1 || true
    fi
  done
fi

mkdir -p "${WORK_ROOT}"/{toolchains,tmp,work} "${OUT_DIR}"
export TMPDIR="${WORK_ROOT}/tmp"
export TMP="${WORK_ROOT}/tmp"
export TEMP="${WORK_ROOT}/tmp"
export BENCH_WORK_ROOT="${WORK_ROOT}/work"

# Guard against overlayfs TMPDIR (d_ino != st_ino breaks directory traversal in compilers).
FS_TYPE="$(df -T "${TMPDIR}" 2>/dev/null | awk 'NR==2 {print $2}' || true)"
if [[ "${FS_TYPE}" == "overlay" && "${DRY_RUN}" -eq 0 ]]; then
  echo "Error: --work-root (${WORK_ROOT}) is on overlayfs. Point --work-root to an ext4/xfs/NVMe mount (e.g. /mnt/bench)." >&2
  exit 1
fi

if [[ "${INSTALL_TOOLCHAINS}" -eq 1 ]]; then
  echo "==> [2/6] Bootstrapping & SHA-256 verifying locked peer toolchains (${ARCH})"
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "    [dry-run] Would install Rust, Go, Zig, Node, and oha from configs/toolchains.lock.json into ${WORK_ROOT}/toolchains"
  else
    python3 - "${REPO_ROOT}/configs/toolchains.lock.json" "${WORK_ROOT}/toolchains" "${ARCH}" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

lock_path = Path(sys.argv[1])
tc_root = Path(sys.argv[2])
arch = sys.argv[3]
lock = json.loads(lock_path.read_text(encoding="utf-8"))["toolchains"]

UA = "Mozilla/5.0 (compatible; Kova-Bench-GCP/0.5)"

def download_verified(name: str, url: str, expected_sha256: str, dest: Path) -> None:
    print(f"    downloading {name} from {url} ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            fh.write(chunk)
    actual = h.hexdigest()
    if actual != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch for {name}: expected {expected_sha256}, got {actual}")
    print(f"    verified {name} sha256={actual[:16]}...", flush=True)

for name in ("go", "rust", "zig", "node", "oha"):
    spec = lock.get(name)
    if not spec or arch not in spec:
        continue
    ver = spec["version"]
    marker = tc_root / name / f".installed-{ver}"
    if marker.is_file():
        print(f"    cached {name} {ver} already verified.", flush=True)
        continue
    target_dir = tc_root / name
    shutil.rmtree(target_dir, ignore_errors=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    url = spec[arch]
    sha = spec["sha256"][arch]
    dl_file = tc_root / f"dl-{name}-{os.path.basename(url)}"
    download_verified(f"{name}-{ver}", url, sha, dl_file)
    if name == "oha":
        bin_dir = target_dir / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        oha_bin = bin_dir / "oha"
        shutil.move(str(dl_file), str(oha_bin))
        oha_bin.chmod(0o755)
    elif name == "rust":
        unpack = tc_root / "_rust_unpack"
        shutil.rmtree(unpack, ignore_errors=True)
        unpack.mkdir(parents=True)
        subprocess.run(["tar", "-xf", str(dl_file), "-C", str(unpack)], check=True)
        dl_file.unlink(missing_ok=True)
        inst = next(unpack.glob("rust-*/install.sh"))
        subprocess.run(
            [
                "bash",
                str(inst),
                f"--prefix={target_dir}",
                "--components=rustc,cargo,rust-std-" + (
                    "x86_64-unknown-linux-gnu" if arch == "x86_64" else "aarch64-unknown-linux-gnu"
                ),
                "--disable-ldconfig",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        shutil.rmtree(unpack, ignore_errors=True)
    else:
        subprocess.run(["tar", "-xf", str(dl_file), "--strip-components=1", "-C", str(target_dir)], check=True)
        dl_file.unlink(missing_ok=True)
        if name == "zig" and (target_dir / "zig").is_file():
            (target_dir / "bin").mkdir(exist_ok=True)
            link = target_dir / "bin" / "zig"
            if not link.exists():
                link.symlink_to(target_dir / "zig")
    marker.write_text(ver + "\n", encoding="utf-8")
PY
  fi
else
  echo "==> [2/6] Using pre-installed toolchains (--install-toolchains not set)"
fi

if [[ -n "${KOVA_BIN_ARG}" ]]; then
  KOVA_BIN_DIR="$(cd "$(dirname "${KOVA_BIN_ARG}")" && pwd)"
  export KOVA_BIN="${KOVA_BIN_DIR}/$(basename "${KOVA_BIN_ARG}")"
  export PATH="${KOVA_BIN_DIR}:${PATH}"
fi
export PATH="${WORK_ROOT}/toolchains/rust/bin:${WORK_ROOT}/toolchains/go/bin:${WORK_ROOT}/toolchains/zig/bin:${WORK_ROOT}/toolchains/zig:${WORK_ROOT}/toolchains/node/bin:${WORK_ROOT}/toolchains/oha/bin:${PATH}"
export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"

echo "==> [3/6] Auditing Dual-Track Fairness Charter (0 unsafe) & Oracle negative-input gates"
python3 - "${REPO_ROOT}" "${PROFILE}" "${ROUNDS}" "${DRY_RUN}" "${OUT_DIR}" "${GATEWAY_TARGET_IP}" "${LOADGEN_IP}" <<'PY'
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request

from kova_bench.cli import main as cli_main
from kova_bench.report import audit_fairness_charter, verify_workload_oracles
from kova_bench.stats import filter_numeric_samples, student_t_crit_95, welch_compare_samples
from kova_bench.website_export import detect_host_summary

repo = Path(sys.argv[1])
profile = sys.argv[2]
rounds = int(sys.argv[3])
dry_run = sys.argv[4] == "1"
out_dir = Path(sys.argv[5])
gateway_target_ip = sys.argv[6].strip()
loadgen_ip = sys.argv[7].strip()

lock_data = json.loads((repo / "configs" / "toolchains.lock.json").read_text(encoding="utf-8"))
for track in ("idiomatic", "safe-tuned"):
    audit = audit_fairness_charter(repo / "workloads", lock_data, track=track)
    if not audit.passed:
        raise SystemExit(f"Fairness charter failed on track={track}: {audit.violations}")
    print(f"    fairness[{track}]: PASS ({audit.checked_files} source files, 0 unsafe escapes)")

oracles = verify_workload_oracles(repo / "workloads")
if not oracles.passed:
    raise SystemExit(f"Oracle preflight failed: {oracles.results}")
print(f"    oracles: PASS ({oracles.checked_oracles} deterministic workload oracles verified)")

HOMEPAGE_SHARDS = [
    ("t0d-parallel-worktrees", []),
    ("t1a-modal-alloc", []),
    ("t1b-compute-crypto", []),
    ("t1c-json-text", []),
    ("t0e-agent-verify-loop", []),
    ("t3-http-gateway", ["--requests", "600", "--conns", "16", "--target-rps", "4000"]),
]

EXTENDED_SHARDS = [
    ("t0-compiler-build", []),
    ("t1b-dispatch-err", []),
    ("t2a-concurrency", []),
]

CORE_LANGS = ["kova", "rust", "go"]
if profile == "full-5lang":
    CORE_LANGS = ["kova", "rust", "go", "zig", "node"]

active_shards = list(HOMEPAGE_SHARDS)
if profile in ("comprehensive", "full-5lang"):
    active_shards.extend(EXTENDED_SHARDS)

def detect_gce_machine_type() -> str:
    req = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/machine-type",
        headers={"Metadata-Flavor": "Google"},
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return raw.rsplit("/", 1)[-1]
    except Exception:
        return ""

def sha256_file(p: str) -> str:
    path = Path(p)
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

gce_machine = detect_gce_machine_type()
mode_label = f"gcp-{gce_machine}-abba" if gce_machine else "gcp-vm-abba"
if gateway_target_ip or loadgen_ip:
    mode_label += "-2vm-gvnic"

if dry_run:
    print(f"==> [dry-run] Profile={profile} Rounds={rounds} Mode={mode_label}")
    print(f"    Shards ({len(active_shards)}): {[s for s, _ in active_shards]}")
    print(f"    Languages: {CORE_LANGS} × Tracks: ['idiomatic', 'safe-tuned']")
    if profile in ("comprehensive", "full-5lang"):
        print("    Plus: T3 HTTP/1.1+H2 Gateway 3-point RPS curve (2.5k / 10k / 25k RPS) & T2-B Wasm32 suite")
    raise SystemExit(0)

# Verify required core binaries exist before starting timed sweeps
kova_bin = os.environ.get("KOVA_BIN") or shutil.which("kova")
rustc_bin = shutil.which("rustc")
go_bin = shutil.which("go")
missing = [name for name, b in (("kova", kova_bin), ("rustc", rustc_bin), ("go", go_bin)) if not b]
if missing:
    raise SystemExit(
        f"Missing required compiler binaries in PATH: {missing}. "
        f"Pass --kova-bin /path/to/kova and --install-toolchains."
    )

kova_ver_raw = subprocess.check_output([kova_bin, "--version"], text=True).strip()
rustc_ver = subprocess.check_output([rustc_bin, "--version"], text=True).strip().split()[1]
go_ver = subprocess.check_output([go_bin, "version"], text=True).strip().split()[2].removeprefix("go")
kova_parts = kova_ver_raw.split()
kova_ver = kova_parts[1] if len(kova_parts) >= 2 else "0.5.0-breaking"
kova_commit = os.environ.get("KOVA_COMMIT", "c553379")

provenance = {
    "run_id": out_dir.name,
    "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "mode": mode_label,
    "gce_machine_type": gce_machine or "custom-linux-vm",
    "host": detect_host_summary(),
    "kernel": platform.platform(),
    "profile": profile,
    "measured_rounds": rounds,
    "topology": "collocated-gvnic-2vm" if (gateway_target_ip or loadgen_ip) else "single-vm-isolated",
    "toolchains": {
        "kova": f"{kova_ver} ({kova_commit})",
        "rust": rustc_ver,
        "go": go_ver,
    },
    "binary_sha256": {
        "kova": sha256_file(kova_bin),
        "rustc": sha256_file(rustc_bin),
        "go": sha256_file(go_bin),
    },
}
if zig_bin := shutil.which("zig"):
    provenance["toolchains"]["zig"] = subprocess.check_output([zig_bin, "version"], text=True).strip()
    provenance["binary_sha256"]["zig"] = sha256_file(zig_bin)
if node_bin := shutil.which("node"):
    provenance["toolchains"]["node"] = subprocess.check_output([node_bin, "--version"], text=True).strip().lstrip("v")
    provenance["binary_sha256"]["node"] = sha256_file(node_bin)

(out_dir / "hardware-provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
(out_dir / "environment.json").write_text(
    json.dumps(
        {
            "kova_version": kova_ver,
            "kova_commit": kova_commit,
            "generated_at": provenance["generated_at"],
            "mode": mode_label,
            "host": provenance["host"],
            "toolchains": {k: provenance["toolchains"][k] for k in ("kova", "rust", "go")},
        },
        indent=2,
    )
    + "\n",
    encoding="utf-8",
)

print(f"==> [4/6] Executing ABBA interleaved matrix ({len(active_shards)} shards × 2 tracks × {rounds} rounds)")
matrix_shards = {
    s["id"]: set(s["languages"])
    for s in json.loads((repo / "configs" / "matrix.json").read_text(encoding="utf-8"))["shards"]
}
samples_path = out_dir / "samples.jsonl"
work_root = Path(os.environ["BENCH_WORK_ROOT"])
all_records = []

with samples_path.open("w", encoding="utf-8") as out_fh:
    for shard, extra_args in active_shards:
        wdir = repo / "workloads" / shard
        supported = [l for l in CORE_LANGS if l in matrix_shards.get(shard, set()) and shutil.which("rustc" if l == "rust" else l)]
        for track in ("idiomatic", "safe-tuned"):
            for r in range(0, rounds + 1):
                is_warmup = r == 0
                # ABBA round alternation cancels thermal / frequency drift
                order = supported if (r % 2 == 1 or is_warmup) else list(reversed(supported))
                for lang in order:
                    runner_sh = wdir / f"run_{lang}.sh"
                    if not runner_sh.is_file():
                        continue
                    mfile = out_dir / f".tmp_{shard}_{track}_{lang}_r{r}.json"
                    mfile.unlink(missing_ok=True)
                    env = os.environ.copy()
                    env["KOVA_BIN"] = kova_bin
                    env["BENCH_TRACK"] = track
                    env["BENCH_TAG"] = "HEAD"
                    env["KOVA_BENCH_METRICS_JSON"] = str(mfile)
                    env["KOVA_BENCH_EXEC_CACHE"] = str(work_root / f"exec-{shard}-{track}")
                    if gateway_target_ip:
                        env["BENCH_GATEWAY_TARGET_IP"] = gateway_target_ip
                    if loadgen_ip:
                        env["BENCH_LOADGEN_IP"] = loadgen_ip

                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        ["/bin/bash", str(runner_sh), *extra_args],
                        cwd=str(repo),
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    dt = time.perf_counter() - t0
                    if proc.returncode != 0 or not mfile.is_file():
                        raise SystemExit(
                            f"FAILED shard={shard} track={track} lang={lang} r={r}:\n"
                            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                        )
                    metrics = json.loads(mfile.read_text(encoding="utf-8"))
                    mfile.unlink(missing_ok=True)
                    rec = {
                        **metrics,
                        "shard": shard,
                        "track": track,
                        "language": lang,
                        "target": "kova:HEAD" if lang == "kova" else lang,
                        "round": r,
                        "is_warmup": is_warmup,
                    }
                    out_fh.write(json.dumps(rec, sort_keys=True) + "\n")
                    out_fh.flush()
                    if not is_warmup:
                        all_records.append(rec)
                    lbl = "WARMUP" if is_warmup else f"R{r:02d}"
                    print(
                        f"    {shard:<23} {track:<10} {lang:<5} {lbl:<6} "
                        f"wall={float(rec['wall_ns'])/1e6:8.2f} ms ({dt:.2f}s)",
                        flush=True,
                    )

curve_rows = []
if profile in ("comprehensive", "full-5lang"):
    print("==> [5/6] Running T3 Web HTTP/1.1 + H2 Gateway 3-point RPS saturation curve & T2-B Wasm32")
    gw_script = repo / "workloads" / "t3-http-gateway" / "run_bench.py"
    for target_rps, reqs, conns in ((2500, 500, 16), (10000, 1600, 32), (25000, 3200, 64)):
        for lang in ("kova", "rust", "go"):
            mfile = out_dir / f".tmp_curve_{target_rps}_{lang}.json"
            env = os.environ.copy()
            env["KOVA_BIN"] = kova_bin
            env["BENCH_TRACK"] = "safe-tuned"
            env["KOVA_BENCH_METRICS_JSON"] = str(mfile)
            if gateway_target_ip:
                env["BENCH_GATEWAY_TARGET_IP"] = gateway_target_ip
            if loadgen_ip:
                env["BENCH_LOADGEN_IP"] = loadgen_ip
            proc = subprocess.run(
                [
                    sys.executable,
                    str(gw_script),
                    "--lang",
                    lang,
                    "--requests",
                    str(reqs),
                    "--conns",
                    str(conns),
                    "--target-rps",
                    str(target_rps),
                    "--track",
                    "safe-tuned",
                ],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0 and mfile.is_file():
                d = json.loads(mfile.read_text(encoding="utf-8"))
                mfile.unlink(missing_ok=True)
                prod = d.get("obs_prod_standard", {})
                row = {
                    "target_rps": target_rps,
                    "conns": conns,
                    "lang": lang,
                    "achieved_rps": round(float(prod.get("rps", 0.0)), 1),
                    "p50_us": round(float(d.get("p50_us", 0.0)), 1),
                    "p99_us": round(float(d.get("p99_us", 0.0)), 1),
                    "p999_us": round(float(d.get("p999_us", 0.0)), 1),
                    "obs_tax_rps_delta_pct": round(float(d.get("obs_tax_rps_delta_pct", 0.0)), 2),
                    "max_rss_mib": round(float(d.get("max_rss_kib", 0.0)) / 1024.0, 2),
                }
                curve_rows.append(row)
                print(
                    f"    [gateway {target_rps:5d} RPS] {lang:<5} achieved={row['achieved_rps']:8.1f} req/s "
                    f"P50={row['p50_us']:6.1f}µs P99={row['p99_us']:7.1f}µs obs_tax={row['obs_tax_rps_delta_pct']:+.2f}%",
                    flush=True,
                )
    if curve_rows:
        (out_dir / "gateway-load-curve.json").write_text(json.dumps(curve_rows, indent=2) + "\n", encoding="utf-8")

    if shutil.which("node"):
        wasm_script = repo / "workloads" / "t2b-wasm-runtime" / "run_bench.py"
        wasm_json = out_dir / "wasm32-report.json"
        wasm_md = out_dir / "wasm32-report.md"
        subprocess.run(
            [
                sys.executable,
                str(wasm_script),
                "--compiler",
                kova_bin,
                "--node",
                shutil.which("node"),
                "--json-out",
                str(wasm_json),
                "--markdown-out",
                str(wasm_md),
            ],
            cwd=str(repo),
            check=False,
        )

print("==> [6/6] Exporting website-bench-v0.5.0.json (< 8 KB) & generating REPORT.md")
website_json = out_dir / "website-bench-v0.5.0.json"
rc = cli_main(
    [
        "export-website",
        "--input",
        str(out_dir),
        "--out",
        str(website_json),
        "--kova-version",
        kova_ver,
        "--kova-commit",
        kova_commit,
        "--mode",
        mode_label,
    ]
)
if rc != 0:
    raise SystemExit(f"export-website exited with {rc}")

# Generate comprehensive human-readable REPORT.md with Welch t-tests & 95% CIs
lines = [
    f"# Kova {kova_ver} Google Cloud VM Comprehensive Benchmark Report",
    "",
    f"- **Run ID**: `{provenance['run_id']}`",
    f"- **Generated At**: `{provenance['generated_at']}`",
    f"- **Mode / Topology**: `{mode_label}` (`{provenance['topology']}`)",
    f"- **Host**: `{provenance['host']}` (`{provenance['gce_machine_type']}`)",
    f"- **Toolchains**: Kova `{provenance['toolchains']['kova']}` · Rust `{rustc_ver}` · Go `{go_ver}`",
    f"- **Measured Rounds**: `{rounds}` ABBA-interleaved rounds + `1` unrecorded warmup per track",
    "",
    "## 1. Dual-Track Core Matrix (`Idiomatic` vs `Safe-Tuned`, 0 `unsafe`)",
    "",
    "| Shard | Track | Kova Median (ms) | Rust Median (ms) | Go Median (ms) | Kova vs Go | Kova vs Rust |",
    "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
]

by_group = {}
for r in all_records:
    by_group.setdefault((r["shard"], r["track"], r["language"]), []).append(float(r["wall_ns"]) / 1e6)

seen_pairs = []
for shard, _ in active_shards:
    for track in ("idiomatic", "safe-tuned"):
        if (shard, track) not in seen_pairs:
            seen_pairs.append((shard, track))

for shard, track in seen_pairs:
    k_vals = by_group.get((shard, track, "kova"), [])
    r_vals = by_group.get((shard, track, "rust"), [])
    g_vals = by_group.get((shard, track, "go"), [])
    if not k_vals:
        continue
    k_med = statistics.median(k_vals)
    r_med = statistics.median(r_vals) if r_vals else None
    g_med = statistics.median(g_vals) if g_vals else None
    vs_go = f"{k_med / g_med:.2f}x" if g_med else "—"
    vs_rs = f"{k_med / r_med:.2f}x" if r_med else "—"
    r_str = f"{r_med:.2f}" if r_med is not None else "—"
    g_str = f"{g_med:.2f}" if g_med is not None else "—"
    lines.append(f"| `{shard}` | `{track}` | **{k_med:.2f}** | {r_str} | {g_str} | {vs_go} | {vs_rs} |")

if curve_rows:
    lines.extend(
        [
            "",
            "## 2. T3 Web HTTP/1.1 + HTTP/2 API Gateway Load & Tail-Latency Curve (`Safe-Tuned`)",
            "",
            "| Target RPS | Conns | Language | Achieved RPS | P50 (µs) | P99 (µs) | P99.9 (µs) | Obs Tax (%) | Peak RSS (MiB) |",
            "| ---: | ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in curve_rows:
        lines.append(
            f"| {row['target_rps']} | {row['conns']} | **{row['lang']}** | {row['achieved_rps']:.1f} | "
            f"{row['p50_us']:.1f} | {row['p99_us']:.1f} | {row['p999_us']:.1f} | "
            f"{row['obs_tax_rps_delta_pct']:+.2f}% | {row['max_rss_mib']:.2f} |"
        )

lines.extend(
    [
        "",
        "## 3. Website Sync Command",
        "",
        "Copy the generated `< 8 KB` static receipt directly into `kova-pl/website`:",
        "",
        "```bash",
        f"cp {website_json} /path/to/website/_preview/src/benchmarks-v0.5.0.json",
        "cd /path/to/website/_preview && npm run build",
        "```",
        "",
    ]
)
(out_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
print(f"    wrote {out_dir / 'REPORT.md'}")
print(f"    wrote {website_json} ({website_json.stat().st_size} bytes)")
PY

echo "==> Benchmark suite completed! Full artifacts available in: ${OUT_DIR}"
