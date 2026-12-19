<p><a href="https://github.com/kova-pl/kova"><img src="https://raw.githubusercontent.com/kova-pl/kova/main/assets/brand/kova-logo.svg" alt="Kova" width="44" /></a></p>

# kova-pl/benchmarks

> **Experimental:** Kova and its ecosystem packages are under active early development. APIs, syntax, tooling, and binary formats may change without notice and are not yet recommended for production use.

`kova-pl/benchmarks` provides a reproducible cross-language benchmark harness and longitudinal regression-tracking suite for the Kova programming language alongside reference implementations in Rust, Go, Zig, and Node.js. It is designed for controlled, statistically rigorous measurement rather than marketing comparisons; see [workloads/README.md](./workloads/README.md) for workload contracts and runner details.

## Local benchmark suites and comparisons

The [benchmark methodology](./docs/BENCHMARK_METHODOLOGY.md) explains the four
measurement quadrants in English and Chinese and includes local run recipes.

- [`scripts/kova-poop`](./scripts/kova-poop) interleaves local command runs
  to compare multiple metrics, following Zig’s `poop`.
- [`python3 -m kova_bench.benchstat`](./src/kova_bench/benchstat.py) compares
  Go `benchstat`-compatible results using the Mann-Whitney U test and reports
  geometric means (geomeans). Set `PYTHONPATH=src` from the repository root.

To verify all six local test suites, set `KOVA_BIN` to your compiler or use
the `kova` on your `PATH` and run from the repository root.

```sh
KOVA_BIN="${KOVA_BIN:-$(command -v kova)}" PYTHONPATH=src python3 -m unittest \
  tests/test_benchstat_and_poop.py tests/test_t0d_compiler_specimens.py \
  tests/test_t1e_clbg_codegen.py tests/test_t1f_allocator_burst.py \
  tests/test_t1g_json_corpora_vm.py tests/test_t3b_openloop_tfb.py -v
```

## Governance & Licensing

Original Kova code and documentation are available under [Apache 2.0](./LICENSE-APACHE) or [MIT](./LICENSE-MIT) at your option (`Apache-2.0 OR MIT`). See [LICENSE](./LICENSE).
See the [governance](https://github.com/kova-pl/.github/blob/main/GOVERNANCE.md), [contribution guide](https://github.com/kova-pl/.github/blob/main/CONTRIBUTING.md), [AI policy](https://github.com/kova-pl/.github/blob/main/AI_POLICY.md), and [trademark and brand artwork policy](https://github.com/kova-pl/.github/blob/main/TRADEMARK.md).
