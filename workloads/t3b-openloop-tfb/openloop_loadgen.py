"""HTTP/1.1 constant-rate loopback driver. Requires Python 3.11+."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import math
import statistics
import subprocess
import time

import oracle

NS = 1_000_000_000
PATHS = tuple(oracle.RESPONSES)
REQUESTS = {p: f"GET {p} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n".encode()
            for p in PATHS}


class HdrHistogram:
    """Sparse HdrHistogram with 1 ns units, 2048 sub-buckets and 1024 overlap."""

    def __init__(self):
        self.counts = Counter()
        self.count = self.maximum = 0

    def record(self, value):
        if value < 0:
            raise ValueError("negative latency")
        shift = max(0, value.bit_length() - 11)
        index = (shift << 10) + (value >> shift)
        self.counts[index] += 1
        self.count += 1
        self.maximum = max(self.maximum, value)

    def percentile(self, p):
        if not 0 <= p <= 100 or not self.count:
            raise ValueError("invalid percentile or empty histogram")
        rank = max(1, int(self.count * p / 100 + 0.5))
        for index in sorted(self.counts):
            rank -= self.counts[index]
            if rank <= 0:
                shift = max(0, (index >> 10) - 1)
                low = (index - (shift << 10)) << shift
                return low if p == 0 else low + (1 << shift) - 1

    def summary(self):
        return {**{f"P{p}": self.percentile(p) for p in (50, 90, 95, 99, 99.9, 99.99)},
                "Max": self.maximum}


class Latencies:
    def __init__(self):
        self.service = HdrHistogram()
        self.corrected = HdrHistogram()

    def record(self, due, sent, done):
        if not due <= sent <= done:
            raise ValueError("timestamps out of order")
        self.service.record(done - sent)
        self.corrected.record(done - due)

    def summary(self):
        return dict(count=self.service.count, uncorrected_ns=self.service.summary(),
                    corrected_ns=self.corrected.summary())


async def exchange(reader, writer, path):
    mime, expected = oracle.RESPONSES[path]
    async with asyncio.timeout(10):
        sent = time.monotonic_ns()
        writer.write(REQUESTS[path])
        await writer.drain()
        head = await reader.readuntil(b"\r\n\r\n")
        status, *lines = head[:-4].decode("ascii").split("\r\n")
        headers = sorted((k.lower(), v.strip()) for k, v in
                         (line.split(":", 1) for line in lines))
        if status != "HTTP/1.1 200 OK" or headers != [
            ("connection", "keep-alive"), ("content-length", str(len(expected))),
            ("content-type", mime)
        ]:
            raise ValueError(f"{path}: unexpected HTTP response {head!r}")
        body = await reader.readexactly(len(expected))
        done = time.monotonic_ns()
        if hashlib.sha256(body).hexdigest() != oracle.SHA256[path]:
            raise ValueError(f"{path}: body checksum mismatch")
        return sent, done, body


async def preflight(reader, writer):
    bodies = {}
    for path in PATHS:
        _, _, bodies[path] = await exchange(reader, writer, path)
    return bodies


def rss_kib(pid):
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], timeout=5))


async def schedule(queue, start, rate, count):
    # The producer never waits for a free socket. Even late wakeups retain
    # the original integer deadline, including after the last planned tick.
    for i in range(count):
        due = start + i * NS // rate
        while (remaining := due - time.monotonic_ns()) > 0:
            await asyncio.sleep(remaining / NS)
        queue.put_nowait((due, PATHS[i % len(PATHS)]))
        if i % 256 == 255:
            await asyncio.sleep(0)


async def measure(port, pid, rate_rps, duration_sec, conns):
    if min(rate_rps, duration_sec, conns, pid) <= 0 or not math.isfinite(duration_sec):
        raise ValueError("expected positive finite load settings and server pid")
    count = math.ceil(rate_rps * duration_sec)
    queue = asyncio.Queue()
    total = Latencies()
    paths = {p: Latencies() for p in PATHS}
    samples = []
    stopped = asyncio.Event()
    sockets = []

    async def consume(reader, writer):
        while (job := await queue.get()) is not None:
            due, path = job
            sent, done, _ = await exchange(reader, writer, path)
            total.record(due, sent, done)
            paths[path].record(due, sent, done)

    async def sample():
        while not stopped.is_set():
            rss = await asyncio.to_thread(rss_kib, pid)
            samples.append((time.monotonic_ns(), rss))
            try:
                await asyncio.wait_for(stopped.wait(), 0.05)
            except TimeoutError:
                pass

    try:
        for _ in range(conns):
            pair = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 10)
            sockets.append(pair)
            await preflight(*pair)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(sample())
            start = time.monotonic_ns()
            end = start + round(duration_sec * NS)
            async with asyncio.TaskGroup() as workers:
                for pair in sockets:
                    workers.create_task(consume(*pair))
                await schedule(queue, start, rate_rps, count)
                for _ in sockets:
                    queue.put_nowait(None)
            finished = time.monotonic_ns()
            await asyncio.sleep(max(0, end - finished) / NS)
            stopped.set()
    finally:
        for _, writer in sockets:
            writer.close()
        for _, writer in sockets:
            await writer.wait_closed()

    if total.service.count != count:
        raise RuntimeError("incomplete run")
    steady = [rss for t, rss in samples if (start + end) // 2 <= t <= end]
    return dict(rate_rps=rate_rps, duration_sec=duration_sec, conns=conns,
                drain_ns=max(0, finished - end), peak_rss_kib=max(r for _, r in samples),
                steady_rss_kib=statistics.median(steady) if steady else samples[-1][1],
                rss_samples=len(samples), **total.summary(),
                endpoints={p: lat.summary() for p, lat in paths.items() if lat.service.count})


def load_options(parser):
    parser.add_argument("--rate-rps", type=int, default=1000)
    parser.add_argument("--duration-sec", type=float, default=10)
    parser.add_argument("--conns", type=int, default=4)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--pid", type=int, required=True)
    load_options(parser)
    print(json.dumps(asyncio.run(measure(**vars(parser.parse_args())))))
