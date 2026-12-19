# Workload Runner Contract

Each shard listed in `configs/matrix.json` resolves (after stripping `-x86_64` / `-aarch64` host suffixes) to `workloads/<shard-id>/run_<lang>.sh`.

## Environment Variables Supplied by `kova_bench.abba`

- `BENCH_WORK_ROOT`: Root workspace on the Spot VM (`/mnt/bench`, mounted on local Titanium NVMe when present).
- `BENCH_SHARD`: Shard identifier (e.g., `t0-compiler-build-x86_64`).
- `BENCH_LANG`: Target language (`kova`, `rust`, `go`, `zig`, `node`).
- `BENCH_TAG`: For `kova`, the unpacked anchor or head directory under `/mnt/bench/kova/<tag>`.
- `BENCH_TRACK`: `idiomatic` or `safe-tuned`.
- `BENCH_LOADGEN_IP`: Internal VPC IP of the co-located `c4-highcpu-8` load generator VM during `T3` stages.
- `KOVA_BENCH_METRICS_JSON`: Optional output path where the workload script writes deterministic and isolated target metrics:

```json
{
  "wall_ns": 12450800,
  "max_rss_kib": 24576,
  "alloc_count": 1024,
  "alloc_bytes": 65536,
  "text_bytes": 54208,
  "bss_bytes": 4096
}
```

The last line printed to `stdout` is recorded as the deterministic output checksum.

## Implemented Cross-Language Suites (`kova`, `rust`, `go`, `zig`, `node`)

### 1. `t0-compiler-build` (`T0`: Build Speed, Early Cutoff & Binary Footprint)

- `gen_workspace.py`: Generates a deterministic 50-package (`BENCH_T0_PACKAGES`, default `50`) diamond dependency DAG for Kova (`mod.kova` current syntax + `keel.mod` fallback), Rust (`Cargo` workspace), Go (`go.mod` internal packages), Zig (`@import` DAG), and Node.js (ESM graph).
- Measures:
  1. Clean cold optimized build (`-O3` / `--release` / `-OReleaseFast` / V8 cold parse+eval) and verifies the pre-edit 64-bit DAG checksum.
  2. Private leaf function body mutation (`--mode edit-leaf`, preserving public package signatures to exercise `.bmeta` Early Cutoff) followed by incremental rebuild and post-edit checksum verification.
  3. Stripped `.text` and `.bss` byte counts via `workloads/_common/elf_sections.py`.

### 2. `t1a-modal-alloc` (`T1-A`: Modal Memory Islands, `SlotMap` ABA & Request Churn)

- `oracle.py`: Reference implementation and exact 60-bit checksum oracle (`DEFAULT_PARAMS = (65536, 4096, 20000)` -> `632472800206892017`).
- Three-phase workload + preflight malformed-frame rejection across all 5 languages:
  1. **Preflight Guard**: Rejects truncated/empty frames (`declared_items != actual_tags_len`) before timing begins.
  2. **Phase 1 — Retained 16 MiB Snapshot (`BENCH_T1A_NODES`, default `65536` x 256B)**: Builds a 16 MiB live catalog snapshot (`MutIsland` -> `FrozenIsland` in Kova; live heap slices/objects in Rust, Go, Zig, and Node.js).
  3. **Phase 2 — Generational `SlotMap` (`BENCH_T1A_SLOTS`, default `4096`)**: Evicts and re-inserts active tenant sessions on every request wave, verifying stale-handle rejection both immediately after removal and after physical slot reuse with an incremented generation (`aba_rejects == 2 * requests`).
  4. **Phase 3 — Per-Request Order Scratch (`BENCH_T1A_REQUESTS`, default `20000` x 32 items)**: Contrasts `idiomatic` per-request allocation (`ArenaIsland` scope in Kova, `Vec` in `#![forbid(unsafe_code)]` Rust, GC slices in Go, per-request `ArenaAllocator` in Zig, JS objects in Node.js) against `safe-tuned` zero-`unsafe` buffer reuse (`ScratchArena::clear`, `sync.Pool` + `debug.SetMemoryLimit`, `ArenaAllocator.reset(.retain_capacity)`, flat `BigInt64Array` slab).

### 3. `t1b-compute-crypto` (`T1-B`: Scalar Compute, Sorting, Hashing & Bytecode Dispatch)

