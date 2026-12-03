# kovar-benchmarks

Cross-language benchmark harness (`T0-T3`) and Google Cloud Spot VM longitudinal performance tracker for the Kovar programming language, comparing Kovar against Rust, Go, Zig, and Node.js.

## Architecture

1. **GCS Object Cache (`gs://<bucket>/cache/`)**:
   - Upstream toolchains (Rust, Go, Zig, Node.js, `oha`), Ubuntu `.deb` bootstrap archives (`zstd`, `jq`, `numactl`, `binutils`), deterministic corpora, and Kovar release anchors (`v0.4.3`, previous tag, `HEAD`) are pre-staged in Google Cloud Storage as `.tar.zst` archives.
   - Fresh Spot VMs avoid `apt-get update` mirrors and external CDNs. `scripts/vm_bootstrap.sh` enables `gcloud storage` multi-process sliced downloads and streams `gcloud storage cat | zstd -d -T0 | tar -xf -` concurrently into local Titanium NVMe or RAM.
   - The benchmark harness itself is content-addressed by deterministic tree SHA-256 (`gs://<bucket>/cache/suites/<sha256>.tar.zst`) and copied server-side per run.

2. **Right-Sized Two-Phase Spot Topology (No Bare Metal)**:
   - **Stage A (`t0-t2`)**: Compiler, runtime primitives, and 7 standard library domains run on a single 4-vCPU Spot VM (`c4d-standard-4` on `x86_64`, `c4a-standard-4` on `aarch64`) in the lowest-price Spot zone (`~$0.013-$0.036` per 18-minute run).
   - **Stage B (`t3-net` / `t3-bigmem`)**: Multi-node network and NVMe storage shards spin up `c4-standard-4-lssd` + `c4-highcpu-8` (and `c4-standard-8` 30 GiB solely for the 16 GiB live-heap gateway shard) inside a single-zone `COLLOCATED` placement policy (`$0` internal VPC traffic) with `--max-run-duration` hard billing fuses and `--instance-termination-action=DELETE`.

3. **Drift-Resistant Longitudinal Tracking**:
   - **Co-Scheduled ABBA Interleaving**: Each shard runs pinned Kovar anchors (`anchor_base`, `anchor_prev`) alongside `HEAD` in mirror-symmetric `ABBA` order using isolated child processes.
   - **Preemption Checkpointing**: Shards (`2-5 min` each) upload `<shard>.jsonl` atomically to `gs://<bucket>/runs/<run_id>/shards/`. A background metadata watcher aborts partial shards on Spot preemption, and `benchctl` resumes only unfinished shards on a replacement Spot VM.
   - **Dual Regression Gate**: Zero-noise deterministic checks (`alloc_count`, `alloc_bytes`, `text_bytes`, `bss_bytes` at `>= 0.5%`) paired with Welch's two-sample t-test + Holm-Bonferroni correction (`p <= 0.01` and full 95% CI slower than `+3.0%`).

## Runnable Cross-Language Workloads (`workloads/`)

- `workloads/t0-compiler-build`: 50-package diamond DAG clean compile, private leaf edit incremental rebuild (`.bmeta` Early Cutoff), and stripped `.text`/`.bss` binary footprint across Kovar, Rust, Go, Zig, and Node.js.
- `workloads/t1a-modal-alloc`: 16 MiB retained snapshot (`FrozenIsland` vs GC/native heap), generational `SlotMap` ABA stale-handle rejection, and 20k x 32-item per-request order scratch churn across `idiomatic` and `safe-tuned` tracks in Kovar, Rust (`#![forbid(unsafe_code)]`), Go, Zig, and Node.js, verified against a shared 60-bit checksum oracle.

See `workloads/README.md` for environment overrides (`BENCH_T0_PACKAGES`, `BENCH_T1A_NODES`, `BENCH_T1A_SLOTS`, `BENCH_T1A_REQUESTS`, `BENCH_TRACK`) and the metrics contract.

## Quickstart (`gcloud` CLI)

### 1. Initialize GCS Bucket and Pre-Warm Cache

```sh
# Create bucket with uniform access and 7-day transient run cleanup lifecycle.
./scripts/gcs_init_bucket.sh --project <gcp-project> --bucket <gcs-bucket> --location us-central1

# Seed offline .debs and repacked Rust/Go/Zig/Node/oha .tar.zst bundles using a short-lived GCP Spot VM
# (consumes zero local upload bandwidth).
./scripts/gcs_seed_cache.sh --project <gcp-project> --bucket <gcs-bucket> --arch x86_64 --remote-seed

# Upload pinned Kovar anchor and candidate build tarballs.
./scripts/gcs_seed_cache.sh --project <gcp-project> --bucket <gcs-bucket> --arch x86_64 \
  --kovar-tag v0.4.3 --kovar-archive /path/to/kovar-v0.4.3-linux-x86_64.tar.gz
./scripts/gcs_seed_cache.sh --project <gcp-project> --bucket <gcs-bucket> --arch x86_64 \
  --kovar-tag HEAD --kovar-archive /path/to/kovar-head-linux-x86_64.tar.gz
```

### 2. Inspect Cheapest Spot Zone and Dry-Run Plan

```sh
./scripts/benchctl zone-select --stage t0-t2 --arch x86_64
./scripts/benchctl run --project <gcp-project> --bucket <gcs-bucket> --phase all --dry-run
```

### 3. Trigger Manual Run and Statistical Report

```sh
# Longitudinal Kovar version check (Stage A single 4-vCPU Spot VM).
./scripts/benchctl run \
  --project <gcp-project> \
  --bucket <gcs-bucket> \
  --phase t0-t2 \
  --langs kovar \
  --anchor-base v0.4.3 \
  --head HEAD \
  --rounds 10

# Evaluate Welch + Holm-Bonferroni regression gates.
./scripts/benchctl analyze \
  --bucket <gcs-bucket> \
  --latest \
  --baseline-target kovar:v0.4.3 \
  --experiment-target kovar:HEAD
```

## Running Tests Locally

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
