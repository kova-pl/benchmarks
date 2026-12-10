#!/usr/bin/env python3
"""Deterministic multi-package DAG and deep chain workspace generator for T0-1.

Supports two topologies across Kova, Rust, Go, Zig, and Node.js:
  - diamond-50: wide 50-package diamond DAG (default)
  - chain-12x48fn: 12-layer deep linear dependency chain with 48 exported
    functions per layer and deterministic 64-bit unsigned mixing
"""

from __future__ import annotations

import argparse
from functools import lru_cache
import os
from pathlib import Path
from typing import List, Sequence, Tuple

TOPOLOGIES = ("diamond-50", "chain-12x48fn")
MASK31 = 0x7FFFFFFF
MASK32 = 0xFFFFFFFF


def fnv1a_32(name: str) -> int:
    h = 2166136261
    for b in name.encode("utf-8"):
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def kova_mod_fingerprint(name: str) -> int:
    return (0x70C04210 << 32) | fnv1a_32(name)


def pkg_name(idx: int) -> str:
    return f"pkg{idx:02d}"


def layer_name(idx: int) -> str:
    return f"layer{idx:02d}"


def dependencies(idx: int) -> List[int]:
    if idx == 0:
        return []
    deps = [(idx - 1) // 2]
    if idx % 5 == 0 and idx > 2:
        deps.append(idx - 2)
    if idx % 7 == 0 and idx > 3:
        deps.append(idx - 3)
    return sorted(set(deps))


def build_dag(count: int) -> Tuple[List[int], ...]:
    return tuple(dependencies(i) for i in range(count))


def pick_leaf(dag: Tuple[List[int], ...]) -> int:
    imported = {d for deps in dag for d in deps}
    leaves = [i for i in range(len(dag)) if i not in imported]
    return leaves[-1]


def chain_salt(layer_idx: int, fn_idx: int) -> int:
    return ((layer_idx + 1) * 1315423911 + (fn_idx + 1) * 2654435761) & MASK31


def expected_chain_checksum(
    layers: int,
    edited_leaf: bool = False,
    fns_per_layer: int = 48,
) -> int:
    if layers < 1:
        raise ValueError("layers must be >= 1")
    if fns_per_layer < 1:
        raise ValueError("fns_per_layer must be >= 1")
    leaf_layer = layers - 1

    @lru_cache(maxsize=None)
    def eval_fn(layer_idx: int, fn_idx: int, seed: int) -> int:
        bias = 11 if (edited_leaf and layer_idx == leaf_layer) else 3
        salt = chain_salt(layer_idx, fn_idx)
        v = ((seed ^ (seed >> 11)) & MASK31) * 2654435761 + salt + bias
        if layer_idx > 0:
            d0 = (fn_idx + 1) % fns_per_layer
            c0 = eval_fn(layer_idx - 1, d0, (v >> 7) ^ (fn_idx + 13))
            v = ((v ^ c0) & MASK31) * 2246822519 + (c0 & MASK32) + (layer_idx * 97 + fn_idx)
            if fn_idx % 6 == 0:
                d1 = (fn_idx + 7) % fns_per_layer
                c1 = eval_fn(layer_idx - 1, d1, (v >> 9) ^ (fn_idx + 29))
                v = ((v ^ c1) & MASK31) * 3266489917 + (c1 & MASK32)
        return v

    total = 1469598103934665603
    for f in range(fns_per_layer):
        r = eval_fn(leaf_layer, f, (f + 1) * 1009)
        total = ((total ^ r) & MASK31) * 2654435761 + (r >> 3) + (f + 1)
    return total


def expected_checksum(
    count: int,
    edited_leaf: bool = False,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> int:
    if topology == "chain-12x48fn":
        return expected_chain_checksum(count, edited_leaf=edited_leaf, fns_per_layer=fns_per_layer)
    if topology != "diamond-50":
        raise ValueError(f"Unsupported topology: {topology}")

    dag = build_dag(count)
    leaf = pick_leaf(dag)

    @lru_cache(maxsize=None)
    def eval_pkg(idx: int, seed: int) -> int:
        bias = 11 if (edited_leaf and idx == leaf) else 3
        base = seed * 3 + 7 + idx + bias
        acc = base
        for offset, dep in enumerate(dag[idx]):
            acc += eval_pkg(dep, seed + offset + 1)
        return acc

    return sum(eval_pkg(i, i + 1) for i in range(count))


def _write_kova_manifest(root: Path, ws_name: str, legacy_keel: bool) -> None:
    if legacy_keel:
        (root / "keel.mod").write_text(
            f'{{\n  name: "{ws_name}",\n  version: "0.1.0",\n  keel: "0.2.0",\n  paths: ["src"],\n  capabilities: [],\n}}\n',
            encoding="utf-8",
        )
    else:
        fp = kova_mod_fingerprint(ws_name)
        (root / "mod.kova").write_text(
            "pub const mod_info = Mod {\n"
            f'    name: "{ws_name}",\n'
            f"    fingerprint: 0x{fp:016x},\n"
            '    version: "0.1.0",\n'
            '    kova: "0.4.5",\n'
            "    capabilities: [],\n"
            "    deps: .{},\n"
            "}\n",
            encoding="utf-8",
        )


def write_kova_workspace(
    root: Path,
    count: int,
    legacy_keel: bool = False,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> None:
    ext = "keel" if legacy_keel else "kova"
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    _write_kova_manifest(root, "t0_workspace", legacy_keel)

    if topology == "chain-12x48fn":
        for l_idx in range(count):
            lname = layer_name(l_idx)
            ldir = src_dir / lname
            ldir.mkdir(parents=True, exist_ok=True)
            lines = [f"package {lname}", ""]
            if l_idx > 0:
                prev = layer_name(l_idx - 1)
                imports = ", ".join(f"fn_{prev}_{f:02d}" for f in range(fns_per_layer))
                lines.append(f"import {prev}.{{{imports}}}")
                lines.append("")
            lines += [
                f"fn bias_{lname}() -> u64 {{",
                "    return 3",
                "}",
                "",
            ]
            for f in range(fns_per_layer):
                salt = chain_salt(l_idx, f)
                lines.append(f"pub fn fn_{lname}_{f:02d}(seed: u64) -> u64 {{")
                lines.append(
                    f"    let mut v: u64 = ((seed ^ (seed >> 11)) & 0x7fffffff) * 2654435761 + {salt} + bias_{lname}()"
                )
                if l_idx > 0:
                    prev = layer_name(l_idx - 1)
                    d0 = (f + 1) % fns_per_layer
                    lines.append(f"    let c0: u64 = fn_{prev}_{d0:02d}((v >> 7) ^ {f + 13})")
                    lines.append(
                        f"    v = ((v ^ c0) & 0x7fffffff) * 2246822519 + (c0 & 0xffffffff) + {l_idx * 97 + f}"
                    )
                    if f % 6 == 0:
                        d1 = (f + 7) % fns_per_layer
                        lines.append(f"    let c1: u64 = fn_{prev}_{d1:02d}((v >> 9) ^ {f + 29})")
                        lines.append("    v = ((v ^ c1) & 0x7fffffff) * 3266489917 + (c1 & 0xffffffff)")
                lines.append("    return v")
                lines.append("}")
                lines.append("")
            (ldir / f"{lname}.{ext}").write_text("\n".join(lines), encoding="utf-8")

        top = layer_name(count - 1)
        top_imports = ", ".join(f"fn_{top}_{f:02d}" for f in range(fns_per_layer))
        main_lines = [
            "package main",
            "",
            "import std.fmt.{fmt_u64}",
            f"import {top}.{{{top_imports}}}",
            "",
            "pub fn main() -> i64 {",
            "    let mut total: u64 = 1469598103934665603",
        ]
        for f in range(fns_per_layer):
            main_lines.append(f"    let r{f:02d}: u64 = fn_{top}_{f:02d}({(f + 1) * 1009})")
            main_lines.append(
                f"    total = ((total ^ r{f:02d}) & 0x7fffffff) * 2654435761 + (r{f:02d} >> 3) + {f + 1}"
            )
        main_lines += ["    println(fmt_u64(total))", "    return 0", "}", ""]
        (src_dir / f"main.{ext}").write_text("\n".join(main_lines), encoding="utf-8")
        return

    dag = build_dag(count)
    for idx, deps in enumerate(dag):
        p = pkg_name(idx)
        p_dir = src_dir / p
        p_dir.mkdir(parents=True, exist_ok=True)
        lines = [f"package {p}", ""]
        for d in deps:
            dp = pkg_name(d)
            lines.append(f"import {dp}.{{compute_{dp}}}")
        if deps:
            lines.append("")
        lines += [
            f"pub struct S{idx:02d}State {{",
            "    pub acc: i64,",
            "    pub steps: i64,",
            "}",
            "",
            f"fn bias_{p}() -> i64 {{",
            "    return 3",
            "}",
            "",
            f"pub fn compute_{p}(seed: i64) -> i64 {{",
            f"    let mut st = S{idx:02d}State {{ acc: seed * 3 + 7 + {idx} + bias_{p}(), steps: 1 }}",
        ]
        for offset, d in enumerate(deps):
            dp = pkg_name(d)
            lines.append(f"    st.acc = st.acc + compute_{dp}(seed + {offset + 1})")
            lines.append("    st.steps = st.steps + 1")
        lines += [
            "    return st.acc",
            "}",
            "",
        ]
        (p_dir / f"{p}.{ext}").write_text("\n".join(lines), encoding="utf-8")

    main_lines = ["package main", "", "import std.fmt.{fmt_i64}"]
    for idx in range(count):
        p = pkg_name(idx)
        main_lines.append(f"import {p}.{{compute_{p}}}")
    main_lines += ["", "pub fn main() -> i64 {", "    let mut total: i64 = 0"]
    for idx in range(count):
        p = pkg_name(idx)
        main_lines.append(f"    total = total + compute_{p}({idx + 1})")
    main_lines += ["    println(fmt_i64(total))", "    return 0", "}", ""]
    (src_dir / f"main.{ext}").write_text("\n".join(main_lines), encoding="utf-8")


def write_rust_workspace(
    root: Path,
    count: int,
    safe_tuned: bool = False,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> None:
    crates_dir = root / "crates"
    crates_dir.mkdir(parents=True, exist_ok=True)
    lto_line = 'lto = "thin"\ncodegen-units = 16\n' if safe_tuned else ""

    if topology == "chain-12x48fn":
        members = [f'"crates/{layer_name(i)}"' for i in range(count)] + ['"crates/app"']
        (root / "Cargo.toml").write_text(
            "[workspace]\n"
            'resolver = "2"\n'
            f"members = [{', '.join(members)}]\n\n"
            "[profile.release]\n"
            "opt-level = 3\n"
            "debug = false\n"
            f"{lto_line}",
            encoding="utf-8",
        )
        for l_idx in range(count):
            lname = layer_name(l_idx)
            cdir = crates_dir / lname
            (cdir / "src").mkdir(parents=True, exist_ok=True)
            dep_lines = ""
            if l_idx > 0:
                prev = layer_name(l_idx - 1)
                dep_lines = f'{prev} = {{ path = "../{prev}" }}\n'
            (cdir / "Cargo.toml").write_text(
                f'[package]\nname = "{lname}"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{dep_lines}',
                encoding="utf-8",
            )
            body = [
                "#[inline(never)]",
                f"fn bias_{lname}() -> u64 {{ 3 }}",
                "",
            ]
            for f in range(fns_per_layer):
                salt = chain_salt(l_idx, f)
                mut_kw = "mut " if l_idx > 0 else ""
                body.append(f"pub fn fn_{f:02d}(seed: u64) -> u64 {{")
                body.append(
                    f"    let {mut_kw}v: u64 = ((seed ^ (seed >> 11)) & 0x7fff_ffff) * 2654435761 + {salt} + bias_{lname}();"
                )
                if l_idx > 0:
                    prev = layer_name(l_idx - 1)
                    d0 = (f + 1) % fns_per_layer
                    body.append(f"    let c0: u64 = {prev}::fn_{d0:02d}((v >> 7) ^ {f + 13});")
                    body.append(
                        f"    v = ((v ^ c0) & 0x7fff_ffff) * 2246822519 + (c0 & 0xffff_ffff) + {l_idx * 97 + f};"
                    )
                    if f % 6 == 0:
                        d1 = (f + 7) % fns_per_layer
                        body.append(f"    let c1: u64 = {prev}::fn_{d1:02d}((v >> 9) ^ {f + 29});")
                        body.append("    v = ((v ^ c1) & 0x7fff_ffff) * 3266489917 + (c1 & 0xffff_ffff);")
                body.append("    v")
                body.append("}")
                body.append("")
            (cdir / "src" / "lib.rs").write_text("\n".join(body), encoding="utf-8")

        top = layer_name(count - 1)
        app_dir = crates_dir / "app"
        (app_dir / "src").mkdir(parents=True, exist_ok=True)
        (app_dir / "Cargo.toml").write_text(
            f'[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{top} = {{ path = "../{top}" }}\n',
            encoding="utf-8",
        )
        main_rs = ["fn main() {", "    let mut total: u64 = 1469598103934665603;"]
        for f in range(fns_per_layer):
            main_rs.append(f"    let r{f:02d}: u64 = {top}::fn_{f:02d}({(f + 1) * 1009});")
            main_rs.append(
                f"    total = ((total ^ r{f:02d}) & 0x7fff_ffff) * 2654435761 + (r{f:02d} >> 3) + {f + 1};"
            )
        main_rs += ['    println!("{total}");', "}", ""]
        (app_dir / "src" / "main.rs").write_text("\n".join(main_rs), encoding="utf-8")
        return

    dag = build_dag(count)
    members = [f'"crates/{pkg_name(i)}"' for i in range(count)] + ['"crates/app"']
    (root / "Cargo.toml").write_text(
        "[workspace]\n"
        'resolver = "2"\n'
        f"members = [{', '.join(members)}]\n\n"
        "[profile.release]\n"
        "opt-level = 3\n"
        "debug = false\n"
        f"{lto_line}",
        encoding="utf-8",
    )

    for idx, deps in enumerate(dag):
        p = pkg_name(idx)
        cdir = crates_dir / p
        (cdir / "src").mkdir(parents=True, exist_ok=True)
        dep_lines = "\n".join(f'{pkg_name(d)} = {{ path = "../{pkg_name(d)}" }}' for d in deps)
        (cdir / "Cargo.toml").write_text(
            f'[package]\nname = "{p}"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{dep_lines}\n',
            encoding="utf-8",
        )
        body = [
            "#[derive(Clone, Copy)]",
            f"pub struct S{idx:02d}State {{ pub acc: i64, pub steps: i64 }}",
            "",
            "#[inline(never)]",
            f"fn bias_{p}() -> i64 {{ 3 }}",
            "",
            f"pub fn compute_{p}(seed: i64) -> i64 {{",
            f"    let mut st = S{idx:02d}State {{ acc: seed * 3 + 7 + {idx} + bias_{p}(), steps: 1 }};",
        ]
        for offset, d in enumerate(deps):
            dp = pkg_name(d)
            body.append(f"    st.acc += {dp}::compute_{dp}(seed + {offset + 1});")
            body.append("    st.steps += 1;")
        body += ["    st.acc", "}", ""]
        (cdir / "src" / "lib.rs").write_text("\n".join(body), encoding="utf-8")

    app_dir = crates_dir / "app"
    (app_dir / "src").mkdir(parents=True, exist_ok=True)
    app_deps = "\n".join(f'{pkg_name(i)} = {{ path = "../{pkg_name(i)}" }}' for i in range(count))
    (app_dir / "Cargo.toml").write_text(
        f'[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n{app_deps}\n',
        encoding="utf-8",
    )
    main_rs = ["fn main() {", "    let mut total: i64 = 0;"]
    for i in range(count):
        p = pkg_name(i)
        main_rs.append(f"    total += {p}::compute_{p}({i + 1});")
    main_rs += ['    println!("{total}");', "}", ""]
    (app_dir / "src" / "main.rs").write_text("\n".join(main_rs), encoding="utf-8")


def write_go_workspace(
    root: Path,
    count: int,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "go.mod").write_text("module example.com/t0bench\n\ngo 1.23\n", encoding="utf-8")

    if topology == "chain-12x48fn":
        for l_idx in range(count):
            lname = layer_name(l_idx)
            pdir = root / "internal" / lname
            pdir.mkdir(parents=True, exist_ok=True)
            lines = [f"package {lname}", ""]
            if l_idx > 0:
                prev = layer_name(l_idx - 1)
                lines += [
                    "import (",
                    f'\t"example.com/t0bench/internal/{prev}"',
                    ")",
                    "",
                ]
            lines += [
                "//go:noinline",
                f"func bias{l_idx:02d}() uint64 {{ return 3 }}",
                "",
            ]
            for f in range(fns_per_layer):
                salt = chain_salt(l_idx, f)
                lines.append(f"func Fn{f:02d}(seed uint64) uint64 {{")
                lines.append(
                    f"\tv := ((seed ^ (seed >> 11)) & 0x7fffffff) * 2654435761 + {salt} + bias{l_idx:02d}()"
                )
                if l_idx > 0:
                    prev = layer_name(l_idx - 1)
                    d0 = (f + 1) % fns_per_layer
                    lines.append(f"\tc0 := {prev}.Fn{d0:02d}((v >> 7) ^ {f + 13})")
                    lines.append(
                        f"\tv = ((v ^ c0) & 0x7fffffff) * 2246822519 + (c0 & 0xffffffff) + {l_idx * 97 + f}"
                    )
                    if f % 6 == 0:
                        d1 = (f + 7) % fns_per_layer
                        lines.append(f"\tc1 := {prev}.Fn{d1:02d}((v >> 9) ^ {f + 29})")
                        lines.append("\tv = ((v ^ c1) & 0x7fffffff) * 3266489917 + (c1 & 0xffffffff)")
                lines.append("\treturn v")
                lines.append("}")
                lines.append("")
            (pdir / f"{lname}.go").write_text("\n".join(lines), encoding="utf-8")

        top = layer_name(count - 1)
        cmd_dir = root / "cmd" / "app"
        cmd_dir.mkdir(parents=True, exist_ok=True)
        mlines = [
            "package main",
            "",
            "import (",
            '\t"fmt"',
            f'\t"example.com/t0bench/internal/{top}"',
            ")",
            "",
            "func main() {",
            "\tvar total uint64 = 1469598103934665603",
        ]
        for f in range(fns_per_layer):
            mlines.append(f"\tr{f:02d} := {top}.Fn{f:02d}({(f + 1) * 1009})")
            mlines.append(
                f"\ttotal = ((total ^ r{f:02d}) & 0x7fffffff) * 2654435761 + (r{f:02d} >> 3) + {f + 1}"
            )
        mlines += ["\tfmt.Println(total)", "}", ""]
        (cmd_dir / "main.go").write_text("\n".join(mlines), encoding="utf-8")
        return

    dag = build_dag(count)
    for idx, deps in enumerate(dag):
        p = pkg_name(idx)
        pdir = root / "internal" / p
        pdir.mkdir(parents=True, exist_ok=True)
        lines = [f"package {p}", ""]
        if deps:
            lines.append("import (")
            for d in deps:
                lines.append(f'\t"example.com/t0bench/internal/{pkg_name(d)}"')
            lines.append(")")
            lines.append("")
        lines += [
            f"type S{idx:02d}State struct {{ Acc int64; Steps int64 }}",
            "",
            "//go:noinline",
            f"func bias{idx:02d}() int64 {{ return 3 }}",
            "",
            "func Compute(seed int64) int64 {",
            f"\tst := S{idx:02d}State{{Acc: seed*3 + 7 + {idx} + bias{idx:02d}(), Steps: 1}}",
        ]
        for offset, d in enumerate(deps):
            lines.append(f"\tst.Acc += {pkg_name(d)}.Compute(seed + {offset + 1})")
            lines.append("\tst.Steps++")
        lines += ["\treturn st.Acc", "}", ""]
        (pdir / f"{p}.go").write_text("\n".join(lines), encoding="utf-8")

    cmd_dir = root / "cmd" / "app"
    cmd_dir.mkdir(parents=True, exist_ok=True)
    mlines = ["package main", "", "import (", '\t"fmt"']
    for i in range(count):
        mlines.append(f'\t"example.com/t0bench/internal/{pkg_name(i)}"')
    mlines += [")", "", "func main() {", "\tvar total int64 = 0"]
    for i in range(count):
        mlines.append(f"\ttotal += {pkg_name(i)}.Compute({i + 1})")
    mlines += ["\tfmt.Println(total)", "}", ""]
    (cmd_dir / "main.go").write_text("\n".join(mlines), encoding="utf-8")


def write_zig_workspace(
    root: Path,
    count: int,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> None:
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)

    if topology == "chain-12x48fn":
        for l_idx in range(count):
            lname = layer_name(l_idx)
            lines = []
            if l_idx > 0:
                prev = layer_name(l_idx - 1)
                lines.append(f'const {prev} = @import("{prev}.zig");')
                lines.append("")
            lines += [
                f"noinline fn bias_{lname}() u64 {{ return 3; }}",
                "",
            ]
            binding = "var" if l_idx > 0 else "const"
            for f in range(fns_per_layer):
                salt = chain_salt(l_idx, f)
                lines.append(f"pub fn fn_{f:02d}(seed: u64) u64 {{")
                lines.append(
                    f"    {binding} v: u64 = ((seed ^ (seed >> 11)) & 0x7fffffff) * 2654435761 + {salt} + bias_{lname}();"
                )
                if l_idx > 0:
                    prev = layer_name(l_idx - 1)
                    d0 = (f + 1) % fns_per_layer
                    lines.append(f"    const c0: u64 = {prev}.fn_{d0:02d}((v >> 7) ^ {f + 13});")
                    lines.append(
                        f"    v = ((v ^ c0) & 0x7fffffff) * 2246822519 + (c0 & 0xffffffff) + {l_idx * 97 + f};"
                    )
                    if f % 6 == 0:
                        d1 = (f + 7) % fns_per_layer
                        lines.append(f"    const c1: u64 = {prev}.fn_{d1:02d}((v >> 9) ^ {f + 29});")
                        lines.append("    v = ((v ^ c1) & 0x7fffffff) * 3266489917 + (c1 & 0xffffffff);")
                lines.append("    return v;")
                lines.append("}")
                lines.append("")
            (src_dir / f"{lname}.zig").write_text("\n".join(lines), encoding="utf-8")

        top = layer_name(count - 1)
        mlines = [
            'const std = @import("std");',
            f'const {top} = @import("{top}.zig");',
            "",
            "pub fn main() !void {",
            "    var total: u64 = 1469598103934665603;",
        ]
        for f in range(fns_per_layer):
            mlines.append(f"    const r{f:02d}: u64 = {top}.fn_{f:02d}({(f + 1) * 1009});")
            mlines.append(
                f"    total = ((total ^ r{f:02d}) & 0x7fffffff) * 2654435761 + (r{f:02d} >> 3) + {f + 1};"
            )
        mlines += [
            "    var buf: [64]u8 = undefined;",
            '    const out = try std.fmt.bufPrint(&buf, "{d}\\n", .{total});',
            '    if (@hasDecl(std.Io, "Threaded")) {',
            "        const io = std.Io.Threaded.global_single_threaded.io();",
            "        try std.Io.File.stdout().writeStreamingAll(io, out);",
            "    } else {",
            '        const stdout = if (@hasDecl(std.fs.File, "stdout")) std.fs.File.stdout() else std.io.getStdOut();',
            "        try stdout.writeAll(out);",
            "    }",
            "}",
            "",
        ]
        (src_dir / "main.zig").write_text("\n".join(mlines), encoding="utf-8")
        return

    dag = build_dag(count)
    for idx, deps in enumerate(dag):
        p = pkg_name(idx)
        state_binding = "var" if deps else "const"
        lines = []
        for d in deps:
            dp = pkg_name(d)
            lines.append(f'const {dp} = @import("{dp}.zig");')
        if deps:
            lines.append("")
        lines += [
            f"pub const S{idx:02d}State = struct {{ acc: i64, steps: i64 }};",
            "",
            f"noinline fn bias_{p}() i64 {{ return 3; }}",
            "",
            "pub fn compute(seed: i64) i64 {",
            f"    {state_binding} st = S{idx:02d}State{{ .acc = seed * 3 + 7 + {idx} + bias_{p}(), .steps = 1 }};",
        ]
        for offset, d in enumerate(deps):
            lines.append(f"    st.acc += {pkg_name(d)}.compute(seed + {offset + 1});")
            lines.append("    st.steps += 1;")
        lines += ["    return st.acc;", "}", ""]
        (src_dir / f"{p}.zig").write_text("\n".join(lines), encoding="utf-8")

    mlines = ['const std = @import("std");']
    for i in range(count):
        p = pkg_name(i)
        mlines.append(f'const {p} = @import("{p}.zig");')
    mlines += [
        "",
        "pub fn main() !void {",
        "    var total: i64 = 0;",
    ]
    for i in range(count):
        mlines.append(f"    total += {pkg_name(i)}.compute({i + 1});")
    mlines += [
        "    var buf: [64]u8 = undefined;",
        '    const out = try std.fmt.bufPrint(&buf, "{d}\\n", .{total});',
        '    if (@hasDecl(std.Io, "Threaded")) {',
        "        const io = std.Io.Threaded.global_single_threaded.io();",
        "        try std.Io.File.stdout().writeStreamingAll(io, out);",
        "    } else {",
        '        const stdout = if (@hasDecl(std.fs.File, "stdout")) std.fs.File.stdout() else std.io.getStdOut();',
        "        try stdout.writeAll(out);",
        "    }",
        "}",
        "",
    ]
    (src_dir / "main.zig").write_text("\n".join(mlines), encoding="utf-8")


def write_node_workspace(
    root: Path,
    count: int,
    topology: str = "diamond-50",
    fns_per_layer: int = 48,
) -> None:
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text('{"name":"t0bench","version":"0.1.0","type":"module"}\n', encoding="utf-8")

    if topology == "chain-12x48fn":
        for l_idx in range(count):
            lname = layer_name(l_idx)
            lines = []
            if l_idx > 0:
                prev = layer_name(l_idx - 1)
                lines.append(f'import * as {prev} from "./{prev}.mjs";')
                lines.append("")
            lines += [
                f"function bias_{lname}() {{ return 3n; }}",
                "",
            ]
            for f in range(fns_per_layer):
                salt = chain_salt(l_idx, f)
                lines.append(f"export function fn_{f:02d}(seed) {{")
                lines.append(
                    f"  let v = ((seed ^ (seed >> 11n)) & 0x7fffffffn) * 2654435761n + {salt}n + bias_{lname}();"
                )
                if l_idx > 0:
                    prev = layer_name(l_idx - 1)
                    d0 = (f + 1) % fns_per_layer
                    lines.append(f"  const c0 = {prev}.fn_{d0:02d}((v >> 7n) ^ {f + 13}n);")
                    lines.append(
                        f"  v = ((v ^ c0) & 0x7fffffffn) * 2246822519n + (c0 & 0xffffffffn) + {l_idx * 97 + f}n;"
                    )
                    if f % 6 == 0:
                        d1 = (f + 7) % fns_per_layer
                        lines.append(f"  const c1 = {prev}.fn_{d1:02d}((v >> 9n) ^ {f + 29}n);")
                        lines.append("  v = ((v ^ c1) & 0x7fffffffn) * 3266489917n + (c1 & 0xffffffffn);")
                lines.append("  return v;")
                lines.append("}")
                lines.append("")
            (src_dir / f"{lname}.mjs").write_text("\n".join(lines), encoding="utf-8")

        top = layer_name(count - 1)
        mlines = [
            f'import * as {top} from "./{top}.mjs";',
            "",
            "let total = 1469598103934665603n;",
        ]
        for f in range(fns_per_layer):
            mlines.append(f"const r{f:02d} = {top}.fn_{f:02d}({(f + 1) * 1009}n);")
            mlines.append(
                f"total = ((total ^ r{f:02d}) & 0x7fffffffn) * 2654435761n + (r{f:02d} >> 3n) + {f + 1}n;"
            )
        mlines += ["process.stdout.write(total.toString() + '\\n');", ""]
        (src_dir / "main.mjs").write_text("\n".join(mlines), encoding="utf-8")
        return

    dag = build_dag(count)
    for idx, deps in enumerate(dag):
        p = pkg_name(idx)
        lines = []
        for d in deps:
            dp = pkg_name(d)
            lines.append(f'import {{ compute as compute_{dp} }} from "./{dp}.mjs";')
        if deps:
            lines.append("")
        lines += [
            f"function bias_{p}() {{ return 3n; }}",
            "",
            "export function compute(seed) {",
            f"  let acc = seed * 3n + 7n + {idx}n + bias_{p}();",
        ]
        for offset, d in enumerate(deps):
            lines.append(f"  acc += compute_{pkg_name(d)}(seed + {offset + 1}n);")
        lines += ["  return acc;", "}", ""]
        (src_dir / f"{p}.mjs").write_text("\n".join(lines), encoding="utf-8")

    mlines = []
    for i in range(count):
        p = pkg_name(i)
        mlines.append(f'import {{ compute as compute_{p} }} from "./{p}.mjs";')
    mlines += ["", "let total = 0n;"]
    for i in range(count):
        mlines.append(f"total += compute_{pkg_name(i)}({i + 1}n);")
    mlines += ["process.stdout.write(total.toString() + '\\n');", ""]
    (src_dir / "main.mjs").write_text("\n".join(mlines), encoding="utf-8")


def edit_leaf_body(
    root: Path,
    lang: str,
    count: int,
    topology: str = "diamond-50",
) -> int:
    if topology == "chain-12x48fn":
        leaf = count - 1
        p = layer_name(leaf)
    elif topology == "diamond-50":
        dag = build_dag(count)
        leaf = pick_leaf(dag)
        p = pkg_name(leaf)
    else:
        raise ValueError(f"Unsupported topology: {topology}")

    if lang in ("kova", "kova-legacy"):
        ext = "keel" if lang == "kova-legacy" else "kova"
        target = root / "src" / p / f"{p}.{ext}"
        before, after = "return 3", "return 11"
    elif lang == "rust":
        target = root / "crates" / p / "src" / "lib.rs"
        before, after = "{ 3 }", "{ 11 }"
    elif lang == "go":
        target = root / "internal" / p / f"{p}.go"
        before, after = "return 3", "return 11"
    elif lang == "zig":
        target = root / "src" / f"{p}.zig"
        before, after = "return 3;", "return 11;"
    elif lang == "node":
        target = root / "src" / f"{p}.mjs"
        before, after = "return 3n;", "return 11n;"
    else:
        raise ValueError(f"Unsupported lang: {lang}")

    source = target.read_text(encoding="utf-8")
    if before not in source:
        raise ValueError(f"Expected edit marker {before!r} in {target}")
    target.write_text(source.replace(before, after, 1), encoding="utf-8")
    return leaf


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T0 multi-package DAG and deep-chain generator.")
    parser.add_argument("--mode", choices=["generate", "edit-leaf", "checksum"], required=True)
    parser.add_argument("--lang", choices=["kova", "kova-legacy", "rust", "go", "zig", "node"], default="kova")
    parser.add_argument("--dir", type=Path, default=Path("."))
    parser.add_argument(
        "--topology",
        choices=list(TOPOLOGIES),
        default=os.environ.get("BENCH_T0_TOPOLOGY", "diamond-50"),
    )
    parser.add_argument("--packages", type=int, default=None)
    parser.add_argument(
        "--fns-per-layer",
        type=int,
        default=int(os.environ.get("BENCH_T0_FNS_PER_LAYER", "48")),
    )
    parser.add_argument("--track", choices=["idiomatic", "safe-tuned"], default="idiomatic")
    parser.add_argument("--edited", action="store_true")
    args = parser.parse_args(argv)

    packages = args.packages
    if packages is None:
        packages = 12 if args.topology == "chain-12x48fn" else 50

    if args.mode == "checksum":
        print(
            expected_checksum(
                packages,
                edited_leaf=args.edited,
                topology=args.topology,
                fns_per_layer=args.fns_per_layer,
            )
        )
        return 0

    if args.mode == "edit-leaf":
        edit_leaf_body(args.dir, args.lang, packages, topology=args.topology)
        return 0

    if args.lang == "kova":
        write_kova_workspace(
            args.dir,
            packages,
            legacy_keel=False,
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    elif args.lang == "kova-legacy":
        write_kova_workspace(
            args.dir,
            packages,
            legacy_keel=True,
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    elif args.lang == "rust":
        write_rust_workspace(
            args.dir,
            packages,
            safe_tuned=(args.track == "safe-tuned"),
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    elif args.lang == "go":
        write_go_workspace(
            args.dir,
            packages,
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    elif args.lang == "zig":
        write_zig_workspace(
            args.dir,
            packages,
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    elif args.lang == "node":
        write_node_workspace(
            args.dir,
            packages,
            topology=args.topology,
            fns_per_layer=args.fns_per_layer,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
