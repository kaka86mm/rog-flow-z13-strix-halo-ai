# Heterogeneous Local AI Stack Architecture (128GB Strix Halo)

This document explains the memory math, model pairing rationale, cross-model context warming, and GPU bus scheduling behind `router/z13-router.py`.

---

## 1. Why Three Co-Resident Models Beat One

The Strix Halo 128GB platform has a unique superpower: **121.5 GiB of unified memory** shared between a 40-CU RDNA 3.5 GPU (`~225 GB/s`) and an XDNA2 NPU. Keeping three complementary roles permanently resident eliminates cold model reloads (`0 s` switch time):

| Service | Port | Compute | Footprint | Role |
|---|---:|---|---:|---|
| **Jev (`d1-omni:2b`)** | `:52625` | XDNA2 NPU | `~4.2 GiB`* | **System 1**: ~80 ms zero-output-token structured probability router (`noul`/`choice`/`score`) + guardrail + native image/audio |
| **Qwen4-35B-A3B (`UD-Q4_K_XL` + DFlash2)** | `:8080` | 8060S GPU | `~38.7 GiB` GTT | **System 2 Fast Lane**: 3B-active MoE (`THINK=off`), ultra-low TTFT (`61–150 ms`), 256K ctx — handles ~75% of routine Q&A/code |
| **Muse Glimmer 1.5 (`30B Dense` + DFlash-2 + ViT-G/14)** | `:8081` | 8060S GPU | `~25.3–27.7 GiB` GTT* | **System 2 Deep Lane**: full 30B dense reasoning + **1M native context** (`Q8_0` Global KV `kv_q8: true`, `6.91 GiB`, full `FAST_PREFILL` + FQ4 fusion) + 4096-tok Vision OCR |
| **Z13 Router (`z13-router.py`)** | `:8082` | CPU | `~33 MiB` | OpenAI proxy, GPU Gate, Session Affinity, Shadow Warmup, Prometheus `/metrics` |
| **OS + Desktop + Command Center + Kernel/Page Cache** | — | — | `~14 GiB` | Ubuntu 26.04 GNOME + desktop apps + PyQt6 tray (`~11 GiB`) + kernel slabs/page cache (`~3 GiB`) |
| **Total Resident** | — | — | **`~83 GiB`** | **`~37 GiB` free headroom, `Swap = 0 B`** |

