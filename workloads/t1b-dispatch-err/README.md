# T1-B Dispatch, Generator, Context, and Value-Semantic Error Suite (`t1b-dispatch-err`)

Five-language (`kova`, `rust`, `go`, `zig`, `node`), dual-track (`idiomatic` and `safe-tuned`) runtime dispatch and value-semantic error benchmark suite, succeeding the legacy B5 dispatch/generator shard.

## Evaluated Phases

All five implementations execute identical deterministic phases configurable via `BENCH_T1B_ITERS` (default `2000000`) and verify exact 60-bit checksum parity against `oracle.py`:

1. **Direct Call**: Concrete static calls across four recurrence step functions.
2. **Monomorphized Generic Call**: Compile-time specialized generic dispatch across four concrete step engines.
3. **Open-World Polymorphic Dispatch (Predictable Table)**: Dynamic trait/interface vtable dispatch over a repeating 4-entry predictable receiver schedule (`pred[i & 4095] = i & 3`).
4. **Open-World Polymorphic Dispatch (PRNG-Shuffled Table)**: Dynamic trait/interface vtable dispatch over a Fisher-Yates PRNG-shuffled 4,096-entry receiver table (`shuf[i & 4095]`), measuring indirect branch-misprediction sensitivity (`branch_mispredict_ratio = dyn_shuf_ns / dyn_pred_ns`).
5. **Closed-World Tagged / Devirtualized Dispatch**: Tagged-union / enum dispatch over the identical PRNG-shuffled receiver sequence, verifying semantic equality (`closed == dyn_shuf`).
6. **Synchronous Stateful Generator / Iterator**: Pull-based stateful iterator/generator yielding transformed elements across `BENCH_T1B_ITERS` steps.
7. **Request Context Propagation**: Three-level call chain (`outer -> mid -> leaf`) propagating tenant salt and trace epoch via Kova `Key[i64]` / `with (...)` ambient context (and each language's idiomatic vs tuned context carrier).
8. **Value-Semantic Error Branch Paths (1% and 50% Error Rates)**: Two-level `Result` / error-union return propagation at deterministic `1%` (`655 / 65536`) and `50%` (`32768 / 65536`) error rates with zero stack-unwinding exceptions.

## Metrics Contract

Each `run_<lang>.sh` wrapper emits `METRICS {...}` on line 1 and the verified 60-bit decimal checksum on the final line, and populates `KOVA_BENCH_METRICS_JSON` via `workloads/_common/bench_lib.sh`:

- `ns_per_op`
- `branch_mispredict_ratio`
- `err_1pct_ns_per_op`
- `err_50pct_ns_per_op`
- `alloc_count` and `alloc_bytes`
- `text_bytes`, `bss_bytes`, and `max_rss_kib`

## Historical E01 Snapshot Preservation

The byte-for-byte E01 historical B5 files (`main.kova`, `main.rs`, `main.go`, `main.c`) remain at the root of this directory for manifest audit provenance (`workloads/e01-migration.json`), where input `"0"` produces checksum `2142414646` and input `"1"` produces checksum `882769167`. The migrated Kova 0.4.5 B5 seed-parity kernel (using `??` and `+` with zero `E0920` retired syntax) is also provided in `kova/b5_seed_parity.kova`, while the active 5-language matrix suite lives under `kova/`, `rust/`, `go/`, `zig/`, and `node/`.
