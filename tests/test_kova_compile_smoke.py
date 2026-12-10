"""Static syntax/fingerprint audit and live Kova compiler smoke gate across workloads."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKLOADS_DIR = REPO_ROOT / "workloads"

RETIRED_ORELSE_RE = re.compile(r"\borelse\b")
RETIRED_CATCH_PIPE_RE = re.compile(r"\bcatch\s*\|[^|\n]*\|")
RETIRED_CONCAT_RE = re.compile(r"\+\+")

MOD_NAME_RE = re.compile(r'\bname\s*:\s*"([^"]+)"')
MOD_FINGERPRINT_RE = re.compile(r"\bfingerprint\s*:\s*(0x[0-9a-fA-F_]+|\d[0-9_]*)")


def _require_live_kova() -> bool:
    return (
        os.environ.get("KOVA_REQUIRE_BIN") == "1"
        or os.environ.get("GITHUB_ACTIONS") == "true"
    )


def fnv1a_32(name: str) -> int:
    h = 2166136261
    for byte in name.encode("utf-8"):
        h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
    return h


def strip_strings_and_comments(source: str) -> str:
    """Replace comments and double-quoted string bodies with spaces while preserving line numbers."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_string = False
    while i < n:
        ch = source[i]
        if in_string:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                in_string = False
                out.append('"')
            elif ch == "\n":
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        if ch == '"':
            in_string = True
            out.append('"')
            i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def resolve_kova_compiler() -> Path | None:
    explicit = os.environ.get("KOVA_BIN")
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    which_kova = shutil.which("kova")
    if which_kova:
        candidates.append(Path(which_kova))
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            if cand.name.startswith("keelc"):
                continue
            return cand.resolve()
    return None


