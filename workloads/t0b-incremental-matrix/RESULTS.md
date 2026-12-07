# T0-B · Incremental compile matrix

Kova compile time, peak RAM, cache disk footprint, and total disk writes across cache-acceleration and codegen-unit matrices.

Every row verifies the exact signed 64-bit executable checksum after the build. Wall time is the measured compiler invocation; priming builds and output checks run outside it.

## Provenance

| Field | Value |
| --- | --- |
| platform | `Darwin arm64` |
| uname | `Darwin 27.0.0` |
| python | `3.15.2` |
| compiler_version | `kova 0.2.0 (stage1 self-hosted)` |
| compiler_sha256 | `ca0e57b7faffb1ff56fdb2ee43bbc713e6bcd3d8ba06df4eb3f918858c0e738f` |
| compiler | `kova` |
| toolchains | `{'kova': 'kova 0.2.0 (stage1 self-hosted)'}` |

## Configuration

| Field | Value |
| --- | --- |
| Packages | 20, 50 |
| Scenarios | cold, warm_noop, warm_restore, private_body_edit, public_sig_edit |
| Cache acceleration | 0, 1 |
| CGU counts | 1, 2, 4 |
| Rounds | 3 measured |
| Optimisation | `-O0` |

`auto` is not a valid `KEEL_CGU_COUNT`: the compiler accepts an integer and treats `<= 1` as single-module codegen. Smaller scalar changes can leave CGU shards hot even when the frontend cache invalidates.

## Results

Values are medians across measured rounds. RAM and footprint use MiB; executable size uses KiB.
Peak RAM takes the larger of NSProcess/resource high-water and profiler tree observations.

