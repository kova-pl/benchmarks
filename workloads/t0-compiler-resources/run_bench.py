#!/usr/bin/env python3
"""Generate and benchmark equivalent multi-package compiler workloads."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

LANGUAGES = ("kova", "rust", "go", "zig")
SCENARIOS = ("cold_clean", "warm_noop", "incr_private_body", "incr_public_api")
PACKAGE_TIERS = (10, 50, 200)
GO_MODULE = "example.com/compiler-resources"
MIB = 1024 ** 2
KIB = 1024
RSS_SAMPLE_SECONDS = 0.01
DISK_SAMPLE_SECONDS = 0.05


def shared_package(count: int) -> int:
    return max(4, count // 4)


def build_dag(count: int) -> tuple[tuple[int, ...], ...]:
    """Two branches feed a shared package, followed by a tree of diamonds."""
    if count not in PACKAGE_TIERS:
        raise ValueError(f"expected a package tier from {PACKAGE_TIERS}, got {count}")
    shared = shared_package(count)
    dag = [(), (0,), (0,), (1, 2)]
    dag.extend(((i - 1) // 2,) for i in range(4, shared))
    dag.append((shared - 2, shared - 1))
    for i in range(shared + 1, count):
        diamond, role = divmod(i - shared - 1, 3)
        hub = (diamond + 1) // 2
        # Reuse the deepest hubs as the tier grows to bound repeated calls
        # through chains of diamonds while increasing the package count.
        if hub >= 7:
            hub = 4 + (hub - 4) % 3
        parent = shared + 3 * hub
        dag.append((parent,) if role < 2 else (i - 2, i - 1))
    return tuple(dag)


def expected_checksum(count: int, scenario: str) -> int:
    dag = build_dag(count)
    shared = shared_package(count)
    public_bias = 29 if scenario == "incr_public_api" else 17

    @lru_cache(maxsize=None)
    def compute(i: int, seed: int) -> int:
        private_bias = 11 if i == count - 1 and scenario == "incr_private_body" else 3
        value = seed * 3 + i + seed % 97 + private_bias
        if i == shared or shared in dag[i]:
            value += public_bias
        for offset, dep in enumerate(dag[i], 1):
            value += compute(dep, seed + offset)
        return value

    return sum(compute(i, i + 1) * (1_000_000_007 + 2 * i) for i in range(count))


def fnv1a_32(name: str) -> int:
    h = 2166136261
    for byte in name.encode("utf-8"):
        h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
    return h


def kova_mod_manifest(name: str) -> str:
    fp = (0x70C04210 << 32) | fnv1a_32(name)
    return (
        "pub const mod_info = Mod {\n"
        f'    name: "{name}",\n'
        f"    fingerprint: 0x{fp:016x},\n"
        '    version: "0.1.0",\n'
        '    kova: "0.5.0",\n'
        "    capabilities: [],\n"
        "    deps: .{},\n"
        "}\n"
    )


def package_name(i: int) -> str:
    return f"pkg{i:03d}"


def package_path(root: Path, lang: str, i: int) -> Path:
    name = package_name(i)
    return {
        "kova": root / "src" / name / f"{name}.kova",
        "rust": root / "crates" / name / "src" / "lib.rs",
        "go": root / "internal" / name / f"{name}.go",
        "zig": root / "src" / f"{name}.zig",
    }[lang]


def write_source(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(source)


def write_crate(path: Path, name: str, deps: tuple[int, ...]) -> None:
    dependency_lines = "".join(
        f'{package_name(dep)} = {{ path = "../{package_name(dep)}" }}\n' for dep in deps
    )
    write_source(
        path,
        f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'
        f'\n[dependencies]\n{dependency_lines}',
    )


PUBLIC_CONSTANTS = {
    "kova": "pub const PUBLIC_BIAS: i64 = {}",
    "rust": "pub const PUBLIC_BIAS: i64 = {};",
    "go": "const PublicBias int64 = {}",
    "zig": "pub const public_bias: i64 = {};",
}
PRIVATE_BODIES = {
    "kova": "return seed % 97 + {}",
    "rust": "seed % 97 + {}",
    "go": "return seed%97 + {}",
    "zig": "return @mod(seed, 97) + {};",
}


def write_package(root: Path, lang: str, i: int, deps: tuple[int, ...], shared: int) -> None:
    path = package_path(root, lang, i)
    name = package_name(i)
    names = [package_name(dep) for dep in deps]
    private = PRIVATE_BODIES[lang].format(3)
    if lang == "kova":
        lines = [f"package {name}", ""]
        for dep, module in zip(deps, names):
            symbols = f"compute_{module}" + (", PUBLIC_BIAS" if dep == shared else "")
            lines.append(f"import {module}.{{{symbols}}}")
        functions = [
            f"fn bias_{name}(seed: i64) -> i64 {{ {private} }}",
            f"pub fn compute_{name}(seed: i64) -> i64 {{",
        ]
        expression = "    return seed * 3 + {index} + " + f"bias_{name}(seed)"
        call = "compute_{module}(seed + {offset})"
        own_constant = imported_constant = "PUBLIC_BIAS"
        terminator = ""
    elif lang == "rust":
        write_crate(path.parents[1] / "Cargo.toml", name, deps)
        lines = []
        functions = [
            "#[inline(never)]",
            f"fn bias(seed: i64) -> i64 {{ {private} }}",
            "pub fn compute(seed: i64) -> i64 {",
        ]
        expression = "    seed * 3 + {index} + bias(seed)"
        call = "{module}::compute(seed + {offset})"
        own_constant, imported_constant = "PUBLIC_BIAS", f"{package_name(shared)}::PUBLIC_BIAS"
        terminator = ""
    elif lang == "go":
        lines = [f"package {name}", ""]
        lines.extend(f'import "{GO_MODULE}/internal/{module}"' for module in names)
        functions = [
            "//go:noinline",
            f"func bias(seed int64) int64 {{ {private} }}",
            "func Compute(seed int64) int64 {",
        ]
        expression = "\treturn seed*3 + {index} + bias(seed)"
        call = "{module}.Compute(seed + {offset})"
        own_constant, imported_constant = "PublicBias", f"{package_name(shared)}.PublicBias"
        terminator = ""
    else:
        lines = [f'const {module} = @import("{module}.zig");' for module in names]
        functions = [
            f"noinline fn bias(seed: i64) i64 {{ {private} }}",
            "pub fn compute(seed: i64) i64 {",
        ]
        expression = "    return seed * 3 + {index} + bias(seed)"
        call = "{module}.compute(seed + {offset})"
        own_constant, imported_constant = "public_bias", f"{package_name(shared)}.public_bias"
        terminator = ";"

    if i == shared:
        lines.extend(["", PUBLIC_CONSTANTS[lang].format(17)])
    terms = [expression.format(index=i)]
    if i == shared:
        terms.append(own_constant)
    if shared in deps:
        terms.append(imported_constant)
    terms.extend(call.format(module=module, offset=offset) for offset, module in enumerate(names, 1))
    lines.extend(["", *functions, " + ".join(terms) + terminator, "}", ""])
    write_source(path, "\n".join(lines))


def generate_workspace(root: Path, lang: str, count: int) -> None:
    dag = build_dag(count)
    names = [package_name(i) for i in range(count)]
    for i, deps in enumerate(dag):
        write_package(root, lang, i, deps, shared_package(count))

    if lang == "kova":
        write_source(root / "mod.kova", kova_mod_manifest("compiler_resources"))
        path = root / "src" / "main.kova"
        lines = ["package main", "", "import std.fmt.{fmt_i64}"]
        lines.extend(f"import {name}.{{compute_{name}}}" for name in names)
        lines.extend(["", "@io", "pub fn main() -> i64 {", "    let mut total: i64 = 0"])
        combine = "    total = total + compute_{name}({seed}) * {weight}"
        end = ["    println(fmt_i64(total))", "    return 0"]
    elif lang == "rust":
        members = [f'"crates/{name}"' for name in [*names, "app"]]
        write_source(
            root / "Cargo.toml",
            f'[workspace]\nresolver = "2"\nmembers = [{", ".join(members)}]\n'
            '\n[profile.release]\nstrip = true\n',
        )
        write_crate(root / "crates" / "app" / "Cargo.toml", "app", tuple(range(count)))
        path = root / "crates" / "app" / "src" / "main.rs"
        lines = ["fn main() {", "    let mut total: i64 = 0;"]
        combine = "    total += {name}::compute({seed}) * {weight};"
        end = ['    println!("{total}");']
    elif lang == "go":
        write_source(root / "go.mod", f"module {GO_MODULE}\n\ngo 1.22\n")
        path = root / "cmd" / "app" / "main.go"
        lines = ["package main", "", "import (", '\t"fmt"']
        lines.extend(f'\t"{GO_MODULE}/internal/{name}"' for name in names)
        lines.extend([")", "", "func main() {", "\tvar total int64"])
        combine = "\ttotal += {name}.Compute({seed}) * {weight}"
        end = ["\tfmt.Println(total)"]
    else:
        write_source(root / "build.zig", """\
