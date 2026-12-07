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

- `gen_workspace.py`: Generates a deterministic 50-package (`BENCH_T0_PACKAGES`, default `50`) diamond dependency DAG for Kova (`mod.kova` v0.4.2 unified syntax + `keel.mod` fallback), Rust (`Cargo` workspace), Go (`go.mod` internal packages), Zig (`@import` DAG), and Node.js (ESM graph).
- Measures:
  1. Clean cold optimized build (`-O3` / `--release` / `-OReleaseFast` / V8 cold parse+eval) and verifies the pre-edit 64-bit DAG checksum.
  2. Private leaf function body mutation (`--mode edit-leaf`, preserving public package signatures to exercise `.bmeta` Early Cutoff) followed by incremental rebuild and post-edit checksum verification.
  3. Stripped `.text` and `.bss` byte counts via `workloads/_common/elf_sections.py`.

### 2. `t1a-modal-alloc` (`T1-A`: Modal Memory Islands, `SlotMap` ABA & Request Churn)

- `oracle.py`: Reference implementation and exact 60-bit checksum oracle (`DEFAULT_PARAMS = (65536, 4096, 20000)` -> `632472800206892017`).
- Three-phase workload + preflight malformed-frame rejection across all 5 languages:
  1. **Preflight Guard**: Rejects truncated/empty frames (`declared_items != actual_tags_len`) before timing begins.
  2. **Phase 1 — Retained 16 MiB Snapshot (`BENCH_T1A_NODES`, default `65536` x 256B)**: Builds a 16 MiB live catalog snapshot (`ArenaIsland` -> `freeze(move builder)` `FrozenIsland` in Kova; live heap slices/objects in Rust, Go, Zig, and Node.js).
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