- `oracle.py`: Deterministic 64-bit checksum oracle with `--scale small|default`, phase-level output (`numeric`, `sort`, `hash`, `vm`), and a CLI JSON report. The default scale uses 1,000,000 numeric rounds, 200,000 sort keys, an 8 MiB deterministic hash buffer, and 1,000,000 VM operations.
- Four kernels run in Kova, Rust, Go, Zig, and Node.js and must emit the same per-phase and combined checksums:
  1. **Numeric/bitwise mix**: `xorshift64*`, FNV-style mixing, SipHash-style rotate/XOR/multiply, and an 8x8 integer matrix dot product over mutation-shared matrices.
  2. **In-place sort**: deterministic signed `i64` keys sorted independently by Lomuto quicksort and heapsort; both sorted arrays are folded and checked for equality.
  3. **SHA-256 + BLAKE3-style compression**: a streaming 8 MiB deterministic buffer passes through an unrolled SHA-256 message schedule and a chained 7-round BLAKE3-style compression loop. Hash throughput is reported as MiB/s.
  4. **Bytecode dispatch**: a 1,024-instruction generated program executes 1,000,000 VM operations through a 16-way `match`/`switch` dispatch with arithmetic, rotate/shift, memory, swap, and conditional-jump opcodes.
- `run_bench.py`: Cross-platform Python driver that discovers toolchains, builds native targets into a shared executable cache, executes each target as a fresh process, validates phase checksums against the oracle, and writes JSON with wall time and hash MiB/s. It honors `KOVA_BIN`, `KOVA_BENCH_ZIG`, and `KOVA_BENCH_EXEC_CACHE`.
- `run_<lang>.sh`: Standard ABBA-compatible wrappers.

### 4. `t1c-json-text` (`T1-C`: JSON Parsing, Projection & String Processing)

- `oracle.py`: Deterministic generator for `10,000` API-style NDJSON records with nested arrays, escaped quotes, integers, booleans, and tabs; canonical projection; exact FNV-1a 64 checksum.
- Five-language parse/filter/project/re-serialize loop across Kova `std.json` + `std.text` + `std.fmt`, Rust zero-crate stdlib, Go `encoding/json`, Zig `std.json`, and Node.js `JSON.parse` / `JSON.stringify`.
- `run_bench.py`: cross-platform toolchain discovery, exact checksum enforcement, wall latency, peak RSS, records/sec, matched records/sec, and input MiB/s. Default checksum: `14908833035170882605`.

### 5. `t0c-compiler-lsp` (`T0-C`: Self-hosted Compiler & Workspace LSP)

- Migrated from core `benchmarks/b13_compiler_lsp/` at `281da163`. The driver and LSP client use the current Kova compiler
  layout and generate a `mod.kova` workspace.
- `run.py` measures Stage-1 self-host compile wall time, LOC/s, Darwin peak
  RSS, KIR/object/binary sizes and checksums, compiler phase timings, and the
  self-link path.
- `lsp_bench.mjs` drives persistent stdio `initialize`, workspace symbol,
  diagnostics, completion, definition, and hover queries; the driver also
  times `kova check --json` and `--emit-sema-json`.
- Set `KOVA_ROOT` (or `KEEL_ROOT`) to the core checkout that owns `compiler/`,
  `std/`, and `keel_backend_libs.rsp`.

### 6. `t1b-dispatch-err` (`T1-B`: Dispatch, Generators & Context)

- Migrated from core `benchmarks/cross_lang/b5_dispatch_gen/` at `281da163`.
  The ABBA shard runs Kova, Go, and Rust and validates both input checksums.
- C, Go, Rust, and Kova compare dynamic dispatch, direct/monomorphized calls,
  generator traversal, and a plain loop over 5,000,000 iterations.
- Input byte `"0"` must produce checksum `2142414646`; input byte `"1"` must
  produce `882769167`.

### 7. `t1d-err-obs-overhead` (`T1-D`: Error Path & Live Observability)

- Migrated byte-for-byte from core `benchmarks/b12_err_obs_overhead/` at
  `281da163`, with only core-root discovery and provenance additions.
- Measures a three-level typed error chain across Kova, Rust, Go,
  `std::expected` C++, and exception C++, plus an HTTP keep-alive server with
  observability disabled, stub-idle, and live `keel-obsd`.
- Verifies closed-form error counts/checksums and requires the live collector
  to observe every expected event.

### 8. `t3-http-gateway` (`T3`: HTTP/1.1 Gateway)

- Migrated from core `benchmarks/cross_lang/b3_http_api/` plus the shared
  `loadgen.go` at `281da163`. The ABBA shard runs Kova, Go, and Rust on loopback.
