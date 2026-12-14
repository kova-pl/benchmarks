"""Unit tests for benchctl export-website (kova.website_benchmarks.v1)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from kova_bench.cli import main as cli_main
from kova_bench.website_export import (
    HOMEPAGE_CARDS,
    HOMEPAGE_LANGUAGES,
    MAX_WEBSITE_JSON_BYTES,
    WEBSITE_SCHEMA,
    export_website_benchmarks,
)


class TestWebsiteExport(unittest.TestCase):
    def test_exports_six_cards_kova_rust_go_only_under_8kb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            metrics_dir = troot / "metrics"
            metrics_dir.mkdir(parents=True, exist_ok=True)

            (metrics_dir / "environment.json").write_text(
                json.dumps(
                    {
                        "mode": "sandbox-measured-preview",
                        "host": "x86_64 · Test Xeon (2 vCPU) · Linux 6.12",
                        "generated_at": "2026-12-14T04:00:00Z",
                    }
                ),
                encoding="utf-8",
            )

            lines = []
            lines.append(
                json.dumps(
                    {
                        "shard": "t0d-parallel-worktrees",
                        "track": "idiomatic",
                        "target": "kova:HEAD",
                        "is_warmup": True,
                        "wall_ns": 999_000_000,
                    }
                )
            )
            for ns in (800_000_000, 810_000_000, 820_000_000):
                lines.append(
                    json.dumps(
                        {
                            "shard": "t0d-parallel-worktrees",
                            "track": "idiomatic",
                            "target": "kova:v0.4.3",
                            "is_warmup": False,
                            "wall_ns": ns,
                        }
                    )
                )

            for track_idx, track in enumerate(("idiomatic", "safe-tuned")):
                scale = 0.9 if track_idx == 1 else 1.0
                for spec in HOMEPAGE_CARDS:
                    for lang, base_ms in (("kova", 14.0), ("rust", 15.0), ("go", 24.0), ("node", 60.0), ("zig", 16.0)):
                        if lang == "rust" and spec.shard == "t0d-parallel-worktrees" and track == "safe-tuned":
                            continue
                        for jitter_ms in (-0.4, 0.0, 0.5):
                            lines.append(
                                json.dumps(
                                    {
                                        "shard": f"{spec.shard}-x86_64",
                                        "track": track,
                                        "target": f"{lang}:HEAD" if lang == "kova" else lang,
                                        "wall_ns": int((base_ms + jitter_ms) * scale * 1_000_000),
                                        "second_worktree_ns": 18_000_000,
                                        "allocated_disk_bytes": 1_572_864,
                                        "max_rss_kib": 14336,
                                        "hash_mib_s": 195.4,
                                        "records_per_sec": 410000.0,
                                        "mi_b_per_sec": 96.2,
                                        "diag_est_tokens": 52,
                                        "diag_structured": lang in ("kova", "rust"),
                                        "verified_kernel_ns": 3_200_000,
                                        "p99_us": 420.0,
                                        "obs_tax_rps_delta_pct": -1.8,
                                    }
                                )
                            )

            (metrics_dir / "samples.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            out_json = troot / "website-bench.json"

            rc = cli_main(
                [
                    "export-website",
                    "--input",
                    str(metrics_dir),
                    "--out",
                    str(out_json),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_json.is_file())
            raw_bytes = out_json.read_bytes()
            self.assertLess(len(raw_bytes), MAX_WEBSITE_JSON_BYTES)

            doc = json.loads(raw_bytes.decode("utf-8"))
            self.assertEqual(doc["schema"], WEBSITE_SCHEMA)
            self.assertEqual(doc["kova_version"], "0.5.0-breaking")
            self.assertEqual(doc["kova_commit"], "c553379")
            self.assertEqual(set(doc["environment"]["toolchains"].keys()), set(HOMEPAGE_LANGUAGES))
            self.assertEqual(
                [c["id"] for c in doc["cards"]],
                [
                    "parallel-worktrees",
                    "modal-memory",
                    "compute-dispatch",
                    "json-gateway",
                    "agent-verify-loop",
                    "web-http-gateway",
                ],
            )

            for card in doc["cards"]:
                for track in ("idiomatic", "safe-tuned"):
                    langs = tuple(r["lang"] for r in card["tracks"][track])
                    self.assertEqual(langs, ("kova", "rust", "go"))

            web_card = next(c for c in doc["cards"] if c["id"] == "web-http-gateway")
            self.assertEqual(web_card["unit"], "µs")
            web_kova = next(r for r in web_card["tracks"]["idiomatic"] if r["lang"] == "kova")
            self.assertEqual(web_kova["status"], "measured")
            self.assertAlmostEqual(float(web_kova["median"]), 420.0, places=1)
            self.assertIn("obs", web_kova["aux"])

            pw_card = doc["cards"][0]
            pw_st = {r["lang"]: r for r in pw_card["tracks"]["safe-tuned"]}
            self.assertEqual(pw_st["rust"]["status"], "pending_spot_run")
            self.assertIsNone(pw_st["rust"]["median"])
            self.assertIsNone(pw_st["rust"]["ci95"])

    def test_merges_prior_website_json_with_new_shard_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            step1_dir = troot / "step1"
            step1_dir.mkdir()
            (step1_dir / "m1.jsonl").write_text(
                "\n".join(
                    json.dumps(
                        {
                            "shard": "t1a-modal-alloc",
                            "track": "idiomatic",
                            "language": "kova",
                            "wall_ns": ns,
                            "max_rss_kib": 12288,
                        }
                    )
                    for ns in (9_000_000, 9_500_000, 10_000_000)
                )
                + "\n",
                encoding="utf-8",
            )
            step1_out = troot / "step1_website.json"
            export_website_benchmarks(input_path=step1_dir, out_path=step1_out)

            step2_dir = troot / "step2"
            step2_dir.mkdir()
            (step2_dir / "prior.json").write_bytes(step1_out.read_bytes())
            (step2_dir / "gw.jsonl").write_text(
                "\n".join(
                    json.dumps(
                        {
                            "shard": "t3-http-gateway",
                            "track": "idiomatic",
                            "language": "kova",
                            "wall_ns": ns,
                            "p99_us": 380.0,
                            "obs_tax_rps_delta_pct": -1.2,
                        }
                    )
                    for ns in (240_000_000, 245_000_000, 250_000_000)
                )
                + "\n",
                encoding="utf-8",
            )
            merged_out = troot / "merged.json"
            doc = export_website_benchmarks(input_path=step2_dir, out_path=merged_out)
            self.assertLess(merged_out.stat().st_size, MAX_WEBSITE_JSON_BYTES)
            modal_card = next(c for c in doc["cards"] if c["id"] == "modal-memory")
            web_card = next(c for c in doc["cards"] if c["id"] == "web-http-gateway")
            self.assertEqual(modal_card["tracks"]["idiomatic"][0]["status"], "measured")
            self.assertEqual(web_card["tracks"]["idiomatic"][0]["status"], "measured")

    def test_ingests_receipt_json_directly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            receipt_file = troot / "receipt.json"
            receipt_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "track": "idiomatic",
                        "target_summaries": {
                            "t1a-modal-alloc": {
                                "kova:HEAD": {
                                    "n": 4,
                                    "wall_ns_median": 9_500_000.0,
                                    "wall_ns_mean": 9_600_000.0,
                                    "wall_ns_stdev": 300_000.0,
                                    "resource_medians": {"simultaneous_tree_peak_rss_kib": 12288.0},
                                }
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            out_file = troot / "out.json"
            doc = export_website_benchmarks(
                input_path=receipt_file,
                out_path=out_file,
                generated_at="2026-12-14T04:00:00Z",
            )
            self.assertLess(out_file.stat().st_size, MAX_WEBSITE_JSON_BYTES)
            modal_card = next(c for c in doc["cards"] if c["id"] == "modal-memory")
            kova_row = next(r for r in modal_card["tracks"]["idiomatic"] if r["lang"] == "kova")
            self.assertEqual(kova_row["status"], "measured")
            self.assertAlmostEqual(kova_row["median"], 9.5, places=2)
            self.assertIsNotNone(kova_row["ci95"])


if __name__ == "__main__":
    unittest.main()
