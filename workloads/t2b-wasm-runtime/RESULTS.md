# T2-B Wasm32 Runtime Benchmark

Measured locally with Node.js V8; all four backends were available. Values
are medians from the run recorded in `results.json`.

- Host: `macOS-27.0.1-arm64-arm-64bit-Mach-O` / `arm64`
- Node: `v26.4.0`
- Kova: `kova 0.2.0 (stage1 self-hosted)`
- Target: `wasm32-unknown-unknown`
- Buffer: `1048576` bytes, passes: `16`
- Expected checksum: `4534571369389734676`

| Backend | Status | Cold build ms | Warm build ms | Disk write B | Wasm raw B | Wasm gzip-9 B | Cold instantiate ms | Exec ms | MB/s | Checksum |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `kova` | `ok` | 50.797 | 52.701 | 4595 | 4595 | 3065 | 0.053 | 51.282 | 327.2 | `4534571369389734676` |
| `rust` | `ok` | 49.419 | 48.811 | 1568 | 1568 | 1493 | 0.046 | 51.668 | 324.7 | `4534571369389734676` |
| `zig` | `ok` | 104.747 | 112.624 | 706 | 706 | 445 | 0.042 | 53.465 | 313.8 | `4534571369389734676` |
| `js` | `ok` | - | - | - | 1283 | 643 | - | 1626.036 | 10.3 | `4534571369389734676` |
