# Live T2-B Wasm32 Run

Measured locally on the host below with Node.js V8. All four backends were
available and executed. Values are medians from the recorded run; see
`results.json` for every sample, build command, and toolchain digest.

| Backend | Cold build ms | Warm build ms | Disk write B | Wasm raw B | Wasm gzip-9 B | Cold instantiate ms | Exec ms | Exec MB/s | Checksum |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Kova `-O3` | 53.110 | 52.935 | 4595 | 4595 | 3065 | 0.053 | 53.887 | 311.3 | `4534571369389734676` |
| Rust `opt-level=3` | 49.761 | 50.834 | 1568 | 1568 | 1493 | 0.044 | 55.359 | 303.1 | `4534571369389734676` |
| Zig `ReleaseFast` | 115.419 | 115.619 | 706 | 706 | 445 | 0.046 | 54.481 | 307.9 | `4534571369389734676` |
| Pure JS (V8) | - | - | - | 1283 | 643 | - | 1643.537 | 10.2 | `4534571369389734676` |

Host: macOS 27.0.1 arm64, Node.js v26.4.0, Kova 0.2.0 (stage1 self-hosted),
Rust target `wasm32-wasip1`, Zig 0.15.2. The JavaScript row reports source
script bytes rather than a Wasm artifact.
