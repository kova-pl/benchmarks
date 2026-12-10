# Compiler resources

Compare Kova, Rust, Go, and Zig on the same 10-, 50-, or 200-package dependency graph. Each graph has an executable that exercises every package. A shared package feeds a tree of diamond dependencies, with at most eight dependency edges between the shared package and any downstream package. Rust uses workspace crates, Go uses internal packages, Zig uses source modules, and Kova uses `mod.kova` and `.kova` sources.

## Run

Use Python 3.10+ on macOS, Linux, or Windows, with the selected native toolchains installed. The runner uses the Python standard library. Use Kova v0.4.6 or newer, Rust with Cargo, Go 1.22 or newer, and Zig 0.16.0. Keep the paths to required native linkers and SDKs available to the toolchains.

```sh
python3 workloads/t0-compiler-resources/run_bench.py \
  --langs kova,rust,go,zig --packages 10,50,200 --kova /path/to/kova \
  --opt release --rounds 3 --out-json results.json --out-md results.md
```

On Windows, invoke the script with `py -3` and pass the path to `kova.exe` or set `KOVA_BIN`. Select only installed toolchains with `--langs`. The defaults are all four languages, all three tiers, release mode, and three rounds. JSON goes to stdout when `--out-json` is omitted. Progress goes to stderr.

The release builds use Kova `-O3`, Cargo's stripped release profile, Go's optimized build with debug and symbol stripping, and Zig `ReleaseFast` with stripping. The Kova size is that of the compiler's linked release executable. Debug uses Kova `-O0`, Cargo's dev profile, Go `-N -l`, and Zig `Debug`.

## Scenarios

| Scenario | Starting point | Change |
| --- | --- | --- |
| `cold_clean` | Fresh workspace and empty toolchain caches | Build the entire graph |
| `warm_noop` | Verified cold build | Rebuild with zero source changes |
| `incr_private_body` | Verified warm build | Change one private function body in the last leaf package |
| `incr_public_api` | Independently built and verified baseline | Change a public constant used by multiple direct importers |

Every scenario executes the output and verifies the exact decimal signed 64-bit checksum against the same Python oracle. Source edits, baseline setup for the public case, and executable verification occur outside the measured build commands. The public edit's workspace starts fresh for each round so its cache contains the baseline only.

Kova's local and global cache paths are set explicitly, including `KEEL_GLOBAL_CACHE_DIR`. Go's build and module caches are isolated. Rust's artifacts and compiler build state live in the Cargo target directory, and its Cargo home is isolated. Zig's local and global caches are isolated from its install prefix. Build artifacts and compiler temporary files share the build directory. The toolchain installation, SDK, and OS file cache are shared across rounds.

## Measurement

JSON includes one row per language, tier, and scenario. Each numeric field is the median across rounds, with the individual samples available under `rounds`. The Markdown report displays the medians to three decimal places. Checksums are JSON strings so consumers preserve every digit.

| Field | Meaning |
| --- | --- |
| `wall_ms` | Monotonic elapsed time of the build command in milliseconds |
| `peak_rss_mb` | Maximum sampled sum of resident memory across the build tree, with an available per-process high-water mark used as a floor |
| `peak_job_commit_mb` | Kernel-reported peak committed memory for the Windows Job Object, available when job measurement succeeds for every round |
| `build_dir_mb`, `cache_dir_mb` | Peak sampled and final logical file bytes in each tree, with hard links deduplicated within each tree when file identities are available |
| `disk_write_mb` | Native write counter or filesystem growth estimate, annotated with the source for each round |
| `binary_kb` | Size of the final executable |

The `_mb` and `_kb` fields use MiB and KiB. RSS is sampled about every 10 ms and footprint about every 50 ms. Short-lived processes and artifacts can fall between samples. The RSS sum can count pages shared by multiple processes.

- macOS samples each observed process's `proc_pid_rusage` disk-write counter. A child can finish between samples or write again before it exits. [Apple XNU rusage fields](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/resource.h)
- Linux reads `write_bytes` from `/proc/<pid>/io` on the exited compiler before reaping it. This includes I/O charged to children that the compiler waited for. [Linux kernel procfs documentation](https://www.kernel.org/doc/html/latest/filesystems/proc.html)
- Windows starts the compiler suspended and assigns it to a Job Object before resuming it. Job I/O counts write transfers, including non-storage I/O. If the host prevents job assignment, the collector uses the root process's working set and `GetProcessIoCounters`. [Windows Job Object I/O accounting](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_and_io_accounting_information)

When the native counter is unavailable or smaller than the visible filesystem growth, the row uses `filesystem_delta_lower_bound`. This fallback takes the maximum observed net growth across the build and cache trees, using allocated blocks where available. It can miss overwrites and transient writes, and copy-on-write filesystems can affect the block estimate. Each round records the raw counter and filesystem estimate for comparison. A zero records zero observed bytes for that method.

## Workload wrappers

The four `run_<lang>.sh` scripts implement the workload runner contract. They default to 50 packages, one round, and release mode. Override these values using `BENCH_T0_PACKAGES`, `BENCH_T0_ROUNDS`, or `BENCH_T0_OPT`. The wrappers use toolchains staged under `BENCH_WORK_ROOT`, when present, and select the staged Kova compiler using `BENCH_TAG`. Set `KOVA_BIN` for a local Kova run.

A wrapper prints the last tier's public-edit checksum on its final stdout line. When `KOVA_BENCH_METRICS_JSON` is set, it writes the full report with top-level `wall_ns` (sum of scenario medians) and `max_rss_kib` (largest scenario median).