| Packages | Accel | CGUs | Scenario | Wall ms | Peak RAM MiB | Cache peak MiB | Cache final MiB | Write MiB | Binary KiB | CGU hit/total | Frontend hit/patch/invalidate |
| ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 20 | 0 | 1 | cold | 1854.434 | 82.891 | 0.159 | 0.159 | 0.500 | 111.234 | 0/0 | 0/0/0 |
| 20 | 0 | 1 | private_body_edit | 2535.337 | 83.844 | 0.198 | 0.198 | 0.305 | 111.250 | 0/0 | 0/0/1 |
| 20 | 0 | 1 | public_sig_edit | 2384.675 | 83.656 | 0.172 | 0.172 | 0.277 | 111.250 | 0/0 | 0/0/1 |
| 20 | 0 | 1 | warm_noop | 1883.390 | 60.469 | 0.159 | 0.159 | 0.258 | 111.234 | 0/0 | 0/0/0 |
| 20 | 0 | 1 | warm_restore | 2033.562 | 60.328 | 0.159 | 0.159 | 0.258 | 111.234 | 0/0 | 0/0/0 |
| 20 | 0 | 2 | cold | 1657.847 | 81.344 | 0.218 | 0.218 | 0.598 | 111.016 | 0/2 | 0/0/0 |
| 20 | 0 | 2 | private_body_edit | 1933.794 | 81.062 | 0.284 | 0.284 | 0.277 | 111.031 | 1/2 | 0/0/1 |
| 20 | 0 | 2 | public_sig_edit | 1192.010 | 69.328 | 0.231 | 0.231 | 0.141 | 111.016 | 2/2 | 0/0/1 |
| 20 | 0 | 2 | warm_noop | 2029.148 | 45.844 | 0.218 | 0.218 | 0.121 | 111.016 | 2/2 | 0/0/0 |
| 20 | 0 | 2 | warm_restore | 1872.773 | 45.844 | 0.218 | 0.218 | 0.121 | 111.016 | 2/2 | 0/0/0 |
| 20 | 0 | 4 | cold | 1114.888 | 80.016 | 0.224 | 0.224 | 0.645 | 111.453 | 0/4 | 0/0/0 |
| 20 | 0 | 4 | private_body_edit | 1254.104 | 79.078 | 0.277 | 0.277 | 0.242 | 111.500 | 3/4 | 0/0/1 |
| 20 | 0 | 4 | public_sig_edit | 1209.618 | 69.328 | 0.237 | 0.237 | 0.141 | 111.484 | 4/4 | 0/0/1 |
| 20 | 0 | 4 | warm_noop | 782.630 | 45.812 | 0.224 | 0.224 | 0.121 | 111.453 | 4/4 | 0/0/0 |
| 20 | 0 | 4 | warm_restore | 1191.354 | 45.844 | 0.224 | 0.224 | 0.121 | 111.453 | 4/4 | 0/0/0 |
| 20 | 1 | 1 | cold | 1606.931 | 94.031 | 0.317 | 0.317 | 0.684 | 111.234 | 0/0 | 0/0/0 |
| 20 | 1 | 1 | private_body_edit | 1489.476 | 85.578 | 0.483 | 0.483 | 0.449 | 111.250 | 0/0 | 0/0/1 |
| 20 | 1 | 1 | public_sig_edit | 1707.726 | 85.562 | 0.457 | 0.457 | 0.422 | 111.250 | 0/0 | 0/0/1 |
| 20 | 1 | 1 | warm_noop | 969.205 | 60.969 | 0.317 | 0.317 | 0.145 | 111.234 | 0/0 | 0/0/0 |
| 20 | 1 | 1 | warm_restore | 969.109 | 60.734 | 0.317 | 0.317 | 0.254 | 111.234 | 0/0 | 0/0/0 |
| 20 | 1 | 2 | cold | 1190.085 | 89.688 | 0.376 | 0.376 | 0.781 | 111.016 | 0/2 | 0/0/0 |
| 20 | 1 | 2 | private_body_edit | 1034.281 | 80.625 | 0.569 | 0.569 | 0.422 | 111.031 | 1/2 | 0/0/1 |
| 20 | 1 | 2 | public_sig_edit | 876.495 | 71.375 | 0.516 | 0.516 | 0.285 | 111.016 | 2/2 | 0/0/1 |
| 20 | 1 | 2 | warm_noop | 977.554 | 46.578 | 0.376 | 0.376 | 0.008 | 111.016 | 2/2 | 0/0/0 |
| 20 | 1 | 2 | warm_restore | 653.218 | 46.312 | 0.376 | 0.376 | 0.117 | 111.016 | 2/2 | 0/0/0 |
| 20 | 1 | 4 | cold | 1411.112 | 89.656 | 0.383 | 0.383 | 0.859 | 111.453 | 0/4 | 0/0/0 |
| 20 | 1 | 4 | private_body_edit | 861.401 | 80.078 | 0.563 | 0.563 | 0.387 | 111.500 | 3/4 | 0/0/1 |
| 20 | 1 | 4 | public_sig_edit | 844.365 | 71.422 | 0.523 | 0.523 | 0.285 | 111.484 | 4/4 | 0/0/1 |
| 20 | 1 | 4 | warm_noop | 870.947 | 46.609 | 0.383 | 0.383 | 0.008 | 111.453 | 4/4 | 0/0/0 |
| 20 | 1 | 4 | warm_restore | 892.251 | 46.328 | 0.383 | 0.383 | 0.117 | 111.453 | 4/4 | 0/0/0 |
| 50 | 0 | 1 | cold | 1216.869 | 101.047 | 0.210 | 0.210 | 0.754 | 132.484 | 0/0 | 0/0/0 |
| 50 | 0 | 1 | private_body_edit | 1186.601 | 103.031 | 0.280 | 0.280 | 0.441 | 132.484 | 0/0 | 0/0/1 |
| 50 | 0 | 1 | public_sig_edit | 1144.656 | 103.031 | 0.239 | 0.239 | 0.398 | 132.484 | 0/0 | 0/0/1 |
| 50 | 0 | 1 | warm_noop | 822.156 | 70.719 | 0.210 | 0.210 | 0.363 | 132.484 | 0/0 | 0/0/0 |
| 50 | 0 | 1 | warm_restore | 737.064 | 70.812 | 0.210 | 0.210 | 0.363 | 132.484 | 0/0 | 0/0/0 |
| 50 | 0 | 2 | cold | 1132.147 | 98.219 | 0.307 | 0.307 | 0.898 | 131.641 | 0/2 | 0/0/0 |
| 50 | 0 | 2 | private_body_edit | 1159.130 | 98.828 | 0.431 | 0.431 | 0.418 | 131.672 | 1/2 | 0/0/1 |
| 50 | 0 | 2 | public_sig_edit | 1111.977 | 80.438 | 0.336 | 0.336 | 0.176 | 131.656 | 2/2 | 0/0/1 |
| 50 | 0 | 2 | warm_noop | 913.780 | 47.953 | 0.307 | 0.307 | 0.141 | 131.641 | 2/2 | 0/0/0 |
| 50 | 0 | 2 | warm_restore | 896.050 | 47.984 | 0.307 | 0.307 | 0.141 | 131.641 | 2/2 | 0/0/0 |
| 50 | 0 | 4 | cold | 1346.490 | 95.859 | 0.315 | 0.315 | 0.988 | 132.094 | 0/4 | 0/0/0 |
| 50 | 0 | 4 | private_body_edit | 1413.162 | 96.625 | 0.421 | 0.421 | 0.371 | 132.125 | 3/4 | 0/0/1 |
| 50 | 0 | 4 | public_sig_edit | 1093.755 | 80.516 | 0.344 | 0.344 | 0.180 | 132.125 | 4/4 | 0/0/1 |
| 50 | 0 | 4 | warm_noop | 878.283 | 48.000 | 0.315 | 0.315 | 0.145 | 132.094 | 4/4 | 0/0/0 |
| 50 | 0 | 4 | warm_restore | 899.541 | 48.047 | 0.315 | 0.315 | 0.145 | 132.094 | 4/4 | 0/0/0 |
| 50 | 1 | 1 | cold | 1482.975 | 113.453 | 0.397 | 0.397 | 0.969 | 132.484 | 0/0 | 0/0/0 |
| 50 | 1 | 1 | private_body_edit | 1741.132 | 106.344 | 0.621 | 0.621 | 0.523 | 132.484 | 0/0 | 0/0/1 |
| 50 | 1 | 1 | public_sig_edit | 1232.300 | 106.328 | 0.580 | 0.580 | 0.574 | 132.484 | 0/0 | 0/0/1 |
| 50 | 1 | 1 | warm_noop | 1005.316 | 72.625 | 0.397 | 0.397 | 0.227 | 132.484 | 0/0 | 0/0/0 |
| 50 | 1 | 1 | warm_restore | 1003.279 | 72.266 | 0.397 | 0.397 | 0.359 | 132.484 | 0/0 | 0/0/0 |
| 50 | 1 | 2 | cold | 1424.908 | 105.312 | 0.493 | 0.493 | 1.109 | 131.641 | 0/2 | 0/0/0 |
| 50 | 1 | 2 | private_body_edit | 1433.411 | 97.141 | 0.771 | 0.771 | 0.590 | 131.672 | 1/2 | 0/0/1 |
| 50 | 1 | 2 | public_sig_edit | 1225.348 | 83.984 | 0.676 | 0.676 | 0.348 | 131.656 | 2/2 | 0/0/1 |
| 50 | 1 | 2 | warm_noop | 733.432 | 50.375 | 0.493 | 0.493 | 0.008 | 131.641 | 2/2 | 0/0/0 |
| 50 | 1 | 2 | warm_restore | 746.740 | 49.797 | 0.493 | 0.493 | 0.137 | 131.641 | 2/2 | 0/0/0 |
| 50 | 1 | 4 | cold | 1883.258 | 104.953 | 0.501 | 0.501 | 1.176 | 132.094 | 0/4 | 0/0/0 |
| 50 | 1 | 4 | private_body_edit | 1526.469 | 96.891 | 0.762 | 0.762 | 0.547 | 132.125 | 3/4 | 0/0/1 |
| 50 | 1 | 4 | public_sig_edit | 1283.636 | 84.250 | 0.685 | 0.685 | 0.355 | 132.125 | 4/4 | 0/0/1 |
| 50 | 1 | 4 | warm_noop | 944.541 | 50.438 | 0.501 | 0.501 | 0.008 | 132.094 | 4/4 | 0/0/0 |
| 50 | 1 | 4 | warm_restore | 883.494 | 49.922 | 0.501 | 0.501 | 0.141 | 132.094 | 4/4 | 0/0/0 |

## Resource accounting

The runner reuses `src/kova_bench/profiler.py` without changes. On macOS, resident memory combines `wait4`/`proc_pid_rusage` lifetimes with periodic process-group sampling; disk writes come from per-process `ri_diskio_byteswritten` counters and directory footprint sampling. On Linux, `/proc/<pid>/io` adds descendant I/O before reaping and `/proc` memory supplies tree peaks. On Windows, the suspended root is assigned to a Win32 Job Object before resume; Job Object Class 8 supplies basic/I-O accounting and Class 9 supplies peak job/process commit, while exact write bytes come from the job's `WriteTransferCount`.

Cache disk footprint is the apparent byte sum of the local and global cache trees. Write bytes are the profiler's native counter where present, otherwise the measured footprint growth lower bound; the per-round method is retained in `results.json`.
