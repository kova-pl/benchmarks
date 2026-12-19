# Kova benchmark methodology · Kova 基准测试方法

Compare Kova with Rust, Go, Zig, C and Node where a suite implements the same
contract. Publish the revision, machine, OS, CPU architecture, toolchain and
runtime versions, flags, input hash, cache policy, worker count, power mode,
round order and raw observations. Keep the machine idle and repeat on each
target architecture. Mark missing ports N/A. Treat failed verification as a
failed run. Never substitute zero for either.

在实现相同契约的套件中对比 Kova 与 Rust、Go、Zig、C、Node。记录提交版本、机器、
操作系统、CPU 架构、编译器及运行时版本、参数、输入哈希、缓存策略、工作线程数、
电源模式、轮次顺序和原始样本。保持机器空闲，各架构分别复测。缺少实现标为
N/A，校验失败则整次测量无效，两者均不可填零。

## Four quadrants · 四象限

The matrix describes coverage across branches. Check the directories in the
revision under test. T0D, T1E, T1F and T1G are companion suites absent from the
B6 base revision. 本表覆盖多个分支。以被测版本实际目录为准，B6 基线未包含
T0D、T1E、T1F、T1G。每个单元格单独报告样本量、中位数及四分位距。

### 1. Compiler speed and incremental cutoff · 编译速度与增量截断

| Suite | Measurement | 观测与判定 |
|---|---|---|
| `t0-compiler-build` | Time clean builds of identical generated dependency graphs. Report wall ms and compiled SLOC/s. | 固定生成图规模，记录干净构建耗时与每秒实际编译行数。 |
| `t0b-incremental-matrix` | Separate cold, warm no-op, restore, private body and public signature edits. Cross cache acceleration with codegen unit count. | 冷构建、热缓存无修改、删除产物恢复、私有函数体和公开签名修改分别测，交叉控制缓存加速与代码生成单元数。 |
| `t0c-compiler-lsp` | Separate self-hosted build phases from persistent LSP startup, diagnostics and query latency. | 分开统计自举编译阶段和常驻语言服务启动、诊断、查询延迟。 |
| `t0d-compiler-specimens` | Pin specimen sources and sizes. Compare phase costs across language features and scales. | 固定样例源码与规模，定位不同语言特性在哪个阶段增加成本。 |

Clone the same warm baseline independently for each edit. Count invalidated
and rebuilt units against reachable dependents. A private edit should stop
at unchanged exported interfaces. For public edits check that consumers see
the new contract. Verify the executable outside the timed build. Report OS
page cache state separately from compiler caches.

每类修改独立复制同一热缓存基线。记录可达依赖方数量、失效和实际重编译单元数。
私有修改应在导出接口未变处截断，公开修改要验证下游看到了新契约。在计时区间外
运行产物校验结果。操作系统页缓存与编译器缓存分开说明。

### 2. Compiler memory and footprint · 编译内存与产物体积

Use `t0-compiler-resources` at 10, 50 and 200 packages. Report peak build-tree
RSS, cache and build directory bytes, disk writes and executable size by
scenario. Record sampling interval and shared-page double counting. Normalize
as **MiB / 100k LOC = peak RSS bytes / 2²⁰ × 100000 / compiled LOC**.
Count the transitive source closure with one blank/comment policy. For a
no-op with zero compiled LOC report N/A and absolute RSS.

用 `t0-compiler-resources` 比较 10、50、200 包。按场景记录编译进程树峰值 RSS、
缓存及构建目录字节数、写盘量和可执行文件大小。注明采样间隔与共享页重复计数风险。
沿导入闭包统一去除空行和注释，按上式折算每十万行内存；无重编译时只报绝对值。

Inspect ELF with `size -A` or Mach-O with `size -m`. Separate executable
code (.text / __text), initialized data, zero-filled storage (.bss / __bss),
symbols and debug information. BSS consumes virtual address space and can
become resident on access. Match stripping and static/dynamic linking.
For Node split runtime installation, application source and dependencies.

用对应平台的 size 命令拆分代码段、初始化数据、零填充段、符号与调试信息。
.bss 占虚拟地址空间，访问后才可能驻留，不能直接加到磁盘体积。统一符号剥离与
静态或动态链接策略。Node 单列运行时、应用源码与依赖。

### 3. Runtime throughput and code generation · 运行吞吐与代码生成质量

| Suite | Matched work and metric | 对齐工作量与指标 |
|---|---|---|
| `t1b-compute-crypto` | Fixed inputs and rounds, operations/s or bytes/s, exact digest | 固定输入和轮次，核对摘要，报告操作数或字节吞吐 |
| `t1b-dispatch-err` | Same recurrence via dynamic/direct calls, generators and loops, ns/iteration | 同一递推分别走动态调用、直接调用、生成器和循环，比较每步耗时 |
| `t1c-json-text` | Parse, project and serialize identical records, records/s | 同一批记录解析、投影、序列化，报告每秒记录数 |
| `t1e-clbg-codegen` | Match algorithm, numeric precision and thread count per kernel | 逐个内核统一算法、精度和线程数，检查向量化及分配 |
| `t1g-json-corpora-vm` | Split corpus throughput from VM instruction throughput | 分开统计各语料字节吞吐与虚拟机指令吞吐 |
| `t1d-err-obs-overhead` | Compare success, error and instrumentation modes at fixed event rates | 固定事件频率，对比正常、错误和观测开销 |

