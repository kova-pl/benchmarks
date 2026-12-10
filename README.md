<p><a href="https://github.com/kova-pl/kova"><img src="https://raw.githubusercontent.com/kova-pl/kova/main/assets/brand/kova-logo.svg" alt="Kova" width="44" /></a></p>

# kova-pl/benchmarks

> **Experimental:** Kova and its ecosystem packages are under active early development. APIs, syntax, tooling, and binary formats may change without notice and are not yet recommended for production use.

`kova-pl/benchmarks` provides a reproducible cross-language benchmark harness and longitudinal regression-tracking suite for the Kova programming language alongside reference implementations in Rust, Go, Zig, and Node.js. It is designed for controlled, statistically rigorous measurement rather than marketing comparisons; see [workloads/README.md](./workloads/README.md) for workload contracts and runner details.

## Verification

Install pytest and run `python3 -m pytest -q` with a current Kova compiler on
`PATH` or selected by `KOVA_BIN`. Use `KOVA_ROOT` to include tests that inspect
the core compiler source checkout.

The manual Spot workflow builds and verifies the scheduled Kova workloads
with every scheduled compiler tag on each requested architecture before
provisioning benchmark VMs. Its comparison defaults are `v0.4.6`
and `HEAD`. Both execution and analysis use the same explicit run ID.
Each run stores `manifest.json` beside its GCS `shards/` directory. Resuming
requires the original configuration and suite, and analysis requires every
scheduled shard. For local analysis, place the manifest and shard JSONL files
in the same input directory.
Peer-only runs compare the first two requested languages shared by every
scheduled shard. Each scheduled shard must support a comparison pair.

The Spot bootstrap reads the toolchain lock from the run's suite bundle.
Seed the content-addressed toolchain archives with
`scripts/gcs_seed_cache.sh --remote-seed` for each target architecture.
Kova anchors use the per-tag SHA-256 metadata published by the same script.

## License

Unless explicitly stated otherwise, original code in this repository is dual-licensed under either of:

- [Apache License, Version 2.0](./LICENSE-APACHE)
- [MIT License](./LICENSE-MIT)

at your option (`Apache-2.0 OR MIT`). See [LICENSE](./LICENSE) for details.

### Brand & Artwork Copyright

The **Kova** name and logo are separately copyrighted (`All rights reserved`) and are **not** licensed under Apache-2.0 or MIT. See [TRADEMARK.md](https://github.com/kova-pl/kova/blob/main/TRADEMARK.md).
