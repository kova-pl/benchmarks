# T1-B dispatch and generator parity (B5 successor)

Source-only successor for the `t1b-dispatch-err` matrix shard, migrated
byte-for-byte from the core Kova `benchmarks/cross_lang/b5_dispatch_gen/`
shard at commit `281da163028bd9f989a53b0c2fe876668db90821`.

The workload advances the same recurrence through 5,000,000 iterations in each
phase and compares dynamic trait/interface dispatch, direct or monomorphized
dispatch, generator-style traversal, and a plain loop. The Keel variant also
measures a `Key[i64]` context lookup. An input byte selects the implementation:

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

printf '\0' | /tmp/t1b-dispatch-c
printf '\0' | /tmp/t1b-dispatch-go
printf '\0' | /tmp/t1b-dispatch-rust
```

The Kova source uses the v1.0-era `catch |error|` / `orelse` syntax from the
source commit. Compile it with the compiler pinned to `281da163`:

```sh
KOVA_ROOT=/path/to/kova-core kova build main.keel -O3 -o /tmp/t1b-dispatch-kova
```

Current post-v1.0 compilers intentionally reject that retired syntax; this is
an upstream language-evolution boundary, not a workload regression. There are
no committed result artifacts for this shard.

## Fair-benchmark charter

- Keep the 5,000,000-iteration count and the same input byte across languages.
- Compare only dispatch phases with equivalent semantics; Keel's additional
  context phase is reported separately.
- Verify every phase against the checksum table before accepting timings.
- Treat results as host- and toolchain-specific and preserve compiler/runtime
  hashes in provenance.
