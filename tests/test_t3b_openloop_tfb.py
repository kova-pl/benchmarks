import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "workloads/t3b-openloop-tfb"
# Other workloads also ship top-level modules named oracle and run_bench.
with patch.dict(sys.modules), patch.object(sys, "path", [str(ROOT), *sys.path]):
    for name in ("oracle", "openloop_loadgen", "run_bench"):
        sys.modules.pop(name, None)
    import oracle
    import openloop_loadgen as load
    import run_bench as bench


class HistogramTests(unittest.TestCase):
    def test_boundaries(self):
        for value, upper in [(0, 0), (2047, 2047), (2048, 2049),
                             (4095, 4095), (4096, 4099), (2**40, 2**40 + 2**30 - 1)]:
            h = load.HdrHistogram()
            h.record(value)
            self.assertEqual(h.percentile(100), upper)
            self.assertEqual(h.maximum, value)

    def test_percentile_accuracy(self):
        h = load.HdrHistogram()
        for value in range(1, 100001):
            h.record(value)
        for p in (50, 90, 95, 99, 99.9, 99.99):
            expected = round(1000 * p)
            self.assertLessEqual(expected, h.percentile(p))
            self.assertLess(h.percentile(p), expected * 1.001)

    def test_stall_backlog(self):
        lat = load.Latencies()
        # First request stalls, two more arrive before the socket frees.
        for times in [(0, 0, 100), (10, 100, 101), (20, 101, 102)]:
            lat.record(*times)
        self.assertEqual(lat.service.percentile(50), 1)
        self.assertEqual(lat.corrected.percentile(50), 91)
        self.assertEqual(lat.corrected.count, 3)


class DriverTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_slots_survive_without_consumers(self):
        q = asyncio.Queue()
        with patch.object(load, "time") as clock:
            clock.monotonic_ns.return_value = 2 * load.NS
            await load.schedule(q, 1, 3, 4)
        self.assertEqual([q.get_nowait()[0] for _ in range(4)],
                         [1, 333333334, 666666667, 1000000001])

    async def test_preflight_rejects_mismatch(self):
        good = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 13\r\n"
                b"Connection: keep-alive\r\n\r\nHello, World!")
        for old, new in [(b"200", b"201"), (b"text/plain", b"text/html"),
                         (b"13", b"14"), (b"World", b"world"),
                         (b"keep-alive", b"close"), (b"13", b"13\r\nContent-Length: 13")]:
            reader = asyncio.StreamReader()
            reader.feed_data(good.replace(old, new))
            reader.feed_eof()
            with self.assertRaises(ValueError):
                await load.preflight(reader, Mock(drain=AsyncMock()))


class ServerTests(unittest.TestCase):
    def check_server(self, lang, tool):
        if not shutil.which(tool):
            self.skipTest(f"{lang} toolchain unavailable")
        processes = []
        real_preflight = load.preflight

        async def probe(reader, writer):
            bodies = await real_preflight(reader, writer)
            for path, (_, expected) in oracle.RESPONSES.items():
                self.assertEqual(bodies[path], expected)
                self.assertEqual(hashlib.sha256(bodies[path]).hexdigest(), oracle.SHA256[path])
            return bodies

        async def measure(port, pid, *args):
            processes.append(pid)
            return await load.measure(port, pid, *args)

        with patch.object(sys, "argv", ["run_bench.py", "--scale", "small", "--langs", lang]), \
                patch.object(load, "preflight", probe), patch.object(bench, "measure", measure), \
                patch("builtins.print") as output:
            bench.main()
        report = json.loads(output.call_args.args[0])
        self.assertEqual(report["count"], 100)
        self.assertEqual([e["count"] for e in report["endpoints"].values()], [34, 33, 33])
        self.assertGreaterEqual(report["peak_rss_kib"], report["steady_rss_kib"])
        self.assertGreater(report["steady_rss_kib"], 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(processes[0], 0)

    def test_kova(self):
        self.check_server("kova", os.environ.get("KOVA_BIN") or "kova")

    def test_c(self):
        self.check_server("c", "clang")

    def test_rust(self):
        self.check_server("rust", "rustc")

    def test_go(self):
        self.check_server("go", "go")


if __name__ == "__main__":
    unittest.main()
