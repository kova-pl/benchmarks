# Google Cloud VM 权威性能基准测试指南（Kova v0.5.0+）

本文档说明如何在 Google Cloud 独立物理核虚拟机上运行 Kova `v0.5.0` 对标 **Rust (`1.96.1`)** 与 **Go (`1.27.3`)**（可选附加 **Zig `0.17.1`** / **Node `24.12.0`**）的完整权威基准套件，并一键产出可审计工程报告 `REPORT.md` 与官网静态收据 `website-bench-v0.5.0.json`（`< 8 KB`）。

## 1. 为什么在 Google Cloud 独立机型上跑更有说服力？

容器化共享沙盒受限于虚拟 CPU 抢占、宿主机超卖与 `overlayfs` / 环回网卡（Loopback）同机干扰，只适合做功能验证与预检。要在系统编程语言社区建立公信力，基准环境需满足 4 条硬指标：

1. **独占现代物理核心与确定性频率**：采用 Google Cloud 第 4 代 **C4（Intel Xeon Emerald Rapids）** 或 **C4A（Google Axion Arm64 Neoverse-V2）** 标准实例，并锁定 Linux CPU `performance` 调速器，消除突发积分（Burstable vCPU）与频率爬坡抖动。
2. **本地 Titanium NVMe SSD 隔离构建 I/O**：T0 并行 Worktree 与增量编译对元数据 `stat`/`fsync` 高度敏感。挂载 375 GiB 本地 NVMe SSD（`/mnt/bench`，`ext4 -o noatime`）可彻底避开云盘网络抖动与 `/tmp` `overlayfs` inode 不一致问题。
3. **T3 Web 网关双机 `COLLOCATED` gVNIC 物理同架压测**：单机 Loopback 压测会让压测端与服务端争抢同一颗 CPU 的 L3 缓存与内核 `softirq`。使用同区域 `COLLOCATED` 紧凑放置策略（Compact Placement Policy）将 **SUT 服务端 VM** 与 **Loadgen 压测端 VM** 部署在同一物理机架，通过 50–100 Gbps `gVNIC` 内网开环发包（同可用区内网流量 `$0` 免费），测出的 P99 / P99.9 尾延迟与在线可观测性税具有极高工业说服力。
4. **ABBA 交错采样 + 双轨零 `unsafe` 审计 + `oracle.py` 强校验**：每一轮按 `Kova -> Rust -> Go` 与 `Go -> Rust -> Kova` 正反向交替执行（默认 `1` 轮预热 + `11` 轮实测），抵消机器热漂移；所有代码强制通过静态 `0 unsafe` 公平宪章扫描与确定性输出校验和检查。

## 2. 推荐 Google Cloud 虚拟机配置

| 部署拓扑 | 角色 | 推荐 GCE 机型 | 架构与规格 | 适用场景与预估单次成本（Spot / 按需） |
| :--- | :--- | :--- | :--- | :--- |
| **方案 A：单机全栈实测**（最省心，约 25 分钟） | SUT + 本地隔离压测 | `c4-standard-8-lssd`（或 `c3-standard-8-lssd`） | `x86_64` · 8 vCPU · 30–32 GiB RAM · 375 GiB 本地 NVMe | 一次跑完 T0–T3 全部 11 套基准 + Web 网关曲线 + Wasm32（Spot 约 `$0.10`，按需约 `$0.22`） |
| **方案 B：双机同架权威实测**（官网旗舰推荐） | SUT 被测服务端 | `c4-standard-8-lssd` | `x86_64` · 8 vCPU · 30 GiB RAM · 375 GiB 本地 NVMe | T0–T2 在 SUT 独占运行；T3 Web 网关跨 `gVNIC` 物理网络双机压测（整套 Spot 约 `$0.18`） |
| **方案 B 配套压测机** | Loadgen 开环发包机 | `c4-highcpu-8` | `x86_64` · 8 vCPU · 16 GiB RAM · `gVNIC` | 运行抗协调遗漏开环压测器，零 CPU 争抢 |
| **方案 C：Arm64 跨架构验证**（可选加分项） | Arm64 SUT | `c4a-standard-8-lssd` | `aarch64` · 8 vCPU · 32 GiB RAM · 375 GiB 本地 NVMe | 验证 Kova LLVM 后端在 Arm64 服务器上的代码生成质量 |

