# T3 HTTP/1.1 + H2-Frame Gateway (`t3-http-gateway`)

Five-language (`kova`, `rust`, `go`, `zig`, `node`) production gateway workload measuring HTTP/1.1 keep-alive + RFC 9113 H2-frame routing, Bearer HMAC token authentication, OTLP JSON trace payload transformation, and **I-2 Production Observability Tax** under open-loop constant-rate pacing.

## Architecture & Fairness Contracts

1. **Open-Loop Coordinated-Omission-Free Load Generation (`open_loop_loadgen.py` + `oha 1.5.0`)**:
   - Requests are scheduled at deterministic arrival timestamps $t_{\text{sched}}(i) = t_0 + i \cdot \Delta t$.
   - End-to-end request latency is anchored to $t_{\text{done}}(i) - t_{\text{sched}}(i)$ (and drives `oha --latency-correction` when `oha` or `BENCH_LOADGEN_IP` cross-VM `COLLOCATED` gVNIC topology is active), preventing stall-induced Coordinated Omission.
2. **Gateway Middleware & Routes**:
   - Keyed two-pass HMAC-FNV32 Bearer authentication (`401 Unauthorized` on bad/missing token).
   - `POST /v1/otlp/traces`: parses OTLP span JSON (`trace_id`, `span_id`, `service`, `duration_us`, `attrs`) and computes deterministic shard + 30-bit transform digest.
   - `POST /v1/h2-frame`: decodes 9-byte RFC 9113 HTTP/2 frame header (`length24`, `type`, `flags`, 31-bit odd client `stream_id`) + payload and rejects malformed/even-stream frames with `400 Bad Request`.
3. **I-2 Observability Tax A/B Comparison**:
   - Executes back-to-back `obs=off` vs `obs=prod-standard` (structured span timing + 1024-slot ring buffer diagnostics) and evaluates `obs_tax_rps_delta_pct` and `obs_tax_p99_us_delta` against I-2 thresholds, reporting `P50 / P99 / P99.9` open-loop latencies.
   - Preserves E01 baseline sources (`api.kova`, `legacy.kova`, `native.kova`, `main.c`, `main.go`, `main.rs`, `loadgen.go`) alongside v0.4.5-native `kova/e01_native_v045.kova` and `kova/main.kova`.
