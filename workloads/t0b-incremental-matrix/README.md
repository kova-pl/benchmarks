# T0-B · Incremental compile matrix

This suite measures Kova's compiler cost on deterministic 20- and 50-package monorepos across cache-acceleration and code-generation-unit (CGU) settings. It records wall time, peak RAM, cache disk footprint, disk bytes written, executable size, exact checksums, and the compiler's own cache/CGU timing counters.

## Workload

Each generated workspace has one `main.kova` executable and N packages under `src/pkgNNN/pkgNNN.kova` (with a root `mod.kova` manifest). Packages form a private chain from `pkg000` to the leaf. The shared package `N/4` is imported by every fifth downstream package, so public edits reach several consumers while private leaf edits stay local.

The generator is deterministic and has no third-party dependencies. Package source is intentionally small and repetitive; the matrix measures compiler pipeline and cache behavior, not application compute.

## Scenarios

| Scenario | Starting state |
| --- | --- |
| `cold` | Fresh source tree, empty local and global caches, no executable |
| `warm_noop` | Verified baseline build, intact executable, zero source edits |
| `warm_restore` | Verified baseline build, executable deleted, warm caches |
| `private_body_edit` | Verified baseline build, one private bias body changed from `+3` to `+11` in the leaf package |
| `public_sig_edit` | Verified baseline build, one exported parameter type changed from `BiasInput` to `BiasWideInput` in the shared package |

Private-edit and public-edit scenarios use independently cloned baseline workspaces and caches. A public edit intentionally leaves the executable's value unchanged; it exercises signature invalidation and downstream invalidation scope without making the checksum oracle depend on an ABI accident. Every build's stdout is verified against `expected_checksum()` after measurement, outside the timed compiler invocation.

## Matrix

The checked-in run uses:

- packages: `20,50`
- `KEEL_CACHE_ACCEL`: `0,1`
- `KEEL_CGU_COUNT`: `1,2,4`
- optimisation: `-O0`, where Kova exposes CGU sharding
- rounds: `3` measured rounds

`auto` is not accepted for `KEEL_CGU_COUNT`: the compiler parses an integer and treats values `<= 1` as single-module codegen. The report records `auto_supported: false`.

## Resource accounting

`run_bench.py` imports `src/kova_bench/profiler.py` unchanged and calls `profile_command()` for each measured build:

- **macOS/Darwin**: `wait4` plus `proc_pid_rusage` lifetime records and process-group sampling supply resident/physical peaks and per-process disk read/write counters.
- **Linux**: `/proc/<pid>/stat`/`VmHWM`, `/proc/<pid>/io`, and `wait4` provide descendant-aware memory and I/O totals before the root is reaped.
- **Windows**: the root starts suspended, is assigned to a Win32 Job Object, then resumes. Job Object Class 8 provides basic/I-O accounting; Class 9 provides peak job/process commit. Exact write bytes use the job's `WriteTransferCount`.

Cache footprint is the profiler's apparent-file-size sum over the local and global cache trees. Peak RAM is the maximum of the OS high-water mark and the profiler's tree/lifetime observations across platforms (`peak_memory_kib`).

The measured compiler is launched directly under the profiler. A tiny sidecar (`measure_command.py`) returns after the real process exits and writes the compiler's JSON timing record to a log; it does not materially change the compiler's memory/write totals. Priming builds run outside the profiler using the same sidecar.

## Run

```sh
PYTHONPATH=src python3 workloads/t0b-incremental-matrix/run_bench.py \
  --packages 20,50 \
  --cache-accel 0,1 --cgu-counts 1,2,4 --rounds 3 \
  --out-json workloads/t0b-incremental-matrix/results.json \
  --out-md workloads/t0b-incremental-matrix/RESULTS.md
```

Compiler discovery checks `--kova`, `KOVA_BIN`, `KEEL_BIN`, then `build-unified/kova`, `build/kova`, `build/macos-arm64-release/kova`, and finally `PATH`. To select a compiler through `KOVA_BIN`:

```sh
PYTHONPATH=src python3 workloads/t0b-incremental-matrix/run_bench.py \
  --kova "$KOVA_BIN" \
  --out-json /tmp/t0b-results.json --out-md /tmp/t0b-results.md
```

Results are sanitized: absolute paths are replaced with `<path>`, and provenance contains only platform, Python version, compiler hash/version, and timing metadata. No hostnames, IP addresses, or user-specific absolute paths are emitted.

## Files

- `run_bench.py` — deterministic generator/oracle, matrix runner, resource reporting, sanitization
- `measure_command.py` — sidecar that preserves the compiler's timing JSON while keeping the measured tree small
- `capture_output.py` — helper used by priming builds to retain build logs
- `README.md` — workload and method documentation
- `RESULTS.md` — sanitized macOS arm64 live results
- `results.json` — machine-readable results, per-round records, and cache/CGU counters

## Verification

```sh
PYTHONPATH=src python3 -m unittest tests/test_t0b_incremental.py -v
```

The unit tests cover the DAG/oracle, exact single-file edits, environment isolation, timing parsing, report rendering, and live profiler accounting. The live smoke test runs the 20-package matrix once and requires all five checksums plus positive resource metrics.