## 3. 快速上手：创建 GCP VM 并一键开跑

### 3.1 方案 A：单台 `c4-standard-8-lssd` 一键创建与运行

在本地安装好 `gcloud` 的终端执行以下命令创建带本地 NVMe 的 Ubuntu 24.04 实例：

```bash
export ZONE="us-central1-a"
gcloud compute instances create kova-bench-sut \
  --zone="${ZONE}" \
  --machine-type=c4-standard-8-lssd \
  --network-interface=nic-type=GVNIC \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-type=hyperdisk-balanced \
  --boot-disk-size=50GB
```

SSH 登录机器后，上传或编译好 `kova` `0.5.0` 二进制（例如放在 `~/kova/bin/kova`），只需 **3 条命令**即可自动挂载 NVMe、调优内核、按 SHA-256 下载锁定的 `Rust 1.96.1` / `Go 1.27.3` / `Zig 0.17.1` / `Node 24.12.0` 工具链并跑完全套 11 轮 ABBA 测试：

```bash
sudo apt-get update && sudo apt-get install -y git python3 xz-utils zstd jq binutils build-essential

git clone https://github.com/kova-pl/benchmarks.git
cd benchmarks

./scripts/run_gcp_vm_suite.sh \
  --kova-bin ~/kova/bin/kova \
  --work-root /mnt/bench \
  --install-toolchains \
  --tune-os \
  --profile comprehensive \
  --rounds 11
```

### 3.2 方案 B：增加同机架 `COLLOCATED` 压测机跑 T3 Web 网关（最权威网络拓扑）

若希望官网第 6 张卡片（`t3-http-gateway`）及 2.5k / 10k / 25k RPS 饱和度曲线在完全物理隔离的双机 `gVNIC` 上采集：

```bash
export REGION="us-central1"
export ZONE="us-central1-a"

# 1. 创建同物理机架紧凑放置策略（COLLOCATED）
gcloud compute resource-policies create group-placement kova-bench-collocated \
  --region="${REGION}" \
  --collocation=collocated \
  --vm-count=2

# 2. 创建 SUT 与 Loadgen 两台 VM 并绑定紧凑放置策略
gcloud compute instances create kova-bench-sut \
  --zone="${ZONE}" --machine-type=c4-standard-8-lssd \
  --network-interface=nic-type=GVNIC \
  --resource-policies=kova-bench-collocated --maintenance-policy=TERMINATE \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud

gcloud compute instances create kova-bench-lg \
  --zone="${ZONE}" --machine-type=c4-highcpu-8 \
  --network-interface=nic-type=GVNIC \
  --resource-policies=kova-bench-collocated --maintenance-policy=TERMINATE \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud
```

在压测实验时，获取两台机器的内网 IP（`SUT_IP` 与 `LG_IP`），既可使用仓库内置的全自动 Spot 编排器（`./scripts/gcs_init_bucket.sh` → `./scripts/gcs_seed_cache.sh` → `./scripts/benchctl run`），也可直接在机器上传入 `--gateway-target-ip "${SUT_IP}" --loadgen-ip "${LG_IP}"`，收据会自动标记 `"topology": "collocated-gvnic-2vm"` 与 `"mode": "gcp-c4-standard-8-lssd-abba-2vm-gvnic"`。

## 4. 全套测试矩阵设计（`--profile comprehensive` 覆盖的 4 层 11 大实验）

`run_gcp_vm_suite.sh --profile comprehensive` 一次执行涵盖以下 4 个维度的硬核证据：

