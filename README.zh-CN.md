# ROG Flow Z13 (Strix Halo 128G) — 全套 Linux 深度调优与端侧异构 AI 栈

> [English](README.md) | **简体中文**

专为 **华硕 ROG Flow Z13 (GZ302EA — AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` 40 CU / XDNA2 NPU / 128 GiB LPDDR5X-8000)** 打造的完整开源工程套件，包含：
1. **Flow Z13 全套 Linux 硬件与休眠/电源优化配置**（内核启动项、amdgpu、S0i3 深度睡眠 + 5 分钟休眠、防误唤醒 udev、休眠前安全释放 GPU/NPU 守卫、60/180Hz 自动切换、TDP/降压 CLI）
2. **NPU + GPU 异构本地 AI 全家桶与智能网关 `z13-router` v2.6.0**（Jev NPU 80ms 四维路由含思考升级/NSFW 分流/解耦高危护栏 × Qwen4-35B-A3B 快车道 × Muse Glimmer 1.5 30B 1M 上下文深车道 + 毫秒级可抢占影子预热、双后端 OpenAI 全协议归一、双 CoT 前缀哈希与慢客户端隔离）
3. **`libosmos v0.33.0` gfx1151 专项算子与调度补丁集**（`fq4.o` 147 核 0 溢出 W4A8 WMMA、`NW=4` `BM=64` + `RN=4` `BN=64` `S=4`、3 级 `32K→4K` 1M 注意力省 `~2 GiB` 显存、16-wave SWA/Global/DFlash 注意力、ViT-G/14 `Q4_1`/`Q8_0` 全链融合降至 `275.3 ms`、2048-tok 零拷贝回滚、非破坏并发槽位复用与 `WAIT_MS=50ms` 快速中止）
4. **Strix Halo Command Center v8.8.2 桌面控制中心**（PyQt6 托盘 + 明暗自适应 + 中英文实时切换 + 线程安全异步架构 + 网关/模型监控与运维）

---

## 整体架构

与其在 128G 统一内存里只跑单个大模型、或者让两个 GPU 模型互相抢 225 GB/s 内存总线，本方案让 **3 个能力互补的模型同驻内存（实测总占 `~80 / 121.5 GiB`，剩余 `40 GiB`，`Swap = 0 B`）**，通过统一的 OpenAI 兼容入口 `http://127.0.0.1:8082/v1` 对外服务：

```mermaid
flowchart LR
    Client["OpenAI 客户端 / IDE / Agent\nhttp://127.0.0.1:8082/v1 (model: auto)"]
    Router["Z13 智能路由网关 (:8082)\n跨卡互斥门控 · 会话粘性 · 影子预热"]
    Jev["System 1: XDNA2 NPU (:52625)\nFastFlowLM d1-omni:2b\n~80ms · 0 输出 token"]
    Q4["System 2 快车道 (:8080)\nQwen4-35B-A3B MoE (仅 3B 激活)\nUD-Q4_K_XL + DFlash2 · 256K 上下文"]
    Muse["System 2 深车道 (:8081)\nMuse Glimmer 1.5 30B Dense\nW4A8 FQ4 + DFlash-2 + ViT-G/14 · 1M 上下文"]
    CC["Strix Halo Command Center v8.8.2\nPyQt6 托盘 · 实时监控 · 一键运维"]

    Client --> Router
    Router <-->|"80ms 路由 / 思考档位 / 高危拦截"| Jev
    Router -->|"日常问答 / 翻译 / 常规代码"| Q4
    Router -->|"复杂深度推理 / 1M 长文 / 精细视觉"| Muse
    Router -.->|"GPU 空闲异步影子预热"| Muse
    CC -.->|"监控 / 启停 / 实时策略开关"| Router
    CC -.-> Q4
    CC -.-> Muse
    CC -.-> Jev
```

---

## 真机实测数据（ROG Flow Z13 GZ302EA · Ubuntu 26.04 · Kernel 7.0）

| 指标 | 真机实测 | 说明 |
|---|---:|---|
| **Muse Glimmer 1.5 (`:8081`) 单流解码** | **`76.7 tok/s`** | DFlash-2（单轮均接受 `6.35` tok，`Q8_0` `conv_proj` `12.31 ms`，融合 Softcap，`M=16` verify `70.1–71.1 ms`） |
| **Muse Glimmer 1.5 (`:8081`) 四路并发** | **`140.8–168.8 tok/s`** | `osmos-serve` `S=4` 批处理（`RN=4` `BN=64` `nt_blks=1` 提速 `+5.25%`，0-ULP 贪心一致） |
| **Muse Glimmer 1.5 (`:8081`) 冷预填充** | **`605–614 tok/s`** | `OSMOS_MG_FAST_PREFILL=1`（`GS=64/128/256` `RM=2` + 权重尺度预取 + 16-wave SWA/Global 注意力） |
| **Muse Global `Q4_1` / `Q8_0` 注意力 (`@64K`)** | **`2.91×` 解码 / `+30.8%` 预填充** | `v_pk_fma_f16` `Q4_1` + 显式隔离 `mg16` `Q8_0` + 3 级 `32K→4K` 1M 分块（1M 总占 `18.29 GiB`，省 `1.98 GiB`） |
| **Muse ViT-G/14 视觉编码 (`448×448`)** | **`345.9 ms → 275.3 ms`** | **`-20.4%`**，全链融合 `Q4_1`/`Q8_0` QK+2D-RoPE / V-tile + `ffn_up+GELU` + `attn_out+残差` + `ffn_down+残差`（0-ULP 一致） |
| **Muse 混推最大 ITL 抖动** | **`7,270 ms → 567 ms`** | 降幅 **`12.8×`**，中位 ITL `81.8 ms`，纯预填充 0 回归 |
| **Muse 并发换出槽位命中（5.3K tok）** | **`174–280 ms` vs `8.9 s`** | **`32–51×` 提速**（2048-tok 零拷贝回滚 + 非破坏 `slots_read_stream` + 4 路 64-bit `fast_hash64`） |
| **Jev NPU (`:52625`, `d1-omni:2b`) 决策** | **`78–84 ms`** | 快/深双路由（`0.87–0.99` 置信度）+ 破坏性命令拦截（`risk=0.95`） |
| **跨模型升级 (`Qwen4 → Muse`, 3.5K tok)** | **`582 ms` vs `5,994 ms`** | 空闲影子预热命中 **`98.6%` KV 缓存**，首字提速 **`10.3×`** |
| **双模型串行切换 (`Q4 ↔ Muse`)** | **实测 `~0 ms` 损失** | Qwen4 TTFT `61–84 ms`，Muse TTFT `644–649 ms` |
| **全套同驻物理内存占用** | **`80 / 121.5 GiB`** | 余量 `40 GiB`，**`Swap = 0 B`**（Qwen4 + Muse + Jev + 网关 + 桌面） |
| **托盘右键菜单响应延迟** | **`1.52 ms`** | 全后台异步缓存快照，UI 主线程 0 阻塞 |

---

## 仓库目录结构

```text
├── docs/                           # 硬件调优、异构架构、libosmos gfx1151 补丁深度文档
├── examples/                       # 客户端配置模板（含 pi agent models.json.example）
├── router/                         # z13-router v2.6.0 智能路由网关 + 36 项自动化边界测试套件
├── services/                       # Qwen4 / Muse / Jev 启动脚本与 portable systemd 单元
├── system/                         # Flow Z13 全套系统配置 (amdgpu/udev/sysctl/sleep/gz302-reset/pwrcfg/60-180Hz)
├── patches/                        # libosmos v0.33.0 gfx1151 优化与混推调度完整统一补丁
├── dashboard/                      # Strix Halo Command Center v8.8.2 (PyQt6 桌面监控与运维中心)
└── scripts/install.sh              # 模块化一键安装脚本 (--system / --services / --dashboard / --all)
```

---

## 快速部署

```bash
# 0. 安装 Python 运行依赖（Ubuntu / Debian）
sudo apt install -y python3-httpx python3-pyqt6 python3-psutil python3-dbus python3-gi
# （若仅部署路由网关：pip install -r router/requirements.txt）

# 1. 克隆仓库
git clone https://github.com/kaka86mm/rog-flow-z13-strix-halo-ai.git
cd rog-flow-z13-strix-halo-ai

# 2. 模块化安装（可分别用 --system / --services / --dashboard，或一次 --all）
./scripts/install.sh --all

# 3. 参考 system/etc/default/grub.z13.example 合并内核启动项后更新 GRUB 并重启
sudo update-grub && sudo reboot

# 4. 运行网关自动化测试（单元测试 + 36 项边界集成测试）
./router/tests/test_z13_router.py

# 5. 将任意 OpenAI 兼容客户端指向统一网关
curl -s http://127.0.0.1:8082/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"你好，ROG Flow Z13！"}]}'
```

---

## 专题文档

- [ROG Flow Z13 (GZ302EA) Linux 硬件与休眠全套调优手册](docs/Z13-HARDWARE-TUNING.md)
- [异构 AI 栈架构设计、128G 内存账与影子预热原理](docs/AI-STACK-ARCHITECTURE.md)
- [libosmos v0.33.0 gfx1151 内核优化与混推调度补丁说明](docs/LIBOSMOS-GFX1151-NOTES.md)

## 开源协议

MIT License，详见 [LICENSE](LICENSE)。上游依赖组件（`libosmos`、`gufo`、`FastFlowLM`、`z13ctl`）遵循各自原有许可协议。
