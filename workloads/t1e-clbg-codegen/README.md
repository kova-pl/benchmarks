# T1E · CLBG code generation and block compression / 代码生成与块压缩

Five standalone programs run the same single-threaded kernels in the same order.
Each reports kernel timings and exact results, followed by one unsigned decimal
64-bit checksum. All inputs are generated locally.

五个独立程序按相同顺序运行单线程内核。每个程序先输出各项耗时和校验值，
最后一行输出十进制无符号 64 位总校验值。全部输入均在本地生成。

## Local runs / 本地运行

Run from the repository root with Bash and Python 3.10+. Set `KOVA_BIN` to the
compiler executable if Kova is outside PATH. The runner probes Kova, Clang,
Rust, Go (1.21+) and Zig (tested with 0.15.2 and 0.16.0). Set `KOVA_BENCH_ZIG`
to select a Zig executable. Every language explicitly named in `--langs` is
required. Without that option, unavailable compilers are skipped.

在仓库根目录使用 Bash 和 Python 3.10 以上版本运行。若 PATH 中找不到 Kova，
请设置 `KOVA_BIN` 指向编译器。可用 `KOVA_BENCH_ZIG` 指定 Zig。
省略 `--langs` 时自动跳过缺失的工具链，显式指定的语言必须全部通过。

```sh
W=workloads/t1e-clbg-codegen
export KOVA_BIN="$(command -v kova)"  # or set the executable path directly
python3 "$W/oracle.py" --scale small
python3 "$W/run_bench.py" --scale small --langs kova,c,rust,go --rounds 1
python3 "$W/run_bench.py" --scale default --rounds 6 --out-dir .bench-local-out/t1e
PYTHONPATH=src python3 -m unittest tests/test_t1e_clbg_codegen.py -v
```

## Kernels / 内核

| Kernel | small | default | What runs / 测试内容 |
|---|---:|---:|---|
| binary-trees | 12 | 16 | Full trees, traversal, allocation and reclamation / 满二叉树构建、遍历、分配与回收 |
| fannkuch-redux | 9! | 11! | Prefix reversals, bounds check elimination (BCE), branch prediction / 前缀翻转、边界检查消除与分支预测 |
| n-body | 100,000 | 5,000,000 | Five bodies, velocity then position, Δt = 0.01 / 五天体辛欧拉积分，先更新速度再更新位置 |
| spectral-norm | 250 | 2,000 | Ten power iterations with implicit dense matrices / 隐式稠密矩阵的十轮幂迭代 |
| lz4-block | 256 KiB | 4 MiB | Hash probes, variable lengths and overlapping copies / 哈希探测、变长编码与重叠复制 |

**Trees.** A stretch tree at maximum depth + 1 precedes a long-lived tree at
maximum depth. At even depths from 4 through the maximum, each batch builds
`2^(max_depth - depth + 4)` trees. The result sums all traversed node counts,
checking the long-lived root last.

**树分配。** 先创建超出最大深度一层的临时树，再保留一棵最大深度的常驻树。
从深度 4 开始每次增加两层，逐批构建并遍历，最后检查常驻树。结果为遍历的节点总数。

| Language | Storage and lifetime / 存储与生命周期 |
|---|---|
| Kova | `ScopeArena.alloc_pod[Node]` and typed `ScopeRef` links. One reset per depth batch, separate live arena, deferred drops. / 每批一次重置，常驻树使用独立区域，退出时统一释放。 |
| Rust | Safe `Vec` arenas, child indices and `clear()` / 安全向量存储，索引连接，批量清空 |
| Go | Linked structs with garbage collection / 指针连接结构体，由 GC 回收 |
| Zig | `ArenaAllocator.reset(.retain_capacity)` and `deinit` / 重置后复用容量，最后释放 |
| C | Two preallocated pools, cursor rewind and `free` / 两个预分配池，回退游标后复用 |

Kova's POD batch has a constant number of reset calls per depth and no per-node
destructor walk. Allocator chunk management and final release can still cost time.
Kova 每层批次只需一次重置，无须逐节点析构。底层内存块管理与最终释放仍有开销。

