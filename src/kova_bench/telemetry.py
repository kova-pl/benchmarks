"""Process-tree /proc telemetry sampler and hardlink-deduplicated disk accounting."""

from __future__ import annotations

import argparse
from contextlib import suppress
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

UNSUPPORTED = "unsupported"
TelemetryValue = Union[int, str]

_VM_RSS_RE = re.compile(r"^VmRSS:\s+(\d+)\s+kB", re.MULTILINE)
_PSS_RE = re.compile(r"^Pss:\s+(\d+)\s+kB", re.MULTILINE)
_IO_KEYS = ("rchar", "wchar", "syscr", "syscw", "read_bytes", "write_bytes", "cancelled_write_bytes")


def resolve_metrics_json_path(env: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """Resolve metrics JSON output path from KOVA_BENCH_METRICS_JSON or legacy KOVAR_BENCH_METRICS_JSON."""
    source = os.environ if env is None else env
    raw = source.get("KOVA_BENCH_METRICS_JSON") or source.get("KOVAR_BENCH_METRICS_JSON") or ""
    raw = raw.strip()
    return Path(raw) if raw else None


@dataclass(frozen=True)
class DirectoryFootprint:
    allocated_disk_bytes: TelemetryValue
    logical_bytes: int
    unique_inode_count: int
    total_dentry_count: int

    def to_dict(self) -> Dict[str, TelemetryValue]:
        return {
            "allocated_disk_bytes": self.allocated_disk_bytes,
            "logical_bytes": self.logical_bytes,
            "unique_inode_count": self.unique_inode_count,
            "total_dentry_count": self.total_dentry_count,
        }


def measure_directory_footprint(
    paths: Union[Path, str, Iterable[Union[Path, str]]],
) -> DirectoryFootprint:
    """Traverse output/cache paths via os.lstat, deduplicating hardlinks by (st_dev, st_ino).

    Counts non-directory entries (regular files, symlinks, special files) across
    all supplied paths. Two hardlinked dentries sharing (st_dev, st_ino) increment
    total_dentry_count to 2 while counting unique_inode_count, logical_bytes, and
    allocated_disk_bytes (st_blocks * 512) exactly once.
    """
    if isinstance(paths, (str, os.PathLike)):
        root_list = [Path(paths)]
    else:
        root_list = [Path(p) for p in paths]

    seen_inodes: Set[Tuple[int, int]] = set()
    seen_fallback_paths: Set[str] = set()
    visited_dirs: Set[Tuple[int, int]] = set()
    visited_entry_paths: Set[str] = set()

    allocated_bytes = 0
    blocks_supported = True
    logical_bytes = 0
    unique_inodes = 0
    total_dentries = 0

    def record_entry(entry_path: Path, st_info: os.stat_result) -> None:
        nonlocal allocated_bytes, blocks_supported, logical_bytes, unique_inodes, total_dentries
        norm_entry = os.path.abspath(os.fsdecode(entry_path))
        if norm_entry in visited_entry_paths:
            return
        visited_entry_paths.add(norm_entry)
        total_dentries += 1

        if st_info.st_ino:
            inode_key = (int(st_info.st_dev), int(st_info.st_ino))
            if inode_key in seen_inodes:
                return
            seen_inodes.add(inode_key)
        else:
            if norm_entry in seen_fallback_paths:
                return
            seen_fallback_paths.add(norm_entry)

        unique_inodes += 1
        logical_bytes += int(st_info.st_size)
        if hasattr(st_info, "st_blocks"):
            allocated_bytes += int(st_info.st_blocks) * 512
        else:
            blocks_supported = False

    for root in root_list:
        try:
            root_st = os.lstat(root)
        except OSError:
            continue

        if not stat.S_ISDIR(root_st.st_mode):
            record_entry(root, root_st)
            continue

        stack: List[Tuple[Path, os.stat_result]] = [(root, root_st)]
        while stack:
            cur_dir, cur_st = stack.pop()
            if cur_st.st_ino:
                dir_key = (int(cur_st.st_dev), int(cur_st.st_ino))
                if dir_key in visited_dirs:
                    continue
                visited_dirs.add(dir_key)

            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue

            for entry in entries:
                entry_path = Path(entry.path)
                try:
                    st_info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st_info.st_mode):
                    stack.append((entry_path, st_info))
                else:
                    record_entry(entry_path, st_info)

    final_alloc: TelemetryValue = allocated_bytes if blocks_supported else UNSUPPORTED
    return DirectoryFootprint(
        allocated_disk_bytes=final_alloc,
        logical_bytes=logical_bytes,
        unique_inode_count=unique_inodes,
        total_dentry_count=total_dentries,
    )


