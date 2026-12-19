# T1G JSON corpora and arena AST evaluation

Run from this directory with Python 3.10+ and the desired local compilers on
`PATH`. Set `KOVA_BIN` to your Kova executable if needed. The other overrides
are `C_BIN` (Clang), `RUST_BIN` (rustc), `GO_BIN`, and `ZIG_BIN`.
Use Go 1.21+ and Zig 0.15.2 or 0.16.0. No downloads or package installs are
part of the build.

```sh
python3 run_bench.py --scale small --langs kova,c,rust,go --rounds 1
python3 run_bench.py --scale default --langs kova,c,rust,go,zig --rounds 5
./run_kova.sh --scale small
```

The defaults select all five compilers, the default scale and three rounds.
Each `run_<lang>.sh` selects one compiler. A missing requested compiler or a
checksum mismatch fails the run. On macOS 14+ the runner explicitly targets
macOS 14 for Zig 0.15 to avoid missing system symbols on newer SDKs.

## Inputs

The offline generator creates synthetic nativejson-style shapes. The small
and default scales contain about 58 KiB and 3.7 MiB of compact UTF-8 JSON,
plus 500 and 10,000 expression lines respectively. To inspect the fixtures,
run the generator and independent Python oracle directly.

```sh
python3 gen_corpora.py --scale small --out /tmp/t1g
python3 oracle.py /tmp/t1g
python3 run_bench.py --corpus-dir ./nativejson-data --scale small --langs c,go
```

Both the generator and runner accept `--corpus-dir`. Supply all three files
named `canada.json`, `twitter.json`, and `citm_catalog.json`. Their bytes are
copied unchanged. Scale then controls only the expression count. Use trusted,
valid UTF-8 inputs matching these schemas. The specialized readers assume valid
data and the expression parsers assume generator output.

## Checksums

Every phase starts a fresh FNV-1a 64 hash at 14695981039346656037. For each
signed 64-bit value, visit its eight little-endian two's complement bytes.
XOR a byte into the hash, then multiply by 1099511628211 modulo 2^64.
The projection order is fixed.

| Phase | Input | Values in hash order |
| --- | --- | --- |
| canada | canada_like.json | Polygon count, coordinate pair count, west, south, east, north |
| twitter | twitter_like.json | Status count, verified user occurrences, UTF-8 text bytes, escape character count |
| citm_catalog | citm_like.json | Event map size, performance count, price count, sum of integer amounts |
| ast-eval | expressions.txt | One signed result per line in file order |

For Polygon and MultiPolygon geometries, count all component polygons and
all pairs in all rings, including closing vertices. Use two-dimensional
longitude/latitude positions. Round bounds to microdegrees, ties away from zero.
For each top-level status count line feeds, double quotes and backslashes in its
decoded `text`. Nested retweets and hashtag text are excluded. Prices come
from each performance's `prices` array.

Expressions use single-character prefix tokens. Digits are literals and `x`
reads the current binding (initially zero). Binary `+`, `-`, `*` and `<`
perform arithmetic and comparison (0 or 1). `L ab` evaluates `a` then evaluates
`b` with that value bound to `x`. `? abc` evaluates `a` then selects `b` for
nonzero or `c` for zero. Spaces here show operand boundaries. For example,
`L3?<x4-x8+xx` returns -5. Each implementation parses both branches into
nodes before evaluation. The Python oracle evaluates the pure grammar directly.

## Measurement

Each compiler builds once in release mode (Kova `--release`, Clang `-O3`,
rustc `-O`, standard Go build, Zig `ReleaseFast`). Each round uses a fresh
process. Each file is read into memory before its timer starts. Timed work
includes parsing, projection or evaluation, and hashing. All trees remain
allocated until the end of the AST batch, with cleanup inside the AST timer.
The runner checks all four hashes every round and prints one JSON line per
language and phase. Rates divide bytes in MiB or expression count by the
median elapsed time in seconds. Compilation, file reads, process startup,
oracle work and reporting are excluded.

| Language | JSON strategy | AST lifetime |
| --- | --- | --- |
| Kova | std.json JsonCursor | Indexed nodes in one pre-sized vector inside ScopeArena.scoped |
| C | Streaming reader with string scratch space | One pre-sized pool and one free |
| Rust | Recursive descent into a dynamic tree | Boxed nodes with recursive drop |
| Go | encoding/json into maps and slices | Retained roots and a forced GC after releasing the batch |
| Zig | std.json.Value | ArenaAllocator deinit |

Kova and C avoid per-node destruction. Zig can release multiple arena chunks.
Go also forces a collection before the AST timer to clear JSON garbage.
These are end-to-end workload timings. Streaming readers can skip irrelevant
fields, dynamic trees materialize them, and garbage collection can affect
elapsed time. The AST metric combines construction, evaluation and teardown,
so it cannot isolate drop cost.
