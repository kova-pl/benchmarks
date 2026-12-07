# `t1c-json-text` — Structured JSON Parsing, Projection & Text Processing

Cross-language benchmark for deterministic NDJSON generation, parsing, filtering,
field projection, re-serialization, string escaping, and hashing across Kova,
Rust, Go, Zig, and Node.js.

## Workload

1. Generate `10,000` deterministic API-like records (`BENCH_T1C_RECORDS`).
2. Each record contains integers, booleans, nested arrays, nested check objects,
   escaped quotes, backslashes, newlines, and tabs.
3. Repeat parse/filter/project/serialize for `5` rounds (`BENCH_T1C_ROUNDS`).
4. Filter to active records with `amount >= 600`, project into a canonical
   seven-field record, re-serialize as compact NDJSON, and hash every emitted
   line plus `\n` with FNV-1a 64.

The default reference values are:

- Checksum: `14908833035170882605`
- Matched records: `37,790` (7,558 per round)
- Input payload: `2,737,861` bytes
- Projected output: `8,205,915` bytes

## Run

```bash
KOVA_BIN=/path/to/kova python3 workloads/t1c-json-text/run_bench.py
KOVA_BIN=/path/to/kova python3 workloads/t1c-json-text/run_bench.py --langs kova,rust,go,zig,node
KOVA_BIN=/path/to/kova python3 workloads/t1c-json-text/run_bench.py --records 1000 --rounds 2 --json
```

Individual wrappers (`run_kova.sh`, `run_rust.sh`, `run_go.sh`, `run_zig.sh`,
`run_node.sh`) forward all arguments to the runner. The runner:

- discovers toolchains on macOS, Linux, and Windows;
- compiles with `kova build -O3`, `rustc -O`, `go build`, `zig build-exe -OReleaseFast`;
- verifies exact checksum parity for every language;
- reports peak RSS (`max_rss_kib`), wall time, records/sec, matched records/sec,
  and input MiB/s;
- optionally writes aggregate results with `--metrics-json`.

`BENCH_T1C_<LANG>_BIN` overrides a specific toolchain, and `KOVA_BIN` selects
the Kova compiler.

## Oracle

`oracle.py` is the reference implementation:

```bash
python3 workloads/t1c-json-text/oracle.py
python3 workloads/t1c-json-text/oracle.py --records 1000 --rounds 2 --json
python3 workloads/t1c-json-text/oracle.py --emit-payload
```

The projected line format is:

```json
{"id":1,"tenant":"tenant-1","region":"us-west-2","amount":5065,"score":87,"tags":["tag-3","team-1","us-west-2"],"checks_ok":2,"message":"..."}
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest tests/test_t1c_json_text.py -v
```

Tests skip toolchains that are not installed and always assert the oracle
checksum for Kova and every available native implementation.