> \* **Memory footnotes**: Jev `~4.2 GiB` includes XRT/NPU DMA-pinned buffers alongside the `858 MB` process RSS listed below. For Muse with `kv_q8: true` (`Q8_0` Global KV, `15.6×` lower KLD), the shared 1M-token KV pool is `6.91 GiB` (`+2.84 GiB` over `Q4_1`'s `4.06 GiB`), yielding `~25.3 GiB` GTT with lazy ViT-G/14 unloaded (hence `~83 GiB` steady-state total) and `~27.7 GiB` with ViT loaded (including DFlash-2 drafter `~2.0 GiB` and ROCm runtime buffers). With `kv_q8: false` (`Q4_1` KV), total Muse footprint is `~24.9 GiB` (`18.41 GiB` base without drafter/ViT).

### Why is `Qwen4-35B-A3B UD-Q4_K_XL` 34 GiB on disk?
Inspection of both GGUF shards reveals **no quantization bug** — the model actually has **`56.38B` total parameters** (`5.14 bpw` average):
- **Shard 1 (`23.02 GiB`, `35.90B` backbone, `5.51 bpw`)**: Unsloth Dynamic 2.0 protects sensitive layers (`Q6_K` on 24 `ffn_down_exps`, `Q5_K` on 17 expert layers, `Q8_0` on all Attention/SSM/Hyper-Connection weights).
- **Shard 2 (`10.73 GiB`, `20.48B` single tensor `per_layer_token_embd.weight` in `IQ4_NL`)**: 16 hash-indexed Per-Layer Embedding tables (`160,003,584 × 128`). Because lookup reads only a few KB per token, it consumes RAM capacity but **almost zero memory bandwidth** during decode.

### Why keep `d1-omni:2b` on NPU instead of `d1:3b` or `d3:*` (`flm v1.0.17` 6-Model Live Benchmark)?
Benchmarked all 6 FastFlowLM `v1.0.17` System-One decision models live on our XDNA2 NPU across a 16-case 4-dimensional production router suite (`route`, `needs_thinking`, `is_nsfw`, `is_destructive`; 56 scored checks via `/v1/systemone`) under both `--pmode performance` and `--pmode turbo`:

| FLM Model | Boot | Process RSS | Median Latency (`p95`) | Accuracy (56 checks) | Notes |
|---|---:|---:|---:|---:|---|
| **`d1-omni:2b` (Live Default)** | **`2.3 s`** | **`858 MB`** | **`82.6 ms`** (`83.3 ms`) | **`54/56` (`96.4%`)** | **Pareto-optimal**: only sub-100 ms model + only model with audio (`--pmode turbo`: `82.7 ms`, `0 ms` delta) |
| `d1:3b` (3B) | `9.3 s` | `1,886 MB` | `123.8 ms` | `54/56` (`96.4%`) | `+50%` slower, `2.2×` RAM, identical accuracy |
| `d3:lite` (0.8B) | `2.1 s` | `703 MB` | `214.7 ms` | `52/56` (`92.9%`) | Sequential Q4_K readout (`2.6×` slower, `think=9/12`) |
| `d3:nano` (2B) | `3.5 s` | `1,192 MB` | `400.5 ms` | `53/56` (`94.6%`) | `4.8×` slower, lower accuracy than `d1-omni:2b` |
| `d3:mini` (4B) | `6.2 s` | `1,461 MB` | `948.2 ms` | `56/56` (`100.0%`) | `11.5×` slower (slower than Qwen4 TTFT); no audio |
| `d3:flash` (9B) | `10.1 s` | `2,194 MB` | `1,587.8 ms` | `56/56` (`100.0%`) | `19.2×` slower; eats dual-residency headroom |

- **Why `d1-omni:2b` is `2.6×–19.2×` faster**: `d1-omni:2b` runs single-pass BFP16 System-One calibration across all 4 questions (`82.6 ms` total), whereas `d3:*` (`Q4_K` + `readout.safetensors`) evaluates questions sequentially (`215–1,588 ms`). `--pmode turbo` provides zero latency gain over `performance` on `d1-omni:2b`.

---

## 2. Solving Cross-Model Cold Prefill Without Shared KV Tensors

Because Qwen4 and Muse have incompatible tokenizers and architectures, raw KV tensors cannot be copied between them. `z13-router.py` v2.6.1 solves cold prefill and multi-model routing at the gateway layer using four mechanisms:

1. **Preemptible Idle Async Shadow Prefix Warmup (`Qwen4 → Muse`)**:
   - After an `auto`-routed Qwen4 reply completes on a conversation (`1,200–32,000` chars, non-`tool_calls`), the router waits `1.0 s` (`Z13_WARMUP_DELAY_S`).
   - If the GPU is completely idle (`GpuGate.try_acquire_idle()`), it captures the raw TCP socket prior to `Connection: close` detachment and streams a warmup request ending cleanly on the `assistant` turn (no `"."` stub, skipping empty-content non-tool turns, and stripping `tools` when `tool_choice="none"`, so `osmos-serve` saves the exact `...<|eot|><|start|>` prefix for **99%+ cache reuse even after slot eviction to RAM/SSD**) to `:8081` with `max_tokens=1` and locked `reasoning_effort=medium`.
   - If a foreground request arrives mid-warmup, `GpuGate` immediately shuts down the raw warmup socket (`osmos-api` polls disconnects every `50 ms`), waits briefly for `vllm:num_requests_running == 0` so `:8080`/`:8081` never collide on the GPU bus (`~320 ms` measured live preemption vs `8.5 s` cold prefill!), and never marks aborted/in-band-errored warmups as cached.
   - When the user escalates to Muse on a later turn, `osmos-serve` matches **`98.6–99.7%` of the prefix**, cutting cold prefill TTFT by **`10–50×`**.
2. **4-Signal Calibrated NPU Routing (`~80 ms`)**:
   - `d1-omni:2b` evaluates `route` (`qwen4_fast` vs `muse_deep`, fair `0.50` boundary via live-tunable `muse_conf_threshold`), `needs_thinking` (joint escalation `>= 0.72` with `p_muse >= 0.35`), optional `is_nsfw` (`>= 0.65` -> Muse with `effort=low` when opt-in `Z13_ROUTE_NSFW_TO_MUSE=1` is enabled; disabled by default, preserving topic stickiness through tool loops/offline ticks and cleanly escalating back to `effort=high` only when Jev re-classifies a deep technical pivot), and decoupled `is_destructive` (`>= 0.85` guardrail evaluated even if `route` is malformed or on fast-path overrides when blocking is active).
3. **Prefix-Preserving `reasoning_effort` Lock + Dual CoT Prefix-Hash Check**:
   - Muse's chat template injects the `reasoning_effort` level into the system header; changing it mid-session invalidates 100% of KV cache. The router locks the session's warmed `effort` and tracks **both** `include_reasoning=True` and `include_reasoning=False` SHA-256 prefix hashes (covering `tools`, `response_format`, `reasoning_content`, and `input_image`/`image_url` digests) plus `first_msg_sig` continuity checks preventing reused `X-Session-Id` headers or stale warmups from bleeding state across conversations.
4. **Full Dual-Backend OpenAI Parity, Agent Tool-Loop Handoff & Slow-Client Isolation**:
   - Normalizes `developer` role, `max_completion_tokens`, and `input_text`/`input_image` parts for Qwen4 while sanitizing `max_tokens: null`/`<=0`, `seed: -1`, `stop`, penalties, `tool_choice`, `thinking`, and `chat_template_kwargs` across `auto`, failover, and explicit Muse requests (injecting `DEFAULT_MUSE_MAX_TOKENS=32768`).
   - Non-streaming requests release `GpuGate` *before* writing responses to slow clients (while committing session state before sending the final response/EOF so rapid follow-up turns see zero race conditions), streaming writes enforce a bounded `30 s` client socket timeout (`499` on stall), `acquire_fg` uses non-blocking `poll` + `MSG_DONTWAIT` client-disconnect checks; when listening on loopback (`127.0.0.1`, default), all GET/POST endpoints reject foreign `Host` headers (`403` DNS-rebinding defense) and cross-origin loopback `POST` requests (`403`); set `Z13_HOST=0.0.0.0` + optional `Z13_ALLOWED_HOSTS` for LAN use, and set `Z13_ADMIN_TOKEN` (`Authorization: Bearer <token>`) to authorize remote `/admin/*`, `/stats`, `/metrics` access (non-loopback peers are rejected with `403` otherwise even with a forged `Host: 127.0.0.1`). `Access-Control-Allow-Origin` reflects localhost origins only (never `*`).

---

## 3. Preventing Cross-Process GPU Bus Collisions (`GpuGate`)

Both `gufo-flashnext` (`:8080`) and `osmos-serve` (`:8081`) set `GPU_MAX_HW_QUEUES=1`. If both run simultaneously on the same 8060S, they split LPDDR5X bandwidth and trigger KFD/MES preemption jitter.

`GpuGate` implements a **same-backend-parallel / cross-backend-exclusive** lock:
- Concurrent requests to the **same** backend enter immediately (`gate_wait = 0 ms`), preserving Muse's `S=4` (**`154.1 agg tok/s`** under `libosmos v0.37.1` + lossless `gs=32` W4A8 + Wave 2/3) and Qwen4's `S=3` native batching.
- Requests targeting the **other** backend wait cleanly for the active backend's in-flight step to complete (with strict backend alternation fairness and immediate preemption of idle shadow warmup), giving **`~0 ms` serial switching loss** and zero cross-process collisions.
- Dual-residency memory safety: Muse's RAM prefix cache is capped at `12 GiB` (`services/scripts/osmos-meta-int4.json.example` / `services/scripts/osmos.json.example`) while `gufo` enforces both a `20 GiB` explicit RAM cache ceiling (`--cache-ram-bytes 21474836480`) and a `16 GiB` free RAM reserve (`--cache-ram-reserve-bytes`), keeping `Swap = 0 B` permanently.
