# T1-B: Compute & Cryptographic Kernel Benchmark

Four deterministic CPU kernels compare Kova, Rust, Go, Zig, and Node.js. Every target emits a 64-bit checksum per phase plus one combined checksum. The Python oracle is the reference specification.

## Quick Start

```sh
# From the repository root
python3 workloads/t1b-compute-crypto/run_bench.py --scale small
python3 workloads/t1b-compute-crypto/run_bench.py --scale default --repeat 3
```

Useful options:

```text
--phase all|numeric|sort|hash|vm
--langs kova,rust,go,zig,node
--json-out path/to/results.json
--print-oracle
--build-only
```

The runner discovers toolchains, builds each native target into a shared executable cache, runs it in a fresh child process, validates every phase against the oracle, and reports wall time and SHA-256+BLAKE3-style throughput. It does not require Bash.

## Toolchains

| Language | Compiler/runtime | Override |
| --- | --- | --- |
| Kova | `kova` (v0.4.4) | `KOVA_BIN` |
| Rust | `rustc` (edition 2021) | `RUSTC`/`PATH` |
| Go | `go` | `PATH` |
| Zig | `zig` (0.15 API) | `KOVA_BENCH_ZIG` |
| Node.js | `node` | `PATH` |

The compiler cache can be redirected with `KOVA_BENCH_EXEC_CACHE`.

## Scales

| Parameter | `small` | `default` |
| --- | ---: | ---: |
| Numeric rounds | 20,000 | 1,000,000 |
| Sort keys | 20,000 | 200,000 |
| Hash buffer | 1 MiB | 8 MiB |
| VM operations | 100,000 | 1,000,000 |

## Checksums

These vectors are frozen in `oracle.py`:

| Scale | Numeric | Sort | Hash | VM | Combined |
| --- | --- | --- | --- | --- | --- |
| `small` | `0x164bb7948653c0ea` | `0xda17b2e6366a4bfb` | `0x83f0abac20867db6` | `0xbb80631ae8de95cf` | `0x9816398688997add` |
| `default` | `0x88f4304eeb489c4b` | `0x46d9743d1533a1b3` | `0x14d2e7d981119ba4` | `0x7ab9a523a082ddcb` | `0x2c516d96aee33433` |

All arithmetic is defined modulo 2^64. Signed checksums are printed as their two's-complement `i64` decimal value; the JSON also carries the canonical hex form.

## Kernel Contract

1. **Numeric/bitwise mix**: `xorshift64*` state; FNV-style multiply; SipHash-style rotate/XOR/multiply; an 8x8 `u64` matrix dot product; and matrix mutation driven by the generator. This exercises multiply chains, rotate lowering, loop strength reduction, and scalar bounds-check elimination.
2. **Sorting**: 200,000 generated signed `i64` keys. Lomuto quicksort and iterative heapsort run independently on equal inputs. Sorted arrays must match before a per-algorithm fold is combined.
3. **SHA-256 + BLAKE3-style compression**: an 8 MiB deterministic byte buffer. SHA-256 is a full padded implementation with unrolled 64-round compression. BLAKE3-style is a documented chained seven-round compression with the BLAKE3 message permutation; it is labelled style, not a full tree hash. This exercises rotate-heavy bitwise Lua and memory streaming.
4. **Bytecode dispatch**: 1,024 generated instructions, 1,000,000 ops, 16 opcodes covering arithmetic, shift/rotate, memory, register swap, unary complement, conditional jump, and immediate add.

`MiB/s` is reported for the hash phase only. The wall time includes fresh-process startup, deterministic input generation, and printing; it is intentionally outside the timed kernel boundaries only for process startup differences. Phase timings inside the target JSON exclude process launch.

## History

Build logs from a single warm-cache local run should not be committed. Record enough environment detail (CPU model, OS, compiler versions, scale, and repeat count) for a result to be reproducible.
