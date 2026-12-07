"""Build and compare the T2A workloads with Python 3.10+ on macOS, Linux and Windows.

Run each phase in a fresh process. Throughput uses the workload's monotonic
timer, from setup through joins and reduction. Peak RSS includes interpreter
and runtime startup. The final stdout line is the same checksum for every
verified language and can be consumed by the repository's ABBA runner.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from oracle import CAPACITY, CONSUMERS, MAX_COUNT, MESSAGES, PRODUCERS, TASKS
from oracle import Checksum, expected_checksum

ROOT = Path(__file__).resolve().parent
TOOLS = {"kova": ("kova", "keelc"), "go": ("go",), "rust": ("rustc",), "node": ("node",)}
TIMEOUT = 120


def resolve_tool(language: str, kova_bin: str | None = None) -> str | None:
    override = kova_bin or os.environ.get("KOVA_BIN") or os.environ.get("KEEL_BIN")
    if language == "kova" and override:
        executable = shutil.which(override)
        if executable is None:
            raise FileNotFoundError(f"Kova compiler is not executable: {override}")
        return str(Path(executable).absolute())

    work_root = os.environ.get("BENCH_WORK_ROOT")
    if work_root:
        root = Path(work_root)
        if language == "kova":
            staged = root / "kova" / os.environ.get("BENCH_TAG", "HEAD")
        else:
            staged = root / "toolchains" / language
        for directory in (staged / "bin", staged):
            for name in TOOLS[language]:
                filename = f"{name}.exe" if os.name == "nt" else name
                executable = shutil.which(str(directory.absolute() / filename))
                if executable:
                    return executable

    for name in TOOLS[language]:
        executable = shutil.which(name)
        if executable:
            return str(Path(executable).absolute())
    return None


def build(language: str, tool: str, directory: Path) -> list[str]:
    if language == "node":
        return [tool, str(ROOT / "node" / "main.mjs")]

    binary = directory / (f"t2a-{language}.exe" if os.name == "nt" else f"t2a-{language}")
    env = os.environ.copy()
    if language == "kova":
        command = [tool, "build", str(ROOT / "kova" / "main.keel"), "-O3", "-o", str(binary)]
    elif language == "go":
        command = [tool, "build", "-trimpath", "-o", str(binary), str(ROOT / "go" / "main.go")]
        env.update(CGO_ENABLED="0", GOTOOLCHAIN="local")
    else:
        command = [tool, "--edition", "2021", "-O", "-o", str(binary), str(ROOT / "rust" / "main.rs")]
    subprocess.run(command, env=env, stdout=sys.stderr, check=True, timeout=TIMEOUT * 2)
    return [str(binary)]


def windows_peak_rss(handle: int) -> int:
    import ctypes
    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    get_memory = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    get_memory.restype = wintypes.BOOL
    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not get_memory(handle, ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.PeakWorkingSetSize // 1024


def live_peak_rss(process: subprocess.Popen) -> int:
    if os.name == "nt":
        return windows_peak_rss(int(process._handle))
    # Linux wait/getrusage can include the launcher's RSS from before exec.
    status = Path(f"/proc/{process.pid}/status").read_text(encoding="ascii")
    for line in status.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    raise ValueError("Linux process status has no VmHWM counter")


def measure_live(command: list[str]) -> tuple[str, int, int]:
    from concurrent.futures import ThreadPoolExecutor

    env = {**os.environ, "BENCH_T2A_RSS_HANDSHAKE": "1"}
    start = time.perf_counter_ns()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=env, text=True) as process, ThreadPoolExecutor(max_workers=1) as reader:
        try:
            # The target flushes the result and waits for stdin to close so
            # its working set can be queried while the process is still live.
            line = reader.submit(process.stdout.readline).result(timeout=TIMEOUT)
            proc_wall_ns = time.perf_counter_ns() - start
            rss_kib = live_peak_rss(process) if line else 0
            remainder, _ = process.communicate(timeout=TIMEOUT)
        except BaseException:
            process.kill()
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, line + remainder)
    return line + remainder, proc_wall_ns, rss_kib


def measure_posix(command: list[str]) -> tuple[str, int, int]:
    import resource

    start = time.perf_counter_ns()
    process = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             text=True, check=True, timeout=TIMEOUT)
    proc_wall_ns = time.perf_counter_ns() - start
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return process.stdout, proc_wall_ns, peak // 1024 if sys.platform == "darwin" else peak


def measure_child(command: list[str]) -> None:
    # The POSIX high-water mark is cumulative over this helper's children.
    # A new helper observes only the target, free from earlier builds or runs.
    measure = measure_live if os.name == "nt" or sys.platform == "linux" else measure_posix
    stdout, proc_wall_ns, rss_kib = measure(command)
    print(json.dumps({"stdout": stdout, "proc_wall_ns": proc_wall_ns, "max_rss_kib": rss_kib}))


def run_phase(language: str, command: list[str], phase: str, args: list[int],
              expected: Checksum) -> dict:
    invocation = [sys.executable, str(Path(__file__).resolve()), "--measure-child",
                  *command, phase, *map(str, args)]
    process = subprocess.run(invocation, stdout=subprocess.PIPE, text=True, check=True)
    sample = json.loads(process.stdout)
    try:
        count, total, xor, wall_ns = map(int, sample.pop("stdout").split())
    except ValueError as error:
        raise ValueError(f"{language} {phase}: expected count, sum, XOR and elapsed ns") from error

    actual = Checksum(count, total, xor)
    if actual != expected:
        raise ValueError(
            f"{language} {phase}: checksum mismatch, got {actual.token()}, expected {expected.token()}"
        )
    if wall_ns <= 0 or sample["max_rss_kib"] <= 0:
        raise ValueError(f"{language} {phase}: missing wall time or peak RSS measurement")

    sample.update(count=count, sum=str(total), xor=str(xor), wall_ns=wall_ns,
                  wall_ms=wall_ns / 1_000_000, ops_per_sec=count * 1_000_000_000 / wall_ns)
    if phase == "pipeline":
        sample["dropped"] = expected.count - actual.count
    return sample


def add_parameter(parser: argparse.ArgumentParser, name: str, default: int, minimum: int) -> None:
    variable = f"BENCH_T2A_{name.upper()}"

    def parse(raw: str) -> int:
        try:
            value = int(raw)
        except ValueError:
            value = -1
        if not minimum <= value <= MAX_COUNT:
            raise argparse.ArgumentTypeError(f"must be an integer between {minimum} and {MAX_COUNT}")
        return value

    parser.add_argument(f"--{name}", type=parse, default=os.environ.get(variable, str(default)),
                        help=f"default {default}, or set {variable}")


def print_table(runs: list[dict]) -> None:
    print(
        f"{'Language':<9} {'Phase':<9} {'Count':>9} {'Tasks/s or msgs/s':>18} "
        f"{'Wall ms':>12} {'Peak RSS KiB':>13} {'Dropped':>8}"
    )
    for run in runs:
        for phase, sample in run["phases"].items():
            print(
                f"{run['language']:<9} {phase:<9} {sample['count']:>9} "
                f"{sample['ops_per_sec']:>18.2f} {sample['wall_ms']:>12.6f} "
                f"{sample['max_rss_kib']:>13} {sample.get('dropped', ''):>8}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=TOOLS, action="append",
                        help="language to run, repeatable (default: all installed toolchains)")
    parser.add_argument("--kova-bin", help="compiler path (also configurable via KOVA_BIN)")
    parser.add_argument("--json", action="store_true", help="print one JSON report")
    add_parameter(parser, "tasks", TASKS, 0)
    add_parameter(parser, "messages", MESSAGES, 0)
    add_parameter(parser, "producers", PRODUCERS, 1)
    add_parameter(parser, "consumers", CONSUMERS, 1)
    add_parameter(parser, "capacity", CAPACITY, 1)
    options = parser.parse_args()

    tools = {}
    for language in dict.fromkeys(options.lang or TOOLS):
        tool = resolve_tool(language, options.kova_bin)
        if tool:
            tools[language] = tool
        elif options.lang:
            parser.error(f"{language} toolchain unavailable ({'/'.join(TOOLS[language])})")
        else:
            print(f"Skipping {language}: toolchain unavailable", file=sys.stderr)
    if not tools:
        parser.error("no toolchains available")

    phases = {"fan-out": [options.tasks],
              "pipeline": [options.messages, options.producers, options.consumers, options.capacity]}
    expected = {phase: expected_checksum(phase, args[0]) for phase, args in phases.items()}
    checksum = "|".join(result.token() for result in expected.values())

    exec_dir = None
    if work_root := os.environ.get("BENCH_WORK_ROOT"):
        exec_dir = Path(work_root).resolve() / "work"
        exec_dir.mkdir(parents=True, exist_ok=True)
    runs = []
    with tempfile.TemporaryDirectory(prefix="t2a-", dir=exec_dir) as temp:
        for language, tool in tools.items():
            command = build(language, tool, Path(temp).resolve())
            samples = {phase: run_phase(language, command, phase, args, expected[phase])
                       for phase, args in phases.items()}
            runs.append({
                "language": language,
                "wall_ns": sum(sample["wall_ns"] for sample in samples.values()),
                "max_rss_kib": max(sample["max_rss_kib"] for sample in samples.values()),
                "phases": samples,
                "checksum": checksum,
            })

    parameters = {key: getattr(options, key)
                  for key in ("tasks", "messages", "producers", "consumers", "capacity")}
    report = {"parameters": parameters, "runs": runs, "checksum": checksum}
    if destination := os.environ.get("KOVA_BENCH_METRICS_JSON"):
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(runs[0] if len(runs) == 1 else report, indent=2) + "\n", encoding="utf-8")

    if options.json:
        print(json.dumps(report))
    else:
        print_table(runs)
        print(checksum)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--measure-child"]:
            measure_child(sys.argv[2:])
        else:
            main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"T2A: {error}", file=sys.stderr)
        sys.exit(1)
