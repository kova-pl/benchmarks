# Workload Runner Contract & Dual-Track Fairness Charter

`kova-pl/benchmarks` is the canonical owner of cross-language and macro system benchmarks for Kova (while `kova-pl/kova` retains only lightweight micro/smoke benchmarks under the E01 R11 boundary).

Every shard registered in `configs/matrix.json` maps (after stripping `-x86_64` / `-aarch64` host suffixes) to `workloads/<shard-id>/` and must provide executable `run_<lang>.sh` wrappers for 100% of its declared languages. Missing directories, missing `run_<lang>.sh` entrypoints, empty stdout checksums, or zero-comparison runs fail closed immediately.

## Environment Variables Supplied by `kova_bench.abba`

- `BENCH_WORK_ROOT`: Root workspace (`/mnt/bench` on cloud runners or isolated temporary directory locally).
- `BENCH_SHARD`: Shard identifier (e.g., `t0-compiler-build-x86_64`).
- `BENCH_LANG`: Target language (`kova`, `rust`, `go`, `zig`, `node`).
- `BENCH_TAG`: For `kova`, the unpacked anchor or head directory tag.
- `BENCH_TRACK`: `idiomatic` or `safe-tuned` (enforced by `configs/toolchains.lock.json` and `kova_bench.report`).
- `BENCH_LOADGEN_IP`: Internal load-generator IP during multi-VM `T3` runs (defaults to loopback in single-host runs).
- `KOVA_BENCH_METRICS_JSON`: Output path where the runner writes deterministic and process-tree telemetry metrics (`wall_ns`, `max_rss_kib`, `simultaneous_tree_peak_rss_kib`, `simultaneous_tree_peak_pss_kib`, `os_write_bytes`, `allocated_disk_bytes`, `unique_inode_count`, `alloc_count`, `alloc_bytes`, `text_bytes`, `bss_bytes`).

The final non-empty line printed to `stdout` is verified against the workload's deterministic `oracle.py` checksum.

## Five-Language Dual-Track Fairness Charter (`configs/toolchains.lock.json`)

All toolchain tarballs in `configs/toolchains.lock.json` lock verified `x86_64` and `aarch64` SHA-256 digests and enforce two memory-safe comparison tracks:

1. **`idiomatic`**: Natural safe standard-library implementations with zero manual pooling or unsafe escapes (Kova `@no_ffi` safe stdlib, Rust `#![forbid(unsafe_code)]` `-C opt-level=3 -C lto=thin`, Go `-trimpath` without `unsafe.Pointer`/cgo, Zig `-O ReleaseSafe` without `@setRuntimeSafety(false)`/`@ptrCast`, Node.js safe JS/TypedArrays without native N-API addons).
2. **`safe-tuned`**: Throughput-tuned implementations allowing explicit buffer/arena reuse (`ArenaMgr`/`FrozenIsland`, `Vec::clear`, `sync.Pool`, `ArenaAllocator.reset(.retain_capacity)`, pre-allocated `TypedArray` slabs) while retaining 100% bounds and memory safety.

Run `./scripts/benchctl report --input-dir <shards_dir> --output-dir <out_dir> --audit-workloads --verify-oracles` to audit all sources against the charter, run negative-input preflight checks across all `oracle.py` modules, and export `receipt.json` + `receipt.md` with Welch / Session-Block Bootstrap 95% confidence intervals.

## Core `configs/matrix.json` Cross-Language Shards (8 Shards, T0–T3)