1. **T0 编译速度、并行 Worktree 与 AI Agent 诊断闭环（3 套）**
   - `t0-compiler-build`：50 包菱形依赖图（`diamond-50`）与 `chain-12x48fn` 冷构建、4 种增量截断重编（空构建、叶节点函数体、中间层函数体、根公开签名）、剥离符号后 `.text`/`.bss` 体积与空载启动 RSS。
   - `t0d-parallel-worktrees`（**首页卡 01**）：4 个隔离 Worktree 并发执行 10 步改码检查，量化全局共享构建缓存的二次 Worktree 加速比与磁盘落盘字节。
   - `t0e-agent-verify-loop`（**首页卡 05**）：注入契约违例 → 结构化 JSON 诊断（量化诊断 Token 紧凑度）→ 修复重检耗时，以及 20 万帧线协议切片核的契约运行时税率。
2. **T1 零 GC 模态内存、数值加密、多态分派与文本流水线（4 套）**
   - `t1a-modal-alloc`（**首页卡 02**）：16 MiB `MutIsland -> FrozenIsland` 零锁冻结晋升、4,000 个防 ABA 代际 `SlotMap` 句柄与 20,000 次请求级 `ArenaMgr` O(1) 复用。
   - `t1b-compute-crypto`（**首页卡 03**）：安全边界检查下的矩阵混合、归并/快排、1 MiB 流式 SHA-256 与 16 路字节码虚拟机分派。
   - `t1b-dispatch-err`：直接调用、单态化泛型、开放/封闭世界 `dyn Trait`、生成器与 1% / 50% `Result` 值错误传播开销对比。
   - `t1c-json-text`（**首页卡 04**）：10,000 条嵌套 NDJSON × 5 轮 UTF-8 解析、过滤、规范化序列化与 FNV-1a 64 校验。
3. **T2 结构化并发与前端 / 边缘 WebAssembly（2 套）**
   - `t2a-concurrency`：结构化任务扇出与有界 MPMC 高争用消息通道吞吐。
   - `t2b-wasm-runtime`：`kova --target=wasm32-unknown-unknown --wasm-chunks=single -O3` 对比 Rust/Zig Wasm32 的冷热编译速度、`.wasm` / `.wasm.gz` 体积、V8 冷启动实例化延迟与 1 MiB CRC32/64 位数值核性能。
4. **T3 Web HTTP/1.1 + HTTP/2 API 网关与三点负载尾延迟曲线（2 阶段）**
   - `t3-http-gateway`（**首页卡 06**）：固定开环速率下的 Bearer HMAC 鉴权、OTLP JSON 链路转换、RFC 9113 HTTP/2 帧路由，以及 `obs=off` vs `obs=prod-standard` 在线可观测性税对比。
   - **三点开环饱和度曲线（`gateway-load-curve.json`）**：在 `2,500`、`10,000`、`25,000` 目标 RPS（16 / 32 / 64 并发长连接）三档压力下连续采集 P50 / P99 / P99.9 微秒级尾延迟、实测吞吐与峰值 RSS，完整刻画网关从低负载到高水位下的尾延迟拐点。

## 5. 产物清单与一键回填官网首页

跑完后在 `/mnt/bench/results/gcp-<timestamp>/` 下会自动生成 5 份可公开审计的文件：

- `hardware-provenance.json`：GCE 机型、内核、CPU 型号与核数、网络拓扑以及 `kova` / `rustc` / `go` 二进制文件的精确 SHA-256 指纹。
- `samples.jsonl`：全部原始采样记录（含每轮分项耗时、RSS、磁盘写入与校验和）。
- `gateway-load-curve.json` 与 `wasm32-report.md`：Web 网关三档压力尾延迟曲线及 Wasm32 专项报告。
- `REPORT.md`：带中位数、对比倍率与 Web 尾延迟表的完整 Markdown 报告，可直接附在发布博客或 GitHub Release 中。
- `website-bench-v0.5.0.json`（严格小于 `8 KB`）：直接替换 `kova-pl/website/_preview/src/benchmarks-v0.5.0.json` 并运行 `npm run build`，官网首页底部的环境徽章会自动从 `sandbox-measured-preview` 升级为 `gcp-c4-standard-8-lssd-abba`！

测试结束后别忘了销毁实例避免持续计费：

```bash
gcloud compute instances delete kova-bench-sut --zone="${ZONE}" --quiet
```