Separate process startup from hot loops. Log JIT warmup and GC settings.
Compare instrumentation overhead to the same binary configuration with the
feature disabled. Preserve per-input results before aggregation.
进程启动与热循环分开。记录 JIT 预热和 GC 设置。观测开销以相同构建配置下关闭
该功能为基准。汇总前保留逐输入结果。

### 4. Allocation, RSS decay and tails · 分配器、RSS 回落与尾延迟

| Suite | Question | 观测重点 |
|---|---|---|
| `t1a-modal-alloc` | How do object sizes and lifetimes affect allocation cost? | 按对象大小和生命周期记录分配次数、字节数及耗时 |
| `t1f-allocator-burst` | How much RSS remains after a burst and idle period? | 记录突发前、峰值、释放后及空闲期 RSS |
| `t2a-concurrency` | How does throughput scale with tasks and workers? | 固定总工作量，改变任务数和线程数，记录吞吐与内存 |
| `t3-http-gateway` | What throughput does fixed concurrency sustain? | 固定并发量测订单接口吞吐和正确性 |
| `t3-c250k-fanout` | What does a mostly idle socket population cost? | 报实际连接数、每连接 KiB、心跳遗漏与活跃请求尾延迟 |
| `t3b-openloop-tfb` | At fixed arrivals, when does queueing dominate? | 固定到达率，逐接口比较服务时间与排队后的总延迟 |

Sample one PID or a declared process tree at fixed intervals. Plot RSS
against monotonic time with phase markers. At idle time t report retained
fraction (RSS(t) − baseline) / (peak − baseline) when the denominator is
positive. Keep GC, allocator and explicit purge policies visible.
固定采样对象与间隔，在单调时间轴上标出各阶段。峰值高于基线时，用上述公式计算
空闲 t 秒后的残留比例。记录 GC、分配器和主动回收策略。

For T3B, sweep offered RPS at constant connection count and route mix.
Report completed counts, drain, sampled peak and steady RSS, and per-route
P50/P90/P95/P99/P99.9/P99.99/Max in ns. Inspect client CPU and timer lag.
At 10,000 observations only about one observation represents the top 0.01%.
Increase duration and repeat before drawing tail conclusions.

T3B 保持连接数和请求比例不变，逐级增加目标 RPS。报告完成量、排空时间、采样峰值
和稳态 RSS，以及每条路由的上述分位数和最大值（纳秒）。检查客户端 CPU 与定时器
延迟。一万次请求中最慢的万分之一仅约一个样本，应延长并重复测试。

## Six fairness rules · 六条公平铁律

1. **Align optimization / 对齐优化。** Use Kova and clang -O3, Rust opt-level=3,
   Go optimized defaults, Zig ReleaseFast and a pinned production Node runtime.
   Match target ISA, safety checks, LTO, PGO and CPU budgets where possible.
   单列调试构建，披露无法对齐的指令集、安全检查、链接优化、剖面优化及核数差异。
2. **Geometric mean / 几何平均。** For each matched case take baseline/candidate
   time or candidate/baseline throughput. Aggregate positive ratios with
   exp(mean(log(ratio))). Publish coverage and weights. 大于 1 表示加速；
   等权汇总同类用例，披露缺项。禁止混合原始单位或平均分位数。
3. **Significance / 显著性。** Use independent run summaries for two-sided
   Mann-Whitney U in benchstat. Require p < 0.05 to claim a change. Show
   `~` otherwise, with sample count, median, IQR and effect interval.
   每次独立运行取一个统计量，不能把同轮请求当作独立重复。波浪号表示证据不足，
   不代表等效。多重比较预先指定主要指标或校正阈值。
4. **Interleave / 交错运行。** Use kova-poop after identical warmups.
   Repeat with reversed starting order to expose drift. 每轮各跑一次，
   对调首发顺序复测，缓存与输出目录隔离，避免温度与后台负载偏差。
5. **Verify outputs / 校验输出。** Consume computed results to prevent dead
   code elimination (DCE). Compare against an independent oracle, including
   exit status, counts and checksums. 使用确定性输入并让结果可观察，任何不符
   均终止。仅当最后一行稳定且可比较时使用 `--verify-checksum`。
6. **Open loop / 开环。** Closed-loop clients stop sending during stalls,
   causing coordinated omission. Schedule slot i at t₀ + floor(i × 10⁹/R) ns.
   Record both completion minus send and completion minus intended arrival
   in three-significant-digit HdrHistograms. 闭环客户端在服务停顿时减少发包，
   导致协调遗漏。开环保留原定时间，连接忙时排队，双直方图分别记录服务时间与
   含等待的总时间。保留积压并排空，不能重置时钟或重复补样。

