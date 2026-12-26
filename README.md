# ROG Flow Z13 (Strix Halo 128GB) — Full Linux Tuning & Heterogeneous Local AI Stack

> **English** | [简体中文](README.zh-CN.md)

A production-tested, end-to-end **Linux hardware optimization kit**, **heterogeneous NPU + GPU local AI inference stack**, **gfx1151 ROCm/HIP kernel & mixed-scheduler patchset**, and **PyQt6 desktop Command Center** built specifically for the **ASUS ROG Flow Z13 (GZ302EA — AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` 40 CUs / XDNA2 NPU / 128 GiB LPDDR5X-8000)**.

---

## Architecture Overview

Rather than running a single oversized model or letting two GPU models fight over the 225 GB/s unified memory bus, this stack keeps **3 complementary models co-resident in 121.5 GiB unified memory (`~83 GiB` used with `kv_q8: true`, `~37 GiB` free, `Swap = 0 B`)** behind one OpenAI-compatible gateway (`127.0.0.1:8082`):

```mermaid
flowchart LR
    Client["OpenAI Client / IDE / Agent<br/>http://127.0.0.1:8082/v1 (model: auto)"]
    Router["Z13 Smart Router (:8082)<br/>GpuGate · Session Affinity · Shadow Warmup"]
    Jev["System 1: XDNA2 NPU (:52625)<br/>FastFlowLM d1-omni:2b<br/>~80ms · 0 output tokens"]
    Q4["System 2 Fast Lane (:8080)<br/>Qwen4-35B-A3B MoE (3B active)<br/>UD-Q4_K_XL + DFlash2 · 256K ctx"]
    Muse["System 2 Deep Lane (:8081)<br/>Muse Glimmer 1.5 30B Dense<br/>W4A8 FQ4 + DFlash-2 + ViT-G/14 · 1M ctx"]
    CC["Strix Halo Command Center v8.8.6<br/>PyQt6 Tray · Live Telemetry · Ops"]

    Client --> Router
    Router <-->|"80ms route / thinking / guardrail"| Jev
    Router -->|"Fast Q&A / routine code"| Q4
    Router -->|"Deep reasoning / 1M ctx / vision"| Muse
    Router -.->|"Idle async Shadow Prefix Warmup"| Muse
    CC -.->|"Monitor / Start / Stop / Policy"| Router
    CC -.-> Q4
    CC -.-> Muse
    CC -.-> Jev
```

---

## Verified Live Benchmarks (ROG Flow Z13 GZ302EA, Ubuntu 26.04, Kernel 7.0)

| Metric | Measured Result | Notes |
|---|---:|---|
| **Muse Glimmer 1.5 (`:8081`) Native Meta INT4** | **`5.4–5.7 s` boot · `27.7 GiB` (`kv_q8`)** | `libosmos v0.37.1`: 4-shard parallel Meta `fractional_q4` loader + **`27.9×` W4A8 KLD fix** (`mean_KLD=0.000402`, `gs=32`) + **`kv_q8: true` `Q8_0` Global KV** (`+2.84 GiB` for **`15.6×` lower Global KV KLD** `0.000526`, 1M ctx) + 4096-tok Vision OCR + per-token SSE (`0.98` ratio) + `cache_prompt: false` |
| **Muse Glimmer 1.5 (`:8081`) Decode (Single)** | **`60.0–102.3+ tok/s`** | **`v0.37.1` + `m16` `14 waves/SIMD` (`103 VGPR`)** + union-LDS `float4` stores + EMA-gated `15↔31`-node hybrid tree (`json_reason` `49.8 → 60.0 tok/s` **`+20.5%`**, `zh_prose` `59.7 → 70.6 tok/s` **`+18.3%`**, `code_edit` `102.3 tok/s`); Wave 3 Contextual Band Shortlist (`-75.6%` draft `lm_head` tiles, **`-1.84–2.23 ms`** draft) added **`+1.52–2.41%`** fixed-prompt decode (`code_edit` `92.8→95.0`, `json_reason` `50.6→51.4`, `zh_prose` `58.4→59.9`) |
| **Muse Glimmer 1.5 (`:8081`) Decode (4-Lane)** | **`154.1 agg tok/s`** | Batched `S=4` 3-run avg (`[154.0, 158.3, 149.9]`, `muse S=3..4 cum=0.30`, **`+6.9%`** vs `v0.37.0`'s `144.2`, **`+10.8%`** vs upstream `0.001` default `139.1`, 0-ULP exact); Wave 2 `512T select_lanes_kernel` + Wave 3 band shortlist (`3,159` tiles) lifted fixed-prompt `S=4` **`120.5→123.3`** then **`118.0→120.5` (`+2.14%`)** |
| **Muse Glimmer 1.5 (`:8081`) Cold Prefill** | **`552.8–560.8 tok/s`** | Lossless `gs=32` `RM=2` WMMA + `split_rm2` `uint4` 16B coalesced stores (Wave 2 routed `65..512 → split_rm2<32>`: `ptok=373` `read steps -2.3%`, `ffn -3.3%`, HTTP `542.7 → 552.8 tok/s +1.9%`; Wave 3 `fq4.o` **`40/40`** & `q4x_dflash.o` **`57/57 SCR=0`**, reverse-order prefill tie `≤ 0.37%`) |
| **Muse Global `Q4_1` / `Q8_0` Attention (`@64K`)** | **`2.91×` decode / `+30.8%` prefill** | Packed `v_pk_fma_f16` `Q4_1` + scoped `mg16` `Q8_0` + 4-tier `128→1K→4K→8K` 1M chunking (`18.41 GiB` base `Q4_1` held) |
| **Muse ViT-G/14 Vision Encode (`448×448`)** | **`648–814 ms` load · `300 ms` encode** | Up to **4096 tok/image** OCR + PNG alpha + Lanczos-3 + EXIF + fused `Q4_1`/`Q8_0` ViT pipeline (0-ULP exact, `0 B` leaked) |
| **Muse Mixed Prefill+Decode Max ITL** | **`7,270 ms → 567 ms`** | **`12.8×` reduction**, median ITL `81.8 ms`, 0% pure prefill regression |
| **Muse Concurrent Evicted Slot Hit (5.3K tok)** | **`174–280 ms` vs `8.9 s`** | **`32–51×` faster** via upstream `v0.37.1` non-destructive `slots_read_stream` & 2048-tok zero-copy rollback |
| **Jev NPU (`:52625`, `d1-omni:2b`) Routing** | **`78–84 ms`** | Live 6-model `flm v1.0.17` Pareto winner (`82.6 ms`, `54/56 = 96.4%`, audio-capable vs `d3:*` `215–1,588 ms`) + destructive guardrail (`0.95` risk, `0` out tok) |
| **Cross-Model Escalation (`Qwen4 → Muse`, 3.5K tok)** | **`582 ms` vs `5,994 ms`** | **`10.3×` faster TTFT** via idle Shadow Prefix Warmup (`98.6%` KV hit) |
| **Serial Model Switching (`Q4 ↔ Muse`)** | **`~0 ms` penalty** | Qwen4 `61–84 ms` TTFT, Muse `644–649 ms` TTFT (both resident in GTT) |
| **Qwen4-35B-A3B (`:8080`, `gufo 0.45.0`)** | **`3239.6 / 123.1 tok/s`** | Equal-thermal vs `0.44.0`: 9.3K cold prefill `2866.0 → 3239.6 tok/s` (**`+13.0%`**, TTFT `3.24 → 2.90 s`), 256-tok decode `111.6 → 123.1 tok/s` (**`+10.3%`**), short TTFT `124.5 ms`, RSS `1.48 GiB → 933 MiB` |
| **Tuned AC TDP + CO (`75/90/93W`, `CO -25`)** | **`+8.3%` Muse pp / `+25.7%` Q4 dec** | Quiet-at-idle custom fan (`4000 RPM` @ `57°C`), CPU `+16.6%` (`3772 MHz` all-core, `5140 MHz` SC CoreCycler `0` MCE) |
| **Full Stack Co-Residency Memory** | **`83 / 121.5 GiB`** | `~37 GiB` free, **`Swap: 0 B`** (Qwen4 + Muse `kv_q8` + Jev + Router + Desktop) |
| **Command Center Tray Menu Latency** | **`1.52 ms`** | Zero blocking I/O on UI thread (`setup_menu` reads async cache snapshots) |

---

## What's Included

### 1. ROG Flow Z13 (GZ302EA) Linux Hardware Optimizations (`system/`)
- **Unified Memory, Memlock & GPU (`system/etc/modprobe.d/amdgpu.conf`, `system/etc/default/grub.z13.example`, `system/etc/systemd/user.conf.d/99-memlock.conf`, `system/etc/security/limits.d/99-flm-memlock.conf`)**:
  - `ttm.pages_limit=32505856` unlocks ~124 GiB GTT on 128GB Z13 models (scale down for 32GB/64GB units).
  - `amd_pstate=active`, `amdgpu.dcdebugmask=0x600` (fixes 180Hz PSR stutter), `kho=off`.
  - `abmlevel=0`, `sg_display=0`, `cwsr_enable=0` (applied into initramfs via `update-initramfs -u`), plus `LimitMEMLOCK=infinity` configs for `systemd --user` ROCm/XDNA2 services and the **S0i3 deep-sleep pitfall fix** (do NOT clear `PP_GFXOFF_MASK` via `ppfeaturemask=0xffff7fff`).
- **Rock-Solid Suspend & 5-Min Hibernate (`system/sbin/gz302-reset`, `system/sbin/llm-sleep-guard`, `system/etc/udev/rules.d/90-z13-wakeup.rules`, `system/etc/systemd/sleep.conf.d/99-z13.conf`)**:
  - Stops `z13-router` → `osmos-muse-glimmer` → `flm-decision` → `gufo-flashnext` cleanly *before* `sleep.target` (preventing ROCm KFD/GTT hangs) and restores in reverse order after wake.
  - Disables spurious I2C touchscreen/sensor/lightbar/NHI/USB4 wakeups and safely unbinds/rebinds ASUS HID + GL9755 SD reader (`sdhci-pci`).
- **Power, Undervolt & 60/180Hz Refresh Automation (`system/bin/pwrcfg`, `system/bin/z13-refresh-switcher.py`)**:
  - `pwrcfg` CLI presets (`28W` emergency up to `80/92/93W` max) + Curve Optimizer undervolt + fan curve control via `z13ctl`.
  - Automatic `60Hz` (battery) / `180Hz` (AC) panel switcher via Mutter D-Bus + UPower.
- **Memory Swappiness (`system/etc/sysctl.d/99-z13-memory.conf`)**: `vm.swappiness = 10` to keep resident LLM pages out of swap.

### 2. Heterogeneous Smart Router Gateway (`router/`)
- **`router/z13-router.py` (v2.6.1)**: Zero-framework, thread-safe OpenAI-compatible proxy (`127.0.0.1:8082`) with:
  - ~80 ms 4-signal XDNA2 NPU routing (`qwen4_fast` vs `muse_deep` at fair `0.50` boundary + `needs_thinking` joint escalation + opt-in `Z13_ROUTE_NSFW_TO_MUSE=1` Muse routing with `effort=low` & clean topic-pivot re-escalation + decoupled `is_destructive` guardrail).
  - **Preemptible Idle Shadow Prefix Warmup (`Qwen4 → Muse`)**: Captures raw TCP socket prior to `Connection: close` detachment, aborts live `osmos-api` (`REPLY_WAIT_MS=50`) prefill within `~320 ms` on foreground arrival without falsely marking warmed or colliding on the GPU bus; dual CoT prefix-hash validation (`include_reasoning=True/False`) + `first_msg_sig` continuity checks and per-session locked `reasoning_effort`.
  - **Full Dual-Backend OpenAI Protocol Parity & Slow-Client Isolation**: Normalizes `developer` role, `max_completion_tokens`, `reasoning_effort: "off" -> "none"`, and `input_text`/`input_image` for Qwen4; sanitizes `max_tokens: null`/`<=0`, `seed: -1`, `stop`, penalties, `tool_choice`, `thinking`, and `chat_template_kwargs` across `auto`, failover, and explicit Muse; dynamically registers custom `Z13_QWEN4_MODEL`/`Z13_MUSE_MODEL`; detects in-band SSE `{"error": ...}`; releases `GpuGate` before slow non-streaming writes & commits session state before final response flush.
  - **Same-Backend-Parallel / Cross-Backend-Exclusive `GpuGate`**: Preserves `S=4` Muse & `S=3` Qwen4 batching with strict backend alternation fairness and zero 8080/8081 LPDDR5X bus collisions.
  - Standalone `Z13_ENV_FILE` autoload, automatic `ConnectError` failover retry, 64 MiB request cap (`413`), bounded header/body timeouts & concurrency guard (`128`), hardened chunked POST & strict `NaN`/`Inf` validation, DNS-rebinding `Host` protection (`403` on foreign Host when listening on loopback; opt-in LAN via `Z13_HOST=0.0.0.0` + `Z13_ALLOWED_HOSTS` + `Z13_ADMIN_TOKEN` bearer auth for remote `/admin/*`, `/stats`, `/metrics`) + localhost-only `Origin` CORS (`403` on cross-origin loopback POSTs), Prometheus `/metrics`, and live `POST /admin/config` persistence.
  - Automated unit + integration test suites (`router/tests/test_z13_router.py`), plus client setup template (`examples/pi-models.json.example` → `~/.pi/agent/models.json`).

### 3. `libosmos v0.37.1` gfx1151 Optimization Patchset (`patches/`)
- **`patches/libosmos-0.37.1-gfx1151-muse-glimmer.patch`**: Exact clean unified diff against upstream **`libosmos v0.37.1`** (`ec56a64`), preserving **`v0.37.1`** (`RN==2` 12-wave + `uint4` epilogue, burst GEN coalescing, `cache_prompt: false`, per-token SSE burst streaming `0.14 → 0.98`, `auto_stream_ngram`, GCC 15 safety fixes), **`v0.36.1`'s 27.9× W4A8 KLD accuracy fix** (`gs=32` + quantized integer `xsum`, `mean_KLD=0.000402`), **4096-token Vision OCR**, and **4-tier 128K+ prefill** while adding:
  - Zero-spill (**`fq4.o` `40/40 SCR=0`, `q4x_dflash.o` `57/57 SCR=0`**) lossless `gs=32` W4A8 FQ4 WMMA + BLDS kernels: `fq4_wmma_blds_m16_kernel` deferred `d0..dm1` + zero-extra-LDS union-LDS `float4` coalesced stores (`120 → 103 VGPR`, **`14 waves/SIMD`**), `fq4_gate_up_swiglu_split_rm2<32>` register-shuffled `uint4` 16-byte coalesced stores (`192 VGPR, 18992 LDS`, also enabled for `n ∈ [65, 512]`: **`ffn -3.3%`, `read steps -2.3%`** on `ptok=373`), `RM=2` cross-parity VOPD FMA, 4-CTA/token `mg_qk_rope_kv_split4` (`8≤n≤32`), and Muse `S=3..4` `cum_min=0.30` threshold (`154.1 agg tok/s` `S=4`).
  - Wave 2 & Wave 3 draft/tree optimizations: 16-warp `512T` coalesced `select_lanes_kernel` with LDS sampling scratch (`VGPR 243 → 67–72`, **`SCR 272 → 0`**), `512T` coalesced `tree_scores_kernel` (`SCR=0`, 0-ULP exact), `fa_mg16_tree_kernel` `s_td` + 4-case `q_pair` switch + `if constexpr (SWA)` (`NW=8` `6/6 SCR=0`, `NW=16` `SCR 288 → 8–32 B`, `attn_core.o` spills **`97 → 91`**), and **Contextual Band Draft Shortlist** (`OSMOS_DF_BAND_TILES=32`, `BAND_DELTA=8.0`, `BASE=32768`; draft `lm_head` tiles **`10,374 → 2,532` S=1 / `3,159` S=4, `-75.6%`**, `dflash draft -1.84–2.23 ms`, fixed-prompt decode **`+1.52–2.41%`**, `0` extra host syncs, 0-ULP target lossless).
  - Packed `v_pk_fma_f16` `Q4_1` + explicitly-scoped `mg16` `Q8_0` (keeping MiniCPM5 on `dec16`), 2-wave `fa_mg16_one` (`2.91×` @64K), 16-wave cooperative SWA & Global prefill (`+23–31%` @64K), 4-tier `128→1K→4K→8K` 1M chunking (`18.41 GiB` base `Q4_1` held), and 16-wave `pv_accum16_masked` on `attn_df16`.
  - Fused `fq4_mat_softcap` LM-head (`-25.8 MiB/verify`, `n<=64`), single-pass `q4x_df_topk_fast_prob` (`0` spilling kernels in `q4x_dflash.o`), load-time lossless `Q8_0` DFlash-2 `conv_proj` (`-99 MiB`), `2048`-tok drafter ring rollback parity, and `ViT-G/14` full-pipeline fused `Q4_1`/`Q8_0` QK+2D-RoPE / V-tile / `ffn_up+GELU` / `attn_out+res` / `ffn_down+res` (`275.3 ms` `448×448`, `-20.4%`, 0-ULP exact).
  - Mixed prefill+decode dynamic 256-token chunking (`12.8×` max ITL drop, mixed interleaving regression test), **2048-token zero-copy rollback** (with `prompt_end` & stale `ctx_bits` safety), upstream `v0.37.1` non-destructive `slots_read_stream`/`slots_pin` (`32–51×` faster concurrent evicted-slot hits), `REPLY_WAIT_MS=50` fast cancel, and `osmos-api`/ATEM parser hardening (mid-conversation `developer` role, untyped & `Optional[Model]` MCP JSON schemas, generic `to=tool`).
  - **Gufo-Inspired Hybrid Decode, EMA-Gated `15↔31`-Node Adaptive Hybrid Tree & Native Meta Original INT4 Safetensors**: Direct 4-shard parallel interleaved Meta `fractional_q4` Safetensors + `assistant/` DFlash-2 + Shard-4 ViT-G/14 + stat+`fast_hash64`-validated binary tokenizer cache (`5.44–5.68 s` cold boot `-37.8%`, `803 ms` ViT load, `27.7 GiB` with `kv_q8: true` / `24.9 GiB` with `kv_q8: false` at 1M-ctx, zero re-quantization drift, 100% GGUF backward-compatible); backported `libosmos v0.35.1` 0-ULP WMMA/attention hardening; zero-GPU-cost **Prompt Lookup** + **Hybrid Prompt Lookup × DFlash-2 Tree overlay** (`pl_overlay_tree`, 6..15-token historical matches overlaid at `0 ms` GPU cost); **exact descending-probability CDF sampler** + adaptive `DraftBackoff`; **EMA-gated `15↔31`-node cost-aware adaptive branching tree** (`fa_mg16_tree_kernel` 1–2 `MgTreeSlice` passes at `13,328 B` LDS, `SCR=0` `NW=8` / `8–32 B` `NW=16` + single-launch `mg_compact_kv_taps`, `OSMOS_TREE_EMA_GATE=4.5`, calibrated `T=1.0` `OSMOS_TREE_BIG_RATIO=1.165`, `0` extra VRAM, `80.6` greedy 31-node `+7.5%` / `90.1 tok/s` T=0.7, 100% SHA-256 / 0-ULP exact); **dynamic 32K contextual-band FQ4 tile shortlist** (`164K` fallback when `OSMOS_DF_BAND_TILES=0`) + drafter micro-fusions (`fq4_df_conv_quant` + paired K/V seeding, `9.6–10.5 ms` draft); and **fused decode/verify Attention-to-FQ4**.

### 4. Strix Halo Command Center v8.8.6 (`dashboard/`)
- Adaptive Light/Dark + Bilingual (**English / 简体中文**) PyQt6 tray app & dashboard (`--show` flag opens the window directly without AppIndicator), supervised by **`services/systemd/user/strix-halo-dashboard.service`** (installed & rendered by `scripts/install.sh --dashboard`) with atomic `fcntl.flock` single-instance locking, bounded SVG icon caching, memoized `_set_pill` / `_set_btn_style`, persistent 1-worker `ThreadPoolExecutor`, scrollable AI & Ops view, optional **MiniSkydive-Z13** card (auto-hidden when uninstalled), and explicit menu child cleanup (`~140 MiB` steady RSS vs `997 MiB` previously):
  - Converged top-level tray menu (`Hardware & Power`, `AI Stack & Router`, `Network & System`) with **`1.52 ms`** zero-blocking menu open; optional Clash / NodeBabyLink integrations auto-hide cleanly when not installed on your machine.
  - Hardware page: asus-armoury TDP profiles, CPU Curve Optimizer undervolt, battery charge limit, 60/180Hz toggle (GNOME Mutter), RGB control, custom fan curve.
  - AI & Ops page + Maintenance Center: live telemetry for **Z13 Router (`:8082`)**, **Muse Glimmer 1.5 (`:8081`, Prometheus `/metrics`)**, **Qwen4-35B (`:8080`, `gufo`)**, **Jev NPU (`:52625`, FastFlowLM)**, and systemd services — plus live policy toggles, one-click self-tests, and independent battery AI guard.

---

## Repository Structure

```text
├── docs/                           # Hardware tuning, AI stack architecture, libosmos gfx1151 notes
├── examples/                       # Client config templates (e.g. pi-models.json.example -> ~/.pi/agent/models.json)
├── router/                         # z13-router v2.6.1 smart gateway + 39 integration test suites
├── services/                       # Qwen4 / Muse / Jev launch scripts & portable systemd units
├── system/                         # Flow Z13 system configs (amdgpu/memlock/udev/sysctl/sleep/pwrcfg/60-180Hz)
├── patches/                        # libosmos v0.37.1 gfx1151 optimization & mixed-scheduler patch
├── dashboard/                      # Strix Halo Command Center v8.8.6 (PyQt6 tray, telemetry & ops + 16 unit tests)
├── scripts/install.sh              # Modular installer (--system / --services / --dashboard / --all)
└── THIRD_PARTY_NOTICES.md          # Preserved MIT / Apache-2.0 / ISC upstream attributions
```

---

## Upstream Prerequisites

Install these external runtimes separately under their own licenses before starting the full 3-model stack:

- **`libosmos v0.37.1`** (Muse Glimmer 1.5 engine): https://github.com/mrsirg97-rgb/libosmos — clone `--branch v0.37.1` into `$OPS_DIR/libosmos/osmos-0.37.1`, apply `patches/libosmos-0.37.1-gfx1151-muse-glimmer.patch`, and build with ROCm (see [docs/LIBOSMOS-GFX1151-NOTES.md](docs/LIBOSMOS-GFX1151-NOTES.md)).
- **`gufo` Docker runtime (`v0.45.0+`)** (Qwen4-35B-A3B fast lane): https://github.com/gufo-org (`ghcr.io/gufo-org/toolboxes/gufo-runtime:latest`) + Docker (`sudo usermod -aG docker,render,video $USER`).
- **FastFlowLM (`flm v1.0.17+`)** (XDNA2 NPU Jev router): https://github.com/FastFlowLM/FastFlowLM — then run `flm pull d1-omni:2b`.
- **`z13ctl`** (optional, for ASUS TDP/undervolt/RGB/`pwrcfg`): https://github.com/dahui/z13ctl — run `sudo z13ctl setup` for non-root hardware access.
- **Model weights** (download separately): Qwen4-35B-A3B (`UD-Q4_K_XL` + optional `DFlash2` & `mmproj-BF16`) into `~/models/gufo-models/qwen4-35b-a3b-q4/`, and Muse Glimmer 1.5 30B either as **Meta Official INT4 Safetensors** (`INT4/` + `assistant/`) into `~/models/muse-glimmer-1.5-int4/` *(recommended, auto-preferred)* or as GGUFs (`Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf` + `dflash-...` + `mmproj-...`) into `~/models/muse-glimmer-1.5-osmos/`.

---

## Quick Start

```bash
# 0. Install Python & Qt prerequisites (Ubuntu 26.04 / Debian)
#    Note: python3-pyqt6.qtsvg is required for vector icons; on Ubuntu 24.04 LTS,
#    apt python3-httpx is 0.26 (install httpx>=0.27 in a venv if needed).
sudo apt install -y python3-httpx python3-pyqt6 python3-pyqt6.qtsvg python3-dbus python3-gi

# 1. Clone the repository
git clone https://github.com/kaka86mm/rog-flow-z13-strix-halo-ai.git
cd rog-flow-z13-strix-halo-ai

# 2. Install Z13 hardware/memlock/sleep optimizations, AI scripts, and Command Center
#    (Add --dry-run to preview first; 5-min hibernate sleep.conf is only installed if resume= is active or --force is passed.)
./scripts/install.sh --all

# 3. Add your user to GPU/Docker groups, merge GRUB flags from system/etc/default/grub.z13.example
#    (scale ttm.pages_limit for 32/64GB units), then reboot so group memberships & TTM limits take effect
sudo usermod -aG docker,render,video "$USER"
sudo update-grub && sudo reboot

# 4. After reboot: configure Muse (auto-prefers Native Meta INT4; relative paths work out of the box when INT4/ & assistant/ live here),
#    pull the NPU model, launch Qwen4 (accepts either UD-Q4_K_XL/ subdir or flat folder), and enable user services
mkdir -p ~/models/muse-glimmer-1.5-int4
cp ~/gufo-ops/osmos-meta-int4.json.example ~/models/muse-glimmer-1.5-int4/osmos.json
# (Or for GGUF pack: mkdir -p ~/models/muse-glimmer-1.5-osmos && cp ~/gufo-ops/osmos.json.example ~/models/muse-glimmer-1.5-osmos/osmos.json and edit paths)
flm pull d1-omni:2b
~/gufo-ops/gufo-qwen4.sh
systemctl --user enable --now flm-decision.service osmos-muse-glimmer.service z13-router.service
# Optional (GNOME only):
systemctl --user enable --now z13-refresh.service

# 5. Run the router & dashboard automated test suites from the repo directory
cd rog-flow-z13-strix-halo-ai
./router/tests/test_z13_router.py
python3 ./dashboard/tests/test_dashboard_modules.py

# 6. Point any OpenAI-compatible client (or copy examples/pi-models.json.example -> ~/.pi/agent/models.json) at :8082
curl -s http://127.0.0.1:8082/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello from Z13!"}]}'
```

---

## Deep-Dive Documentation

- [ROG Flow Z13 (GZ302EA) Hardware & Linux Tuning Guide](docs/Z13-HARDWARE-TUNING.md)
- [Heterogeneous AI Stack Architecture & 128GB Memory Budget](docs/AI-STACK-ARCHITECTURE.md)
- [libosmos v0.37.1 gfx1151 Optimization & Patch Notes](docs/LIBOSMOS-GFX1151-NOTES.md)
- [Third-Party Notices & Upstream Licenses](THIRD_PARTY_NOTICES.md)

## License

MIT — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for preserved upstream notices (`strix-halo-linux-setup`, `libosmos`, `Lucide`, `gufo`, `FastFlowLM`, `z13ctl`).
