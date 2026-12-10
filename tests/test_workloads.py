import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import pytest

from kova_bench.abba import main as abba_main, resolve_workload_dir

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKLOADS_DIR = REPO_ROOT / "workloads"


def find_exec_temp_parent() -> str | None:
    candidates = []
    home = os.environ.get("HOME")
    if home:
        candidates.append(Path(home) / ".cache")
    candidates.extend([REPO_ROOT.parent, Path("/var/tmp")])
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / f".exec_probe_{os.getpid()}"
            probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            probe.chmod(0o755)
            ok = os.access(probe, os.X_OK)
            probe.unlink(missing_ok=True)
            if ok:
                return str(cand)
        except OSError:
            continue
    return None


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("workload", "settings", "args", "checksum"),
    [
        ("t0-compiler-build", {"BENCH_T0_PACKAGES": "10"}, [], None),
        ("t1a-modal-alloc", {"BENCH_T1A_NODES": "1024", "BENCH_T1A_SLOTS": "128",
                             "BENCH_T1A_REQUESTS": "200"}, [], "278771029777462924"),
        ("t1a-modal-alloc", {"BENCH_T1A_NODES": "1024", "BENCH_T1A_SLOTS": "128",
                             "BENCH_T1A_REQUESTS": "200", "BENCH_TRACK": "safe-tuned"},
         [], "278771029777462924"),
        ("t1c-json-text", {}, ["--records", "100", "--rounds", "1"], None),
    ],
)
def test_matrix_kova_wrappers_build_and_verify(kova_bin, tmp_path, workload, settings, args, checksum):
    metrics = tmp_path / "metrics.json"
    env = {**os.environ, **settings, "KOVA_BIN": str(kova_bin),
           "BENCH_WORK_ROOT": str(tmp_path), "KOVA_BENCH_METRICS_JSON": str(metrics)}
    result = subprocess.run(["bash", WORKLOADS_DIR / workload / "run_kova.sh", *args],
                            env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1].isdigit()
    if checksum:
        assert result.stdout.splitlines()[-1] == checksum
    payload = json.loads(metrics.read_text(encoding="utf-8"))
    assert payload["wall_ns"] > 0
    if workload == "t1a-modal-alloc":
        assert payload["aba_rejects"] == 400

