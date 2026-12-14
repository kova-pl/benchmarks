"""Profile a command and its descendants with native OS resource counters."""

from __future__ import annotations

from contextlib import suppress
import ctypes
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time


@dataclass
class ResourceSample:
    wall_ns: int = 0
    cpu_user_ns: int = 0
    cpu_sys_ns: int = 0
    max_rss_kib: int = 0
    peak_phys_kib: int = 0
    disk_read_bytes: int = 0
    disk_write_bytes: int = 0
    disk_footprint_before_bytes: int = 0
    disk_footprint_after_bytes: int = 0
    disk_footprint_peak_bytes: int = 0
    binary_bytes: int = 0
    perf_counters: dict[str, int] = field(default_factory=dict)
    exit_code: int = 0
    platform: str = ""
    telemetry_source: str = ""
    peak_pagefile_kib: int = 0
    peak_job_commit_kib: int = 0
    peak_process_commit_kib: int = 0
    io_read_ops: int = 0
    io_write_ops: int = 0
    io_other_ops: int = 0
    io_write_chars: int = 0
    cache_bytes: int = 0
    cache_peak_bytes: int = 0
    timed_out: bool = False

    @property
    def disk_peak_bytes(self) -> int:
        return self.disk_footprint_peak_bytes

    @property
    def disk_final_bytes(self) -> int:
        return self.disk_footprint_after_bytes


_BINARY_SUFFIXES = {".exe", ".dll", ".so", ".dylib", ".wasm"}
_BINARY_MAGIC = {
    b"\x7fELF", b"\x00asm", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
}


def _is_binary(path: Path, mode: int) -> bool:
    if not (mode & 0o111 or path.suffix.lower() in _BINARY_SUFFIXES):
        return False
    with suppress(OSError):
        with path.open("rb") as stream:
            magic = stream.read(4)
        return magic in _BINARY_MAGIC or magic.startswith(b"MZ")
    return False


def _is_cache_dir(path: Path) -> bool:
    name = path.name.lower()
    return name in {"cache", ".cache", "gocache", "target"} or (
        name != "bin-cache" and name.endswith("-cache")
    )


class _DiskSampler:
    """Count apparent file sizes every 100 ms and at both endpoints."""

    def __init__(self, watch_dirs, cwd, env):
        base = Path(cwd or ".")
        self.roots = sorted({(base / path).resolve() for path in watch_dirs},
                            key=lambda path: len(path.parts))
        self.cache = self._configured_path(base, env, "BENCH_CACHE_DIR")
        self.binary = self._configured_path(base, env, "BENCH_BINARY_PATH")
        self.peak = self.cache_peak = self.binary_peak = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _configured_path(base, env, name):
        return (base / env[name]).resolve() if env.get(name) else None

    def _measure(self):
        total = cache = binaries = 0
        visited = set()
        sized = set()
        cache_sized = set()
        min_root_depth = min((len(p.parts) for p in self.roots), default=0)
        stack = [
            (
                path,
                (self.cache is not None and (path == self.cache or self.cache in path.parents))
                or any(_is_cache_dir(parent) for parent in path.parents if len(parent.parts) > min_root_depth),
            )
            for path in reversed(self.roots)
        ]
        while stack:
            path, in_cache = stack.pop()
            if path in visited:
                continue
            visited.add(path)
            try:
                info = path.lstat()
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    in_cache = in_cache or path == self.cache or _is_cache_dir(path)
                    with os.scandir(path) as entries:
                        stack.extend((Path(entry.path), in_cache) for entry in entries)
                elif stat.S_ISREG(info.st_mode):
                    key = (info.st_dev, info.st_ino) if info.st_ino else path
                    if key not in sized:
                        sized.add(key)
                        total += info.st_size
                        if self.binary is None and (not in_cache or path.parent.name == "release"):
                            if _is_binary(path, info.st_mode):
                                binaries += info.st_size
                    if in_cache and key not in cache_sized:
                        cache_sized.add(key)
                        cache += info.st_size
            except OSError:
                # Compilers can rename or remove directories during a scan.
                continue
        if self.binary is not None:
            with suppress(OSError):
                if self.binary.is_file():
                    binaries = self.binary.stat().st_size
        self.peak = max(self.peak, total)
        self.cache_peak = max(self.cache_peak, cache)
        self.binary_peak = max(self.binary_peak, binaries)
        return total, cache

    def _run(self):
        while not self.stop.wait(0.1):
            self._measure()

    def __enter__(self):
        self.before, _ = self._measure()
        if self.roots or self.binary is not None:
            self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        if self.thread.ident is not None:
            self.thread.join()

    def apply(self, sample):
        sample.disk_footprint_before_bytes = self.before
        sample.disk_footprint_after_bytes, sample.cache_bytes = self._measure()
        sample.disk_footprint_peak_bytes = self.peak
        sample.cache_peak_bytes = self.cache_peak
        sample.binary_bytes = self.binary_peak


