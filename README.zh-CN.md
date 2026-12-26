# ROG Flow Z13 (Strix Halo 128G) — 全套 Linux 深度调优与端侧异构 AI 栈

> [English](README.md) | **简体中文**

专为 **华硕 ROG Flow Z13 (GZ302EA — AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` 40 CU / XDNA2 NPU / 128 GiB LPDDR5X-8000)** 打造的完整开源工程套件，包含：
1. **Flow Z13 全套 Linux 硬件与电源/内存优化配置**（内核启动项、amdgpu initramfs、`memlock` 无限制配置、S0i3 深度睡眠 + 5 分钟休眠、防误唤醒 udev、休眠前安全释放 GPU/NPU 守卫、60/180Hz 自动切换、TDP/降压 CLI）
2. **NPU + GPU 异构本地 AI 全家桶与智能网关 `z13-router` v2.6.1**（Jev NPU 80ms 四维路由含思考升级/可选 NSFW 分流/解耦高危护栏 × Qwen4-35B-A3B 快车道 × Muse Glimmer 1.5 30B 1M 上下文深车道 + 毫秒级可抢占影子预热、双后端 OpenAI 全协议归一、独立 `.env` 自动加载与局域网白名单支持）
3. **`libosmos v0.37.1` gfx1151 专项算子、EMA 门控 `15↔31` 节点混合分支树与原生 Meta INT4 补丁集**（完整保留上游 `v0.34–v0.37.1` 的 `RN==2` 12-wave + `uint4` 写回、burst GEN 合并、`cache_prompt: false`、**逐 token SSE 流式输出（`0.14 → 0.98`，流畅度 `7×`）**、`auto_stream_ngram`、**`v0.36.1` 27.9× W4A8 KLD 精度修复（`gs=32`、`mean_KLD=0.000402`）**与 **4096-tok 高清视觉 OCR**，并叠加 `m16_kernel` 延迟 scale + 零额外 LDS `float4` 合并写（**`VGPR 120 → 103`, `14 waves/SIMD`**）、`split_rm2` `uint4` 16B 合并写（含 `65..512` 路由提速 **`ffn -3.3%`**、`fq4.o` **`40/40 SCR=0`**）、Wave 2 `512T select_lanes_kernel` 与 Wave 3 `512T tree_scores_kernel`（`q4x_dflash.o` **`57/57 SCR=0`**）、Wave 3 上下文分带草稿词表（draft `lm_head` **`10,374 → 2,532` tiles, `-75.6%`**，`draft -1.84–2.23 ms`，固定提示解码 **`+1.52–2.41%`**）、`fa_mg16_tree_kernel` 去溢出（`NW=8` `6/6 SCR=0`，`NW=16` `SCR 288 → 8–32 B`）及 Muse `S=3..4` `cum_min=0.30` 调优（`S=4` 达 **`154.1 tok/s`**））
4. **Strix Halo Command Center v8.8.6 桌面控制中心**（PyQt6 托盘 + `services/systemd/user/strix-halo-dashboard.service` 守护 + 可滚动 AI 与运维面板 + 可选 **MiniSkydive-Z13** 卡片 + 原子 `fcntl.flock` 防双开 + 有界 SVG 缓存与零泄漏稳态 `~140 MiB` RSS + 明暗自适应与中英文实时切换）

---

## 整体架构

与其在 128G 统一内存里只跑单个大模型、或者让两个 GPU 模型互相抢 225 GB/s 内存总线，本方案让 **3 个能力互补的模型同驻内存（开启 `kv_q8: true` 实测总占 `~83 / 121.5 GiB`，剩余 `~37 GiB`，`Swap = 0 B`）**，通过统一的 OpenAI 兼容入口 `http://127.0.0.1:8082/v1` 对外服务：

```mermaid
flowchart LR
    Client["OpenAI 客户端 / IDE / Agent<br/>http://127.0.0.1:8082/v1 (model: auto)"]
    Router["Z13 智能路由网关 (:8082)<br/>跨卡互斥门控 · 会话粘性 · 影子预热"]
    Jev["System 1: XDNA2 NPU (:52625)<br/>FastFlowLM d1-omni:2b<br/>~80ms · 0 输出 token"]
    Q4["System 2 快车道 (:8080)<br/>Qwen4-35B-A3B MoE (仅 3B 激活)<br/>UD-Q4_K_XL + DFlash2 · 256K 上下文"]
    Muse["System 2 深车道 (:8081)<br/>Muse Glimmer 1.5 30B Dense<br/>W4A8 FQ4 + DFlash-2 + ViT-G/14 · 1M 上下文"]
    CC["Strix Halo Command Center v8.8.6<br/>PyQt6 托盘 · 实时监控 · 一键运维"]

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
| **Muse Glimmer 1.5 (`:8081`) 原生 Meta INT4** | **`5.4–5.7 s` 冷启 · `27.7 GiB` (`kv_q8`)** | `libosmos v0.37.1`：4 分片并行直读 Meta `fractional_q4` + **`27.9×` W4A8 KLD 修复**（`gs=32`，`mean_KLD=0.000402`）+ **`kv_q8: true`**（**`15.6×` Global KV 精度**，`0.000526`）+ 逐 token SSE（`0.98` ratio）+ `cache_prompt: false` |
| **Muse Glimmer 1.5 (`:8081`) 单流解码** | **`60.0–102.3+ tok/s`** | `v0.37.1` + `m16` **`14 waves/SIMD`（`103 VGPR`）** + union-LDS `float4` + EMA 门控 `15↔31` 混合树（`json_reason` `49.8 → 60.0 tok/s` **`+20.5%`**，`zh_prose` `59.7 → 70.6 tok/s` **`+18.3%`**，`code_edit` `102.3 tok/s`）；Wave 3 上下文分带草稿词表（`-75.6%` tiles，draft **`-1.84–2.23 ms`**）固定提示再涨 **`+1.52–2.41%`**（`code_edit` `92.8→95.0`，`json_reason` `50.6→51.4`，`zh_prose` `58.4→59.9`） |
| **Muse Glimmer 1.5 (`:8081`) 四路并发** | **`154.1 tok/s`** | `S=4` 3 次均值（`[154.0, 158.3, 149.9]`，`muse S=3..4 cum=0.30`，对比 `v0.37.0` `144.2` **`+6.9%`**、对比上游默认 `0.001` **`+10.8%`**）；Wave 2 `512T select_lanes_kernel` + Wave 3 分带词表（`3,159` tiles）固定提示 `S=4` **`120.5→123.3`** 后再涨 **`118.0→120.5`（`+2.14%`）** |
| **Muse Glimmer 1.5 (`:8081`) 冷预填充** | **`552.8–560.8 tok/s`** | 无损 `gs=32` `RM=2` + `split_rm2` `uint4` 16B 合并写（Wave 2 将 `65..512` 路由到 `split_rm2<32>`，`ptok=373` `read steps -2.3%`、`ffn -3.3%`、HTTP **`+1.9%`**；Wave 3 `fq4.o` **`40/40`**、`q4x_dflash.o` **`57/57 SCR=0`**，反序预填充持平 `≤ 0.37%`） |
| **Muse Global `Q4_1` / `Q8_0` 注意力 (`@64K`)** | **`2.91×` 解码 / `+30.8%` 预填充** | `v_pk_fma_f16` `Q4_1` + 显式隔离 `mg16` `Q8_0` + 4 级 `128→1K→4K→8K` 1M 分块（`Q4_1` 基础总占 `18.41 GiB`） |
| **Muse ViT-G/14 视觉编码 (`448×448`)** | **`648–814 ms` 加载 · `300 ms` 编码** | 最高 **4096 tok/图** OCR + PNG Alpha + Lanczos-3 + EXIF + 全链融合视觉管线（0-ULP 一致，`0 B` 泄漏） |
| **Muse 混推最大 ITL 抖动** | **`7,270 ms → 567 ms`** | 降幅 **`12.8×`**，中位 ITL `81.8 ms`，纯预填充 0 回归 |
| **Muse 并发换出槽位命中（5.3K tok）** | **`174–280 ms` vs `8.9 s`** | **`32–51×` 提速**（2048-tok 零拷贝回滚 + 上游 `v0.37.1` 非破坏 `slots_read_stream`） |
| **Jev NPU (`:52625`, `d1-omni:2b`) 决策** | **`78–84 ms`** | `flm v1.0.17` 6 模型真机帕累托冠军（`82.6 ms`, `54/56 = 96.4%`, 唯一带音频；对比 `d3:*` `215–1,588 ms`）+ 破坏性命令拦截（`risk=0.95`） |
| **跨模型升级 (`Qwen4 → Muse`, 3.5K tok)** | **`582 ms` vs `5,994 ms`** | 空闲影子预热命中 **`98.6%` KV 缓存**，首字提速 **`10.3×`** |
| **双模型串行切换 (`Q4 ↔ Muse`)** | **实测 `~0 ms` 损失** | Qwen4 TTFT `61–84 ms`，Muse TTFT `644–649 ms` |
| **Qwen4-35B-A3B (`:8080`, `gufo 0.45.0`)** | **`3239.6 / 123.1 tok/s`** | 同温对比 `0.44.0`：9.3K 冷预填充 `2866.0 → 3239.6 tok/s`（**`+13.0%`**，TTFT `3.24 → 2.90 s`），256-tok 解码 `111.6 → 123.1 tok/s`（**`+10.3%`**），短提示 TTFT `124.5 ms`，RSS `1.48 GiB → 933 MiB` |
| **AC 功耗墙 + 降压 (`75/90/93W`, `CO -25`)** | **`+8.3%` Muse 预填充 / `+25.7%` Q4 解码** | 待机静音风扇曲线（`57°C` 仅 `4000 RPM`），CPU 全核 `+16.6%`（`3772 MHz`，32 线程 `5140 MHz` 逐核烤机 0 MCE） |
| **全套同驻物理内存占用** | **`83 / 121.5 GiB`** | 余量 `~37 GiB`，**`Swap = 0 B`**（Qwen4 + Muse `kv_q8` + Jev + 网关 + 桌面） |
| **托盘右键菜单响应延迟** | **`1.52 ms`** | 全后台异步缓存快照，UI 主线程 0 阻塞 |

---

## 仓库目录结构

```text
├── docs/                           # 硬件调优、异构架构、libosmos gfx1151 补丁深度文档
├── examples/                       # 客户端配置模板（pi-models.json.example → ~/.pi/agent/models.json）
├── router/                         # z13-router v2.6.1 智能路由网关 + 39 项自动化边界测试套件
├── services/                       # Qwen4 / Muse / Jev 启动脚本与 portable systemd 单元
├── system/                         # Flow Z13 全套系统配置 (amdgpu/memlock/udev/sysctl/sleep/pwrcfg/60-180Hz)
├── patches/                        # libosmos v0.37.1 gfx1151 优化与混推调度完整统一补丁
├── dashboard/                      # Strix Halo Command Center v8.8.6 (PyQt6 桌面监控与运维中心 + 16 项单元测试)
├── scripts/install.sh              # 模块化一键安装脚本 (--system / --services / --dashboard / --all)
└── THIRD_PARTY_NOTICES.md          # 上游开源项目许可证与版权声明
```

---

## 前置依赖与上游组件

完整部署三模型异构栈前，请先按各自协议安装以下上游运行时与模型权重：

- **`libosmos v0.37.1`**（Muse Glimmer 1.5 推理引擎）：https://github.com/mrsirg97-rgb/libosmos — 克隆 `--branch v0.37.1` 到 `$OPS_DIR/libosmos/osmos-0.37.1`，打上本仓库补丁并用 ROCm 编译（详见 [docs/LIBOSMOS-GFX1151-NOTES.md](docs/LIBOSMOS-GFX1151-NOTES.md)）。
- **`gufo` Docker 运行时（`v0.45.0+`）**（Qwen4-35B-A3B 快车道）：[https://github.com/gufo-org](https://github.com/gufo-org)（`ghcr.io/gufo-org/toolboxes/gufo-runtime:latest`），并将当前用户加入组：`sudo usermod -aG docker,render,video $USER`。
- **FastFlowLM（`flm v1.0.17+`）**（XDNA2 NPU 决策服务）：https://github.com/FastFlowLM/FastFlowLM — 安装后执行 `flm pull d1-omni:2b`（国内可选环境变量 `FLM_USE_MODELSCOPE=1` 或 `--modelscope 1`）。
- **`z13ctl`**（可选，用于华硕 TDP/降压/RGB/`pwrcfg`）：https://github.com/dahui/z13ctl — 运行 `sudo z13ctl setup` 完成免 root 权限配置。
- **模型权重**：自行下载 Qwen4-35B-A3B (`UD-Q4_K_XL` + 可选 `DFlash2` 与 `mmproj-BF16`) 至 `~/models/gufo-models/qwen4-35b-a3b-q4/`；Muse Glimmer 1.5 30B 推荐使用 **Meta 官方原版 INT4 Safetensors**（`INT4/` + `assistant/`）放置于 `~/models/muse-glimmer-1.5-int4/`（启动脚本与控制中心自动优先识别），亦 100% 兼容 GGUF 放置于 `~/models/muse-glimmer-1.5-osmos/`。

---

## 快速部署

```bash
# 0. 安装 Python 与 Qt 运行依赖（Ubuntu 26.04 / Debian）
#    注意：python3-pyqt6.qtsvg 用于渲染矢量图标；Ubuntu 24.04 LTS 的 apt python3-httpx 为 0.26，
#    如需 httpx>=0.27 可在独立 venv 中安装。
sudo apt install -y python3-httpx python3-pyqt6 python3-pyqt6.qtsvg python3-dbus python3-gi

# 1. 克隆仓库
git clone https://github.com/kaka86mm/rog-flow-z13-strix-halo-ai.git
cd rog-flow-z13-strix-halo-ai

# 2. 模块化安装（可先加 --dry-run 预览；仅当内核已启用 resume= 或传入 --force 时才安装 5 分钟休眠配置）
./scripts/install.sh --all

# 3. 将当前用户加入 GPU/Docker 组，并参考 system/etc/default/grub.z13.example 合并内核启动项（32G/64G 机型请按需调小 ttm.pages_limit）后重启
sudo usermod -aG docker,render,video "$USER"
sudo update-grub && sudo reboot

# 4. 重启后：配置 Muse osmos.json（原生 Meta INT4 模板使用相对路径，放好 INT4/ 与 assistant/ 即可零改动启动）、拉取 NPU 模型、启动 Qwen4（自动兼容 UD-Q4_K_XL/ 子目录或平铺目录）并启用用户服务
mkdir -p ~/models/muse-glimmer-1.5-int4
cp ~/gufo-ops/osmos-meta-int4.json.example ~/models/muse-glimmer-1.5-int4/osmos.json
# （如使用 GGUF 包：mkdir -p ~/models/muse-glimmer-1.5-osmos && cp ~/gufo-ops/osmos.json.example ~/models/muse-glimmer-1.5-osmos/osmos.json 并修改权重路径）
flm pull d1-omni:2b
~/gufo-ops/gufo-qwen4.sh
systemctl --user enable --now flm-decision.service osmos-muse-glimmer.service z13-router.service
# 可选（仅 GNOME 桌面）：
systemctl --user enable --now z13-refresh.service

# 5. 回到仓库目录运行网关与控制中心自动化测试
cd rog-flow-z13-strix-halo-ai
./router/tests/test_z13_router.py
python3 ./dashboard/tests/test_dashboard_modules.py

# 6. 将任意 OpenAI 兼容客户端（或复制 examples/pi-models.json.example → ~/.pi/agent/models.json）指向统一网关
curl -s http://127.0.0.1:8082/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"你好，ROG Flow Z13！"}]}'
```

---

## 专题文档

- [ROG Flow Z13 (GZ302EA) Linux 硬件与休眠全套调优手册](docs/Z13-HARDWARE-TUNING.md)
- [异构 AI 栈架构设计、128G 内存账与影子预热原理](docs/AI-STACK-ARCHITECTURE.md)
- [libosmos v0.37.1 gfx1151 内核优化与混推调度补丁说明](docs/LIBOSMOS-GFX1151-NOTES.md)
- [第三方上游组件许可与版权声明](THIRD_PARTY_NOTICES.md)

## 开源协议

MIT License，详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)（保留 `strix-halo-linux-setup`、`libosmos`、`Lucide`、`gufo`、`FastFlowLM`、`z13ctl` 等上游许可声明）。
