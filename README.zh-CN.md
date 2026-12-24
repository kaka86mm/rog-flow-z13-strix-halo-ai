# ROG Flow Z13 (Strix Halo 128G) — 全套 Linux 深度调优与端侧异构 AI 栈

> [English](README.md) | **简体中文**

专为 **华硕 ROG Flow Z13 (GZ302EA — AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` 40 CU / XDNA2 NPU / 128 GiB LPDDR5X-8000)** 打造的完整开源工程套件，包含：
1. **Flow Z13 全套 Linux 硬件与电源/内存优化配置**（内核启动项、amdgpu initramfs、`memlock` 无限制配置、S0i3 深度睡眠 + 5 分钟休眠、防误唤醒 udev、休眠前安全释放 GPU/NPU 守卫、60/180Hz 自动切换、TDP/降压 CLI）
2. **NPU + GPU 异构本地 AI 全家桶与智能网关 `z13-router` v2.6.1**（Jev NPU 80ms 四维路由含思考升级/可选 NSFW 分流/解耦高危护栏 × Qwen4-35B-A3B 快车道 × Muse Glimmer 1.5 30B 1M 上下文深车道 + 毫秒级可抢占影子预热、双后端 OpenAI 全协议归一、独立 `.env` 自动加载与局域网白名单支持）
3. **`libosmos v0.37.0` gfx1151 专项算子、EMA 门控 `15↔31` 节点混合分支树与原生 Meta INT4 补丁集**（完整保留上游 `v0.34–v0.37` 的 **`v0.36.1` 27.9× W4A8 KLD 精度修复（`gs=32`、`mean_KLD=0.000402`）**、**4096-tok 高清视觉 OCR** + PNG Alpha/Lanczos-3/EXIF、4 级 128K+ 预填充与零额外显存 W4A8 草稿模型，并叠加全核 0 溢出无损 `gs=32` `RM=2` W4A8 WMMA + 跨奇偶 VOPD `v_dual_fmac_f32` + `mg_qk_rope_kv_split4`（60W 冷预填充 `506–539 tok/s`，**`kv_q8: true` + `75/90/93W` + `CO -25` 达 `557.0 tok/s`**）、融合 `gs=32` Attention-to-FQ4、ViT-G/14 `Q4_1`/`Q8_0` 多核重排与全链融合、`Prompt Lookup` + **降序概率 CDF 耦合采样 + 自适应 `DraftBackoff` + EMA 门控 `15↔31` 节点代价感知分支树（零额外显存，贪心 31 节点 `80.6 tok/s` `+7.5%` / 采样 `90.1 tok/s` `6.13×`）+ Hybrid Prompt Lookup × DFlash-2 混合树叠加 + 动态 164K 会话短名单**、**4 分片并行交错直读 Meta 原版 INT4 Safetensors 与二进制 Tokenizer 缓存**、2048-tok 零拷贝回滚与 `WAIT_MS=50ms` 快速中止）
4. **Strix Halo Command Center v8.8.3 桌面控制中心**（PyQt6 托盘 + `--show` 直启模式 + 明暗自适应 + 中英文实时切换 + 可选运维工具未安装自动隐藏 + 网关/模型监控与独立电池 AI 守卫）

---

## 整体架构

与其在 128G 统一内存里只跑单个大模型、或者让两个 GPU 模型互相抢 225 GB/s 内存总线，本方案让 **3 个能力互补的模型同驻内存（开启 `kv_q8: true` 实测总占 `~83 / 121.5 GiB`，剩余 `~37 GiB`，`Swap = 0 B`）**，通过统一的 OpenAI 兼容入口 `http://127.0.0.1:8082/v1` 对外服务：

```mermaid
flowchart LR
    Client["OpenAI 客户端 / IDE / Agent\nhttp://127.0.0.1:8082/v1 (model: auto)"]
    Router["Z13 智能路由网关 (:8082)\n跨卡互斥门控 · 会话粘性 · 影子预热"]
    Jev["System 1: XDNA2 NPU (:52625)\nFastFlowLM d1-omni:2b\n~80ms · 0 输出 token"]
    Q4["System 2 快车道 (:8080)\nQwen4-35B-A3B MoE (仅 3B 激活)\nUD-Q4_K_XL + DFlash2 · 256K 上下文"]
    Muse["System 2 深车道 (:8081)\nMuse Glimmer 1.5 30B Dense\nW4A8 FQ4 + DFlash-2 + ViT-G/14 · 1M 上下文"]
    CC["Strix Halo Command Center v8.8.3\nPyQt6 托盘 · 实时监控 · 一键运维"]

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
| **Muse Glimmer 1.5 (`:8081`) 原生 Meta INT4** | **`5.44–5.68 s` 冷启 · `27.7 GiB` (`kv_q8`)** | `libosmos v0.37.0`：4 分片并行直读 Meta `fractional_q4` + **`27.9×` W4A8 KLD 修复**（`mean_KLD=0.000402`, `gs=32`）+ **`kv_q8: true` `Q8_0` Global KV**（仅 `+2.84 GiB` 换 **`15.6×` Global KV 精度**，1M ctx）+ 4096-tok OCR |
| **Muse Glimmer 1.5 (`:8081`) 单流解码** | **`48.0–90.1 tok/s`** | **EMA 门控 `15↔31` 节点代价感知分支树** + **Hybrid Prompt Lookup × DFlash-2 混合树**（零额外显存）+ 降序概率 CDF 耦合 + 动态 164K 短名单（`code_greedy kv_q8` `48.0 tok/s` @75W 降压，`code_sampled T=1.0` `59.0 tok/s`，`code_edit` `165–171 tok/s`，`structured_json` `183.1 tok/s`，`test_mg_dflash_gpu` 31 节点贪心 `80.6` / 采样 `90.1 tok/s`，全路 0-ULP 逐 bit 一致） |
| **Muse Glimmer 1.5 (`:8081`) 四路并发** | **`122.8–135.8 tok/s`** | `osmos-serve` `S=4` 批处理（`gs=32` W4A8 FQ4，原生 Meta INT4 `135.84` vs GGUF `122.8`，0-ULP 贪心一致） |
| **Muse Glimmer 1.5 (`:8081`) 冷预填充** | **`506–557 tok/s`** | 无损 `gs=32` **`RM=2` WMMA + 跨奇偶 VOPD FMA**（60W 默认 `506–539 tok/s`；**`kv_q8: true` + `75/90/93W` + `CO -25`** 13.2K 冷预填充 **`557.0 tok/s` / `23.70 s`**，`fq4.o` 全 25 核 `SCR=0`） |
| **Muse Global `Q4_1` / `Q8_0` 注意力 (`@64K`)** | **`2.91×` 解码 / `+30.8%` 预填充** | `v_pk_fma_f16` `Q4_1` + 显式隔离 `mg16` `Q8_0` + 4 级 `128→1K→4K→8K` 1M 分块（`Q4_1` 基础总占 `18.41 GiB`） |
| **Muse ViT-G/14 视觉编码 (`448×448`)** | **`648–814 ms` 加载 · `300 ms` 编码** | 最高 **4096 tok/图** OCR + PNG Alpha + Lanczos-3 + EXIF + 全链融合视觉管线（0-ULP 一致，`0 B` 泄漏） |
| **Muse 混推最大 ITL 抖动** | **`7,270 ms → 567 ms`** | 降幅 **`12.8×`**，中位 ITL `81.8 ms`，纯预填充 0 回归 |
| **Muse 并发换出槽位命中（5.3K tok）** | **`174–280 ms` vs `8.9 s`** | **`32–51×` 提速**（2048-tok 零拷贝回滚 + 非破坏 `slots_read_stream` + 4 路 64-bit `fast_hash64`） |
| **Jev NPU (`:52625`, `d1-omni:2b`) 决策** | **`78–84 ms`** | `flm v1.0.17` 6 模型真机帕累托冠军（`82.6 ms`, `54/56 = 96.4%`, 唯一带音频；对比 `d3:*` `215–1,588 ms`）+ 破坏性命令拦截（`risk=0.95`） |
| **跨模型升级 (`Qwen4 → Muse`, 3.5K tok)** | **`582 ms` vs `5,994 ms`** | 空闲影子预热命中 **`98.6%` KV 缓存**，首字提速 **`10.3×`** |
| **双模型串行切换 (`Q4 ↔ Muse`)** | **实测 `~0 ms` 损失** | Qwen4 TTFT `61–84 ms`，Muse TTFT `644–649 ms` |
| **AC 功耗墙 + 降压 (`75/90/93W`, `CO -25`)** | **`+8.3%` Muse 预填充 / `+25.7%` Q4 解码** | 待机静音风扇曲线（`57°C` 仅 `4000 RPM`），Qwen4 6K `2928 / 121.3 tok/s`，CPU 全核 `+16.6%`（`3772 MHz`，32 线程 `5140 MHz` 逐核烤机 0 MCE） |
| **全套同驻物理内存占用** | **`83 / 121.5 GiB`** | 余量 `~37 GiB`，**`Swap = 0 B`**（Qwen4 + Muse `kv_q8` + Jev + 网关 + 桌面） |
| **托盘右键菜单响应延迟** | **`1.52 ms`** | 全后台异步缓存快照，UI 主线程 0 阻塞 |

---

## 仓库目录结构

```text
├── docs/                           # 硬件调优、异构架构、libosmos gfx1151 补丁深度文档
├── examples/                       # 客户端配置模板（pi-models.json.example → ~/.pi/agent/models.json）
├── router/                         # z13-router v2.6.1 智能路由网关 + 38 项自动化边界测试套件
├── services/                       # Qwen4 / Muse / Jev 启动脚本与 portable systemd 单元
├── system/                         # Flow Z13 全套系统配置 (amdgpu/memlock/udev/sysctl/sleep/pwrcfg/60-180Hz)
├── patches/                        # libosmos v0.37.0 gfx1151 优化与混推调度完整统一补丁
├── dashboard/                      # Strix Halo Command Center v8.8.3 (PyQt6 桌面监控与运维中心 + 单元测试)
├── scripts/install.sh              # 模块化一键安装脚本 (--system / --services / --dashboard / --all)
└── THIRD_PARTY_NOTICES.md          # 上游开源项目许可证与版权声明
```

---

## 前置依赖与上游组件

完整部署三模型异构栈前，请先按各自协议安装以下上游运行时与模型权重：

- **`libosmos v0.37.0`**（Muse Glimmer 1.5 推理引擎）：https://github.com/mrsirg97-rgb/libosmos — 克隆 `--branch v0.37.0` 到 `$OPS_DIR/libosmos/osmos-0.37.0`，打上本仓库补丁并用 ROCm 编译（详见 [docs/LIBOSMOS-GFX1151-NOTES.md](docs/LIBOSMOS-GFX1151-NOTES.md)）。
- **`gufo` Docker 运行时（`v0.44.0+`）**（Qwen4-35B-A3B 快车道）：[https://github.com/gufo-org](https://github.com/gufo-org)（`ghcr.io/gufo-org/toolboxes/gufo-runtime:latest`），并将当前用户加入组：`sudo usermod -aG docker,render,video $USER`。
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
- [libosmos v0.37.0 gfx1151 内核优化与混推调度补丁说明](docs/LIBOSMOS-GFX1151-NOTES.md)
- [第三方上游组件许可与版权声明](THIRD_PARTY_NOTICES.md)

## 开源协议

MIT License，详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)（保留 `strix-halo-linux-setup`、`libosmos`、`Lucide`、`gufo`、`FastFlowLM`、`z13ctl` 等上游许可声明）。
