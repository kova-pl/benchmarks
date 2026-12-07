#!/usr/bin/env python3
"""Strip a copy of a compiled binary and extract deterministic text and BSS sizes."""

from __future__ import annotations

import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile


def parse_elf_readelf(binary: Path) -> tuple[int, int]:
    res = subprocess.run(["readelf", "-SW", str(binary)], check=True, text=True, capture_output=True)
    text_bytes = 0
    bss_bytes = 0
    # Format: [Nr] Name Type Address Off Size ES Flg Lk Inf Al
    pattern = re.compile(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+[0-9a-fA-F]+\s+[0-9a-fA-F]+\s+([0-9a-fA-F]+)")
    for line in res.stdout.splitlines():
        m = pattern.match(line)
        if not m:
            continue
        sec_name, hex_size = m.group(1), m.group(2)
        size_val = int(hex_size, 16)
        if sec_name == ".text":
            text_bytes += size_val
        elif sec_name in (".bss", ".tbss"):
            bss_bytes += size_val
    return text_bytes, bss_bytes


def parse_sysv_size(binary: Path) -> tuple[int, int]:
    res = subprocess.run(["size", "-A", str(binary)], check=True, text=True, capture_output=True)
    text_bytes = 0
    bss_bytes = 0
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            if parts[0] in (".text", "__text"):
                text_bytes += int(parts[1])
            elif parts[0] in (".bss", ".tbss", "__bss", "__common"):
                bss_bytes += int(parts[1])
    return text_bytes, bss_bytes


def parse_macho_size(binary: Path) -> tuple[int, int]:
    res = subprocess.run(["size", "-m", str(binary)], check=True, text=True, capture_output=True)
    text_bytes = 0
    bss_bytes = 0
    for name, size in re.findall(r"^\s*Section (\w+):\s*(\d+)", res.stdout, re.MULTILINE):
        if name == "__text":
            text_bytes += int(size)
        elif name in {"__bss", "__common", "__thread_bss"}:
            bss_bytes += int(size)
    return text_bytes, bss_bytes


def measure_binary(src_binary: Path) -> dict[str, int]:
    with tempfile.TemporaryDirectory() as tmp:
        copied = Path(tmp) / "stripped.bin"
        shutil.copyfile(src_binary, copied)
        copied.chmod(0o755)
        if shutil.which("strip"):
            strip_args = ["strip", "-S", "-x", str(copied)] if platform.system() == "Darwin" else ["strip", "--strip-all", str(copied)]
            subprocess.run(strip_args, check=False, capture_output=True)

        stripped_total = copied.stat().st_size
        if platform.system() == "Darwin" and shutil.which("size"):
            text_b, bss_b = parse_macho_size(copied)
        elif shutil.which("readelf") and platform.system() == "Linux":
            text_b, bss_b = parse_elf_readelf(copied)
        elif shutil.which("size"):
            text_b, bss_b = parse_sysv_size(copied)
        else:
            text_b, bss_b = stripped_total, 0

        return {
            "stripped_bytes": stripped_total,
            "text_bytes": text_b,
            "bss_bytes": bss_b,
        }


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: elf_sections.py <binary>", file=sys.stderr)
        return 2
    info = measure_binary(Path(sys.argv[1]))
    print(json.dumps(info, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
