#!/usr/bin/env python3
"""Deterministic 50-package diamond DAG workspace generator for Kova, Rust, Go, Zig, and Node.js."""

from __future__ import annotations

import argparse
from functools import lru_cache
from pathlib import Path
from typing import List, Sequence, Tuple


def pkg_name(idx: int) -> str:
    return f"pkg{idx:02d}"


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


def expected_checksum(count: int, edited_leaf: bool = False) -> int:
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


def write_kova_workspace(root: Path, count: int, legacy_keel: bool = False) -> None:
    dag = build_dag(count)
    ext = "keel" if legacy_keel else "kova"
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)

    if legacy_keel:
        (root / "keel.mod").write_text(
            '{\n  name: "t0_workspace",\n  version: "0.1.0",\n  keel: "0.2.0",\n  paths: ["src"],\n  capabilities: [],\n}\n',
            encoding="utf-8",
        )
    else:
        (root / "mod.kova").write_text(
            'pub const mod_info = Mod {\n'
            '    name: "t0_workspace",\n'
            '    fingerprint: 0x70c0_4210_2031_81c3,\n'
            '    version: "0.1.0",\n'
            '    kova: "0.4.6",\n'
            '    capabilities: [],\n'
            '    deps: .{},\n'
            '}\n',
            encoding="utf-8",
        )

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
    main_lines += [""]
    if not legacy_keel:
        main_lines.append("@io")
    main_lines += ["pub fn main() -> i64 {", "    let mut total: i64 = 0"]
    for idx in range(count):
        p = pkg_name(idx)
        main_lines.append(f"    total = total + compute_{p}({idx + 1})")
    main_lines += ["    println(fmt_i64(total))", "    return 0", "}", ""]
    (src_dir / f"main.{ext}").write_text("\n".join(main_lines), encoding="utf-8")


def write_rust_workspace(root: Path, count: int, safe_tuned: bool = False) -> None:
    dag = build_dag(count)
    crates_dir = root / "crates"
    crates_dir.mkdir(parents=True, exist_ok=True)
    members = [f'"crates/{pkg_name(i)}"' for i in range(count)] + ['"crates/app"']
    lto_line = 'lto = "thin"\ncodegen-units = 16\n' if safe_tuned else ""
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


def write_go_workspace(root: Path, count: int) -> None:
    dag = build_dag(count)
    root.mkdir(parents=True, exist_ok=True)
    (root / "go.mod").write_text("module example.com/t0bench\n\ngo 1.23\n", encoding="utf-8")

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
            f"func Compute(seed int64) int64 {{",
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


def write_zig_workspace(root: Path, count: int) -> None:
    dag = build_dag(count)
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)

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
            f"pub fn compute(seed: i64) i64 {{",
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
        '    var buf: [64]u8 = undefined;',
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


def write_node_workspace(root: Path, count: int) -> None:
    dag = build_dag(count)
    src_dir = root / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text('{"name":"t0bench","version":"0.1.0","type":"module"}\n', encoding="utf-8")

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


def edit_leaf_body(root: Path, lang: str, count: int) -> int:
    dag = build_dag(count)
    leaf = pick_leaf(dag)
    p = pkg_name(leaf)

    if lang in ("kova", "kova-legacy"):
        ext = "keel" if lang == "kova-legacy" else "kova"
        target = root / "src" / p / f"{p}.{ext}"
        text = target.read_text(encoding="utf-8").replace("return 3", "return 11", 1)
    elif lang == "rust":
        target = root / "crates" / p / "src" / "lib.rs"
        text = target.read_text(encoding="utf-8").replace("{ 3 }", "{ 11 }", 1)
    elif lang == "go":
        target = root / "internal" / p / f"{p}.go"
        text = target.read_text(encoding="utf-8").replace("return 3", "return 11", 1)
    elif lang == "zig":
        target = root / "src" / f"{p}.zig"
        text = target.read_text(encoding="utf-8").replace("return 3;", "return 11;", 1)
    elif lang == "node":
        target = root / "src" / f"{p}.mjs"
        text = target.read_text(encoding="utf-8").replace("return 3n;", "return 11n;", 1)
    else:
        raise ValueError(f"Unsupported lang: {lang}")

    target.write_text(text, encoding="utf-8")
    return leaf


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T0 multi-package DAG generator.")
    parser.add_argument("--mode", choices=["generate", "edit-leaf", "checksum"], required=True)
    parser.add_argument("--lang", choices=["kova", "kova-legacy", "rust", "go", "zig", "node"], default="kova")
    parser.add_argument("--dir", type=Path, default=Path("."))
    parser.add_argument("--packages", type=int, default=50)
    parser.add_argument("--track", choices=["idiomatic", "safe-tuned"], default="idiomatic")
    parser.add_argument("--edited", action="store_true")
    args = parser.parse_args(argv)

    if args.mode == "checksum":
        print(expected_checksum(args.packages, edited_leaf=args.edited))
        return 0

    if args.mode == "edit-leaf":
        edit_leaf_body(args.dir, args.lang, args.packages)
        return 0

    if args.lang == "kova":
        write_kova_workspace(args.dir, args.packages, legacy_keel=False)
    elif args.lang == "kova-legacy":
        write_kova_workspace(args.dir, args.packages, legacy_keel=True)
    elif args.lang == "rust":
        write_rust_workspace(args.dir, args.packages, safe_tuned=(args.track == "safe-tuned"))
    elif args.lang == "go":
        write_go_workspace(args.dir, args.packages)
    elif args.lang == "zig":
        write_zig_workspace(args.dir, args.packages)
    elif args.lang == "node":
        write_node_workspace(args.dir, args.packages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