def _parse_proc_io_text(text: str) -> Optional[Dict[str, int]]:
    parsed: Dict[str, int] = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if not sep:
            continue
        k = key.strip()
        if k in _IO_KEYS:
            with suppress(ValueError):
                parsed[k] = int(val.strip())
    if "read_bytes" not in parsed or "write_bytes" not in parsed:
        return None
    return parsed


def _read_proc_io_file(path: Path) -> Tuple[Optional[Dict[str, int]], str]:
    """Return (parsed_dict, status) where status is 'ok', 'denied', 'missing', or 'invalid'."""
    try:
        text = path.read_text(encoding="ascii", errors="replace")
    except PermissionError:
        return None, "denied"
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "missing"
    parsed = _parse_proc_io_text(text)
    if parsed is None:
        return None, "invalid"
    return parsed, "ok"


@dataclass
class ProcessTreeTelemetry:
    wall_ns: int
    max_rss_kib: int
    simultaneous_tree_peak_rss_kib: TelemetryValue
    simultaneous_tree_peak_pss_kib: TelemetryValue
    os_read_bytes: TelemetryValue
    os_write_bytes: TelemetryValue
    os_raw_write_bytes: TelemetryValue = UNSUPPORTED
    os_cancelled_write_bytes: TelemetryValue = UNSUPPORTED
    os_rchar_bytes: TelemetryValue = UNSUPPORTED
    os_wchar_bytes: TelemetryValue = UNSUPPORTED
    allocated_disk_bytes: Optional[TelemetryValue] = None
    logical_bytes: Optional[int] = None
    unique_inode_count: Optional[int] = None
    total_dentry_count: Optional[int] = None
    sample_ticks: int = 0
    peak_live_pids: int = 0
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""

    def to_metrics_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "wall_ns": self.wall_ns,
            "max_rss_kib": self.max_rss_kib,
            "simultaneous_tree_peak_rss_kib": self.simultaneous_tree_peak_rss_kib,
            "simultaneous_tree_peak_pss_kib": self.simultaneous_tree_peak_pss_kib,
            "os_read_bytes": self.os_read_bytes,
            "os_write_bytes": self.os_write_bytes,
            "os_raw_write_bytes": self.os_raw_write_bytes,
            "os_cancelled_write_bytes": self.os_cancelled_write_bytes,
            "os_rchar_bytes": self.os_rchar_bytes,
            "os_wchar_bytes": self.os_wchar_bytes,
            "sample_ticks": self.sample_ticks,
            "peak_live_pids": self.peak_live_pids,
        }
        if self.allocated_disk_bytes is not None:
            payload["allocated_disk_bytes"] = self.allocated_disk_bytes
        if self.logical_bytes is not None:
            payload["logical_bytes"] = self.logical_bytes
        if self.unique_inode_count is not None:
            payload["unique_inode_count"] = self.unique_inode_count
        if self.total_dentry_count is not None:
            payload["total_dentry_count"] = self.total_dentry_count
        return payload