_LINUX_IO_FIELDS = {
    "read_bytes": "disk_read_bytes",
    "write_bytes": "disk_write_bytes",
    "syscr": "io_read_ops",
    "syscw": "io_write_ops",
    "wchar": "io_write_chars",
}
_PERF_EVENTS = ("cycles", "instructions", "cache-misses", "branch-misses")


def _parse_proc_io(data: str) -> dict[str, int]:
    values = {}
    for line in data.splitlines():
        key, _, value = line.partition(":")
        if key in _LINUX_IO_FIELDS:
            with suppress(ValueError):
                values[key] = int(value.strip())
    return values


def _parse_perf_stat(data: str) -> dict[str, int]:
    counters = {}
    for line in data.splitlines():
        fields = line.split(",")
        if len(fields) < 3:
            continue
        # Hybrid PMUs may report separate rows, e.g. cpu_core/cycles/.
        match = re.fullmatch(r"(?:[\w-]+/)?([\w-]+)(?:/)?(?::[ukhp]+)?", fields[2].strip())
        if match and match[1] in _PERF_EVENTS:
            with suppress(ValueError):
                counters[match[1]] = counters.get(match[1], 0) + int(fields[0].strip())
    return counters


def _perf_prefix(cwd, env, output):
    perf = shutil.which("perf", path=env.get("PATH", os.defpath))
    if not perf:
        return []
    prefix = [os.path.abspath(perf), "stat", "--no-big-num", "-x,", "-e"]
    # An installed perf can reject events entirely (e.g. perf_event_paranoid,
    # unsupported PMUs or a VM). Probe without ever running the workload twice.
    true = shutil.which("true", path=os.defpath)
    if not true:
        return []

    def available(events):
        try:
            return subprocess.run(
                [*prefix, events, "--", true], cwd=cwd, env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    events = ",".join(_PERF_EVENTS)
    if not available(events):
        events = ",".join(event for event in _PERF_EVENTS if available(event))
    return [*prefix, events, "-o", str(output), "--"] if events else []


def _proc_text(path: Path) -> str:
    with suppress(OSError):
        return path.read_text(encoding="ascii", errors="replace")
    return ""


class _LinuxUsage:
    source = "linux:wait4+procfs"
    poll_interval = 0.005

    def __init__(self):
        self.rss_peak = 0
        self.orphans = {}
        self.root_io = {}
        self.reaped_io = {}
        self.clock_ticks = os.sysconf("SC_CLK_TCK")

    def observe(self, group, root_exited):
        active = False
        try:
            processes = os.scandir("/proc")
        except OSError:
            self.source = "linux:wait4"
            return not root_exited
        with processes:
            for entry in processes:
                if not entry.name.isdecimal():
                    continue
                path = Path(entry.path)
                # comm is parenthesized and may itself contain spaces and ')'.
                fields = _proc_text(path / "stat").rpartition(") ")[2].split()
                if len(fields) < 20 or fields[2] != str(group):
                    continue
                pid = int(entry.name)
                active |= fields[0] not in {"Z", "X"}
                status = _proc_text(path / "status")
                match = re.search(r"^VmHWM:\s+(\d+)", status, re.MULTILINE)
                if match:
                    self.rss_peak = max(self.rss_peak, int(match[1]))
                if pid == group:
                    self.root_io.update(_parse_proc_io(_proc_text(path / "io")))
                else:
                    # A reparented process can no longer roll its usage into
                    # the root at wait time. Keep its last group snapshot.
                    parent = _proc_text(Path("/proc") / fields[1] / "stat")
                    parent_group = parent.rpartition(") ")[2].split()
                    if len(parent_group) >= 3 and parent_group[2] != str(group):
                        key = pid, fields[19]
                        observed = _parse_proc_io(_proc_text(path / "io"))
                        user_ticks = int(fields[11]) + int(fields[13])
                        sys_ticks = int(fields[12]) + int(fields[14])
                        self.orphans[key] = (observed, user_ticks, sys_ticks)
        return active

    def apply(self, sample, usage):
        sample.max_rss_kib = max(self.rss_peak, usage.ru_maxrss)
        for key, field_name in _LINUX_IO_FIELDS.items():
            root_val = max(self.root_io.get(key, 0), self.reaped_io.get(key, 0))
            value = root_val + sum(io.get(key, 0) for io, _, _ in self.orphans.values())
            setattr(sample, field_name, value)
        sample.cpu_user_ns += sum(user for _, user, _ in self.orphans.values()) * 10**9 // self.clock_ticks
        sample.cpu_sys_ns += sum(sys for _, _, sys in self.orphans.values()) * 10**9 // self.clock_ticks


class _DarwinRusageV4(ctypes.Structure):
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in """
        ri_user_time ri_system_time ri_pkg_idle_wkups ri_interrupt_wkups ri_pageins
        ri_wired_size ri_resident_size ri_phys_footprint ri_proc_start_abstime
        ri_proc_exit_abstime ri_child_user_time ri_child_system_time ri_child_pkg_idle_wkups
        ri_child_interrupt_wkups ri_child_pageins ri_child_elapsed_abstime ri_diskio_bytesread
        ri_diskio_byteswritten ri_cpu_time_qos_default ri_cpu_time_qos_maintenance
        ri_cpu_time_qos_background ri_cpu_time_qos_utility ri_cpu_time_qos_legacy
        ri_cpu_time_qos_user_initiated ri_cpu_time_qos_user_interactive ri_billed_system_time
        ri_serviced_system_time ri_logical_writes ri_lifetime_max_phys_footprint ri_instructions
        ri_cycles ri_billed_energy ri_serviced_energy ri_interval_max_phys_footprint ri_runnable_time
        """.split()
    ]


