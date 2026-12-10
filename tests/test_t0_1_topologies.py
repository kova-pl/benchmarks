from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
T0_DIR = REPO_ROOT / "workloads" / "t0-compiler-build"


def load_gen_module():
    spec = importlib.util.spec_from_file_location("t0_1_gen_workspace", T0_DIR / "gen_workspace.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def resolve_kova() -> str | None:
    env_bin = os.environ.get("KOVA_BIN")
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return env_bin
    return shutil.which("kova")


def _require_kova_bin() -> bool:
    return (
        os.environ.get("KOVA_REQUIRE_BIN") == "1"
        or os.environ.get("GITHUB_ACTIONS") == "true"
    )


class TestT01Topologies(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gen = load_gen_module()

    def test_kova_manifest_fnv1a_fingerprint_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "kova_ws"
            rc = self.gen.main(["--mode", "generate", "--lang", "kova", "--dir", str(ws), "--packages", "4"])
            self.assertEqual(rc, 0)
            manifest = (ws / "mod.kova").read_text(encoding="utf-8")
            m_name = re.search(r'name:\s*"([^"]+)"', manifest)
            m_fp = re.search(r"fingerprint:\s*0x([0-9a-fA-F_]+)", manifest)
            self.assertIsNotNone(m_name)
            self.assertIsNotNone(m_fp)
            name = m_name.group(1)
            fp = int(m_fp.group(1).replace("_", ""), 16)
            self.assertGreater(fp >> 32, 0)
            self.assertEqual(fp & 0xFFFFFFFF, self.gen.fnv1a_32(name))

    def test_chain_12x48fn_structure_and_all_languages_generation(self) -> None:
        cold = self.gen.expected_checksum(12, edited_leaf=False, topology="chain-12x48fn", fns_per_layer=48)
        edited = self.gen.expected_checksum(12, edited_leaf=True, topology="chain-12x48fn", fns_per_layer=48)
        self.assertGreater(cold, 0)
        self.assertLess(cold, 1 << 64)
        self.assertNotEqual(cold, edited)

        markers = {
            "kova": ("mod.kova", "src/layer11/layer11.kova", "fn_layer11_47"),
            "rust": ("Cargo.toml", "crates/layer11/src/lib.rs", "pub fn fn_47"),
            "go": ("go.mod", "internal/layer11/layer11.go", "func Fn47"),
            "zig": ("src/main.zig", "src/layer11.zig", "pub fn fn_47"),
            "node": ("package.json", "src/layer11.mjs", "export function fn_47"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for lang, (root_marker, leaf_rel, fn_token) in markers.items():
                ws = base / lang
                rc = self.gen.main(["--mode", "generate", "--lang", lang, "--topology", "chain-12x48fn", "--dir", str(ws)])
                self.assertEqual(rc, 0)
                self.assertTrue((ws / root_marker).is_file())
                leaf_file = ws / leaf_rel
                self.assertTrue(leaf_file.is_file())
                before = leaf_file.read_text(encoding="utf-8")
                self.assertIn(fn_token, before)
                rc_edit = self.gen.main(["--mode", "edit-leaf", "--lang", lang, "--topology", "chain-12x48fn", "--dir", str(ws)])
                self.assertEqual(rc_edit, 0)
                after = leaf_file.read_text(encoding="utf-8")
                self.assertNotEqual(before, after)

    def test_kova_rust_node_parity_and_debug_vs_release_profiles(self) -> None:
        kova_bin = resolve_kova()
        if not kova_bin:
            if _require_kova_bin():
                self.fail("Kova compiler is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true")
            self.skipTest("Kova compiler not available")

        active_langs = ["kova"]
        if shutil.which("cargo") and shutil.which("rustc"):
            active_langs.append("rust")
        if shutil.which("node"):
            active_langs.append("node")

        for topology, pkgs, fns in (("diamond-50", 6, 8), ("chain-12x48fn", 4, 8)):
            exp_edited = str(
                self.gen.expected_checksum(pkgs, edited_leaf=True, topology=topology, fns_per_layer=fns)
            )
            with self.subTest(topology=topology):
                with tempfile.TemporaryDirectory(prefix="/tmp/t0_1_test_") as tmp:
                    troot = Path(tmp)
                    for lang in active_langs:
                        mpath = troot / f"metrics_{lang}.json"
                        env = os.environ.copy()
                        env.update(
                            {
                                "TMPDIR": "/tmp",
                                "BENCH_WORK_ROOT": str(troot / f"work_{lang}"),
                                "KOVA_BIN": kova_bin,
                                "BENCH_T0_TOPOLOGY": topology,
                                "BENCH_T0_PACKAGES": str(pkgs),
                                "BENCH_T0_FNS_PER_LAYER": str(fns),
                                "BENCH_BUILD_PROFILE": "both",
                                "KOVA_BENCH_METRICS_JSON": str(mpath),
                            }
                        )
                        proc = subprocess.run(
                            ["/bin/bash", str(T0_DIR / f"run_{lang}.sh")],
                            env=env,
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(proc.returncode, 0, msg=f"{lang} ({topology}) failed:\n{proc.stderr}")
                        actual = proc.stdout.strip().splitlines()[-1]
                        self.assertEqual(actual, exp_edited)

                        metrics = json.loads(mpath.read_text(encoding="utf-8"))
                        self.assertEqual(metrics["topology"], topology)
                        self.assertEqual(metrics["profile"], "both")
                        self.assertGreater(metrics["debug_cold_build_ns"], 0)
                        self.assertGreater(metrics["cold_build_ns"], 0)
                        self.assertGreater(metrics["incr_leaf_ns"], 0)
                        self.assertGreater(metrics["max_rss_kib"], 0)
                        self.assertGreater(metrics["binary_bytes"], 0)
                        self.assertGreater(metrics["debug_binary_bytes"], 0)
                        self.assertGreater(metrics["written_bytes"], 0)
                        self.assertGreater(metrics["text_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
