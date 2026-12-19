# T3B · Open-loop HTTP tail latency

Use Python 3.11+, POSIX sockets and ps on Linux or macOS. Select installed
compilers with `--langs`. Kova uses `KOVA_BIN` (default `kova` on PATH).
From the repository root run

```sh
d=workloads/t3b-openloop-tfb
python3 "$d/run_bench.py" --scale small
"$d/run_rust.sh" --duration-sec 60 --rate-rps 2000 --conns 16
python3 "$d/oracle.py"
```

The four run scripts select one language. Small defaults to 100 requests/s
for 1 s, full to 1000 for 10 s, both with four connections. Explicit settings
override these defaults. Each compiler builds a fresh temporary executable
(Kova -O3, clang -O3, rustc opt-level=3, optimized Go). Build and startup
are excluded. Each process prints `ready PORT` on ephemeral IPv4 loopback.
For a running server use `python3 openloop_loadgen.py --port PORT --pid PID`
from this directory with the same load flags.

This is a TFB-style in-memory comparison, independent of official database
scores. The [Fortune seed](https://github.com/TechEmpower/FrameworkBenchmarks/blob/master/toolset/databases/postgres/create-postgres.sql)
has 12 records. Each request adds row 0, sorts raw messages and escapes
ampersands, angle brackets and both quotes (apostrophe as `&#x27;`).
JSON uses the fixed ASCII greeting. C and Rust implement just the benchmark
GET protocol with one thread per connection. Go uses net/http, Kova uses
a task per connection with the worker count set to the connection count.
Do not expose these servers to external traffic.

Every socket first checks all three routes against oracle.py. Both preflight
and timed exchanges require HTTP/1.1 200 OK, exactly the three headers
Content-Type, Content-Length and Connection (keep-alive), and SHA-256 equality.
Header order and name case are immaterial. No retries or reconnects.

One JSON line per language reports overall and per-route distributions.
A producer enqueues round-robin plaintext, JSON and fortunes at **aggregate**
rate R for [0, duration), starting with slot zero. Slot i is due at
start + floor(i × 10⁹ / R) ns. Consumers issue one request at a time per
persistent socket. Outstanding slots accumulate without a queue limit and
drain after the window. Budget memory accordingly. A 10 s exchange timeout
or verification failure invalidates the run.

* `uncorrected_ns` measures client send to complete body. `corrected_ns`
  starts at the intended slot, including scheduler lag and socket queueing.
  No synthetic samples. HdrHistogram reports upper equivalent values
  (three significant digits), so even a percentile slightly above the raw
  observed Max is possible. Small runs check correctness only. Collect
  far more than 10,000 samples per endpoint before interpreting P99.99.
* `drain_ns` measures excess completion time beyond the window. A growing
  drain or gap between distributions can also indicate Python or host
  saturation. Sweep rates, check client CPU and repeat below saturation.
* RSS is sampled in KiB from the server PID approximately every 50 ms.
  Peak includes drain. Steady is the median over the second half of the
  arrival window, falling back to the last observation for short windows.
  Samples can miss transient peaks. These two summaries cannot show decay.
