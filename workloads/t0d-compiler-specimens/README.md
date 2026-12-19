# T0-D · Compiler specimens / 编译器压力测试

A rustc-perf-inspired comparison of generated Kova, Rust, Go, Zig and C
projects. Each program prints one decimal checksum. The runner checks every
executable, including each incremental baseline, against `oracle.py`.

本套件借鉴 rustc-perf，用五种语言实现同一组计算。每个可执行文件（包括增量
构建前的基线）都要运行，输出的十进制校验值必须与独立 Python 实现完全一致。

## Local commands / 本地运行

Run from the repository root on macOS or Linux with Python 3.9+.
Set `KOVA_BIN` to your compiler or put `kova` on PATH. The runner probes
`rustc`, `go`, `zig` and `clang`. Omitted languages default to all runnable
tools. Explicitly requesting a missing tool fails the run.

在仓库根目录运行，需 macOS 或 Linux 和 Python 3.9 以上版本。可设置
`KOVA_BIN` 或把 `kova` 加入 PATH。省略 `--langs` 会自动跳过不可用的工具链；
显式指定的编译器缺失时，命令会报错。默认运行完整规模、全部场景、一轮。

```sh
export KOVA_BIN="$(command -v kova)"
suite=workloads/t0d-compiler-specimens
PYTHONPATH=src python3 -m unittest tests/test_t0d_compiler_specimens.py -v
python3 "$suite/run_bench.py" --scale small --langs kova,c,rust,go --rounds 1
python3 "$suite/run_bench.py" --scale default --rounds 3 \
  --specimens many-funcs,serde-dtos --scenarios cold-release,incr-body \
  --out-json /tmp/t0d.json --out-md /tmp/t0d.md --benchstat-out /tmp/t0d.txt
KOVA_BENCH_METRICS_JSON=/tmp/zig.json "$suite/run_zig.sh" --scale small
```

To inspect a project, use a fresh directory per language, specimen and scale.
Repeat generation there with `--mutate body` or `--mutate sig` to apply an edit.
Run the binary without arguments. Larger programs use the argument count
to keep their initial value unknown at compile time.

每个语言、样例、规模组合应使用独立的空目录。在同一目录重复生成可切换编辑模式，
内容不变的源文件保留原时间戳。请勿给生成的程序传参，较大样例用参数数量产生
运行时输入，避免编译器预先算出结果。

```sh
project=$(mktemp -d)
python3 "$suite/gen_specimens.py" --lang rust --specimen many-funcs \
  --scale small --mutate sig --out "$project"
rustc -O "$project/main.rs" -o "$project/app"
"$project/app"
python3 "$suite/oracle.py" many-funcs --scale small --mutate sig
```

## Specimens / 样例

| Name | small → default | Work / 负载 |
|---|---|---|
| empty-hello | ~10 LOC | Startup, standard library and linker floor / 启动、标准库与链接开销 |
| many-funcs | 200/4 → 2,000/20 | Functions/modules in a dependent call chain, symbol lookup and codegen / 多模块函数链、符号查找与代码生成 |
| serde-dtos | 20 → 150 | Nested records round-trip through ASCII code points for `a=D;b=D` (D is a digit). Kova specializes a generic outer record / 嵌套结构体按固定键值格式编码再解码，Kova 对外层泛型结构体做特化 |
| generics-matrix | 16 → 80 | Distinct tagged container instantiations and transforms, typed equivalents in C / 不同标签类型的泛型容器与变换，C 使用具体类型 |
| huge-match-fsm | 128 → 512 | Match/switch arms, three transitions per arm on average, stressing CFG and register allocation / 分支数决定状态数，执行三倍于状态数的转移，考察控制流图与寄存器分配 |

Go uses `//go:noinline` on DTO and generic stages to bound optimizer work on
long chains of dependent remainders. The generated arithmetic fits in signed
64 bits. Zig uses unsigned values for the same nonnegative operations.

Go 的 DTO 和泛型阶段禁用内联，避免连续取模导致优化耗时过长。所有中间值均在
有符号 64 位范围内。Zig 对这些非负数使用无符号运算。

## Scenarios / 场景

| Scenario | Measurement / 测量内容 |
|---|---|
| cold-release | Fresh optimized build and link / 全新目录中的优化编译与链接 |
| cold-check | Fresh check only, no binary metrics / 全新目录中的检查，无可执行文件指标 |
| incr-body | Change one private leaf line from +3 to +4, rebuild / 修改私有叶函数一行后重编 |
| incr-sig | Add a public Entry parameter and pass +5 at the call site / 修改公开函数签名和调用处后重编 |

| Tool | Release / 优化 | Check / 检查 |
|---|---|---|
| Kova | build --release | check |
| Rust | rustc -O -C incremental=cache | rustc --emit=metadata -C incremental=cache |
| Go | go build | go build -o /dev/null |
| Zig | build-exe -OReleaseFast -lc | ast-check per file / 逐文件 |
| Clang | -O3 | -fsyntax-only |

On macOS Zig uses `build-obj -OReleaseFast -lc` and Clang for SDK linking.
Both commands count. Check depth varies, from Zig syntax checks to Go builds.
Each sample starts with a fresh project and private compiler caches where
supported, including Go's standard library. OS file caches remain warm.
Incremental samples reuse their own untimed optimized baseline. The metric
captures actual rebuild latency even for tools that recompile all sources.

macOS 上 Zig 生成目标文件，再由 Clang 链接系统库，两步均计时。检查深度因语言
而异，Zig 只检查语法，Go 仍需构建。每个样本使用新目录，支持时隔离编译器缓存
（含 Go 标准库），不清空系统文件缓存。增量场景先独立构建并验证基线，再保留缓存
进行编辑，只计重编时间。工具链可能全量重编。

## Metrics / 指标

- Wall time sums compiler and linker commands. LOC/s uses physical generated
  source lines excluding manifests. Generation, verification and size inspection
  run outside the timer. / 墙钟时间累加编译和链接命令。吞吐量按源文件物理行数
  计算，不含清单。生成、校验和体积测量均不计时。
- Peak RSS uses each child's `wait4` result, taking the largest step, with
  macOS bytes converted to KiB and Linux KiB unchanged. MiB/100k LOC equals
  MiB × 100000 / LOC. Concurrent process memory is not summed. / 峰值常驻内存
  取各步骤独立峰值的最大值，不叠加并发进程。归一化值按每十万行折算。
- `../_common/elf_sections.py` measures a stripped copy in bytes. Install
  `strip` and `readelf` (Linux) or `size` (macOS) for section measurements.
  / 公共脚本对副本去符号，记录总大小和代码段、零初始化数据段字节数。
- JSON contains per-round `rows`. Markdown and benchstat retain every sample.
  The five `run_<lang>.sh` wrappers write aggregate metrics to
  `KOVA_BENCH_METRICS_JSON` when set. Time and section bytes sum across rows,
  RSS takes the maximum. The last stdout line folds verified checksums in row
  order as `(previous * 131 + value) mod 2^64`, starting at zero and skipping
  checks. / JSON、Markdown 和 benchstat 均保留每轮结果。包装脚本按环境变量
  指定路径写入汇总，时间和段大小求和，内存取峰值。标准输出末行是按顺序从零
  累积的 64 位校验值，跳过纯检查场景。