def _load_py_module(path: Path, unique_name: str):
    spec = importlib.util.spec_from_file_location(unique_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_t0_generator():
    return _load_py_module(WORKLOADS_DIR / "t0-compiler-build" / "gen_workspace.py", "t0_gen_smoke_test")


def load_t0_resources_runner():
    return _load_py_module(WORKLOADS_DIR / "t0-compiler-resources" / "run_bench.py", "t0_res_smoke_test")


def load_t0b_incremental_runner():
    return _load_py_module(WORKLOADS_DIR / "t0b-incremental-matrix" / "run_bench.py", "t0b_inc_smoke_test")


def load_t0c_lsp_runner():
    return _load_py_module(WORKLOADS_DIR / "t0c-compiler-lsp" / "run.py", "t0c_lsp_smoke_test")


class TestKovaStaticAudit(unittest.TestCase):
    def _assert_no_retired_e0920_tokens(self, path: Path, label: str) -> list[str]:
        raw = path.read_text(encoding="utf-8")
        sanitized = strip_strings_and_comments(raw)
        errors: list[str] = []
        for lineno, line in enumerate(sanitized.splitlines(), start=1):
            if RETIRED_ORELSE_RE.search(line):
                errors.append(f"{label}:{lineno}: retired `orelse` token")
            if RETIRED_CATCH_PIPE_RE.search(line):
                errors.append(f"{label}:{lineno}: retired `catch |...|` token")
            if RETIRED_CONCAT_RE.search(line):
                errors.append(f"{label}:{lineno}: retired `++` string concatenation token")
        return errors

    def _assert_valid_mod_kova(self, mod_path: Path, label: str) -> None:
        text = strip_strings_and_comments(mod_path.read_text(encoding="utf-8"))
        active_lines = [
            line for line in mod_path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("//")
        ]
        active_text = "\n".join(active_lines)
        name_match = MOD_NAME_RE.search(active_text)
        fp_match = MOD_FINGERPRINT_RE.search(text)
        self.assertIsNotNone(name_match, msg=f"{label}: missing Mod.name")
        self.assertIsNotNone(fp_match, msg=f"{label}: missing Mod.fingerprint")
        assert name_match is not None and fp_match is not None
        name = name_match.group(1)
        fp_raw = fp_match.group(1).replace("_", "")
        fingerprint = int(fp_raw, 16) if fp_raw.lower().startswith("0x") else int(fp_raw, 10)
        self.assertNotEqual(
            fingerprint >> 32,
            0,
            msg=f"{label}: upper 32 bits of Mod.fingerprint must be non-zero",
        )
        self.assertEqual(
            fingerprint & 0xFFFFFFFF,
            fnv1a_32(name),
            msg=f"{label}: lower 32 bits of Mod.fingerprint do not match FNV-1a({name!r})",
        )

    def test_all_kova_sources_forbid_retired_e0920_syntax(self) -> None:
        kova_files = sorted(WORKLOADS_DIR.rglob("*.kova"))
        self.assertGreaterEqual(len(kova_files), 15)
        violations: list[str] = []
        for path in kova_files:
            rel = str(path.relative_to(REPO_ROOT))
            violations.extend(self._assert_no_retired_e0920_tokens(path, rel))

        gen = load_t0_generator()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "t0_ws"
            self.assertEqual(
                gen.main(["--mode", "generate", "--lang", "kova", "--dir", str(ws), "--packages", "8"]),
                0,
            )
            generated_kova = sorted(ws.rglob("*.kova"))
            self.assertGreaterEqual(len(generated_kova), 10)
            for path in generated_kova:
                rel = f"<generated-t0>/{path.relative_to(ws)}"
                violations.extend(self._assert_no_retired_e0920_tokens(path, rel))

        self.assertEqual(violations, [], msg="\n".join(violations))


    def test_repository_hygiene_zero_legacy_keel_or_archives(self) -> None:
        keel_files = [
            str(p.relative_to(REPO_ROOT))
            for p in REPO_ROOT.rglob("*")
            if ".git" not in p.parts and p.is_file() and (p.suffix == ".keel" or p.name == "keel.mod")
        ]
        self.assertEqual(keel_files, [], msg=f"Retired .keel / keel.mod files remain: {keel_files}")
        self.assertFalse((WORKLOADS_DIR / "_archive").exists(), "workloads/_archive must be retired")
        legacy_dirs = [
            str(p.relative_to(REPO_ROOT))
            for p in REPO_ROOT.rglob("*kova-legacy*")
            if ".git" not in p.parts
        ]
        self.assertEqual(legacy_dirs, [], msg=f"Legacy kova-legacy directories remain: {legacy_dirs}")

    def test_all_mod_kova_manifests_have_valid_fingerprints(self) -> None:
        mod_files = sorted(WORKLOADS_DIR.rglob("mod.kova"))
        self.assertGreaterEqual(len(mod_files), 2)
        for mod_path in mod_files:
            self._assert_valid_mod_kova(mod_path, str(mod_path.relative_to(REPO_ROOT)))

        gen = load_t0_generator()
        t0_res = load_t0_resources_runner()
        t0b_inc = load_t0b_incremental_runner()
        t0c_lsp = load_t0c_lsp_runner()
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            ws = troot / "t0_ws"
            self.assertEqual(
                gen.main(["--mode", "generate", "--lang", "kova", "--dir", str(ws), "--packages", "6"]),
                0,
            )
            self._assert_valid_mod_kova(ws / "mod.kova", "<generated-t0>/mod.kova")

            res_ws = troot / "t0_res_ws"
            t0_res.generate_workspace(res_ws, "kova", 10)
            self._assert_valid_mod_kova(res_ws / "mod.kova", "<generated-t0-resources>/mod.kova")

            t0b_ws = troot / "t0b_ws"
            t0b_inc.generate_workspace(t0b_ws, 20)
            self._assert_valid_mod_kova(t0b_ws / "mod.kova", "<generated-t0b>/mod.kova")

            t0c_ws = troot / "t0c_ws"
            t0c_lsp.write_workspace(t0c_ws, 6)
            self._assert_valid_mod_kova(t0c_ws / "mod.kova", "<generated-t0c>/mod.kova")


class TestKovaCompileSmoke(unittest.TestCase):
    kova_bin: Path | None = None
    _temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    work_dir: Path
    cache_dir: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.kova_bin = resolve_kova_compiler()
        if cls.kova_bin is None:
            if _require_live_kova():
                raise AssertionError(
                    "KOVA_BIN (or `kova` on PATH) is required when KOVA_REQUIRE_BIN=1 or GITHUB_ACTIONS=true"
                )
            raise unittest.SkipTest("KOVA_BIN (or `kova` on PATH) is not available")
        cls._temp_ctx = tempfile.TemporaryDirectory(prefix="kova_smoke_")
        cls.work_dir = Path(cls._temp_ctx.name)
        cls.cache_dir = cls.work_dir / "global-cache"
        cls.cache_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._temp_ctx is not None:
            cls._temp_ctx.cleanup()
            cls._temp_ctx = None

    def _compile_kova(
        self,
        target: Path,
        out_name: str,
        extra_args: list[str] | None = None,
    ) -> Path:
        assert self.kova_bin is not None
        out_path = self.work_dir / "out" / out_name
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(self.kova_bin),
            "build",
            str(target),
            "--global-cache-dir",
            str(self.cache_dir),
            *(extra_args or []),
            "-o",
            str(out_path),
        ]
        env = os.environ.copy()
        env["KOVA_CACHE_DIR"] = str(self.cache_dir)
        env["KEEL_CACHE_DIR"] = str(self.cache_dir)
        env["KEEL_GLOBAL_CACHE_DIR"] = str(self.cache_dir)
        env["TMPDIR"] = str(self.work_dir)
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
        combined = f"{proc.stdout}\n{proc.stderr}"
        self.assertNotIn("E0920", combined, msg=f"Retired syntax diagnostic in {target}:\n{combined}")
        self.assertNotIn(
            "fingerprint",
            combined.lower(),
            msg=f"Manifest fingerprint diagnostic in {target}:\n{combined}",
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Kova compile failed for {target} (rc={proc.returncode}):\n{combined}",
        )
        self.assertTrue(out_path.is_file() and out_path.stat().st_size > 0, msg=f"Missing output {out_path}")
        return out_path

    def test_compile_package_root_workloads(self) -> None:
        # 1. Generated T0 12-package workspace (mod.kova package root, cold + leaf edit).
        gen = load_t0_generator()
        t0_ws = self.work_dir / "t0_ws"
        self.assertEqual(
            gen.main(["--mode", "generate", "--lang", "kova", "--dir", str(t0_ws), "--packages", "12"]),
            0,
        )
        t0_bin = self._compile_kova(t0_ws, "t0_cold", ["--release"])
        cold_out = subprocess.check_output([str(t0_bin)], text=True).strip()
        self.assertEqual(cold_out, str(gen.expected_checksum(12, edited_leaf=False)))

        self.assertEqual(
            gen.main(["--mode", "edit-leaf", "--lang", "kova", "--dir", str(t0_ws), "--packages", "12"]),
            0,
        )
        t0_edit_bin = self._compile_kova(t0_ws, "t0_edited", ["--release"])
        edit_out = subprocess.check_output([str(t0_edit_bin)], text=True).strip()
        self.assertEqual(edit_out, str(gen.expected_checksum(12, edited_leaf=True)))

        # 2. Generated T0-compiler-resources 10-package workspace (mod.kova + execution checksum).
        t0_res = load_t0_resources_runner()
        res_ws = self.work_dir / "t0_resources_10pkg"
        t0_res.generate_workspace(res_ws, "kova", 10)
        res_bin = self._compile_kova(res_ws, "t0_resources_10pkg_bin", ["-O3"])
        res_out = subprocess.check_output([str(res_bin)], text=True).strip()
        self.assertEqual(res_out, str(t0_res.expected_checksum(10, "cold_clean")))

        # 3. Generated T0-B incremental-matrix 20-package workspace (mod.kova + execution checksum).
        t0b = load_t0b_incremental_runner()
        t0b_ws = self.work_dir / "t0b_incremental_20pkg"
        t0b.generate_workspace(t0b_ws, 20)
        t0b_bin = self._compile_kova(t0b_ws, "t0b_incremental_20pkg_bin", ["-O0"])
        t0b_out = subprocess.check_output([str(t0b_bin)], text=True).strip()
        self.assertEqual(t0b_out, str(t0b.expected_checksum(20, "cold")))

        # 4. Generated T0-C compiler-lsp 6-package workspace (mod.kova + execution output).
        t0c = load_t0c_lsp_runner()
        t0c_ws = self.work_dir / "t0c_lsp_6pkg"
        t0c.write_workspace(t0c_ws, 6)
        t0c_bin = self._compile_kova(t0c_ws, "t0c_lsp_6pkg_bin")
        t0c_out = subprocess.check_output([str(t0c_bin)], text=True).strip()
        self.assertEqual(t0c_out, "bench b13 ok")

        # 5. T1-A modal allocator package root (workloads/t1a-modal-alloc/kova/mod.kova).
        self._compile_kova(WORKLOADS_DIR / "t1a-modal-alloc" / "kova", "t1a_modal_alloc")

        # 6. T1-B compute/crypto (direct entrypoint + staged mod.kova package root).
        self._compile_kova(WORKLOADS_DIR / "t1b-compute-crypto" / "kova" / "main.kova", "t1b_compute_entry")
        t1b_pkg = self.work_dir / "t1b_compute_pkg"
        (t1b_pkg / "src").mkdir(parents=True, exist_ok=True)
        shutil.copy2(WORKLOADS_DIR / "t1b-compute-crypto" / "kova" / "mod.kova", t1b_pkg / "mod.kova")
        shutil.copy2(WORKLOADS_DIR / "t1b-compute-crypto" / "kova" / "main.kova", t1b_pkg / "src" / "main.kova")
        self._compile_kova(t1b_pkg, "t1b_compute_pkg_bin")

    def test_compile_standalone_and_e01_workloads(self) -> None:
        standalone_targets = (
            ("t1b_dispatch_err", WORKLOADS_DIR / "t1b-dispatch-err" / "main.kova", None),
            ("t1c_json_text", WORKLOADS_DIR / "t1c-json-text" / "kova" / "main.kova", None),
            ("t1d_err_path", WORKLOADS_DIR / "t1d-err-obs-overhead" / "err_path" / "main.kova", None),
            ("t2a_concurrency", WORKLOADS_DIR / "t2a-concurrency" / "kova" / "main.kova", None),
            (
                "t2b_wasm.wasm",
                WORKLOADS_DIR / "t2b-wasm-runtime" / "kova" / "main.kova",
                ["--target=wasm32-unknown-unknown", "--wasm-chunks=single"],
            ),
            ("t3_c250k_server", WORKLOADS_DIR / "t3-c250k-fanout" / "kova" / "server.kova", None),
            ("t3_c250k_spawn", WORKLOADS_DIR / "t3-c250k-fanout" / "kova" / "spawn.kova", None),
        )
        for out_name, src_path, extra in standalone_targets:
            with self.subTest(workload=out_name):
                self._compile_kova(src_path, out_name, extra)

        # T1-D observability HTTP server (links obs_bridge.c with BENCH_OBS_DISABLED=1).
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if cc is not None:
            bridge_obj = self.work_dir / "obs_bridge_disabled.o"
            bridge_src = WORKLOADS_DIR / "t1d-err-obs-overhead" / "obs_overhead" / "obs_bridge.c"
            subprocess.run(
                [cc, "-std=c11", "-O2", "-DBENCH_OBS_DISABLED=1", "-c", str(bridge_src), "-o", str(bridge_obj)],
                check=True,
                capture_output=True,
                text=True,
            )
            self._compile_kova(
                WORKLOADS_DIR / "t1d-err-obs-overhead" / "obs_overhead" / "server.kova",
                "t1d_obs_server",
                [f"--link-lib={bridge_obj}"],
            )

        # T3 HTTP gateway (native.kova + legacy.kova + api.kova + archived order.kova).
        gw_stage = self.work_dir / "t3_http_gateway_stage"
        gw_stage.mkdir(parents=True, exist_ok=True)
        for name in ("api.kova", "legacy.kova", "native.kova"):
            shutil.copy2(WORKLOADS_DIR / "t3-http-gateway" / name, gw_stage / name)
        shutil.copy2(
            WORKLOADS_DIR / "t3-http-gateway" / "order" / "order.kova",
            gw_stage / "order.kova",
        )
        self._compile_kova(gw_stage / "native.kova", "t3_http_gateway_native")
        self._compile_kova(gw_stage / "legacy.kova", "t3_http_gateway_legacy")


if __name__ == "__main__":
    unittest.main()