class TestWorkloads(unittest.TestCase):
    def test_all_shell_scripts_have_valid_bash_syntax(self) -> None:
        scripts = sorted(
            list((REPO_ROOT / "scripts").glob("*.sh"))
            + list(WORKLOADS_DIR.rglob("*.sh"))
        )
        self.assertGreaterEqual(len(scripts), 15)
        for script in scripts:
            proc = subprocess.run(["/bin/bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=f"Syntax error in {script}: {proc.stderr}")

    def test_resolve_workload_dir_strips_host_arch_suffix(self) -> None:
        self.assertEqual(
            resolve_workload_dir(WORKLOADS_DIR, "t0-compiler-build-x86_64"),
            WORKLOADS_DIR / "t0-compiler-build",
        )
        self.assertEqual(
            resolve_workload_dir(WORKLOADS_DIR, "t1a-modal-alloc-aarch64"),
            WORKLOADS_DIR / "t1a-modal-alloc",
        )

    def test_elf_sections_extracts_text_and_bss_from_native_binary(self) -> None:
        cc = shutil.which("gcc") or shutil.which("clang")
        if not cc:
            self.skipTest("No C compiler installed")
        elf_mod = load_module(WORKLOADS_DIR / "_common" / "elf_sections.py", "elf_sections_test")
        with tempfile.TemporaryDirectory(dir=find_exec_temp_parent()) as tmp:
            src = Path(tmp) / "sample.c"
            out = Path(tmp) / "sample.bin"
            src.write_text(
                "static char big_bss[8192];\n"
                "int main(int argc, char **argv) { big_bss[argc & 4095] = 1; return big_bss[0] - 1; }\n",
                encoding="utf-8",
            )
            subprocess.run([cc, "-O2", str(src), "-o", str(out)], check=True)
            measured = elf_mod.measure_binary(out)
            self.assertGreater(measured["stripped_bytes"], 0)
            self.assertGreater(measured["text_bytes"], 0)
            self.assertGreaterEqual(measured["bss_bytes"], 8192)

    def test_t0_generator_all_languages_and_leaf_edit_checksums(self) -> None:
        gen = load_module(WORKLOADS_DIR / "t0-compiler-build" / "gen_workspace.py", "t0_gen_test")
        cold = gen.expected_checksum(12, edited_leaf=False)
        edited = gen.expected_checksum(12, edited_leaf=True)
        self.assertNotEqual(cold, edited)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            expected_files = {
                "kova": "mod.kova",
                "kova-legacy": "keel.mod",
                "rust": "Cargo.toml",
                "go": "go.mod",
                "zig": "src/main.zig",
                "node": "package.json",
            }
            for lang, marker in expected_files.items():
                ws = base / lang
                rc = gen.main(["--mode", "generate", "--lang", lang, "--dir", str(ws), "--packages", "12"])
                self.assertEqual(rc, 0)
                self.assertTrue((ws / marker).is_file(), msg=f"Missing {marker} for {lang}")
                rc_edit = gen.main(["--mode", "edit-leaf", "--lang", lang, "--dir", str(ws), "--packages", "12"])
                self.assertEqual(rc_edit, 0)

    def test_t0_node_runner_end_to_end(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not installed")
        gen = load_module(WORKLOADS_DIR / "t0-compiler-build" / "gen_workspace.py", "t0_gen_node")
        exp_edited = str(gen.expected_checksum(16, edited_leaf=True))

        with tempfile.TemporaryDirectory() as tmp:
            metrics_path = Path(tmp) / "metrics.json"
            env = os.environ.copy()
            env["BENCH_T0_PACKAGES"] = "16"
            env["KOVA_BENCH_METRICS_JSON"] = str(metrics_path)
            proc = subprocess.run(
                ["/bin/bash", str(WORKLOADS_DIR / "t0-compiler-build" / "run_node.sh")],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.stdout.strip().splitlines()[-1], exp_edited)
            metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
            self.assertGreater(metrics["cold_build_ns"], 0)
            self.assertGreater(metrics["incr_leaf_ns"], 0)
            self.assertGreater(metrics["text_bytes"], 0)

    def test_t1a_oracle_and_node_dual_track_via_abba(self) -> None:
        oracle = load_module(WORKLOADS_DIR / "t1a-modal-alloc" / "oracle.py", "t1a_oracle_test")
        small_chk = str(oracle.compute_checksum(1024, 128, 200))
        self.assertEqual(small_chk, "278771029777462924")

        # Verify ABA generation guard directly on SlotTable.
        tbl = oracle.SlotTable(4)
        h1 = tbl.insert(oracle.SessionEntry(1, 100, 7))
        self.assertIsNotNone(tbl.remove(h1))
        self.assertIsNone(tbl.get(h1))
        h2 = tbl.insert(oracle.SessionEntry(2, 200, 9))
        self.assertEqual(h1.index, h2.index)
        self.assertNotEqual(h1.generation, h2.generation)
        self.assertIsNone(tbl.get(h1))

        if not shutil.which("node") or not shutil.which("go"):
            self.skipTest("Node and Go are required for the ABBA pair")

        with tempfile.TemporaryDirectory(dir=find_exec_temp_parent()) as tmp:
            wroot = Path(tmp)
            (wroot / "suite").mkdir(parents=True)
            (wroot / "suite" / "workloads").symlink_to(WORKLOADS_DIR)

            old_env = {k: os.environ.get(k) for k in ("BENCH_T1A_NODES", "BENCH_T1A_SLOTS", "BENCH_T1A_REQUESTS")}
            os.environ["BENCH_T1A_NODES"] = "1024"
            os.environ["BENCH_T1A_SLOTS"] = "128"
            os.environ["BENCH_T1A_REQUESTS"] = "200"
            try:
                out_idiom = wroot / "out" / "idiomatic.jsonl"
                out_tuned = wroot / "out" / "safe_tuned.jsonl"
                self.assertEqual(
                    abba_main(
                        [
                            "--work-root",
                            str(wroot),
                            "--shard",
                            "t1a-modal-alloc-x86_64",
                            "--rounds",
                            "2",
                            "--langs",
                            "node,go",
                            "--track",
                            "idiomatic",
                            "--output",
                            str(out_idiom),
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    abba_main(
                        [
                            "--work-root",
                            str(wroot),
                            "--shard",
                            "t1a-modal-alloc-x86_64",
                            "--rounds",
                            "2",
                            "--langs",
                            "node,go",
                            "--track",
                            "safe-tuned",
                            "--output",
                            str(out_tuned),
                        ]
                    ),
                    0,
                )
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            rows_idiom = [json.loads(x) for x in out_idiom.read_text(encoding="utf-8").splitlines()]
            rows_tuned = [json.loads(x) for x in out_tuned.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows_idiom), 4)
            self.assertEqual(len(rows_tuned), 4)
            self.assertTrue(all(r["checksum"] == small_chk for r in rows_idiom + rows_tuned))
            node_idiom = next(row for row in rows_idiom if row["target"] == "node")
            node_tuned = next(row for row in rows_tuned if row["target"] == "node")
            self.assertLess(node_tuned["alloc_count"], node_idiom["alloc_count"])
            self.assertLess(node_tuned["alloc_bytes"], node_idiom["alloc_bytes"])


if __name__ == "__main__":
    unittest.main()