const std = @import("std");

pub fn build(b: *std.Build) void {
    const optimize = b.standardOptimizeOption(.{});
    const exe = b.addExecutable(.{
        .name = "app",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/main.zig"),
            .target = b.graph.host,
            .optimize = optimize,
            .strip = optimize != .Debug,
            .link_libc = true,
        }),
    });
    b.installArtifact(exe);
}
""")
        path = root / "src" / "main.zig"
        lines = ['const std = @import("std");']
        lines.extend(f'const {name} = @import("{name}.zig");' for name in names)
        lines.extend([
            'extern "c" fn puts(text: [*:0]const u8) c_int;',
            "",
            "pub fn main() !void {",
            "    var total: i64 = 0;",
        ])
        combine = "    total += {name}.compute({seed}) * {weight};"
        end = [
            "    var buf: [32]u8 = undefined;",
            '    const text = try std.fmt.bufPrintZ(&buf, "{d}", .{total});',
            "    _ = puts(text);",
        ]
    lines.extend(combine.format(name=name, seed=i + 1, weight=1_000_000_007 + 2 * i)
                 for i, name in enumerate(names))
    write_source(path, "\n".join([*lines, *end, "}", ""]))


def apply_edit(root: Path, lang: str, count: int, scenario: str) -> None:
    if scenario == "incr_private_body":
        path = package_path(root, lang, count - 1)
        pattern, before, after = PRIVATE_BODIES[lang], 3, 11
    elif scenario == "incr_public_api":
        path = package_path(root, lang, shared_package(count))
        pattern, before, after = PUBLIC_CONSTANTS[lang], 17, 29
    else:
        raise ValueError(f"no edit for {scenario}")
    source = path.read_text(encoding="utf-8")
    original = pattern.format(before)
    if source.count(original) != 1:
        raise ValueError(f"{path}: expected exactly one edit target")
    write_source(path, source.replace(original, pattern.format(after), 1))


def resolve_tool(name: str, lang: str, override: str | None = None) -> str:
    if override:
        candidates = [override]
    else:
        work_root = os.environ.get("BENCH_WORK_ROOT")
        candidates = []
        if work_root:
            if lang == "kova":
                staged = Path(work_root) / "kova" / os.environ.get("BENCH_TAG", "HEAD")
                candidates.extend(str(staged / subdir / tool)
                                  for subdir in ("bin", "") for tool in ("kova", "keelc"))
            else:
                staged = Path(work_root) / "toolchains" / lang
                candidates.extend(str(staged / subdir / name) for subdir in ("bin", ""))
        if lang == "kova":
            candidates.extend(filter(None, (os.environ.get("KOVA_BIN"), os.environ.get("KEEL_BIN"))))
            candidates.extend(("kova", "keelc"))
        else:
            candidates.append(name)
    for candidate in candidates:
        executable = shutil.which(candidate)
        if executable:
            return os.path.abspath(executable)
    raise ValueError(f"{lang}: executable not found ({override or name})")


def tool_version(name: str, executable: str) -> str:
    flag = "version" if name in ("go", "zig") else "--version"
    result = subprocess.run([executable, flag], capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise ValueError(f"{name}: version check failed ({result.returncode})\n{result.stderr.strip()}")
    return result.stdout.strip()


@dataclass
class Build:
    command: list[str]
    workspace: Path
    artifacts: Path
    cache: Path
    binary: Path
    env: dict[str, str]


def prepare_build(root: Path, lang: str, count: int, opt: str, tools: dict[str, str]) -> Build:
    workspace, artifacts, cache = (root / name for name in ("workspace", "build", "cache"))
    generate_workspace(workspace, lang, count)
    temp = artifacts / "tmp"
    temp.mkdir(parents=True)
    cache.mkdir()
    env = os.environ.copy()
    env.update(TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp))
    executable = "app.exe" if os.name == "nt" else "app"
    binary = artifacts / executable
    release = opt == "release"

    if lang == "kova":
        local, global_cache = cache / "local", cache / "global"
        local.mkdir()
        global_cache.mkdir()
        env.update(KEEL_CACHE_DIR=str(local), KEEL_GLOBAL_CACHE_DIR=str(global_cache),
                   KOVA_CACHE_DIR=str(local))
        command = [tools["kova"], "build", str(workspace), "-O3" if release else "-O0",
                   "-o", str(binary)]
    elif lang == "rust":
        env.update(CARGO_HOME=str(cache), CARGO_TARGET_DIR=str(artifacts), RUSTC=tools["rustc"],
                   CARGO_NET_OFFLINE="true", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
        command = [tools["cargo"], "build", "--offline", "--quiet", "-p", "app"]
        if release:
            command.append("--release")
        binary = artifacts / opt / executable
    elif lang == "go":
        env.update(GOCACHE=str(cache / "build"), GOMODCACHE=str(cache / "modules"),
                   GOTMPDIR=str(temp), GOTOOLCHAIN="local", GOENV="off", GOWORK="off",
                   GOTELEMETRY="off", GOFLAGS="")
        command = [tools["go"], "build", "-trimpath", "-o", str(binary)]
        if release:
            command.append("-ldflags=-s -w")
        else:
            command.append("-gcflags=all=-N -l")
        command.append("./cmd/app")
    else:
        binary = artifacts / "bin" / executable
        command = [tools["zig"], "build", "--prefix", str(artifacts),
                   "--cache-dir", str(cache / "local"), "--global-cache-dir", str(cache / "global"),
                   f'-Doptimize={"ReleaseFast" if release else "Debug"}']
    return Build(command, workspace, artifacts, cache, binary, env)


def directory_usage(root: Path, allocated_links: set) -> tuple[int, int]:
    """Logical bytes per tree and allocated bytes across both trees."""
    size = allocated = 0
    linked = set()
    pending = [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            info = (os.stat(entry.path, follow_symlinks=False) if os.name == "nt"
                                    else entry.stat(follow_symlinks=False))
                            if info.st_ino and info.st_nlink > 1:
                                identity = info.st_dev, info.st_ino
                                if identity in linked:
                                    continue
                                linked.add(identity)
                                if identity in allocated_links:
                                    size += info.st_size
                                    continue
                                allocated_links.add(identity)
                            size += info.st_size
                            allocated += info.st_blocks * 512 if hasattr(info, "st_blocks") else info.st_size
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass
    return size, allocated


class BuildSamples:
    def __init__(self, build: Build):
        self.build = build
        self.peak_rss = 0
        self.peak_job_commit = None
        self.build_peak, self.cache_peak, self.initial_bytes = self.footprint()
        self.fs_growth = 0

    def footprint(self) -> tuple[int, int, int]:
        links = set()
        build, build_allocated = directory_usage(self.build.artifacts, links)
        cache, cache_allocated = directory_usage(self.build.cache, links)
        return build, cache, build_allocated + cache_allocated

    def sample_disk(self) -> tuple[int, int]:
        build, cache, allocated = self.footprint()
        self.build_peak = max(self.build_peak, build)
        self.cache_peak = max(self.cache_peak, cache)
        self.fs_growth = max(self.fs_growth, allocated - self.initial_bytes)
        return build, cache

    def sample_until(self, stopped: threading.Event, rss) -> None:
        next_disk = time.monotonic() + DISK_SAMPLE_SECONDS
        while not stopped.is_set():
            self.peak_rss = max(self.peak_rss, rss())
            if time.monotonic() >= next_disk and not stopped.is_set():
                self.sample_disk()
                next_disk = time.monotonic() + DISK_SAMPLE_SECONDS
            stopped.wait(RSS_SAMPLE_SECONDS)


def bind(api, name: str, result, *arguments):
    fn = getattr(api, name)
    fn.restype = result
    fn.argtypes = arguments
    return fn


class DarwinProcesses:
    def __init__(self, group: int):
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        self.list_pids = bind(libproc, "proc_listpids", ctypes.c_int, ctypes.c_uint,
                              ctypes.c_uint, ctypes.c_void_p, ctypes.c_int)
        self.rusage = bind(libproc, "proc_pid_rusage", ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_void_p)
        self.group = group
        self.writes = {}

    def rss(self) -> int:
        # PROC_PGRP_ONLY isolates the compiler and its linker/worker processes.
        size = self.list_pids(2, self.group, None, 0)
        pids = (ctypes.c_int * (max(0, size) // ctypes.sizeof(ctypes.c_int) + 32))()
        self.list_pids(2, self.group, pids, ctypes.sizeof(pids))
        resident = 0
        for pid in set(pids) | {self.group}:
            if pid <= 0:
                continue
            # rusage_info_v2: UUID followed by 18 uint64_t fields.
            usage = (ctypes.c_uint64 * 20)()
            if self.rusage(pid, 2, usage) == 0:
                resident += usage[8]  # ri_resident_size
                identity = pid, usage[10]  # ri_proc_start_abstime
                self.writes[identity] = max(self.writes.get(identity, 0), usage[19])
        return resident

    def written(self) -> tuple[int | None, str]:
        self.rss()  # The root is still waitable and may have a final counter.
        return (sum(self.writes.values()) if self.writes else None,
                "macos_proc_pid_rusage_sampled")


class LinuxProcesses:
    def __init__(self, group: int):
        self.group = group
        self.page_size = os.sysconf("SC_PAGE_SIZE")

    def rss(self) -> int:
        resident = 0
        try:
            with os.scandir("/proc") as processes:
                for entry in processes:
                    if not entry.name.isdecimal():
                        continue
                    try:
                        stat = (Path(entry.path) / "stat").read_bytes().rsplit(b")", 1)[-1].split()
                        if len(stat) > 21 and int(stat[2]) == self.group:
                            resident += max(int(stat[21]), 0) * self.page_size
                    except OSError:
                        pass
        except OSError:
            pass
        return resident

    def written(self) -> tuple[int | None, str]:
        # A leader's terminal I/O accounting includes children it waited for.
        try:
            for line in Path(f"/proc/{self.group}/io").read_bytes().splitlines():
                if line.startswith(b"write_bytes:"):
                    return int(line.split()[1]), "linux_proc_io"
        except OSError:
            pass
        return None, "linux_proc_io"


def measure_posix(build: Build, log, samples: BuildSamples) -> tuple[int, int, int | None, str]:
    start = time.perf_counter_ns()
    proc = subprocess.Popen(build.command, cwd=build.workspace, env=build.env, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    stopped = threading.Event()
    worker = None
    try:
        processes = DarwinProcesses(proc.pid) if sys.platform == "darwin" else LinuxProcesses(proc.pid)
        worker = threading.Thread(target=samples.sample_until, args=(stopped, processes.rss))
        worker.start()
        # Leave the exited compiler in the process table long enough to read its I/O.
        if hasattr(os, "waitid"):
            os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        wall_ns = time.perf_counter_ns() - start
        stopped.set()
        worker.join()
        writes, method = processes.written()
        self_w_before = None
        if sys.platform != "darwin" and writes is None:
            try:
                for line in Path("/proc/self/io").read_bytes().splitlines():
                    if line.startswith(b"write_bytes:"):
                        self_w_before = int(line.split()[1])
                        break
            except OSError:
                pass
        _, status, usage = os.wait4(proc.pid, 0)
        if self_w_before is not None and writes is None:
            try:
                for line in Path("/proc/self/io").read_bytes().splitlines():
                    if line.startswith(b"write_bytes:"):
                        writes = max(0, int(line.split()[1]) - self_w_before)
                        break
            except OSError:
                pass
        proc.returncode = os.waitstatus_to_exitcode(status)
        rss = usage.ru_maxrss * (1 if sys.platform == "darwin" else KIB)
        samples.peak_rss = max(samples.peak_rss, rss)
        return proc.returncode, wall_ns, writes, method
    finally:
        stopped.set()
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        if worker is not None:
            worker.join()


class WindowsJobBasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time_limit", ctypes.c_int64), ("job_time_limit", ctypes.c_int64),
        ("flags", ctypes.c_uint32), ("minimum_working_set", ctypes.c_size_t),
        ("maximum_working_set", ctypes.c_size_t), ("active_process_limit", ctypes.c_uint32),
        ("affinity", ctypes.c_size_t), ("priority_class", ctypes.c_uint32),
        ("scheduling_class", ctypes.c_uint32),
    ]


class WindowsJobExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", WindowsJobBasicLimits), ("io", ctypes.c_uint64 * 6),
        ("process_memory_limit", ctypes.c_size_t), ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class WindowsJob:
    def __init__(self):
        from ctypes import wintypes as w

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, dword, pointer, boolean = w.HANDLE, w.DWORD, ctypes.c_void_p, w.BOOL
        create = bind(kernel, "CreateJobObjectW", handle, pointer, w.LPCWSTR)
        self.close = bind(kernel, "CloseHandle", boolean, handle)
        self.assign = bind(kernel, "AssignProcessToJobObject", boolean, handle, handle)
        self.query = bind(kernel, "QueryInformationJobObject", boolean, handle, ctypes.c_int,
                          pointer, dword, pointer)
        self.open_process = bind(kernel, "OpenProcess", handle, dword, boolean, dword)
        self.memory = bind(kernel, "K32GetProcessMemoryInfo", boolean, handle, pointer, dword)
        self.process_io = bind(kernel, "GetProcessIoCounters", boolean, handle, pointer)
        self.resume = bind(kernel, "ResumeThread", dword, handle)
        self.terminate = bind(kernel, "TerminateJobObject", boolean, handle, w.UINT)
        self.job = create(None, None)

        class MemoryCounters(ctypes.Structure):
            _fields_ = [
                ("size", dword), ("faults", dword), ("peak", ctypes.c_size_t),
                ("working_set", ctypes.c_size_t), ("other", ctypes.c_size_t * 6),
            ]

        self.memory_counters = MemoryCounters
        self.root = None
        self.assigned = False
        self.peak_process = 0

    def attach(self, root: int) -> None:
        self.root = root
        self.assigned = bool(self.job and self.assign(self.job, root))

    def pids(self) -> tuple[int, ...]:
        if not self.assigned:
            return ()
        capacity = 32
        while True:
            # JobObjectBasicProcessIdList: two DWORDs followed by ULONG_PTR IDs.
            class ProcessList(ctypes.Structure):
                _fields_ = [("assigned", ctypes.c_uint32), ("listed", ctypes.c_uint32),
                            ("pids", ctypes.c_size_t * capacity)]

            pids = ProcessList()
            if self.query(self.job, 3, ctypes.byref(pids), ctypes.sizeof(pids), None):
                return tuple(pids.pids[:pids.listed])
            if ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                return ()
            capacity = max(capacity * 2, pids.assigned)

    def working_set(self, handle: int) -> int:
        counters = self.memory_counters()
        counters.size = ctypes.sizeof(counters)
        if self.memory(handle, ctypes.byref(counters), counters.size):
            self.peak_process = max(self.peak_process, counters.peak)
            return counters.working_set
        return 0

    def rss(self) -> int:
        resident = self.working_set(self.root)
        for pid in self.pids():
            if pid == self.pid:
                continue
            child = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if child:
                try:
                    resident += self.working_set(child)
                finally:
                    self.close(child)
        return resident

    def written(self) -> tuple[int | None, str]:
        if self.assigned:
            # Basic accounting is 48 bytes, followed by six uint64_t I/O counters.
            combined = (ctypes.c_uint64 * 12)()
            if self.query(self.job, 8, combined, ctypes.sizeof(combined), None):
                return combined[10], "windows_job_write_transfer"
        io = (ctypes.c_uint64 * 6)()
        if self.process_io(self.root, io):
            return io[4], "windows_process_write_transfer"
        return None, "windows_process_write_transfer"

    def peak_commit(self) -> int | None:
        limits = WindowsJobExtendedLimits()
        if self.assigned and self.query(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None):
            return limits.peak_job_memory
        return None


def measure_windows(build: Build, log, samples: BuildSamples) -> tuple[int, int, int | None, str]:
    import _winapi
    import msvcrt

    job = WindowsJob()
    root = thread = None
    stopped = threading.Event()
    worker = None
    completed = False
    try:
        with open(os.devnull, "rb") as devnull:
            input_handle = msvcrt.get_osfhandle(devnull.fileno())
            output_handle = msvcrt.get_osfhandle(log.fileno())
            handles = [input_handle, output_handle]
            startup = subprocess.STARTUPINFO(
                dwFlags=subprocess.STARTF_USESTDHANDLES, hStdInput=input_handle,
                hStdOutput=output_handle, hStdError=output_handle,
                lpAttributeList={"handle_list": handles},
            )
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            try:
                start = time.perf_counter_ns()
                root, thread, job.pid, _ = _winapi.CreateProcess(
                    build.command[0], subprocess.list2cmdline(build.command), None, None,
                    True, 0x00000004 | 0x00080000, build.env, str(build.workspace), startup,
                )  # CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT
            finally:
                for handle in handles:
                    os.set_handle_inheritable(handle, False)

        job.attach(root)
        if job.resume(thread) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        worker = threading.Thread(target=samples.sample_until, args=(stopped, job.rss))
        worker.start()
        # Bounded waits let Ctrl-C reach Python on Windows.
        while _winapi.WaitForSingleObject(root, 100) == _winapi.WAIT_TIMEOUT:
            pass
        wall_ns = time.perf_counter_ns() - start
        completed = True
        stopped.set()
        worker.join()
        job.rss()
        samples.peak_rss = max(samples.peak_rss, job.peak_process)
        samples.peak_job_commit = job.peak_commit()
        writes, method = job.written()
        return _winapi.GetExitCodeProcess(root), wall_ns, writes, method
    finally:
        stopped.set()
        if root is not None and not completed:
            if not job.assigned or not job.terminate(job.job, 1):
                _winapi.TerminateProcess(root, 1)
            _winapi.WaitForSingleObject(root, 1000)
        if worker is not None:
            worker.join()
        for handle in (thread, root, job.job):
            if handle:
                job.close(handle)


def measure_build(build: Build) -> dict:
    samples = BuildSamples(build)
    measure = measure_windows if os.name == "nt" else measure_posix
    with tempfile.TemporaryFile(mode="w+b") as log:
        code, wall_ns, writes, method = measure(build, log, samples)
        if code:
            log.seek(0)
            output = log.read().decode(errors="replace").strip()
            raise RuntimeError(f"{Path(build.command[0]).name} exited with {code}\n{output}")
    build_final, cache_final = samples.sample_disk()
    counter = writes
    if writes is None or samples.fs_growth > writes:
        writes, method = samples.fs_growth, "filesystem_delta_lower_bound"
    return {
        "wall_ms": wall_ns / 1_000_000,
        "peak_rss_mb": samples.peak_rss / MIB,
        "peak_job_commit_mb": samples.peak_job_commit / MIB if samples.peak_job_commit is not None else None,
        "build_dir_mb": {"peak": samples.build_peak / MIB, "final": build_final / MIB},
        "cache_dir_mb": {"peak": samples.cache_peak / MIB, "final": cache_final / MIB},
        "disk_write_mb": writes / MIB,
        "disk_write_method": method,
        "disk_write_counter_mb": counter / MIB if counter is not None else None,
        "filesystem_delta_mb": samples.fs_growth / MIB,
    }


def verify_binary(build: Build, expected: int) -> int:
    result = subprocess.run([str(build.binary)], cwd=build.workspace, env=build.env,
                            check=True, capture_output=True, text=True)
    output = result.stdout
    if output != f"{expected}\n":
        raise RuntimeError(f"checksum mismatch for {build.binary.name}: expected {expected}, got {output!r}")
    return build.binary.stat().st_size


def run_round(root: Path, lang: str, count: int, opt: str, tools: dict[str, str]) -> dict:
    result = {}
    for case, scenarios in (("private", SCENARIOS[:3]), ("public", SCENARIOS[3:])):
        build = prepare_build(root / case, lang, count, opt, tools)
        if case == "public":
            baseline = subprocess.run(
                build.command, cwd=build.workspace, env=build.env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            if baseline.returncode:
                raise RuntimeError(f"public baseline build exited with {baseline.returncode}\n{baseline.stdout}")
            verify_binary(build, expected_checksum(count, "cold_clean"))
        for scenario in scenarios:
            if scenario.startswith("incr_"):
                apply_edit(build.workspace, lang, count, scenario)
            try:
                row = measure_build(build)
                checksum = expected_checksum(count, scenario)
                row["binary_kb"] = verify_binary(build, checksum) / KIB
                row["checksum"] = str(checksum)
            except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
                raise RuntimeError(f"{lang}, {count} packages, {scenario}: {exc}") from exc
            result[scenario] = row
    return result


def summarize(samples: list[dict]) -> dict:
    values = {}
    for key in ("wall_ms", "peak_rss_mb", "disk_write_mb", "binary_kb"):
        values[key] = statistics.median(sample[key] for sample in samples)
    commits = [sample["peak_job_commit_mb"] for sample in samples]
    values["peak_job_commit_mb"] = statistics.median(commits) if all(value is not None for value in commits) else None
    for key in ("build_dir_mb", "cache_dir_mb"):
        values[key] = {kind: statistics.median(sample[key][kind] for sample in samples)
                       for kind in ("peak", "final")}
    values["disk_write_methods"] = sorted({sample["disk_write_method"] for sample in samples})
    values["checksum"] = samples[0]["checksum"]
    values["rounds"] = samples
    return values


def markdown(report: dict) -> str:
    lines = [
        "# Compiler resources",
        "",
        f'{report["host"]}, {report["opt"]}, {report["rounds"]} round(s).',
        "",
        "Values are medians. Memory and footprint use MiB, and executable size uses KiB.",
        "",
        "| Language | Packages | Scenario | Wall ms | Peak RSS | Peak job commit | Build peak / final | "
        "Cache peak / final | Write MiB | Write method(s) | Binary KiB | Checksum |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |",
    ]
    for row in report["results"]:
        build, cache = row["build_dir_mb"], row["cache_dir_mb"]
        methods = ", ".join(row["disk_write_methods"])
        commit = row["peak_job_commit_mb"]
        commit_text = f"{commit:.3f}" if commit is not None else "—"
        lines.append(
            f'| {row["language"]} | {row["packages"]} | {row["scenario"]} | {row["wall_ms"]:.3f} | '
            f'{row["peak_rss_mb"]:.3f} | {commit_text} | {build["peak"]:.3f} / {build["final"]:.3f} | '
            f'{cache["peak"]:.3f} / {cache["final"]:.3f} | {row["disk_write_mb"]:.3f} | '
            f'{methods} | {row["binary_kb"]:.3f} | `{row["checksum"]}` |'
        )
    return "\n".join(lines) + "\n"


def parse_list(parser: argparse.ArgumentParser, raw: str, choices: tuple, option: str) -> tuple:
    try:
        values = tuple(type(choices[0])(item.strip()) for item in raw.split(","))
    except ValueError:
        values = ()
    if not values or len(set(values)) != len(values) or any(value not in choices for value in values):
        parser.error(f"{option} must contain unique choices from {', '.join(map(str, choices))}")
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--langs", default=",".join(LANGUAGES))
    parser.add_argument("--packages", default=",".join(map(str, PACKAGE_TIERS)))
    parser.add_argument("--kova")
    parser.add_argument("--opt", choices=("release", "debug"), default="release")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--out-json", type=Path)
    parser.add_argument("--out-md", type=Path)
    parser.add_argument("--wrapper", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    languages = parse_list(parser, args.langs, LANGUAGES, "--langs")
    tiers = parse_list(parser, args.packages, PACKAGE_TIERS, "--packages")
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if args.wrapper and len(languages) != 1:
        parser.error("a workload wrapper runs one language")
    try:
        tools = {}
        for lang in languages:
            names = ("cargo", "rustc") if lang == "rust" else (lang,)
            for name in names:
                override = args.kova if lang == "kova" else None
                if lang == "kova" and not args.wrapper and not override:
                    override = os.environ.get("KOVA_BIN")
                tools[name] = resolve_tool(name, lang, override)
        report = {
            "schema_version": 1,
            "host": f"{platform.system()} {platform.machine()}",
            "opt": args.opt,
            "rounds": args.rounds,
            "toolchains": {
                name: tool_version(name, executable)
                for name, executable in tools.items()
            },
            "results": [],
        }
        work_root = os.environ.get("BENCH_WORK_ROOT")
        scratch = Path(work_root).resolve() / "work" / "bin-cache" if work_root else None
        if scratch:
            scratch.mkdir(parents=True, exist_ok=True)
        for count in tiers:
            for lang in languages:
                rounds = []
                for round_index in range(args.rounds):
                    print(f"{lang} | {count} packages | round {round_index + 1}/{args.rounds}",
                          file=sys.stderr, flush=True)
                    with tempfile.TemporaryDirectory(prefix="t0-res-", dir=scratch) as directory:
                        rounds.append(run_round(Path(directory), lang, count, args.opt, tools))
                for scenario in SCENARIOS:
                    row = summarize([sample[scenario] for sample in rounds])
                    report["results"].append({"language": lang, "packages": count,
                                              "scenario": scenario, **row})
        if args.wrapper:
            results = report["results"]
            report["wall_ns"] = round(sum(row["wall_ms"] for row in results) * 1_000_000)
            report["max_rss_kib"] = round(max(row["peak_rss_mb"] for row in results) * KIB)
            metrics_path = os.environ.get("KOVA_BENCH_METRICS_JSON")
            if metrics_path:
                write_source(Path(metrics_path), json.dumps(report, indent=2) + "\n")

        if args.out_md:
            write_source(args.out_md, markdown(report))
        if args.out_json:
            write_source(args.out_json, json.dumps(report, indent=2) + "\n")
        if args.wrapper:
            print(report["results"][-1]["checksum"])
        elif not args.out_json:
            print(json.dumps(report, indent=2))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