class _DarwinUsage:
    source = "macos:wait4"
    # A parent may reap its child before we can read the child's exit record.
    poll_interval = 0.001

    def __init__(self):
        self.records = {}
        self.pending = {}
        self.phys_peak = 0
        self.lib = None
        with suppress(OSError, AttributeError):
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
            lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            lib.proc_pid_rusage.restype = ctypes.c_int
            lib.proc_listpgrppids.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
            lib.proc_listpgrppids.restype = ctypes.c_int
            self.lib = lib
            self.pids = (ctypes.c_int * 64)()

    def observe(self, group, root_exited):
        if self.lib is None:
            return not root_exited
        while True:
            count = self.lib.proc_listpgrppids(group, self.pids, ctypes.sizeof(self.pids))
            if count < len(self.pids):
                break
            self.pids = (ctypes.c_int * (2 * len(self.pids)))()

        # The group listing can omit zombies. Query the root and previously
        # observed descendants before the kernel discards their exit records.
        active_pids = set(self.pids[:max(0, count)]) - {0}
        active = False
        footprint = 0
        pending, self.pending = self.pending, {}
        for pid in active_pids | pending.keys() | {group}:
            info = _DarwinRusageV4()
            if self.lib.proc_pid_rusage(pid, 4, ctypes.byref(info)) == 0:
                if pid not in active_pids and pid != group and info.ri_proc_start_abstime != pending[pid]:
                    continue
                self.records[pid, info.ri_proc_start_abstime] = info
                self.phys_peak = max(self.phys_peak, info.ri_lifetime_max_phys_footprint)
                if pid in active_pids and not info.ri_proc_exit_abstime:
                    active = True
                    footprint += info.ri_phys_footprint
                    self.pending[pid] = info.ri_proc_start_abstime
        self.phys_peak = max(self.phys_peak, footprint)
        return active or (count < 0 and not root_exited)

    def apply(self, sample, usage):
        sample.max_rss_kib = max(
            usage.ru_maxrss, max((info.ri_resident_size for info in self.records.values()), default=0)
        ) // 1024
        sample.io_read_ops = usage.ru_inblock
        sample.io_write_ops = usage.ru_oublock
        if self.records:
            sample.telemetry_source += "+proc_pid_rusage"
            sample.peak_phys_kib = self.phys_peak // 1024
            sample.disk_read_bytes = sum(info.ri_diskio_bytesread for info in self.records.values())
            sample.disk_write_bytes = sum(info.ri_diskio_byteswritten for info in self.records.values())
            sample.cpu_user_ns = max(sample.cpu_user_ns, sum(info.ri_user_time for info in self.records.values()))
            sample.cpu_sys_ns = max(sample.cpu_sys_ns, sum(info.ri_system_time for info in self.records.values()))