**Numeric kernels.** Fannkuch alternates signs in CLBG permutation order and
reports both the sum and maximum flips. N-body uses solar masses scaled by
4π² and yearly velocities scaled by 365.24. The Sun offsets total momentum.
Spectral norm alternates `v = AᵀAu` and `u = AᵀAv` with
`A(i,j) = 1 / ((i+j)(i+j+1)/2 + i + 1)`. These f64 loops exercise SIMD
auto-vectorization opportunities. Fused multiply-add (FMA) changes rounding,
so Clang uses `-O3 -ffp-contract=off` and Go explicitly rounds products.
Both final energy and norm are multiplied by 10⁹ and truncated toward zero.

**数值内核。** Fannkuch 按 CLBG 排列顺序交替加减，输出校验和与最大翻转次数。
五天体使用太阳质量单位和年速度，修正太阳初速度以抵消总动量。谱范数交替计算
两次 AᵀA 乘积。这些双精度循环可用于观察编译器的 SIMD 自动向量化能力。
融合乘加会改变舍入，因此 Clang 关闭乘加收缩，Go 显式舍入乘积。
能量与谱范数均乘以 10⁹ 后向零截断。

**Block format.** The synthetic Silesia-style workload repeats 64-byte records
with a little-endian 32-bit counter and 60 bytes of prose and JSON. A 65,536-slot
table indexes four-byte words by the upper 16 bits of their 32-bit product with
2654435761. Greedy matches use LZ4 tokens, length extensions, 16-bit distances
and a final literal run. Decoding supports overlapping matches. The programs
compare every byte and fold compressed length and decoded FNV-1a-64 into
`lz4`. MiB/s counts input bytes once over generation, encoding, decoding,
verification and hashing. Kova and Zig report whole MiB/s.

**块格式。** 合成语料每条 64 字节，包含小端序 32 位计数器、英文短句和 JSON。
压缩器用四字节乘法哈希查询 65,536 个槽位，贪心匹配后写入 LZ4 标记、长度扩展、
16 位距离与末尾字面量。解压支持重叠复制，逐字节校验后合并压缩长度与输出哈希。
吞吐量用单份输入大小除以生成、压缩、解压、校验和哈希的总耗时。

## Checks and reports / 校验与报告

The oracle caches independently computed vectors. Pass `--recompute` to rerun
the Python algorithms, including the full permutation enumeration. Starting at
14695981039346656037, fold each integer as `(h XOR value) × 1099511628211 mod 2^64`
in tree, signed permutation sum, maximum flips, energy, norm and block order.
The block pair uses the same fold with a fresh initial value.

预计算向量可通过 `oracle.py --recompute` 重新计算，默认规模会枚举全部 11! 个排列。
总校验按树、排列校验和、最大翻转次数、能量、谱范数、压缩块的顺序合并。
负整数按 64 位补码处理。

| Scale | Fannkuch | Compressed bytes / 压缩字节 | Checksum / 总校验值 |
|---|---|---:|---:|
| small | (8629, 30) | 20,548 | 452798128541486649 |
| default | (556355, 51) | 327,810 | 9378453991808755180 |

The runner builds once per invocation in the executable cache, reverses language
order every other round and measures each process separately via `bench_lib.sh`.
The printed report directory defaults to the cache under `t1e-clbg-codegen/<scale>`.
`results.json` includes all samples, compiler versions, internal `wall_ns`,
external `proc_wall_ns`, peak RSS in KiB and section sizes in bytes.
`results.md` summarizes medians and peak RSS. `benchstat.txt` contains one
ns/op sample per phase and round.

运行器每次调用只编译一次，每轮反转语言顺序，每个样本在独立进程中测量。
默认报告目录位于可执行缓存，也可通过 `--out-dir` 指定。JSON 保存原始数据、
编译器版本、内外部耗时、峰值 RSS 与代码段大小，Markdown 汇总中位数和峰值，
benchstat 文件保存每轮各阶段耗时。

For ABBA, each `run_{kova,c,rust,go,zig}.sh` wrapper takes one sample, defaults
to `BENCH_T1E_SCALE=small` and honors `KOVA_BENCH_METRICS_JSON`.
ABBA 脚本每次采样一次，默认为小规模，可使用环境变量或 `--scale` 切换。

```sh
KOVA_BENCH_METRICS_JSON=/tmp/t1e.json "$W/run_kova.sh" --scale small
```