- Go, Rust, C, and Kova server implementations parse and format the same
  order fixture. Go, Rust, and C use the codec under
  `_archive/core-cross-lang/order/`. Kova builds the colocated `order.kova`.
- The load generator rejects a malformed order during preflight, then requires
  zero errors and zero new measured connections over 32/64 keep-alive
  connections.

### 9. `t3-c250k-fanout` (`T3`: C10K Keep-alive & Spawn Fanout)

- Migrated from core `benchmarks/b8_c10k_io/` at `281da163`. The ABBA shard
  runs Kova and Go on Linux. The standalone suite also runs Rust and C on macOS.
- Measures 1,000/5,000/10,000 persistent HTTP/1.1 connections, idle heartbeat
  delivery, delayed-request tail latency, peak RSS per connection, and
  10,000-task spawn/barrier/teardown across Kova, Go, Rust, and C.
- Set `KOVA_ROOT` (or `KEEL_ROOT`) so `HEAD:std` is extracted from the matching
  core checkout.

### 10. `t0d-compiler-specimens` (Compiler Throughput & Incremental Builds)

The [rustc-perf-style suite](./t0d-compiler-specimens/README.md) runs 5 specimens
× 4 scenarios across Kova, Rust, Go, Zig, and C. Each specimen measures a cold
release build, a cold check, and incremental rebuilds after a private function
body edit and a public signature change.

### 11. `t1e-clbg-codegen` (Code Generation & Compression)

The [code generation suite](./t1e-clbg-codegen/README.md) times four Computer
Language Benchmarks Game (CLBG) kernels (`binary-trees`, `fannkuch-redux`,
`n-body`, and `spectral-norm`) plus `lz4-block` compression.

### 12. `t1f-allocator-burst` (Allocator Stress & RSS Decay)

The [allocator suite](./t1f-allocator-burst/README.md) adapts `mimalloc-bench`
patterns to measure allocation churn and memory retention after bursts.
It exercises Kova’s `ScopeArena(RetainPolicy.Adaptive)` across four traces
(`burst-rss-decay`, `larson-churn`, `rptest-mixed`, and `xmalloc-handoff`).

### 13. `t1g-json-corpora-vm` (JSON Throughput & AST Evaluation)

The [JSON and VM suite](./t1g-json-corpora-vm/README.md) measures throughput
on generated JSON modeled on the `nativejson` corpora `canada`, `twitter`, and
`citm_catalog`. The `ast-eval` workload evaluates arena-allocated syntax trees.

### 14. `t3b-openloop-tfb` (Open-Loop HTTP Tail Latency)

The [HTTP suite](./t3b-openloop-tfb/README.md) drives the TechEmpower-style
`/plaintext`, `/json`, and `/fortunes` endpoints at a fixed rate. Its open-loop
driver records latency in HdrHistogram from each request’s scheduled start
to avoid coordinated omission during stalls.

## Migrated historical suites

`workloads/_archive/core-cross-lang/` preserves the original B1-B6 harness,
shared order codec, and canonical `results.json` / `results.md` pair.
`workloads/_archive/core-b-series/` preserves the historical suite index.
The HTTP gateway uses the archived order codec. The matrix registers the
gateway runner under `t3-http-gateway`.
See `workloads/e01-migration.json` for the exact 50-file source-to-destination
mapping, skipped classifications, and R11 deletion candidates.

## Provenance and fairness

- Source migration base: core commit `281da163028bd9f989a53b0c2fe876668db90821`.
- Destination base: `kova-pl/benchmarks` commit `db898612`.
- Measure on an otherwise unloaded host. Do not run other benchmarks, builds,
  or parallel suite instances alongside a measured run.
- Use the prebuilt Kova compiler and runtime archives. Benchmark worktrees must
  not rebuild the compiler or leave binary artifacts behind.
- Keep workload inputs, iteration counts, warmup rounds, and deterministic
  checksums identical across languages. Any output or checksum mismatch fails
  the suite.
- Treat results as host- and toolchain-specific. Only compare reports with
  matching compiler/runtime hashes, platform, CPU, memory, rounds, and
  timestamps.
- Publish `results.json` and `results.md` atomically as a pair. Do not commit
  smoke or otherwise loaded measurements; canonical reports are generated from
  a clean, unloaded run.
- ABBA workloads build with the current Kova compiler. Historical Keel sources
  preserved from `281da163` may require the compiler pinned to that commit.
