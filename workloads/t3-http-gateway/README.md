# T3 HTTP gateway (B3 successor)

Source-only successor for the `t3-http-gateway` matrix shard, migrated
byte-for-byte from the core Kova `benchmarks/cross_lang/b3_http_api/` shard at
commit `281da163028bd9f989a53b0c2fe876668db90821`.

The shard drives 10,000 `POST /orders` requests over 32 and 64 concurrent
HTTP/1.1 connections. It rejects a malformed order during preflight, verifies
HTTP version, status, content type, and exact response body, and requires zero
errors and zero new measured connections.

| File | Role |
| --- | --- |
| `main.go` | Go `net/http` server |
| `main.rs` | Rust std-only threaded TCP server |
| `main.c` | C pthread/POSIX socket server |
| `native.kova` | Kova native HTTP framing adapter |
| `legacy.kova` | Kova compatibility adapter for pre-hardening runtimes |
| `api.kova` | Shared Kova request validation and response formatting |
| `loadgen.go` | Shared dependency-free loopback load generator |

## Shared order codec

The Go, C, Rust, and Kova variants use the shared order codec archived at
`workloads/_archive/core-cross-lang/order/`. A B3 runner must stage the shard
and codec as sibling directories, matching the original core layout:

```text
sources/
  t3_http_gateway/
    main.c
    main.rs
    ...
  order/
    order.go
    order.h
    order.rs
    order.keel
```

The Go build compiles `main.go` together with `order.go`; `main.c` includes
`../order/order.h`; `main.rs` imports `../order/order.rs`; and `api.kova`
imports the `order` package. The source files intentionally remain
byte-identical to the core commit; staging is the runner's job.

## Validation

Go, C, and Rust can be compiled directly from this directory after staging the
order codec. Kova compilation also needs the matching core `std/` checkout:

```sh
KOVA_ROOT=/path/to/kova-core \
  kova build native.kova -O3 -o /tmp/t3-http-gateway
```

`native.kova` requires a runtime that exports the HTTP keep-alive framing ABI;
use `legacy.kova` for older runtimes. There are no committed result artifacts
for this shard. Smoke or loaded reports must stay outside the worktree.

## Fair-benchmark charter

- Use the same order fixtures, warmup count, request count, and connection
  widths for every language.
- Keep the load generator on the same host and otherwise idle.
- A measured row must report zero errors and zero new connections for
  keep-alive mode.
- Treat results as host- and toolchain-specific; compare only runs with
  matching compiler/runtime hashes and provenance.