## Local recipes · 本地运行

Use Bash from the repository root, Python 3.11+ and installed compilers.
Export KOVA_BIN first if Kova is outside PATH. 在仓库根目录执行，按需提前设置
KOVA_BIN。以下命令将原始结果保存到临时目录。

### Smoke and full single suite · 冒烟和单套件完整运行

```bash
set -eu
export KOVA_BIN="${KOVA_BIN:-$(command -v kova)}"
out=$(mktemp -d)
echo "$out"
PYTHONPATH=src python3 -m unittest tests/test_t3b_openloop_tfb.py -v
d=workloads/t3b-openloop-tfb
python3 "$d/run_bench.py" --scale small > "$out/smoke.jsonl"
python3 "$d/run_bench.py" --scale full --duration-sec 60 --rate-rps 2000 \
  --conns 16 --langs kova,c,rust,go > "$out/full.jsonl"
```

One pass validates a load point. Repeat in rotated order for inference.
单轮只验证一个负载点。统计推断需要轮换语言顺序并多次独立运行。

### A/B compiler comparison · 编译器对比

Set KOVA_OLD and KOVA_NEW to absolute compiler paths. Unset values default
to KOVA_BIN for an A/A sanity check. This measures **warm no-op build wall
time** including compiler startup. Use matching source and separate warm
caches. For cold builds create a fresh cache per sample. The B6 base lacks
both tools. The fallback extracts the companion commit into a temporary
directory if present in local Git history. In a shallow clone without that
commit use a checkout containing both tools.

把 KOVA_OLD 和 KOVA_NEW 设为两个编译器的绝对路径。未设置时回退到 KOVA_BIN
进行同版本自检。测量包含启动成本的热缓存无修改构建。冷构建需每个样本独立空缓存。
B6 基线缺少这两个工具，脚本会从本地 Git 历史提取到临时目录。浅克隆缺少该提交时，
请在已合入两个工具的版本中运行。

```bash
set -eu
export A="${KOVA_OLD:-$KOVA_BIN}" B="${KOVA_NEW:-$KOVA_BIN}"
export work="$(mktemp -d)"
tools=$PWD
if [ ! -x "$tools/scripts/kova-poop" ]; then
  tools="$work/tools"
  mkdir "$tools"
  git archive d35645fcb3385475494c697652ca469beb1f9aa6 scripts/kova-poop src/kova_bench | tar -x -C "$tools"
fi
export PYTHONPATH="$tools/src"
src=workloads/t3b-openloop-tfb/main.kova
"$tools/scripts/kova-poop" --warmup 1 --rounds 10 --interleave \
  --label "Old=\"$A\" build $src --global-cache-dir \"$work/cacheA\" -O3 -o \"$work/old\"" \
  --label "New=\"$B\" build $src --global-cache-dir \"$work/cacheB\" -O3 -o \"$work/new\"" \
  --benchstat-out "$work/both.txt" --json "$work/raw.json"
for side in Old New; do
  sed -n "s/^Benchmark$side /BenchmarkBuild /p" "$work/both.txt" > "$work/$side.txt"
done
python3 -m kova_bench.benchstat --alpha 0.05 "$work/Old.txt" "$work/New.txt"
echo "$work"
```

Keep the same benchmark name on both sides so benchstat pairs by name and
unit. Read the individual Build row for the significance gate. Verify both
compiler outputs separately with the T3B oracle before accepting numbers.
下列命令分别用两个编译器重建并验证 HTTP 契约。两个文件内的测试名必须一致，
以便按名称和单位配对。以 Build 行判断显著性，保留原始 JSON。

```bash
for side in A B; do
  KOVA_BIN="${!side}" workloads/t3b-openloop-tfb/run_kova.sh --scale small > "$work/$side.jsonl"
done
```

## Bottleneck triage · 瓶颈排查清单

1. **Phase timing / 阶段计时。** Reproduce the same cache state. Capture
   `--timings` or the T0C phase report. Compare parsing, semantic analysis,
   lowering, code generation and linking. 核对缓存命中率和失效范围，先找出增加
   绝对耗时最多的阶段。确认实际生成了报告，缺失值不可记为零。
2. **LLVM IR diff / 中间表示差异。** For the same target and flags use
   `--emit-llvm` where supported. Confirm both IR files exist, normalize
   paths and compare with `diff -u old.ll new.ll`. Check inlining, bounds
   checks, vectorization, copies and allocations. 若工具链未导出 IR，记录限制，
   用反汇编辅助核查热点，保留相同目标与参数。
3. **RSS curve / 驻留内存曲线。** Align timestamps with allocation, release,
   idle and request backlog. Compare peak, steady state and decay. Match
   live allocation counts before attributing retention to fragmentation.
   将时间轴与分配、释放、空闲、积压事件对齐；用存活对象数区分仍在使用的内存与
   分配器保留。T3B 两个 RSS 摘要不足以推断回落曲线，需要另采时间序列。
