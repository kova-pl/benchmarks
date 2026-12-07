# T2-B · Wasm32 compile speed, footprint, and runtime

This suite compares the Kova `wasm32-unknown-unknown` backend against optional
Rust and Zig Wasm builds plus a pure V8 JavaScript baseline. Every profile runs
the same deterministic kernel over a 1 MiB linear-memory buffer: 16 passes of
table-driven CRC32 plus a wrapping 64-bit numeric transform. The exact signed
64-bit checksum must match `oracle.py`.

## What is measured

| Metric | Method |
| --- | --- |
| Cold build | Fresh isolated build directory and compiler cache, median of `--build-rounds` |
| Warm build | A successful priming build, then median of clean artifact rebuilds |
| Disk write volume | Child `ru_oublock` block writes, or isolated workspace byte growth on platforms without block accounting |
| Footprint | Raw `.wasm` bytes and deterministic gzip-9 `.wasm.gz` bytes |
| Cold instantiation | Fresh Node.js subprocess for each sample; `read`, `compile`, and `instantiate` timed separately |
| In-Wasm execution | Warmup calls followed by timed `compute(buffer_ptr, buffer_len, passes)` samples |
| JS baseline | Same kernel in `js/baseline.mjs`, timed by the same Node host without Wasm |

## Backends

- Kova: `--target=wasm32-unknown-unknown --wasm-chunks=single -O3`
- Rust: first installed target among `wasm32-unknown-unknown`,
  `wasm32-wasip1`, and `wasm32-wasip2`; `opt-level=3`, stripped symbols,
  `panic=abort`, no entry point
- Zig: `wasm32-freestanding`, `ReleaseFast`, exported memory, stripped
- JavaScript: pure V8 baseline with no Wasm artifact

Optional toolchains are recorded as `skipped` in the report when absent.

## Run

```sh
python3 workloads/t2b-wasm-runtime/run_bench.py \
  --compiler build/kova \
  --node "$(command -v node)" \
  --json-out /tmp/t2b-wasm.json \
  --markdown-out /tmp/t2b-wasm.md

bash workloads/t2b-wasm-runtime/run_kova.sh --json-out /tmp/t2b-kova.json
bash workloads/t2b-wasm-runtime/run_node.sh --json-out /tmp/t2b-node.json
```

Tool paths can also be supplied with `KOVA_BIN`/`KEEL_BIN`, `NODE_BIN`,
`RUSTC_BIN`, and `ZIG_BIN`. All generated artifacts and caches stay in a
temporary directory unless `--keep-work` is passed.

## Files

- `oracle.py` — exact reference checksum and canonical buffer specification
- `kova/main.keel` — live Kova Wasm source validated with the supplied v0.4.4 tree compiler
- `node/harness.mjs` — universal Node instantiation and execution harness
- `js/baseline.mjs`, `rust/main.rs`, `zig/main.zig` — optional references
- `run_bench.py`, `run_kova.sh`, `run_node.sh` — cross-platform driver and entrypoints