def _profile_posix(cmd, cwd, env, timeout, sample):
    observer = _DarwinUsage() if sample.platform == "Darwin" else _LinuxUsage()
    sample.telemetry_source = observer.source
    start = time.perf_counter_ns()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, start_new_session=True)
    deadline = start + int(timeout * 1e9)
    has_waitid = hasattr(os, "waitid")
    reaped = None
    try:
        while True:
            if has_waitid:
                exited = bool(os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT))
                active = observer.observe(proc.pid, root_exited=exited)
            else:
                # Observe before wait4(WNOHANG) so proc_pid_rusage captures exited zombies before XNU reaps them.
                active = observer.observe(proc.pid, root_exited=reaped is not None)
                if reaped is None:
                    wpid, wstatus, wusage = os.wait4(proc.pid, os.WNOHANG)
                    if wpid == proc.pid:
                        reaped = (wstatus, wusage)
                        active = observer.observe(proc.pid, root_exited=True)
                exited = reaped is not None
            if exited and not active:
                break
            remaining = (deadline - time.perf_counter_ns()) / 1e9
            if remaining <= 0:
                sample.timed_out = True
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                break
            time.sleep(min(observer.poll_interval, remaining))
        if sample.timed_out:
            if has_waitid:
                os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
                observer.observe(proc.pid, root_exited=True)
            elif reaped is None:
                _, wstatus, wusage = os.wait4(proc.pid, 0)
                reaped = (wstatus, wusage)
                observer.observe(proc.pid, root_exited=True)
        if reaped is not None:
            status, usage = reaped
        else:
            io_before = _parse_proc_io(_proc_text(Path("/proc/self/io"))) if sample.platform == "Linux" else {}
            _, status, usage = os.wait4(proc.pid, 0)
            if sample.platform == "Linux" and io_before:
                io_after = _parse_proc_io(_proc_text(Path("/proc/self/io")))
                observer.reaped_io = {
                    k: max(0, io_after.get(k, 0) - io_before.get(k, 0))
                    for k in _LINUX_IO_FIELDS
                }
        proc.returncode = os.waitstatus_to_exitcode(status)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    sample.wall_ns = time.perf_counter_ns() - start
    sample.exit_code = 124 if sample.timed_out else proc.returncode
    sample.cpu_user_ns = round(usage.ru_utime * 1e9)
    sample.cpu_sys_ns = round(usage.ru_stime * 1e9)
    sample.telemetry_source = observer.source
    observer.apply(sample, usage)


# Use fixed-width Win32 types so layout checks also work on Unix hosts.
_DWORD = ctypes.c_uint32
_SIZE_T = ctypes.c_size_t
_HANDLE = ctypes.c_void_p
_BOOL = ctypes.c_int32


class _WindowsIOCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _WindowsBasicAccounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int64) for name in (
        "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime",
    )] + [(name, _DWORD) for name in (
        "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses",
    )]


class _WindowsBasicAndIOAccounting(ctypes.Structure):
    _fields_ = [("BasicInfo", _WindowsBasicAccounting), ("IoInfo", _WindowsIOCounters)]


class _WindowsBasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", _DWORD), ("MinimumWorkingSetSize", _SIZE_T), ("MaximumWorkingSetSize", _SIZE_T),
        ("ActiveProcessLimit", _DWORD), ("Affinity", _SIZE_T), ("PriorityClass", _DWORD),
        ("SchedulingClass", _DWORD),
    ]


