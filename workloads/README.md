# Workload Runner Contract

Each shard listed in `configs/matrix.json` maps to `workloads/<shard-id>/run_<lang>.sh`.

## Environment Variables Supplied by `kovar_bench.abba`

- `BENCH_WORK_ROOT`: Root workspace on the Spot VM (`/mnt/bench`, mounted on local Titanium NVMe when present).
- `BENCH_SHARD`: Shard identifier (e.g., `t0-compiler-build-x86_64`).
- `BENCH_LANG`: Target language (`kovar`, `rust`, `go`, `zig`, `node`).
- `BENCH_TAG`: For `kovar`, the unpacked anchor or head directory under `/mnt/bench/kovar/<tag>`.
- `BENCH_TRACK`: `idiomatic` or `safe-tuned`.
- `BENCH_LOADGEN_IP`: Internal VPC IP of the co-located `c4-highcpu-8` load generator VM during `T3` stages.
- `KOVAR_BENCH_METRICS_JSON`: Optional output path where the workload script writes deterministic metrics:

```json
{
  "wall_ns": 12450800,
  "alloc_count": 1024,
  "alloc_bytes": 65536,
  "text_bytes": 54208,
  "bss_bytes": 4096
}
```

The last line printed to `stdout` is recorded as the deterministic output checksum.
