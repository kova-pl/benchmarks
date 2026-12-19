"""Emit one deterministic compiler specimen, preserving unchanged source mtimes."""

import argparse
from pathlib import Path

from oracle import MOD, MUTATIONS, SCALES, SIZES, size

EXT = dict(kova="kova", rust="rs", go="go", zig="zig", c="c")
MANIFEST = """Mod {
    name: "stress",
    version: "0.1.0",
    fingerprint: 0x7df5172baefd3536,
    kova: "0.2.0",
    paths: ["src"],
    capabilities: [],
}
"""


class Project:
    def __init__(self, lang):
        self.lang = lang
        self.files = {}
        self.headers = [self.pick(
            'package stress\nimport std.fmt.{fmt_i64}', '',
            'package main\nimport "fmt"',
            'extern "c" fn printf(format: [*:0]const u8, ...) c_int;',
            '#include <stdio.h>')]
        self.defs = []
        self.steps = []

    def pick(self, kova, rust, go, zig, c):
        return (kova, rust, go, zig, c)[list(EXT).index(self.lang)]

    def path(self, name):
        prefix = "src/" if self.lang == "kova" else ""
        return prefix + name + "." + EXT[self.lang]

    def fn(self, name, body, public=False, extra=False, param="x"):
        visibility = self.pick("pub ", "pub ", "", "pub ", "") if public else ""
        if self.lang == "c" and not public:
            visibility = "static "
        args = ", ".join(self.pick(f"{v}: i64", f"{v}: i64", f"{v} int64",
                                   f"{v}: i64", f"long long {v}")
                         for v in ([param, "delta"] if extra else [param]))
        head = self.pick(f"fn {name}({args}) -> i64", f"fn {name}({args}) -> i64",
                         f"func {name}({args}) int64", f"fn {name}({args}) i64",
                         f"long long {name}({args})")
        return f"{visibility}{head} {{\n    {body}\n}}"

    def ret(self, expr):
        return self.pick(f"return {expr}", expr, f"return {expr}",
                         f"return {expr};", f"return {expr};")

    def chain(self, names, initial):
        decl = self.pick("let mut x =", "let mut x =", "x :=", "var x: i64 =", "long long x =")
        end = self.pick("", ";", "", ";", ";")
        return "\n    ".join([f"{decl} {initial}{end}"] +
                             [f"x = {name}(x){end}" for name in names])

    def groups(self, n):
        if self.lang == "go":
            self.files["go.mod"] = "module stress.local/bench\n\ngo 1.18\n"
        width = 50 if n == 200 else 100
        for start in range(0, n, width):
            module = f"group{start // width}"
            name = f"Run{start // width}"
            header = self.pick(f"package {module}", "", f"package {module}", "", "")
            lines = [header]
            names = []
            for i in range(start, start + width):
                names.append(f"step{i}")
                lines.append(self.fn(names[-1], self.ret(f"(x * 131 + {i+1}) % {MOD}")))
            # Use a separate parameter so the accumulator can be mutable.
            body = self.chain(names, "seed") + "\n    " + self.ret("x")
            lines.append(self.fn(name, body, True, param="seed"))
            path = f"{module}/code" if self.lang in ("kova", "go") else module
            self.files[self.path(path)] = "\n".join(lines) + "\n"
            self.headers.append(self.pick(f"import stress.{module}.{{{name}}}",
                                          f"mod {module};", f'import "stress.local/bench/{module}"',
                                          f'const {module} = @import("{module}.zig");',
                                          f"long long {name}(long long);"))
            self.steps.append(self.pick(name, f"{module}::{name}", f"{module}.{name}", f"{module}.{name}", name))

    def record(self, name, fields):
        members = ", ".join(f"{key}: {kind}" for key, kind in fields)
        go = "; ".join(f"{key} {kind.replace('i64', 'int64')}" for key, kind in fields)
        c = " ".join(f"{kind.replace('i64', 'long long')} {key};" for key, kind in fields)
        self.defs.append(self.pick(f"struct {name} {{ {members} }}",
                                   f"struct {name} {{ {members} }}",
                                   f"type {name} struct {{ {go} }}",
                                   f"const {name} = struct {{ {members} }};",
                                   f"typedef struct {{ {c} }} {name};"))

    def literal(self, name, **fields):
        prefix = self.pick("", "", "", ".", ".")
        sep = self.pick(": ", ": ", ": ", " = ", " = ")
        values = ", ".join(prefix + k + sep + v for k, v in fields.items())
        return ("(" + name + ")" if self.lang == "c" else name) + "{" + values + "}"

    def bind(self, kind, name, expr):
        return self.pick(f"let {name} = {expr}", f"let {name} = {expr};",
                         f"{name} := {expr}", f"const {name} = {expr};",
                         f"{kind} {name} = {expr};")

    def pipeline(self, i, lines, value):
        name = f"stage{i}"
        lines.append(self.ret(f"(x * 131 + {value}) % {MOD}"))
        # Bound Go SSA expansion across the dependent modulo operations.
        if self.lang == "go":
            self.defs.append("//go:noinline")
        self.defs.append(self.fn(name, "\n    ".join(lines)))
        self.steps.append(name)

    def dtos(self, n):
        if self.lang == "kova":
            self.defs.append("struct Dto[T] { a: i64, child: T }")
        for i in range(n):
            inner, dto = f"Inner{i}", f"Dto{i}"
            self.record(inner, [("b", "i64")])
            if self.lang == "kova":
                dto = f"Dto[{inner}]"
            else:
                self.record(dto, [("a", "i64"), ("child", inner)])

            def make(a, b):
                return self.literal(dto, a=a, child=self.literal(inner, b=b))

            src = make(f"(x + {i}) % 10", f"(x / 10 + {i}) % 10")
            # ASCII code points for a=D;b=D with single decimal digits.
            data = "97, 61, d.a + 48, 59, 98, 61, d.child.b + 48"
            wire = self.pick(f"let wire = [{data}]", f"let wire = [{data}];",
                             f"wire := [...]int64{{{data}}}", f"const wire = [_]u64{{{data}}};",
                             f"long long wire[] = {{{data}}};")
            decode = make("wire[2] - 48", "wire[6] - 48")
            self.pipeline(i, [self.bind(dto, "d", src), wire, self.bind(dto, "out", decode)],
                          "out.a * 10 + out.child.b")

    def matrix(self, n):
        self.defs.append(self.pick(
            "struct Cell[T] { item: T }\nfn unpack[T](c: Cell[T]) -> T { return c.item }",
            "struct Cell<T> { item: T }\nfn unpack<T>(c: Cell<T>) -> T { c.item }",
            "type Cell[T any] struct { item T }\nfunc unpack[T any](c Cell[T]) T { return c.item }",
            "fn Cell(comptime T: type) type { return struct { item: T }; }\n"
            "fn unpack(comptime T: type, c: Cell(T)) T { return c.item; }", ""))
        for i in range(n):
            tag = f"Tag{i}"
            self.record(tag, [("value", "i64")])
            cell = self.pick(f"Cell[{tag}]", "Cell", f"Cell[{tag}]", f"Cell({tag})", f"Cell{i}")
            if self.lang == "c":
                self.record(cell, [("item", tag)])
                self.defs.append(f"static {tag} unpack{i}({cell} c) {{ return c.item; }}")
            packed = self.literal(cell, item=self.literal(tag, value=f"x % 97 + {i}"))
            unpack = self.pick(f"unpack[{tag}](c)", "unpack(c)", f"unpack[{tag}](c)",
                               f"unpack({tag}, c)", f"unpack{i}(c)")
            self.pipeline(i, [self.bind(cell, "c", packed), self.bind(tag, "v", unpack)],
                          "v.value * 3 + 1")

    def fsm(self, n):
        start = self.pick("match x % N {", "match x % N {", "switch x % N {",
                          "return switch (x % N) {", "switch (x % N) {")
        lines = [start.replace("N", str(n))]
        for i in range(n):
            expr = f"(x * {31 + i % 13} + {i*i + 7}) % {MOD}"
            arm = self.pick(f"{i} => {{ return {expr} }}", f"{i} => {expr},",
                            f"case {i}: return {expr}", f"{i} => {expr},",
                            f"case {i}: return {expr};")
            lines.append("    " + arm)
        lines.append("    " + self.pick("_ => { return 0 }", "_ => unreachable!(),",
                                        "default: panic(0)", "else => unreachable,", "default: abort();"))
        lines.append("};" if self.lang == "zig" else "}")
        if self.lang == "c":
            self.headers.append("#include <stdlib.h>")
        self.defs.append(self.fn("dispatch", "\n    ".join(lines)))
        loop = self.pick(
            "let mut x = seed\n    let mut i: i64 = 0\n    while i < N { x = dispatch(x)\n        i = i + 1 }",
            "let mut x = seed;\n    for _ in 0..N { x = dispatch(x); }",
            "x := seed\n    for i := 0; i < N; i++ { x = dispatch(x) }",
            "var x = seed;\n    for (0..N) |_| { x = dispatch(x); }",
            "long long x = seed;\n    for (int i = 0; i < N; ++i) x = dispatch(x);")
        self.defs.append(self.fn("walk", loop.replace("N", str(3*n)) + "\n    " + self.ret("x"),
                                 param="seed"))
        self.steps.append("walk")

    def render(self, specimen, scale, mutation):
        n = size(specimen, scale)
        sig = mutation == "sig"
        self.defs.append(self.fn("leaf", self.ret("x + 4" if mutation == "body" else "x + 3")))
        self.defs.append(self.fn("Entry", self.ret("leaf(x)" + (" + delta" if sig else "")), True, sig))
        if specimen == "many-funcs":
            self.groups(n)
        elif specimen == "serde-dtos":
            self.dtos(n)
        elif specimen == "generics-matrix":
            self.matrix(n)
        elif specimen == "huge-match-fsm":
            self.fsm(n)
        elif specimen != "empty-hello":
            raise ValueError(specimen)

        head = self.pick("fn main()", "fn main()", "func main()",
                         "pub export fn main(argc: c_int, _: [*][*:0]u8) c_int", "int main(int argc, char **argv)")
        seed = "17"
        prelude = ""
        if self.steps:
            if self.lang == "kova":
                self.headers.append("import std.os.{args}")
                prelude = "let argv = args()\n    "
            if self.lang == "go":
                self.headers.append('import "os"')
            seed = self.pick("16 + builtin.to[i64](argv.len())", "16 + std::env::args_os().len() as i64",
                             "16 + int64(len(os.Args))", "16 + @as(u64, @intCast(argc))", "16 + argc")
        elif self.lang == "zig":
            prelude = "_ = argc;\n    "
        initial = f"Entry({seed}{', 5' if sig else ''})"
        if self.steps:
            prelude += self.chain(self.steps, initial) + "\n    "
            initial = "x"
        output = self.pick(f"println(fmt_i64({initial}))", f'println!("{{}}", {initial});',
                           f"fmt.Println({initial})", f'_ = printf("%llu\\n", {initial});\n    return 0;',
                           f'printf("%lld\\n", {initial});\n    return 0;')
        main = f"{head} {{\n    {prelude}{output}\n}}"
        if self.lang == "kova":
            self.files["mod.kova"] = MANIFEST
        self.files[self.path("main")] = "\n".join(filter(None, self.headers + self.defs + [main])) + "\n"
        if self.lang == "zig":
            return {k: v.replace("i64", "u64") for k, v in self.files.items()}
        return self.files


def generate(root, lang, specimen, scale="default", mutation="none"):
    files = Project(lang).render(specimen, scale, mutation)
    for name, source in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text() != source:
            path.write_text(source)
    return sum(len(source.splitlines()) for name, source in files.items() if name not in ("mod.kova", "go.mod"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=EXT, required=True)
    parser.add_argument("--specimen", choices=SIZES, required=True)
    parser.add_argument("--scale", choices=SCALES, default="default")
    parser.add_argument("--mutate", choices=MUTATIONS, default="none")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    generate(args.out, args.lang, args.specimen, args.scale, args.mutate)