class ProcessTreeSampler:
    """High-frequency background Linux /proc process-tree memory and I/O sampler."""

    def __init__(
        self,
        root_pid: int,
        *,
        interval_ms: float = 2.0,
        proc_root: Union[Path, str] = Path("/proc"),
        platform_name: Optional[str] = None,
        track_process_group: bool = True,
    ) -> None:
        if interval_ms <= 0 or not math.isfinite(interval_ms):
            raise ValueError("interval_ms must be positive and finite")
        self.root_pid = int(root_pid)
        self.interval_ms = float(interval_ms)
        self._interval_sec = self.interval_ms / 1000.0
        self.proc_root = Path(proc_root)
        self.platform_name = platform.system() if platform_name is None else platform_name
        self.track_process_group = track_process_group

        try:
            page_bytes = int(os.sysconf("SC_PAGE_SIZE"))
        except (AttributeError, ValueError, OSError):
            page_bytes = 4096
        self._page_kib = max(1, page_bytes // 1024)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._proc_supported = self.platform_name == "Linux" and self.proc_root.is_dir()
        self._rss_denied = False
        self._rss_missing = False
        self._pss_denied = False
        self._pss_missing = False
        self._io_denied = False
        self._io_missing = False

        self._sample_ticks = 0
        self._live_rss_ticks = 0
        self._live_pss_ticks = 0
        self._live_io_ticks = 0
        self._peak_live_pids = 0

        self._peak_tree_rss_kib = 0
        self._peak_tree_pss_kib = 0

        self._peak_tree_io: Dict[str, int] = {k: 0 for k in _IO_KEYS}
        self._orphan_io: Dict[Tuple[int, str], Dict[str, int]] = {}
        self._reaped_io: Optional[Dict[str, int]] = None
        self._known_tree_incarnations: Set[Tuple[int, str]] = set()

    def _read_pid_stat(self, pid_dir: Path) -> Optional[Tuple[str, int, int, str]]:
        """Parse (state, ppid, pgrp, starttime) from /proc/<pid>/stat."""
        try:
            raw = (pid_dir / "stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return None
        _, sep, after = raw.rpartition(") ")
        if not sep:
            return None
        fields = after.split()
        if len(fields) < 20:
            return None
        with suppress(ValueError):
            state = fields[0]
            ppid = int(fields[1])
            pgrp = int(fields[2])
            starttime = fields[19]
            return state, ppid, pgrp, starttime
        return None

    def _pid_still_alive(self, pid: int) -> bool:
        parsed = self._read_pid_stat(self.proc_root / str(pid))
        if parsed is None:
            return False
        return parsed[0] not in {"Z", "X"}

    def _read_pid_rss_kib(self, pid: int, pid_dir: Path) -> Optional[int]:
        try:
            statm = (pid_dir / "statm").read_text(encoding="ascii", errors="replace")
            parts = statm.split()
            if len(parts) >= 2:
                return int(parts[1]) * self._page_kib
        except PermissionError:
            self._rss_denied = True
            return None
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            pass

        try:
            status = (pid_dir / "status").read_text(encoding="ascii", errors="replace")
            match = _VM_RSS_RE.search(status)
            if match:
                return int(match.group(1))
        except PermissionError:
            self._rss_denied = True
            return None
        except FileNotFoundError:
            if self._pid_still_alive(pid):
                self._rss_missing = True
            return None
        except (OSError, ValueError):
            return None

        if self._pid_still_alive(pid):
            self._rss_missing = True
        return None

    def _read_pid_pss_kib(self, pid: int, pid_dir: Path) -> Optional[int]:
        if self._pss_denied or self._pss_missing:
            return None
        try:
            rollup = (pid_dir / "smaps_rollup").read_text(encoding="ascii", errors="replace")
        except PermissionError:
            self._pss_denied = True
            return None
        except FileNotFoundError:
            if self._pid_still_alive(pid):
                self._pss_missing = True
            return None
        except OSError:
            if self._pid_still_alive(pid):
                self._pss_missing = True
            return None

        match = _PSS_RE.search(rollup)
        if not match:
            if self._pid_still_alive(pid):
                self._pss_missing = True
            return None
        with suppress(ValueError):
            return int(match.group(1))
        return None

    def _read_pid_io(self, pid: int, pid_dir: Path) -> Optional[Dict[str, int]]:
        if self._io_denied or self._io_missing:
            return None
        parsed, status = _read_proc_io_file(pid_dir / "io")
        if status == "denied":
            self._io_denied = True
            return None
        if status in {"missing", "invalid"}:
            if self._pid_still_alive(pid):
                self._io_missing = True
            return None
        return parsed

    def sample_once(self) -> bool:
        """Execute a single /proc tree sweep. Returns True if at least one live PID was observed."""
        if not self._proc_supported:
            return False

        with self._lock:
            try:
                entries = list(os.scandir(self.proc_root))
            except OSError:
                self._proc_supported = False
                return False

            proc_table: Dict[int, Tuple[str, int, int, str]] = {}
            children_map: Dict[int, List[int]] = {}
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                pid = int(entry.name)
                parsed = self._read_pid_stat(Path(entry.path))
                if parsed is None:
                    continue
                proc_table[pid] = parsed
                children_map.setdefault(parsed[1], []).append(pid)

            self._sample_ticks += 1

            tree_pids: Set[int] = set()
            if self.root_pid in proc_table:
                queue = [self.root_pid]
                while queue:
                    cur = queue.pop()
                    if cur in tree_pids:
                        continue
                    tree_pids.add(cur)
                    for child in children_map.get(cur, ()):
                        if child not in tree_pids:
                            queue.append(child)

            if self.track_process_group:
                root_pgrp = proc_table[self.root_pid][2] if self.root_pid in proc_table else self.root_pid
                for pid, (_, _, pgrp, _) in proc_table.items():
                    if pgrp == root_pgrp:
                        tree_pids.add(pid)

            for pid, (_, _, _, stime) in proc_table.items():
                if (pid, stime) in self._known_tree_incarnations:
                    tree_pids.add(pid)

            alive_pids: List[int] = []
            for pid in sorted(tree_pids):
                info = proc_table.get(pid)
                if info is None:
                    continue
                state, ppid, _, stime = info
                self._known_tree_incarnations.add((pid, stime))
                if state not in {"Z", "X"}:
                    alive_pids.append(pid)

            if not alive_pids:
                return False

            self._peak_live_pids = max(self._peak_live_pids, len(alive_pids))

            tick_rss = 0
            got_rss = False
            tick_pss = 0
            got_pss_all = True
            got_any_pss = False
            tick_io: Dict[str, int] = {k: 0 for k in _IO_KEYS}
            got_any_io = False

            for pid in alive_pids:
                pid_dir = self.proc_root / str(pid)
                rss_val = self._read_pid_rss_kib(pid, pid_dir)
                if rss_val is not None:
                    tick_rss += rss_val
                    got_rss = True

                pss_val = self._read_pid_pss_kib(pid, pid_dir)
                if pss_val is not None:
                    tick_pss += pss_val
                    got_any_pss = True
                else:
                    if self._pss_denied or self._pss_missing:
                        got_pss_all = False

                io_val = self._read_pid_io(pid, pid_dir)
                if io_val is not None:
                    got_any_io = True
                    for k in _IO_KEYS:
                        tick_io[k] += io_val.get(k, 0)
                    _, ppid, _, stime = proc_table[pid]
                    if pid != self.root_pid and ppid not in tree_pids:
                        self._orphan_io[(pid, stime)] = io_val

            if got_rss and not self._rss_denied and not self._rss_missing:
                self._live_rss_ticks += 1
                self._peak_tree_rss_kib = max(self._peak_tree_rss_kib, tick_rss)

            if got_any_pss and got_pss_all and not self._pss_denied and not self._pss_missing:
                self._live_pss_ticks += 1
                self._peak_tree_pss_kib = max(self._peak_tree_pss_kib, tick_pss)

            if got_any_io and not self._io_denied and not self._io_missing:
                self._live_io_ticks += 1
                for k in _IO_KEYS:
                    self._peak_tree_io[k] = max(self._peak_tree_io[k], tick_io[k])

            return True

    def _loop(self) -> None:
        while not self._stop_event.wait(self._interval_sec):
            self.sample_once()

    def start(self) -> "ProcessTreeSampler":
        if self._thread is not None:
            return self
        self._stop_event.clear()
        self.sample_once()
        self._thread = threading.Thread(
            target=self._loop,
            name=f"kova-tree-sampler-{self.root_pid}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.sample_once()

    def __enter__(self) -> "ProcessTreeSampler":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def record_reaped_io_delta(
        self,
        before: Optional[Mapping[str, int]],
        after: Optional[Mapping[str, int]],
    ) -> None:
        """Incorporate /proc/self/io delta across wait4(root_pid) for short-lived children."""
        if before is None or after is None:
            return
        with self._lock:
            self._reaped_io = {
                k: max(0, int(after.get(k, 0)) - int(before.get(k, 0)))
                for k in _IO_KEYS
            }

    def snapshot(
        self,
        *,
        wall_ns: int = 0,
        wait4_max_rss_kib: int = 0,
        footprint: Optional[DirectoryFootprint] = None,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> ProcessTreeTelemetry:
        with self._lock:
            # Simultaneous tree peak RSS
            if not self._proc_supported or self._rss_denied or self._rss_missing:
                sim_rss: TelemetryValue = UNSUPPORTED
            elif self._live_rss_ticks > 0:
                sim_rss = self._peak_tree_rss_kib
            elif wait4_max_rss_kib > 0 and (self.proc_root / "self" / "statm").is_file():
                sim_rss = int(wait4_max_rss_kib)
            else:
                sim_rss = UNSUPPORTED

            # Simultaneous tree peak PSS
            if (
                not self._proc_supported
                or self._pss_denied
                or self._pss_missing
                or self._live_pss_ticks == 0
            ):
                sim_pss: TelemetryValue = UNSUPPORTED
            else:
                sim_pss = self._peak_tree_pss_kib

            # OS storage read/write bytes
            if not self._proc_supported or self._io_denied or self._io_missing:
                os_read: TelemetryValue = UNSUPPORTED
                os_write: TelemetryValue = UNSUPPORTED
                os_raw_write: TelemetryValue = UNSUPPORTED
                os_cancelled: TelemetryValue = UNSUPPORTED
                os_rchar: TelemetryValue = UNSUPPORTED
                os_wchar: TelemetryValue = UNSUPPORTED
            elif self._live_io_ticks > 0 or self._reaped_io is not None:
                orphan_totals = {
                    k: sum(item.get(k, 0) for item in self._orphan_io.values())
                    for k in _IO_KEYS
                }
                merged: Dict[str, int] = {}
                for k in _IO_KEYS:
                    reaped_plus_orphans = (
                        (self._reaped_io.get(k, 0) + orphan_totals[k])
                        if self._reaped_io is not None
                        else 0
                    )
                    merged[k] = max(self._peak_tree_io[k], reaped_plus_orphans)
                os_read = merged["read_bytes"]
                os_raw_write = merged["write_bytes"]
                os_cancelled = merged["cancelled_write_bytes"]
                os_write = max(0, os_raw_write - os_cancelled)
                os_rchar = merged["rchar"]
                os_wchar = merged["wchar"]
            else:
                os_read = UNSUPPORTED
                os_write = UNSUPPORTED
                os_raw_write = UNSUPPORTED
                os_cancelled = UNSUPPORTED
                os_rchar = UNSUPPORTED
                os_wchar = UNSUPPORTED

            compat_max_rss = int(wait4_max_rss_kib)
            if isinstance(sim_rss, int) and sim_rss > compat_max_rss:
                compat_max_rss = sim_rss

            return ProcessTreeTelemetry(
                wall_ns=wall_ns,
                max_rss_kib=compat_max_rss,
                simultaneous_tree_peak_rss_kib=sim_rss,
                simultaneous_tree_peak_pss_kib=sim_pss,
                os_read_bytes=os_read,
                os_write_bytes=os_write,
                os_raw_write_bytes=os_raw_write,
                os_cancelled_write_bytes=os_cancelled,
                os_rchar_bytes=os_rchar,
                os_wchar_bytes=os_wchar,
                allocated_disk_bytes=footprint.allocated_disk_bytes if footprint else None,
                logical_bytes=footprint.logical_bytes if footprint else None,
                unique_inode_count=footprint.unique_inode_count if footprint else None,
                total_dentry_count=footprint.total_dentry_count if footprint else None,
                sample_ticks=self._sample_ticks,
                peak_live_pids=self._peak_live_pids,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
            )


def run_sampled_command(
    cmd: Sequence[Union[str, os.PathLike[str]]],
    *,
    cwd: Optional[Union[str, os.PathLike[str]]] = None,
    env: Optional[Mapping[str, str]] = None,
    interval_ms: float = 2.0,
    footprint_paths: Sequence[Union[Path, str]] = (),
    proc_root: Union[Path, str] = Path("/proc"),
    platform_name: Optional[str] = None,
    capture_stdout: bool = True,
    capture_stderr: bool = True,
    check: bool = False,
    timeout_sec: Optional[float] = None,
) -> ProcessTreeTelemetry:
    """Spawn a command in a dedicated session, sample its live process tree, and reap cleanly."""
    argv = [os.fsdecode(x) for x in cmd]
    if not argv:
        raise ValueError("cmd must not be empty")

    proc_root_path = Path(proc_root)
    plat = platform.system() if platform_name is None else platform_name
    use_self_io = plat == "Linux" and proc_root_path == Path("/proc") and (proc_root_path / "self" / "io").is_file()

    io_before: Optional[Dict[str, int]] = None
    if use_self_io:
        io_before, st_before = _read_proc_io_file(proc_root_path / "self" / "io")
        if st_before != "ok":
            io_before = None

    stdout_opt = subprocess.PIPE if capture_stdout else None
    stderr_opt = subprocess.PIPE if capture_stderr else None

    t0 = time.perf_counter_ns()
    proc = subprocess.Popen(
        argv,
        cwd=os.fsdecode(cwd) if cwd is not None else None,
        env=dict(env) if env is not None else None,
        stdout=stdout_opt,
        stderr=stderr_opt,
        text=True,
        start_new_session=True,
    )

    sampler = ProcessTreeSampler(
        proc.pid,
        interval_ms=interval_ms,
        proc_root=proc_root_path,
        platform_name=plat,
    )
    if not use_self_io and plat == "Linux" and proc_root_path == Path("/proc"):
        _, self_io_status = _read_proc_io_file(proc_root_path / "self" / "io")
        if self_io_status == "denied":
            sampler._io_denied = True
        elif self_io_status in {"missing", "invalid"}:
            sampler._io_missing = True

    out_chunks: List[str] = []
    err_chunks: List[str] = []

    def _drain(stream: Any, sink: List[str]) -> None:
        try:
            data = stream.read()
            if data:
                sink.append(data)
        finally:
            with suppress(OSError):
                stream.close()

    readers: List[threading.Thread] = []
    if proc.stdout is not None:
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_out.start()
        readers.append(t_out)
    if proc.stderr is not None:
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        t_err.start()
        readers.append(t_err)

    sampler.start()
    wait4_rss_kib = 0
    timed_out = False
    has_waitid = hasattr(os, "waitid") and hasattr(os, "WNOWAIT")
    reaped_status: Optional[int] = None

    try:
        deadline_ns = (t0 + int(timeout_sec * 1e9)) if timeout_sec is not None else None
        while True:
            if has_waitid:
                res = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                if res is not None:
                    break
            else:
                wpid, wstatus, wusage = os.wait4(proc.pid, os.WNOHANG)
                if wpid == proc.pid:
                    reaped_status = wstatus
                    ru_raw = int(wusage.ru_maxrss)
                    wait4_rss_kib = ru_raw // 1024 if platform.system() == "Darwin" else ru_raw
                    break

            if deadline_ns is not None and time.perf_counter_ns() >= deadline_ns:
                timed_out = True
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                break
            time.sleep(min(0.002, sampler._interval_sec))
    finally:
        sampler.stop()
        if reaped_status is None:
            _, reaped_status, wusage = os.wait4(proc.pid, 0)
            ru_raw = int(wusage.ru_maxrss)
            wait4_rss_kib = ru_raw // 1024 if platform.system() == "Darwin" else ru_raw
        proc.returncode = os.waitstatus_to_exitcode(reaped_status)
        wall_ns = time.perf_counter_ns() - t0

        if use_self_io and io_before is not None:
            io_after, st_after = _read_proc_io_file(proc_root_path / "self" / "io")
            if st_after == "ok" and io_after is not None:
                sampler.record_reaped_io_delta(io_before, io_after)

        for r in readers:
            r.join(timeout=5.0)

    stdout_str = "".join(out_chunks)
    stderr_str = "".join(err_chunks)
    if timed_out:
        raise subprocess.TimeoutExpired(argv, timeout_sec or 0.0, output=stdout_str, stderr=stderr_str)
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, argv, output=stdout_str, stderr=stderr_str)

    footprint = measure_directory_footprint(footprint_paths) if footprint_paths else None
    return sampler.snapshot(
        wall_ns=wall_ns,
        wait4_max_rss_kib=wait4_rss_kib,
        footprint=footprint,
        exit_code=int(proc.returncode),
        stdout=stdout_str,
        stderr=stderr_str,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Sample process-tree memory, I/O, and disk footprint.")
    parser.add_argument("--meta-out", type=Path, required=True, help="JSON output file for sampled telemetry")
    parser.add_argument("--interval-ms", type=float, default=2.0, help="Sampling interval in milliseconds")
    parser.add_argument(
        "--footprint-path",
        action="append",
        default=[],
        help="Directory or artifact path to measure via hardlink-deduplicated lstat",
    )
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Command and arguments after '--'")
    args = parser.parse_args(argv)

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("Target command is required after '--'")

    result = run_sampled_command(
        cmd,
        interval_ms=args.interval_ms,
        footprint_paths=args.footprint_path,
        capture_stdout=True,
        capture_stderr=False,
        check=True,
    )
    footprint = (
        measure_directory_footprint(args.footprint_path)
        if args.footprint_path
        else DirectoryFootprint(
            allocated_disk_bytes=0,
            logical_bytes=0,
            unique_inode_count=0,
            total_dentry_count=0,
        )
    )
    meta = result.to_metrics_dict()
    meta.update(footprint.to_dict())
    args.meta_out.parent.mkdir(parents=True, exist_ok=True)
    args.meta_out.write_text(json.dumps(meta, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(result.stdout)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
