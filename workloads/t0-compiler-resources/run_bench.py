#!/usr/bin/env python3
"""Generate and benchmark equivalent multi-package compiler workloads."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

LANGUAGES = ("kova", "rust", "go", "zig")
SCENARIOS = ("cold_clean", "warm_noop", "incr_private_body", "incr_public_api")
PACKAGE_TIERS = (10, 50, 200)
GO_MODULE = "example.com/compiler-resources"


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
        parent = shared + 3 * ((diamond + 1) // 2)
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


def package_name(i: int) -> str:
    return f"pkg{i:03d}"


def package_path(root: Path, lang: str, i: int) -> Path:
    name = package_name(i)
    return {
        "kova": root / "src" / name / f"{name}.keel",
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
        write_source(
            root / "keel.mod",
            '{\n  name: "compiler_resources",\n  version: "0.1.0",\n  keel: "0.2.0",\n'
            '  paths: ["src"],\n  capabilities: [],\n}\n',
        )
        path = root / "src" / "main.keel"
        lines = ["package main", "", "import std.fmt.{fmt_i64}"]
        lines.extend(f"import {name}.{{compute_{name}}}" for name in names)
        lines.extend(["", "pub fn main() -> i64 {", "    let mut total: i64 = 0"])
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