class _WindowsExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _WindowsBasicLimit), ("IoInfo", _WindowsIOCounters)] + [
        (name, _SIZE_T) for name in (
            "ProcessMemoryLimit", "JobMemoryLimit", "PeakProcessMemoryUsed", "PeakJobMemoryUsed",
        )
    ]


class _WindowsProcessMemory(ctypes.Structure):
    _fields_ = [("cb", _DWORD), ("PageFaultCount", _DWORD)] + [(name, _SIZE_T) for name in (
        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
    )]


class _WindowsJob:
    PROCESS_ID_LIST = 3
    BASIC_AND_IO_ACCOUNTING = 8
    EXTENDED_LIMIT = 9
    KILL_ON_JOB_CLOSE = 0x2000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def __init__(self):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, result, args in (
            ("CreateJobObjectW", _HANDLE, [ctypes.c_void_p, ctypes.c_wchar_p]),
            ("AssignProcessToJobObject", _BOOL, [_HANDLE, _HANDLE]),
            ("SetInformationJobObject", _BOOL, [_HANDLE, _DWORD, ctypes.c_void_p, _DWORD]),
            ("QueryInformationJobObject", _BOOL, [_HANDLE, _DWORD, ctypes.c_void_p, _DWORD, ctypes.c_void_p]),
            ("TerminateJobObject", _BOOL, [_HANDLE, ctypes.c_uint]),
            ("ResumeThread", _DWORD, [_HANDLE]),
            ("OpenProcess", _HANDLE, [_DWORD, _BOOL, _DWORD]),
            ("K32GetProcessMemoryInfo", _BOOL, [_HANDLE, ctypes.c_void_p, _DWORD]),
            ("CloseHandle", _BOOL, [_HANDLE]),
        ):
            function = getattr(self.api, name)
            function.restype = result
            function.argtypes = args

    def __enter__(self):
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _WindowsExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = self.KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(
            self.handle, self.EXTENDED_LIMIT, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.api.CloseHandle(self.handle)
            raise error
        return self

    def __exit__(self, *_):
        self.api.CloseHandle(self.handle)

    def query(self, kind, result):
        if not self.api.QueryInformationJobObject(
            self.handle, kind, ctypes.byref(result), ctypes.sizeof(result), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def sample_memory(self, root, active_count, sample):
        # The PID-list structure ends in an array of ULONG_PTR. A process
        # can be created between the accounting and PID-list queries.
        count = active_count + 16
        while True:
            result = (_SIZE_T * (8 // ctypes.sizeof(_SIZE_T) + count))()
            try:
                self.query(self.PROCESS_ID_LIST, result)
                break
            except OSError as error:
                if error.winerror != 234:  # ERROR_MORE_DATA
                    raise
                count *= 2
        listed = (_DWORD * 2).from_buffer(result)[1]
        self._sample_working_set(root, sample)
        for pid in result[-count:][:listed]:
            handle = self.api.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                try:
                    self._sample_working_set(handle, sample)
                finally:
                    self.api.CloseHandle(handle)

    def _sample_working_set(self, handle, sample):
        info = _WindowsProcessMemory()
        info.cb = ctypes.sizeof(info)
        if self.api.K32GetProcessMemoryInfo(handle, ctypes.byref(info), info.cb):
            sample.max_rss_kib = max(sample.max_rss_kib, info.PeakWorkingSetSize // 1024)
            sample.peak_pagefile_kib = max(sample.peak_pagefile_kib, info.PeakPagefileUsage // 1024)


def _profile_windows(cmd, cwd, env, timeout, sample):
    import _winapi

    # Start suspended: assigning after the command starts can miss children
    # forked before the assignment. Retain the original thread handle.
    executable = cmd[0]
    if os.path.dirname(executable):
        executable = os.path.abspath(os.path.join(cwd or ".", executable))
    else:
        path = next((value for key, value in env.items() if key.upper() == "PATH"), os.defpath)
        executable = shutil.which(executable, path=path)
        if executable is None:
            raise FileNotFoundError(cmd[0])
    sample.telemetry_source = "windows:job_object+working_set"
    with _WindowsJob() as job:
        start = time.perf_counter_ns()
        root, thread, _, _ = _winapi.CreateProcess(
            executable, subprocess.list2cmdline(cmd), None, None, True, 0x4, env, cwd,
            subprocess.STARTUPINFO(),
        )
        try:
            if not job.api.AssignProcessToJobObject(job.handle, root):
                error = ctypes.WinError(ctypes.get_last_error())
                _winapi.TerminateProcess(root, 1)
                raise error
            if job.api.ResumeThread(thread) == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())

            deadline = start + int(timeout * 1e9)
            while True:
                info = job.query(job.BASIC_AND_IO_ACCOUNTING, _WindowsBasicAndIOAccounting())
                if not info.BasicInfo.ActiveProcesses:
                    break
                remaining = (deadline - time.perf_counter_ns()) / 1e9
                if remaining <= 0 and not sample.timed_out:
                    sample.timed_out = True
                    if not job.api.TerminateJobObject(job.handle, 124):
                        raise ctypes.WinError(ctypes.get_last_error())
                job.sample_memory(root, info.BasicInfo.ActiveProcesses, sample)
                time.sleep(0.005 if sample.timed_out else min(0.005, remaining))

            sample.wall_ns = time.perf_counter_ns() - start
            sample.exit_code = 124 if sample.timed_out else _winapi.GetExitCodeProcess(root)
            sample.cpu_user_ns = info.BasicInfo.TotalUserTime * 100
            sample.cpu_sys_ns = info.BasicInfo.TotalKernelTime * 100
            sample.disk_read_bytes = info.IoInfo.ReadTransferCount
            sample.disk_write_bytes = info.IoInfo.WriteTransferCount
            sample.io_read_ops = info.IoInfo.ReadOperationCount
            sample.io_write_ops = info.IoInfo.WriteOperationCount
            sample.io_other_ops = info.IoInfo.OtherOperationCount
            job._sample_working_set(root, sample)
            limits = job.query(job.EXTENDED_LIMIT, _WindowsExtendedLimit())
            sample.peak_job_commit_kib = limits.PeakJobMemoryUsed // 1024
            sample.peak_process_commit_kib = limits.PeakProcessMemoryUsed // 1024
        finally:
            _winapi.CloseHandle(thread)
            _winapi.CloseHandle(root)


def profile_command(cmd, *, cwd=None, env=None, watch_dirs=(), timeout_sec=600,
                    collect_perf=False) -> ResourceSample:
    """Run an argv sequence, inheriting standard streams and returning exit status.

    Relative watch paths resolve from cwd. Disk footprint is apparent file size.
    BENCH_CACHE_DIR marks a cache root within the watched paths. BENCH_BINARY_PATH
    optionally identifies the artifact whose size to sample. Timeout kills the
    process group/job and returns a sample with exit code 124.

    On Unix the launched process group defines sampling and timeout scope.
    Linux /proc/io and wait4 include waited-for descendants. Darwin exposes
    per-PID I/O, so descendants reaped between observations can be missed.
    Windows I/O totals include all job transfers (including pipes and devices).
    """
    if isinstance(cmd, (str, bytes, os.PathLike)) or not cmd:
        raise ValueError("cmd must be a non-empty argv sequence")
    if timeout_sec <= 0 or not math.isfinite(timeout_sec):
        raise ValueError("timeout_sec must be positive and finite")
    cmd = [os.fsdecode(arg) for arg in cmd]
    cwd = os.fsdecode(cwd) if cwd is not None else None
    env = dict(os.environ if env is None else env)
    sample = ResourceSample(platform=platform.system())

    if sample.platform not in {"Darwin", "Linux", "Windows"}:
        raise NotImplementedError(f"Resource profiling is unavailable on {sample.platform}")
    with tempfile.TemporaryDirectory() as temp:
        stats = Path(temp) / "perf.csv"
        perf = _perf_prefix(cwd, env, stats) if collect_perf and sample.platform == "Linux" else []
        with _DiskSampler(watch_dirs, cwd, env) as disk:
            run = _profile_windows if sample.platform == "Windows" else _profile_posix
            run([*perf, *cmd], cwd, env, timeout_sec, sample)
        disk.apply(sample)
        if perf:
            sample.perf_counters = _parse_perf_stat(_proc_text(stats))
            if sample.perf_counters:
                sample.telemetry_source += "+perf"
    return sample
