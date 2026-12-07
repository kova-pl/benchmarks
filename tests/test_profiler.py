import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from kova_bench import local_runner, profiler


_MIB = 1024 * 1024
_SRC = Path(__file__).resolve().parents[1] / "src"
_SUPPORTED = platform.system() in {"Darwin", "Linux", "Windows"}


class TestProfilerParsers(unittest.TestCase):
    def test_linux_proc_io(self):
        self.assertEqual(profiler._parse_proc_io(
            "rchar: 2000\nwchar: 98765\nsyscr: 6\nsyscw: 4\n"
            "read_bytes: 8192\nwrite_bytes: 94208\ncancelled_write_bytes: 0\nbad line\n"
        ), {
            "wchar": 98765, "syscr": 6, "syscw": 4, "read_bytes": 8192, "write_bytes": 94208,
        })
        self.assertEqual(profiler._parse_proc_io("syscw: invalid\n"), {})

    def test_perf_stat_csv(self):
        data = (
            "# started on sample date\n"
            "200,,cycles,124,100.00,,,\n"
            "500,,cpu_core/instructions/,124,100.00,,,\n"
            "200,,cpu_atom/instructions/,124,95.00,,,\n"
            "<not supported>,,cache-misses,0,0.00,,,\n"
            "<not counted>,,branch-misses,0,0.00,,,\n"
            "40,,branch-misses:u,124,100.00,,,\n"
            "2.5,msec,task-clock,124,100.00,,,\n"
        )
        self.assertEqual(profiler._parse_perf_stat(data), {
            "cycles": 200, "instructions": 700, "branch-misses": 40,
        })

    def test_windows_job_object_layouts(self):
        is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
        basic = profiler._WindowsBasicLimit
        extended = profiler._WindowsExtendedLimit
        self.assertEqual(ctypes.sizeof(profiler._WindowsIOCounters), 48)
        self.assertEqual(profiler._WindowsIOCounters.WriteTransferCount.offset, 32)
        self.assertEqual(ctypes.sizeof(profiler._WindowsBasicAccounting), 48)
        self.assertEqual(ctypes.sizeof(profiler._WindowsBasicAndIOAccounting), 96)
        self.assertEqual(profiler._WindowsBasicAndIOAccounting.IoInfo.offset, 48)
        self.assertEqual(ctypes.sizeof(basic), 64 if is_64bit else 48)
        self.assertEqual(basic.LimitFlags.offset, 16)
        self.assertEqual(ctypes.sizeof(extended), 144 if is_64bit else 112)
        self.assertEqual(extended.PeakProcessMemoryUsed.offset, 128 if is_64bit else 104)
        self.assertEqual(extended.PeakJobMemoryUsed.offset, 136 if is_64bit else 108)
        self.assertEqual(ctypes.sizeof(profiler._WindowsProcessMemory), 72 if is_64bit else 40)

    def test_darwin_rusage_v4_layout(self):
        layout = profiler._DarwinRusageV4
        self.assertEqual(ctypes.sizeof(layout), 296)
        self.assertEqual(layout.ri_phys_footprint.offset, 72)
        self.assertEqual(layout.ri_diskio_bytesread.offset, 144)
        self.assertEqual(layout.ri_diskio_byteswritten.offset, 152)
        self.assertEqual(layout.ri_lifetime_max_phys_footprint.offset, 240)


