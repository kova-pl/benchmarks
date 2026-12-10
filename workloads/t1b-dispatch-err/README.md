# T1-B dispatch and generator parity (B5 successor)

The `t1b-dispatch-err` matrix shard was migrated from the core Kova `benchmarks/cross_lang/b5_dispatch_gen/`
shard at commit `281da163028bd9f989a53b0c2fe876668db90821`.

The workload advances the same recurrence through 5,000,000 iterations in each
phase and compares dynamic trait/interface dispatch, direct or monomorphized
dispatch, generator-style traversal, and a plain loop. The Kova variant also
measures a `Local[i64]` task-local lookup. An input byte selects the implementation:

| Input byte | Input | Checksum (all phases) |
| --- | --- | ---: |
| `0x30` | `"0"` | `2142414646` |
| `0x31` | `"1"` | `882769167` |

The checksum is the required cross-language result. Any phase mismatch must
fail the run.

## Validation

```sh
clang -std=c17 -O2 -Wall -Wextra -Werror workloads/t1b-dispatch-err/main.c \
  -o /tmp/t1b-dispatch-c
go build -trimpath -o /tmp/t1b-dispatch-go workloads/t1b-dispatch-err/main.go
rustc --edition=2024 -C opt-level=3 -C debug-assertions=no \
  workloads/t1b-dispatch-err/main.rs -o /tmp/t1b-dispatch-rust

printf 0 | /tmp/t1b-dispatch-c
printf 0 | /tmp/t1b-dispatch-go
printf 0 | /tmp/t1b-dispatch-rust
```

Compile the Kova variant and verify both inputs:

```sh
kova check workloads/t1b-dispatch-err/main.kova
kova build workloads/t1b-dispatch-err/main.kova -O3 -o /tmp/t1b-dispatch-kova
printf 0 | /tmp/t1b-dispatch-kova
printf 1 | /tmp/t1b-dispatch-kova
```

The matrix runner verifies both seeds and sums the timings of the four shared
phases. The Kova task-local phase is also checked for checksum parity.

## Fair-benchmark charter

- Keep the 5,000,000-iteration count and the same input byte across languages.
- Compare only dispatch phases with equivalent semantics; Keel's additional
  context phase is reported separately.
- Verify every phase against the checksum table before accepting timings.
- Treat results as host- and toolchain-specific and preserve compiler/runtime
  hashes in provenance.
