# T1-F allocator burst and RSS decay

These four single-process traces adapt allocator stress patterns from
mimalloc-bench to reproducible request workloads. They use the platform's
standard allocators. No mimalloc installation is needed.

## Running

From this directory, set `KOVA_BIN` to the Kova executable or put `kova` on
PATH. Use Python 3.10+, Clang and ar on Linux or macOS. Each port also needs
its own compiler. Go uses cgo. Set `ZIG_BIN` to a Zig 0.15.2 executable if
that version is outside PATH.

```sh
python3 oracle.py --scale small
python3 run_bench.py --scale small --langs kova,c,rust,go --rounds 1
python3 run_bench.py --scale default --langs kova,c,rust,go,zig --rounds 3
for policy in adaptive first-chunk keep-all; do
    ./run_kova.sh --scale default --kova-policy "$policy" --rounds 3
done
```

The other single-language entry points are `run_c.sh`, `run_rust.sh`,
`run_go.sh` and `run_zig.sh`. The default language list is kova,c,rust,go.
The runner builds once per language in a temporary directory and starts a
fresh child per round. Each validated run prints a `METRICS` JSON object and
a decimal checksum on the next line. The native programs accept
`--scale small|default` and Kova accepts `--kova-policy` directly. The defaults
are `default` and `adaptive`. Native phase markers go to stderr.

## Work per process

| Scale | N | B | Expected unsigned 64-bit checksum |
| --- | ---: | ---: | ---: |
| small | 256 | 8 | 6705848380440371881 |
| default | 4096 | 128 | 4332074094180808185 |

Each port prefills an 8 MiB + 256 byte source with repeating bytes 0 through
255 before timing. Every allocation copies a full slice starting at the
request or node index modulo 256. The oracle models the length and endpoint
bytes of each consumed buffer. Starting at 17, the running checksum XORs
their sum into the state and multiplies by 1,000,003 modulo 2^64.

* **burst-rss-decay** times each allocation, copy, read and reset or release.
  N requests of 8–32 KiB precede B requests of 4–8 MiB and 3N more small
  requests. Kova uses one ScopeArena with a 32 KiB initial chunk and 64 MiB
  budget. Zig resets an ArenaAllocator with retain_capacity. C uses malloc
  and free, Rust uses owned vectors, and Go lets the GC reclaim slices.
* **larson-churn** starts with N live buffers. Each of 16N timed steps uses
  an LCG to replace one slot, then reads that slot and its neighbor. The
  final traversal covers every survivor. This and subsequent kernels use
  64–4096 byte nodes, Kova Bytes and Zig's general purpose allocator.
* **rptest-mixed** times N waves. One node per wave stays live through the
  RSS sample and final traversal. Nine scratch nodes are consumed immediately.
* **xmalloc-handoff** times N synchronous producer-to-consumer transfers.
  The producer builds 32 owned messages per batch. The consumer reads them
  in order and releases the batch. This measures ownership transfer within
  one thread and excludes queue scheduling.

## Reading the metrics

`wall_ns` sums the four kernel durations. These include setup and final
traversals within the kernel and phase probes. Source initialization, process
startup, compilation, sorting and JSON output are excluded. The shared C
meter sorts every latency sample and takes rank ceil(p × count). The top
level reports the burst histogram across all three phases. Each entry in
`kernels` has its own wall time, request count, phase RSS and p50, p95, p99
and p999 (99.9th percentile) in nanoseconds. Go collects request times with
its native monotonic timer and transfers a histogram at each kernel end.

The child reads current RSS via Mach task info on macOS or /proc/self/statm
on Linux. `baseline_rss_kib`, `peak_rss_kib` and `post_burst_rss_kib` are
snapshots after the warm, spike and recovery phases, respectively.
`steady_rss_kib` aliases the recovery reading. The spike snapshot follows the
last reset, so a transient allocation can exceed this value.

`decay_ratio = (peak - post) / (peak - baseline)` measures the fraction of
excess RSS released. It is null when the spike has no positive excess.
Negative values indicate continued growth. Kova's `arena_retained_bytes`
lists the corresponding three arena capacities. Allocator caching can keep
process RSS high even after the arena shrinks. The suite does not force GC
or OS page reclamation.

The runner also samples the child every 10 ms using /proc/PID/status or ps.
`rss_timeline_us_kib` contains pairs of elapsed microseconds since launch
and RSS in KiB. `external_peak_rss_kib` is their maximum, or null if the
child exited before a reading. This timeline includes startup and can miss
short phases. If a native RSS query fails, the child waits at that phase
boundary for an immediate external reading over a socket pair. The runner
rejects a run if both methods fail.