@unittest.skipUnless(_SUPPORTED, "requires a supported profiler platform")
class TestProfileCommand(unittest.TestCase):
    def test_short_process_flushes_file_and_reports_exit_code(self):
        program = textwrap.dedent("""\
            import os
            import sys

            with open("flushed", "wb") as f:
                f.write(b"x" * (4 * 1024**2))
                f.flush()
                os.fsync(f.fileno())
            sys.exit(7)
            """)
        with tempfile.TemporaryDirectory() as tmp:
            sample = profiler.profile_command(
                [sys.executable, "-c", program], cwd=tmp, watch_dirs=["."],
            )

        self.assertEqual(sample.exit_code, 7)
        self.assertFalse(sample.timed_out)
        self.assertEqual(sample.platform, platform.system())
        self.assertGreater(sample.wall_ns, 0)
        self.assertGreater(sample.max_rss_kib, 0)
        self.assertGreater(sample.cpu_user_ns + sample.cpu_sys_ns, 0)
        self.assertGreaterEqual(sample.disk_write_bytes, 4 * _MIB)
        self.assertEqual(sample.disk_footprint_before_bytes, 0)
        self.assertEqual(sample.disk_footprint_after_bytes, 4 * _MIB)
        self.assertEqual(sample.disk_footprint_peak_bytes, 4 * _MIB)
        if sample.platform == "Linux":
            self.assertGreaterEqual(sample.io_write_chars, 4 * _MIB)
            self.assertGreater(sample.io_write_ops, 0)
        if sample.platform == "Windows":
            self.assertGreater(sample.io_write_ops, 0)
            self.assertGreater(sample.peak_job_commit_kib, 0)
            self.assertGreater(sample.peak_process_commit_kib, 0)

    def test_child_memory_io_and_temporary_cache_peak(self):
        child = textwrap.dedent("""\
            import os
            from pathlib import Path
            import time

            memory = bytearray(64 * 1024**2)
            memory[::4096] = b"x" * (len(memory) // 4096)
            cache = Path("cache")
            cache.mkdir()
            path = cache / "large"
            with path.open("wb") as f:
                f.write(memory[:4 * 1024**2])
                f.flush()
                os.fsync(f.fileno())
            time.sleep(0.25)
            path.unlink()
            Path("app").write_bytes(b"binary")
            """)
        parent = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]], check=True)"
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "start").write_bytes(b"seed")
            env = dict(os.environ, BENCH_BINARY_PATH="app", BENCH_CACHE_DIR="cache")
            sample = profiler.profile_command(
                [sys.executable, "-c", parent, child], cwd=tmp, env=env,
                watch_dirs=[".", "cache"], timeout_sec=20,
            )

        self.assertEqual(sample.exit_code, 0)
        self.assertGreater(sample.wall_ns, 0)
        self.assertGreater(sample.cpu_user_ns + sample.cpu_sys_ns, 0)
        self.assertGreaterEqual(sample.max_rss_kib, 48 * 1024)
        self.assertGreaterEqual(sample.disk_write_bytes, 4 * _MIB)
        self.assertEqual(sample.disk_footprint_before_bytes, 4)
        self.assertEqual(sample.disk_footprint_after_bytes, 10)
        self.assertEqual(sample.disk_footprint_peak_bytes, 4 * _MIB + 4)
        self.assertEqual(sample.cache_bytes, 0)
        self.assertEqual(sample.cache_peak_bytes, 4 * _MIB)
        self.assertEqual(sample.binary_bytes, 6)
        if sample.platform == "Darwin":
            self.assertIn("proc_pid_rusage", sample.telemetry_source)
            self.assertGreaterEqual(sample.peak_phys_kib, 48 * 1024)
        if sample.platform == "Windows":
            self.assertGreaterEqual(sample.peak_pagefile_kib, 48 * 1024)

    def test_timeout_stops_background_child(self):
        child = (
            "from pathlib import Path; import time; Path('started').touch();"
            "time.sleep(2); Path('survived').touch()"
        )
        parent = (
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable, '-c', sys.argv[1]]);"
        )
        with tempfile.TemporaryDirectory() as tmp:
            sample = profiler.profile_command(
                [sys.executable, "-c", parent, child], cwd=tmp, timeout_sec=1,
            )
            self.assertTrue(Path(tmp, "started").exists())
            self.assertEqual(sample.exit_code, 124)
            self.assertTrue(sample.timed_out)
            time.sleep(1.2)
            self.assertFalse(Path(tmp, "survived").exists())


@unittest.skipUnless(_SUPPORTED, "requires a supported profiler platform")
class TestLocalRunner(unittest.TestCase):
    def test_reports_using_python_workload_and_kova_override(self):
        entry = textwrap.dedent("""\
            import json
            import os
            from pathlib import Path

            assert os.environ["BENCH_LANG"] == "kova"
            assert Path(os.environ["KOVA_BIN"]).is_file()
            cache = Path(os.environ["BENCH_CACHE_DIR"])
            (cache / "result").write_bytes(b"x" * 32768)
            Path(os.environ["KOVA_BENCH_METRICS_JSON"]).write_text(
                json.dumps({"wall_ns": 1234, "alloc_count": 42}), encoding="utf-8"
            )
            """)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workload = root / "sample-workload"
            workload.mkdir()
            (workload / "run_kova.py").write_text(entry, encoding="utf-8")
            (workload / "run_kova.sh").write_text("exit 5\n", encoding="utf-8")
            report = root / "reports" / "run.json"
            markdown = report.with_suffix(".md")
            env = dict(os.environ, PYTHONPATH=str(_SRC))
            result = subprocess.run(
                [sys.executable, "-m", "kova_bench.local_runner", str(workload),
                 "--langs", "kova,rust", "--kova", sys.executable,
                 "--rounds", "2", "--warmup", "1", "--out-json", str(report),
                 "--out-md", str(markdown)],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(report.read_text(encoding="utf-8"))
            md = markdown.read_text(encoding="utf-8")

        self.assertEqual(data["rounds"], 2)
        self.assertEqual(data["skipped"], [
            {"workload": "sample-workload", "language": "rust", "reason": "no runner for this platform"},
        ])
        row, = data["results"]
        self.assertEqual(len(row["samples"]), 2)
        self.assertEqual(len(row["warmups"]), 1)
        for sample in row["samples"]:
            self.assertEqual(sample["workload_metrics"], {"wall_ns": 1234, "alloc_count": 42})
            self.assertEqual(sample["disk_final_bytes"], 32768)
            self.assertEqual(sample["cache_bytes"], 32768)
        times = [sample["wall_ns"] for sample in row["samples"]]
        self.assertEqual(row["summary"]["median_ns"], sum(times) / len(times))
        self.assertEqual(row["summary"]["p95_ns"], max(times))
        self.assertEqual(row["summary"]["speedup"], 1.0)
        for text in ("P95 (ms)", "Peak RAM (MB)", "Peak disk (MB)", "Disk write (MB)", "1.00x (kova)"):
            self.assertIn(text, md)

    def test_runner_discovery_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workload = root / "t1a-modal-alloc"
            workload.mkdir()
            script = workload / "run_go.sh"
            script.touch()
            self.assertEqual(
                local_runner._runner_command(workload, "go", windows=True)[2],
                "_workload",
            )
            other = root / "external"
            other.mkdir()
            (other / script.name).touch()
            self.assertIsNone(local_runner._runner_command(other, "go", windows=True))
            python = workload / "run_go.py"
            python.touch()
            for windows in (True, False):
                self.assertEqual(local_runner._runner_command(workload, "go", windows=windows), [
                    sys.executable, str(python),
                ])


if __name__ == "__main__":
    unittest.main()
