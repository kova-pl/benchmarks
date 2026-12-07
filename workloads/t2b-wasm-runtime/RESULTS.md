# T2-B Wasm32 Runtime Benchmark

Measured locally on the host below with Node.js V8. All four backends were
available and executed. Values are medians from the recorded run; see
`results.json` for every sample, build command, and artifact digest.

| Backend | Status | Cold build ms | Warm build ms | Disk write B | Wasm raw B | Wasm gzip-9 B | Cold instantiate ms | Exec ms | MB/s | Checksum |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `kova` | `ok` | 49.073 | 51.105 | 4595 | 4595 | 3065 | 0.050 | 50.948 | 329.3 | `4534571369389734676` |
| `rust` | `ok` | 48.202 | 48.548 | 1568 | 1568 | 1493 | 0.047 | 51.742 | 324.2 | `4534571369389734676` |
| `zig` | `ok` | 113.000 | 109.893 | 706 | 706 | 445 | 0.049 | 51.362 | 326.6 | `4534571369389734676` |
| `js` | `ok` | - | - | - | 1283 | 643 | - | 1635.720 | 10.3 | `4534571369389734676` |

Host: macOS 27.0.1 arm64, Node.js v26.4.0, Kova 0.2.0 (stage1 self-hosted),
Rust target `wasm32-wasip1`, Zig 0.15.2. JavaScript reports source script bytes
rather than a Wasm artifact.
