# ROG Flow Z13 (Strix Halo 128GB) — Full Linux Tuning & Heterogeneous Local AI Stack

> **English** | [简体中文](README.zh-CN.md)

A production-tested, end-to-end **Linux hardware optimization kit**, **heterogeneous NPU + GPU local AI inference stack**, **gfx1151 ROCm/HIP kernel & mixed-scheduler patchset**, and **PyQt6 desktop Command Center** built specifically for the **ASUS ROG Flow Z13 (GZ302EA — AMD Ryzen AI Max+ 395 / Radeon 8060S `gfx1151` 40 CUs / XDNA2 NPU / 128 GiB LPDDR5X-8000)**.

---

## Architecture Overview

Rather than running a single oversized model or letting two GPU models fight over the 225 GB/s unified memory bus, this stack keeps **3 complementary models co-resident in 121.5 GiB unified memory (`~80 GiB` used, `40 GiB` free, `Swap = 0 B`)** behind one OpenAI-compatible gateway (`127.0.0.1:8082`):

```mermaid
flowchart LR
    Client["OpenAI Client / IDE / Agent\nhttp://127.0.0.1:8082/v1 (model: auto)"]
    Router["Z13 Smart Router (:8082)\nGpuGate · Session Affinity · Shadow Warmup"]
    Jev["System 1: XDNA2 NPU (:52625)\nFastFlowLM d1-omni:2b\n~80ms · 0 output tokens"]
    Q4["System 2 Fast Lane (:8080)\nQwen4-35B-A3B MoE (3B active)\nUD-Q4_K_XL + DFlash2 · 256K ctx"]
    Muse["System 2 Deep Lane (:8081)\nMuse Glimmer 1.5 30B Dense\nW4A8 FQ4 + DFlash-2 + ViT-G/14 · 1M ctx"]
    CC["Strix Halo Command Center v8.8.2\nPyQt6 Tray · Live Telemetry · Ops"]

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
| **Muse Glimmer 1.5 (`:8081`) Decode (Single)** | **`76.7 tok/s`** | DFlash-2 (`avg=6.35` tok/rnd, `Q8_0` `conv_proj` `12.31 ms`, `M=16` verify `70.1–71.1 ms`, fused softcap) |
| **Muse Glimmer 1.5 (`:8081`) Decode (4-Lane)** | **`140.8–168.8 agg tok/s`** | Batched `S=4` (`RN=4` `BN=64` `nt_blks=1` `+5.25%` on `M=64` verify, 0-ULP exact) |
| **Muse Glimmer 1.5 (`:8081`) Cold Prefill** | **`605–614 tok/s`** | `OSMOS_MG_FAST_PREFILL=1` (`GS=64/128/256` `RM=2` + scale prefetch, 16-wave SWA & Global attn) |
| **Muse Global `Q4_1` / `Q8_0` Attention (`@64K`)** | **`2.91×` decode / `+30.8%` prefill** | Packed `v_pk_fma_f16` `Q4_1` + scoped `mg16` `Q8_0` + 3-tier `32K→4K` 1M chunking (`18.29 GiB` held) |
| **Muse ViT-G/14 Vision Encode (`448×448`)** | **`345.9 ms → 275.3 ms`** | **`-20.4%`**, full fused `Q4_1`/`Q8_0` QK+2D-RoPE, V-tile, `attn_out+res`, `ffn_up+GELU`, `ffn_down+res` (`0-ULP` exact) |
| **Muse Mixed Prefill+Decode Max ITL** | **`7,270 ms → 567 ms`** | **`12.8×` reduction**, median ITL `81.8 ms`, 0% pure prefill regression |
| **Muse Concurrent Evicted Slot Hit (5.3K tok)** | **`174–280 ms` vs `8.9 s`** | **`32–51×` faster** via non-destructive `slots_read_stream`, 2048-tok zero-copy rollback & 4-way `fast_hash64` |
| **Jev NPU (`:52625`, `d1-omni:2b`) Routing** | **`78–84 ms`** | 2-way route (`0.87–0.99` conf) + destructive guardrail (`0.95` risk, `0` out tok) |
| **Cross-Model Escalation (`Qwen4 → Muse`, 3.5K tok)** | **`582 ms` vs `5,994 ms`** | **`10.3×` faster TTFT** via idle Shadow Prefix Warmup (`98.6%` KV hit) |
| **Serial Model Switching (`Q4 ↔ Muse`)** | **`~0 ms` penalty** | Qwen4 `61–84 ms` TTFT, Muse `644–649 ms` TTFT (both resident in GTT) |
| **Full Stack Co-Residency Memory** | **`80 / 121.5 GiB`** | `40 GiB` free, **`Swap: 0 B`** (Qwen4 + Muse + Jev + Router + Desktop) |
| **Command Center Tray Menu Latency** | **`1.52 ms`** | Zero blocking I/O on UI thread (`setup_menu` reads async cache snapshots) |

---

## What's Included

### 1. ROG Flow Z13 (GZ302EA) Linux Hardware Optimizations (`system/`)
- **Unified Memory & GPU (`system/etc/modprobe.d/amdgpu.conf`, `system/etc/default/grub.z13.example`)**:
  - `ttm.pages_limit=32505856` unlocks ~124 GiB GTT for ROCm.
  - `amd_pstate=active`, `amdgpu.dcdebugmask=0x600` (fixes 180Hz PSR stutter), `kho=off`.
  - `abmlevel=0`, `sg_display=0`, `cwsr_enable=0` (prevents RDNA 3.5 ROCm hangs), plus the **S0i3 deep-sleep pitfall fix** (do NOT clear `PP_GFXOFF_MASK` via `ppfeaturemask=0xffff7fff`).
- **Rock-Solid Suspend & 5-Min Hibernate (`system/sbin/gz302-reset`, `system/sbin/llm-sleep-guard`, `system/etc/udev/rules.d/90-z13-wakeup.rules`, `system/etc/systemd/sleep.conf.d/99-z13.conf`)**:
  - Stops `z13-router` → `osmos-muse-glimmer` → `flm-decision` → `gufo-flashnext` cleanly *before* `sleep.target` (preventing ROCm KFD/GTT hangs) and restores in reverse order after wake.
  - Disables spurious I2C touchscreen/sensor/lightbar/NHI/USB4 wakeups and safely unbinds/rebinds ASUS HID + GL9755 SD reader (`sdhci-pci`).
- **Power, Undervolt & 60/180Hz Refresh Automation (`system/bin/pwrcfg`, `system/bin/z13-refresh-switcher.py`)**:
  - `pwrcfg` CLI presets (`28W` emergency up to `80/92/93W` max) + Curve Optimizer undervolt + fan curve control via `z13ctl`.
  - Automatic `60Hz` (battery) / `180Hz` (AC) panel switcher via Mutter D-Bus + UPower.
- **Memory Swappiness (`system/etc/sysctl.d/99-z13-memory.conf`)**: `vm.swappiness = 10` to keep resident LLM pages out of swap.

### 2. Heterogeneous Smart Router Gateway (`router/`)
- **`router/z13-router.py` (v2.6.0)**: Zero-framework, thread-safe OpenAI-compatible proxy (`127.0.0.1:8082`) with:
  - ~80 ms 4-signal XDNA2 NPU routing (`qwen4_fast` vs `muse_deep` at fair `0.50` boundary + `needs_thinking` joint escalation + `is_nsfw` Muse routing with `effort=low` & clean topic-pivot re-escalation + decoupled `is_destructive` guardrail).
  - **Preemptible Idle Shadow Prefix Warmup (`Qwen4 → Muse`)**: Captures raw TCP socket prior to `Connection: close` detachment, aborts live `osmos-api` (`WAIT_MS=50ms`) prefill within `~320 ms` on foreground arrival without falsely marking warmed or colliding on the GPU bus; dual CoT prefix-hash validation (`include_reasoning=True/False`) + `first_msg_sig` continuity checks and per-session locked `reasoning_effort`.
  - **Full Dual-Backend OpenAI Protocol Parity & Slow-Client Isolation**: Normalizes `developer` role, `max_completion_tokens`, and `input_text`/`input_image` for Qwen4; sanitizes `max_tokens: null`/`<=0`, `seed: -1`, `stop`, penalties, `tool_choice`, `thinking`, and `chat_template_kwargs` across `auto`, failover, and explicit Muse; detects in-band SSE `{"error": ...}`; releases `GpuGate` before slow non-streaming writes & uses non-blocking `poll` + `MSG_DONTWAIT` client-disconnect checks.
  - **Same-Backend-Parallel / Cross-Backend-Exclusive `GpuGate`**: Preserves `S=4` Muse & `S=3` Qwen4 batching with strict backend alternation fairness and zero 8080/8081 LPDDR5X bus collisions.
  - Automatic `ConnectError` failover retry, 64 MiB request cap (`413`), hardened chunked POST & strict `NaN`/`Inf` validation, localhost-only `Origin` + `Host` DNS-rebinding enforcement (`403`) for `/admin/*`, `/stats`, `/metrics`, Prometheus metrics, and live `POST /admin/config` persistence.
  - Automated unit + **36 edge-case integration test suites** (`router/tests/test_z13_router.py`), plus client setup template (`examples/pi-models.json.example`).

### 3. `libosmos v0.33.0` gfx1151 Optimization Patchset (`patches/`)
- **`patches/libosmos-0.33.0-gfx1151-muse-glimmer.patch`**: Exact clean unified diff against upstream `libosmos v0.33.0`:
  - Zero-spill W4A8 FQ4 WMMA + BLDS kernels: `NW=4` (`BM=64`, `104` CTAs) for `M<=16` verify, `RN=4` (`BN=64`, `nt_blks=1`) for `S=4` `M=64` verify (`+5.25%` `140.8 agg tok/s`), `GS=64/128/256` `RM=2` + scale prefetch (`605–614 tok/s` prefill), `n=2..16` `RN=1` DFlash SwiGLU, + upstream 1-ULP `rms_quant_vec4_kernel` bugfix.
  - Packed `v_pk_fma_f16` `Q4_1` + explicitly-scoped `mg16` `Q8_0` (keeping MiniCPM5 on `dec16`), 2-wave `fa_mg16_one` (`2.91×` @64K), 16-wave cooperative SWA & Global prefill (`+23–31%` @64K), 3-tier `32K→4K` 1M chunking (`18.29 GiB` held, `-1.98 GiB`), and `pv_accum16_masked` on `attn_df16`.
  - Fused `fq4_mat_softcap` LM-head (`-25.8 MiB/verify`, `n<=64`), single-pass `q4x_df_topk_fast_prob`, load-time lossless `Q8_0` DFlash-2 `conv_proj` (`-99 MiB`), 16-wave `attn_df16`, `2048`-tok drafter ring rollback parity, and `ViT-G/14` full-pipeline fused `Q4_1`/`Q8_0` QK+2D-RoPE / V-tile / `ffn_up+GELU` / `attn_out+res` / `ffn_down+res` (`275.3 ms` `448×448`, `-20.4%`, 0-ULP exact).
  - Mixed prefill+decode dynamic 256-token chunking (`12.8×` max ITL drop, `F5` test), **2048-token zero-copy rollback** (with `prompt_end` & bounded-reply safety), **non-destructive concurrent `slots_read_stream`** (`32–51×` faster concurrent evicted-slot hits), 4-way 64-bit `fast_hash64` (`v2`, ~35 GB/s), `WAIT_MS=50ms` fast cancel, and `osmos-api`/ATEM parser hardening (mid-conversation `developer` role, untyped MCP JSON schemas, generic `to=tool`).

### 4. Strix Halo Command Center v8.8.2 (`dashboard/`)
- Adaptive Light/Dark + Bilingual (**English / 简体中文**) PyQt6 tray app & dashboard:
  - Converged 7-item top-level tray menu (`Hardware & Power`, `AI Stack & Router (4/4)`, `Network & System`) with **`1.52 ms`** zero-blocking menu open.
  - Hardware page: asus-armoury TDP profiles, CPU Curve Optimizer undervolt, battery charge limit, 60/180Hz toggle, RGB control, custom fan curve.
  - AI & Ops page + 5-tab Maintenance Center: live telemetry for **Z13 Router (`:8082`)**, **Muse Glimmer 1.5 (`:8081`, Prometheus `/metrics`)**, **Qwen4-35B (`:8080`, `gufo`)**, **Jev NPU (`:52625`, FastFlowLM)**, Clash, optional mesh peer diagnostics, and systemd services — plus live policy toggles, one-click self-tests, and battery AI guard.

---

## Quick Start

```bash
# 0. Install Python prerequisites (Ubuntu / Debian)
sudo apt install -y python3-httpx python3-pyqt6 python3-psutil python3-dbus python3-gi
# (or for the router alone: pip install -r router/requirements.txt)

# 1. Clone the repository
git clone https://github.com/kaka86mm/rog-flow-z13-strix-halo-ai.git
cd rog-flow-z13-strix-halo-ai

# 2. Install Z13 hardware/sleep optimizations, AI service scripts, and Command Center
./scripts/install.sh --all

# 3. Apply GRUB parameters from system/etc/default/grub.z13.example, then:
sudo update-grub && sudo reboot

# 4. Run the router unit & integration test suite
./router/tests/test_z13_router.py

# 5. Point any OpenAI-compatible client at the unified gateway:
curl -s http://127.0.0.1:8082/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello from Z13!"}]}'
```

---

## Deep-Dive Documentation

- [ROG Flow Z13 (GZ302EA) Hardware & Linux Tuning Guide](docs/Z13-HARDWARE-TUNING.md)
- [Heterogeneous AI Stack Architecture & 128GB Memory Budget](docs/AI-STACK-ARCHITECTURE.md)
- [libosmos v0.33.0 gfx1151 Optimization & Patch Notes](docs/LIBOSMOS-GFX1151-NOTES.md)

## License

MIT — see [LICENSE](LICENSE). Upstream components (`libosmos`, `gufo`, `FastFlowLM`, `z13ctl`) remain subject to their respective licenses.
