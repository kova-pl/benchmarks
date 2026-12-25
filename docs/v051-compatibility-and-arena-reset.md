# Kova v0.5.1 Compatibility Audit, `ArenaMgr.reset()` Coverage & Compiler Comparison Guide

This document summarizes the v0.5.1 stdlib/syntax audit across `workloads/`,
explains the `t1c-json-text` `ArenaMgr.reset()` benchmark mode for v0.5.1 Wave 1
builds, and documents how to run automated Stage-0 vs Stage-1 (or v0.5.0 vs
v0.5.1) compiler comparisons locally or on Google Colab High-RAM.

## 1. v0.5.1 Compatibility Audit

### Retired `@align` Syntax
- Audited all `.kova` files under `workloads/`: **0 occurrences** of retired
  `@align(...)` syntax (no migration required).

### Stdlib API & Ownership Changes (v0.5.0-breaking `c553379` -> v0.5.1 Wave 1)

| Workload | v0.5.0-breaking (`c553379`) | v0.5.1 Wave 1 Alignment | Notes |
| :--- | :--- | :--- | :--- |
| `t0e-agent-verify-loop` | `kova/src/main.kova` | Updated (`defer argv.destroy()` dropped) | `Vec` implements RAII `Drop` in v0.5.0+/v0.5.1 (`Vec.destroy()` retired). |
| `t1b-compute-crypto` | `kova/main.kova` | Compatible as-is | Pure compute/crypto + `Vec`; no `.destroy()`, no `ArenaMgr`, no `@align`. |
| `t1a-modal-alloc` | `kova/src/main.kova` | `kova/src/main_v051.kova` (auto-selected by `run_kova.sh`) | Migrated `ArenaMgr.new(ByteSize.b(...))`, `MutIsland.create_with_budget(ByteSize.b(...), ...)`, `builtin.size_of[...]`, `Vec.new()`, and `mut` collection receivers; dropped retired `.destroy()` on `FrozenIsland`/`SlotMap` (now RAII `Drop`) and removed retired `LocalGcMgr`. `oracle.py` contract unchanged. |
| `t1c-json-text` | `kova/main.kova` | `kova/main_v051.kova` (recreate) / `kova/main_v051_reset.kova` (reset) (auto-selected by `run_bench.py`) | Migrated `ArenaMgr.new(ByteSize.b(67108864))`, postfix `?` error propagation, and `Vec.get_copy()`; added `--arena-mode reset\|recreate` to benchmark `ArenaMgr.reset()` reuse (when exposed by the SDK) vs per-round recreate. `oracle.py` contract unchanged. |

## 2. Benchmarking `ArenaMgr.reset()` Reuse vs Recreate (`t1c-json-text`)

In v0.5.1 Wave 1, `ArenaMgr` gains `try_reset(self) -> bool` and
`reset(self) -> void`, allowing a single arena handle to rewind its primary
chunk in-place across request/round boundaries instead of destroying and
recreating the arena every iteration.

Run both modes on the same v0.5.1 Wave 1 compiler binary:

```bash
# Single hoisted 64 MiB ArenaMgr rewound via arena.reset() after each round
KOVA_BIN=/path/to/v051/bin/kova python3 workloads/t1c-json-text/run_bench.py \
  --langs kova --kova-profile v051 --arena-mode reset --records 10000 --rounds 5 --json

# Per-round ArenaMgr.new() + arena.destroy() baseline on the same v0.5.1 binary
KOVA_BIN=/path/to/v051/bin/kova python3 workloads/t1c-json-text/run_bench.py \
  --langs kova --kova-profile v051 --arena-mode recreate --records 10000 --rounds 5 --json
```

`run_bench.py` auto-detects `v050` vs `v051` from the compiler's sibling
`std/mem/mem.kova` when `--kova-profile auto` (default) is used.

## 3. Automated Stage-0 vs Stage-1 / Baseline vs Candidate Comparison

Use `scripts/compare_kova_compilers.py` to verify `oracle.py` parity and collect
median-of-N timings across `t1a`, `t1b`, `t1c`, and `t0e`:

```bash
# Quick local smoke comparison (sandbox-safe TMPDIR)
python3 scripts/compare_kova_compilers.py \
  --baseline /path/to/kova-baseline/bin/kova \
  --candidate /path/to/stage1-v051/bin/kova \
  --workloads t1a,t1b,t1c,t0e \
  --profile quick \
  --runs 3 --warmup 1 \
  --tmpdir /tmp/kova-bench-tmp \
  --json-out /tmp/kova_compare.json \
  --md-out /tmp/kova_compare.md

# Full-scale Google Colab High-RAM comparison
python3 scripts/compare_kova_compilers.py \
  --baseline /content/kova-stage0/bin/kova \
  --candidate /content/kova-stage1/bin/kova \
  --workloads t1a,t1b,t1c,t0e \
  --profile default \
  --runs 5 --warmup 1 \
  --json-out /content/kova_compare.json \
  --md-out /content/kova_compare.md
```