1. **`t0-compiler-build`** (`T0` · `kova`, `rust`, `go`, `zig`, `node`): 50-package diamond DAG (`diamond-50`) and 12-layer deep pipeline chain (`chain-12x48fn`) cold/incremental builds (`mod.kova` v0.4.5+ FNV-1a manifest), stripped `.text`/`.bss` sizes, and startup RSS.
2. **`t1a-modal-alloc`** (`T1` · `kova`, `rust`, `go`, `zig`, `node`): 16 MiB `MutIsland` -> `FrozenIsland` catalog snapshot, generational `SlotMap` ABA guard (`aba_rejects == 2 * requests`), and per-request scratch allocation churn (`632472800206892017`).
3. **`t1b-compute-crypto`** (`T1` · `kova`, `rust`, `go`, `zig`, `node`): Numeric/matrix mixing, Lomuto quicksort + heapsort, streaming SHA-256 + BLAKE3-style compression, and a 16-way bytecode dispatch VM.
4. **`t1b-dispatch-err`** (`T1` · `kova`, `rust`, `go`, `zig`, `node`): Direct call, monomorphized generic, open vs closed-world `dyn Trait` dispatch, generator iteration, implicit context, and 1% / 50% value-error paths (`26969733879718937`), plus B5 seed parity (`2142414646` / `882769167`).
5. **`t1c-json-text`** (`T1` · `kova`, `rust`, `go`, `zig`, `node`): 10,000 nested NDJSON record parsing, filtering, canonical projection, string escaping, and FNV-1a 64 checksum (`14908833035170882605`).
6. **`t2a-concurrency`** (`T2` · `kova`, `rust`, `go`, `node`): Bounded MPMC channel fan-in/fan-out, worker scheduling, and deterministic reduction checksum with corrupt-delivery rejection.
7. **`t3-http-gateway`** (`T3` · `kova`, `rust`, `go`, `zig`, `node`): Open-loop HTTP gateway routing, JSON payload transform (with shared `workloads/t3-http-gateway/order/` codec), and live I-2 observability tax toggle (`obs_off` vs `obs_prod_standard`).
8. **`t3-c250k-fanout`** (`T3` · `kova`, `rust`, `go`, `zig`, `node`): High-density idle + active pub/sub connection fan-out measuring `bytes/conn` and `p50`/`p99`/`p99.9` tail delivery latency.

## Specialized Compiler, Incremental & Runtime Suites (5 Suites)

- **`t0-compiler-resources`**: 10/50/200-package DAG resource profiler across Kova (`mod.kova` v0.4.5+), Rust, Go, and Zig (`cold_clean`, `warm_noop`, `incr_private_body`, `incr_public_api`).
- **`t0b-incremental-matrix`**: Kova cache-acceleration x CGU count incremental compilation matrix (`mod.kova` v0.4.5+).
- **`t0c-compiler-lsp`**: Self-hosted compiler (`compiler/kova_s1.kova`) throughput, CLI agent JSON queries (`kova check --json` / `--emit-sema-json`), and persistent stdio `kova lsp` latency (`lsp_bench.mjs`).
- **`t1d-err-obs-overhead`**: Three-level typed value-error chain vs C++ `std::expected`/exceptions and HTTP keep-alive observability bridge overhead (`obs_bridge.c`).
- **`t2b-wasm-runtime`**: `wasm32-unknown-unknown` single-chunk Kova/Rust/Zig guest execution and host instantiation benchmark.

## Local industry benchmark suites

### `t0d-compiler-specimens` (Compiler Throughput & Incremental Builds)

The [rustc-perf-style suite](./t0d-compiler-specimens/README.md) runs 5 specimens
× 4 scenarios across Kova, Rust, Go, Zig, and C. Each specimen measures a cold
release build, a cold check, and incremental rebuilds after a private function
body edit and a public signature change.

### `t1e-clbg-codegen` (Code Generation & Compression)

The [code generation suite](./t1e-clbg-codegen/README.md) times four Computer
Language Benchmarks Game (CLBG) kernels (`binary-trees`, `fannkuch-redux`,
`n-body`, and `spectral-norm`) plus `lz4-block` compression.

### `t1f-allocator-burst` (Allocator Stress & RSS Decay)

The [allocator suite](./t1f-allocator-burst/README.md) adapts `mimalloc-bench`
patterns to measure allocation churn and memory retention after bursts.
It exercises Kova’s `ScopeArena(RetainPolicy.Adaptive)` across four traces
(`burst-rss-decay`, `larson-churn`, `rptest-mixed`, and `xmalloc-handoff`).

### `t1g-json-corpora-vm` (JSON Throughput & AST Evaluation)

The [JSON and VM suite](./t1g-json-corpora-vm/README.md) measures throughput
on generated JSON modeled on the `nativejson` corpora `canada`, `twitter`, and
`citm_catalog`. The `ast-eval` workload evaluates arena-allocated syntax trees.

### `t3b-openloop-tfb` (Open-Loop HTTP Tail Latency)

The [HTTP suite](./t3b-openloop-tfb/README.md) drives the TechEmpower-style
`/plaintext`, `/json`, and `/fortunes` endpoints at a fixed rate. Its open-loop
driver records latency in HdrHistogram from each request’s scheduled start
to avoid coordinated omission during stalls.
