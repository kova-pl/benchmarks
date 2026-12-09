import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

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

    def test_t0_and_t1a_kova_runners_with_mock_compiler(self) -> None:
        cc = shutil.which("gcc") or shutil.which("clang")
        if not cc:
            self.skipTest("No C compiler installed for mock kova codegen")

        with tempfile.TemporaryDirectory(dir=find_exec_temp_parent()) as tmp:
            troot = Path(tmp)
            mock_kova = troot / "kova"
            mock_src = textwrap.dedent(
                """\
                #!/usr/bin/env python3
                import json
                import pathlib
                import re
                import subprocess
                import sys

                ws = pathlib.Path(sys.argv[2])
                out_bin = pathlib.Path(sys.argv[sys.argv.index("-o") + 1])
                assert (ws / "mod.kova").is_file()
                c_src = out_bin.parent / (out_bin.name + ".c")

                if (ws / "src" / "bench_cfg.kova").is_file():
                    cfg = (ws / "src" / "bench_cfg.kova").read_text(encoding="utf-8")
                    n = int(re.search(r"CFG_NODES: i64 = (\\d+)", cfg).group(1))
                    s = int(re.search(r"CFG_SLOTS: i64 = (\\d+)", cfg).group(1))
                    r = int(re.search(r"CFG_REQUESTS: i64 = (\\d+)", cfg).group(1))
                    chk = subprocess.check_output(
                        ["python3", ORACLE_PY, "--nodes", str(n), "--slots", str(s), "--requests", str(r)],
                        text=True,
                    ).strip()
                    hdr = json.dumps({"alloc_count": 5, "alloc_bytes": 65536, "aba_rejects": 2 * r})
                    lines = [
                        "#include <stdio.h>",
                        "static char arena_bss[4096];",
                        "int main(void) {",
                        "    arena_bss[0] = 1;",
                        f'    puts("METRICS " {json.dumps(hdr)});',
                        f'    puts("{chk}");',
                        "    return arena_bss[0] - 1;",
                        "}",
                    ]
                    c_src.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
                else:
                    pkgs = sorted((ws / "src").glob("pkg*/*.kova"))
                    edited = any("return 11" in p.read_text(encoding="utf-8") for p in pkgs)
                    cmd = ["python3", GEN_PY, "--mode", "checksum", "--packages", str(len(pkgs))]
                    if edited:
                        cmd.append("--edited")
                    chk = subprocess.check_output(cmd, text=True).strip()
                    lines = [
                        "#include <stdio.h>",
                        "static char bss[2048];",
                        "int main(int argc, char **argv) {",
                        "    (void)argv;",
                        "    bss[argc & 1023] = 1;",
                        f'    puts("{chk}");',
                        "    return bss[0];",
                        "}",
                    ]
                    c_src.write_text("\\n".join(lines) + "\\n", encoding="utf-8")

                subprocess.run([CC_BIN, "-O2", str(c_src), "-o", str(out_bin)], check=True)
                """
            )
            mock_src = (
                mock_src.replace("ORACLE_PY", repr(str(WORKLOADS_DIR / "t1a-modal-alloc" / "oracle.py")))
                .replace("GEN_PY", repr(str(WORKLOADS_DIR / "t0-compiler-build" / "gen_workspace.py")))
                .replace("CC_BIN", repr(cc))
            )
            mock_kova.write_text(mock_src, encoding="utf-8")
            mock_kova.chmod(0o755)

            m_t0 = troot / "m_t0.json"
            env_t0 = os.environ.copy()
            env_t0.update(
                {
                    "KOVA_BIN": str(mock_kova),
                    "BENCH_WORK_ROOT": str(troot / "wroot"),
                    "BENCH_T0_PACKAGES": "10",
                    "KOVA_BENCH_METRICS_JSON": str(m_t0),
                }
            )
            res_t0 = subprocess.run(
                ["/bin/bash", str(WORKLOADS_DIR / "t0-compiler-build" / "run_kova.sh")],
                env=env_t0,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_t0.returncode, 0, msg=res_t0.stderr)
            t0_data = json.loads(m_t0.read_text(encoding="utf-8"))
            self.assertGreater(t0_data["text_bytes"], 0)
            self.assertGreaterEqual(t0_data["bss_bytes"], 2048)

            m_t1a = troot / "m_t1a.json"
            env_t1a = os.environ.copy()
            env_t1a.update(
                {
                    "KOVA_BIN": str(mock_kova),
                    "BENCH_WORK_ROOT": str(troot / "wroot"),
                    "BENCH_T1A_NODES": "512",
                    "BENCH_T1A_SLOTS": "64",
                    "BENCH_T1A_REQUESTS": "100",
                    "BENCH_TRACK": "safe-tuned",
                    "KOVA_BENCH_METRICS_JSON": str(m_t1a),
                }
            )
            res_t1a = subprocess.run(
                ["/bin/bash", str(WORKLOADS_DIR / "t1a-modal-alloc" / "run_kova.sh")],
                env=env_t1a,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_t1a.returncode, 0, msg=res_t1a.stderr)
            t1a_data = json.loads(m_t1a.read_text(encoding="utf-8"))
            self.assertEqual(t1a_data["aba_rejects"], 200)
            self.assertEqual(t1a_data["alloc_count"], 5)
            self.assertGreater(t1a_data["max_rss_kib"], 0)
            self.assertTrue(res_t1a.stdout.strip().isdigit())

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

        if not shutil.which("node"):
            self.skipTest("node not installed")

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
                            "node",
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
                            "node",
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
            self.assertEqual(len(rows_idiom), 2)
            self.assertEqual(len(rows_tuned), 2)
            self.assertTrue(all(r["checksum"] == small_chk for r in rows_idiom + rows_tuned))
            self.assertLess(rows_tuned[0]["alloc_count"], rows_idiom[0]["alloc_count"])
            self.assertLess(rows_tuned[0]["alloc_bytes"], rows_idiom[0]["alloc_bytes"])


if __name__ == "__main__":
    unittest.main()
