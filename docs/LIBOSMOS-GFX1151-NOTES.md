# `libosmos v0.33.0` gfx1151 (RDNA 3.5) Muse Glimmer 1.5 Optimization Patch Notes

`patches/libosmos-0.33.0-gfx1151-muse-glimmer.patch` is a clean unified diff against upstream `libosmos v0.33.0` targeting **Meta Muse Glimmer 1.5 (30B Dense hybrid SWA-2048 / Global-NoPE + DFlash-2 `B=16` + ViT-G/14 Vision, 1M context)** on **AMD Radeon 8060S (`gfx1151`, RDNA 3.5, 40 CUs)**.

---

## Summary of Optimizations & Hardening

1. **W4A8 FQ4 Prefill & Verify WMMA + BLDS Kernels & Upstream `rms_quant_vec4` 0-ULP Fix (`kernels/fq4.hip`, `include/osmos/gpu/fq4.h`, `src/mg/hip_mg_bufs.c`)**
   - Tuned RDNA 3.5 WMMA GEMM paths (`0 / 147` spilling kernels in `fq4.o`): `NW=4` (`BM=64`, `104` CTAs on 40 CUs) variant of `fq4_wmma_blds_m16_kernel` for `n<=16, total_tiles<=640`, `RN=4` (`BN=64`, `nt_blks=1`) dispatch for `n=33..128` (`S=4` `M=64` verify jumps `133.77 → 140.79 agg tok/s`, **`+5.25%`**, 0-ULP exact!), zero-spill `fq4_wmma_blds_rm2_kernel` for `GS=256` (scale loads moved into `is_blk_end` eliminating `148B` spill) paired with zero-spill `fq4_wmma_blds_kernel<4,4,16>` for `GS=64/128`, enabled `RN=1` `fq4_gate_up_swiglu_split` for `n=2..16`, `QTYPE_BF16` support in `mg_mm_takes` + `hip_mg_step.c`, and strict 16-byte alignment guards.
   - Live end-to-end 30B prefill reaches **`603–614 tok/s`** on 2.3K–3.8K prompts (`M=128` `583–601 tok/s`); isolated `gfx1151` GEMM gains:
     - `fq4_mat (6656×6656, GS=256)`: `M=256` `0.713 → 0.656 ms` (**`+8.7%`**), `M=512` `1.413 → 1.236 ms` (**`+14.3%`**), `M=4096` `10.182 → 9.417 ms` (**`+8.1%`**, `35.65 → 38.54 TFLOP/s`).
     - `fq4_mat (6656×19968, GS=64)`: `M=512` `4.672 → 4.006 ms` (**`+16.6%`**), `M=4096` `31.817 → 30.868 ms` (**`+3.1%`**).
     - `fq4_gate_up_swiglu (19968×6656)`: `M=512` `7.245 → 6.997 ms` (**`+3.5%`**), `M=4096` `58.053 → 55.009 ms` (**`+5.5%`**, `37.51 → 39.59 TFLOP/s`).
   - **Upstream 1-ULP Bugfix (`rms_quant_vec4_kernel` + `fq4_rms_x16`)**: Unifies all Muse-Glimmer RMSNorm paths (`post_add_pre_vec4_kernel`, `rms_quant_vec4_kernel`, `embed_and_norm0`, and `output_norm` across `fuse_out`, `!fuse_out`, `x16`, and stock `Q8_0`-head models) onto the exact same `float4`-grouped reduction tree, eliminating 1-ULP `rsqrt` divergence between chunked prefill and token-by-token decode.
   - **Single-Token QK-Norm + RoPE + KV Decode Kernel (`mg_qk_rope_kv_decode_kernel`)**: Removes an unnecessary intermediate barrier in decode RMS reduction (3 → 2 barriers, 0-ULP exact) and hardens grid/index/alignment bounds across `fq4_*` and `mg_qk_rope_kv_*` entrypoints.
   - Verified with `test_fq4_gpu`, `test_mg_parity_gpu` (0-ULP parity on both `GS_FF=64` and `128`), and 4 KiB memory canary tests.
2. **Packed FP16×2 `Q4_1` / `Q8_0` Dequant & 3-Tier 1M Long-Context Global/SWA Attention (`kernels/port.h`, `kernels/quant_f16.h`, `kernels/attn_core.hip`, `kernels/attn_core_mg16.h`, `kernels/attn_core_draft_g16.h`)**
   - Packed `v_pk_fma_f16` `Q4_1` dequant (`osmos_q4_1_dequant4_u32` with exponent-gap guard `q4_1_fast_ok` for 100% 0-ULP bit-exactness across all FP16 ranges), dedicated 2-wave single-token `fa_mg16_one_kernel`, hoisted `one_page` lookup, explicitly-scoped `d.mg16` flag for `ATTN_ROWS_Q8_0` (keeping MiniCPM5 safely on `attn_core_dec16.h`), `pv_accum16_masked` on `fa_df16_part_kernel` eliminating `0 * V` WMMA boundary hazards, and 16-wave cooperative `fa_mg16_prefill_kernel<16>` for both Global (`>8K`) and SWA (`n>=1024`, halving 39-layer SWA KV reads).
   - **3rd Fixed Absolute Chunk Tier (`[0,4096):128`, `[4096,32768):512`, `[32768,∞):4096`) + `prefill_min` (`256 → 64` at `pos0 >= 16384`)**: Slashes 1M-context split-KV scratch from `2.06 GiB` down to `~112 MiB` (lowering total 1M-context held VRAM from `20.27 GiB → 18.29 GiB`, **`-1.98 GiB` saved!**), preserves exact chunk-prefix invariance across arbitrary lengths (verified 0-ULP in `test_mg_attn_gpu` `test_tier3_32k` on 73 shuffled pages across `32768`/`36864` for both `Q4_1` and `Q8_0`), and accelerates medium-delta continuations at long contexts.
   - Cooperative multi-wave prefill attention with fused FQ4 activation quantization is enabled via `OSMOS_MG_FAST_PREFILL=1` for `M >= 256` (or `>= 64` at `pos0 >= 16384`) across SWA and Global Muse-Glimmer layers (hashed into `compute_identity`; defaults to strict 0-ULP exact mode when unset and leaves non-MG `dec16` models unaffected).
   - Isolated `gfx1151` Global attention gains:
     - `Q4_1 decode M=1 @64K`: `0.268 → 0.092 ms` (**`2.91×` faster**, beats `Q8_0` `0.148 ms` by `1.61×`).
     - `Q4_1 verify M=16 @64K`: `1.179 → 0.955 ms` (**`+23.5%`**, beats `Q8_0` `0.962–0.989 ms`).
     - `Q4_1 prefill @64K (FAST_PREFILL=1, n=4096)`: `198.49 → 151.72 ms` (**`+30.8%`**, beats `Q8_0` `153.27 ms`).
     - `Q8_0 prefill @64K (FAST_PREFILL=1, n=4096)`: `188.42 → 153.27 ms` (**`+22.9%`**); `@16K` `Q4_1` `+22.7%` / `Q8_0` `+18.0%`.
3. **Fused LM-Head Softcap, Lossless `Q8_0` DFlash-2 `conv_proj` & Buffer/Drafter Hardening (`include/osmos/gpu/fq4.h`, `kernels/fq4.hip`, `src/mg/hip_mg_step.c`, `src/mg/hip_mg_bufs.c`, `src/mg/hip_mg_draft*.c`, `src/mg/hip_mg_make.c`)**
   - `fq4_mat_softcap` fuses `logit_scale + tanh softcap` directly into the target LM-head epilogue (0-ULP exact, saves `25.8 MiB/verify` DRAM roundtrip).
   - Load-time `Q8_0` quantization (`gpu_q8_rows`, opt-out via `OSMOS_DF_CONV_Q8=0`) of the 10 dense `BF16` `conv_proj` tensors (`211 → 112 MiB`, **`-99 MiB` VRAM**), plus `df_seed_all_fq4` bypasses unnecessary `seed_mm_min`/`seed_mm_retry` fallback when all drafter weights are FQ4.
   - Fixes missing `!L->k`/`!L->v` `mm_need` check and double-multiplied `df_gw->block * 16` workspace calculation in `hip_mg_bufs.c`, tightens `f->x16` to `3.25 MiB` when drafter weights are FQ4 (**`-126.8 MiB` VRAM**), decouples DFlash-2 last-layer `fuse_out` (`q4x_df_conv_add_rms_x16<false, true>`) from `use_x16`, and adds `isfinite(inv)` subnormal overflow guards on `fa_mg16_prefill_kernel<FUSE_FQ4>` & KV stores.
4. **ViT-G/14 Vision Encoder Full-Pipeline `Q4_1` / `Q8_0` Fusion (`include/osmos/gpu/vit_ops.h`, `kernels/vit.hip`, `src/vision/hip_vision_muse.c`)**
   - Vectorized `decode_h<kQ4_1>` + fused `qk_rope_muse_gemm_kernel` & `v_tile_muse_gemm_kernel` (`Q4_1`/`Q8_0`/`BF16`, eliminating 5.66 GB F32 QKV round-trip), fused `up_bias_act_gemm_kernel<kQ4_1, Shape<64,4,4>>` (`vit_up_bias_act_typed`, `spill=0`), fused `out_residual_gemm_kernel<kQ4_1/kBF16, Shape<64,4,4>>` (`vit_out_residual_typed`, eliminating 50 `vit_residual` launches + `v->a` traffic), and `down_dual_residual_kernel<kQ8_0/kQ4_1/kBF16>` (`vit_down_residual_typed` with `decode_hn<4>` + 4-bank conflict-minimum XOR-swizzled 32 KB LDS, halving 50 layers of `Q8_0` `down_w` reads = `-730 MB` DRAM).
   - Full 50-layer `mmproj` `448×448` image encode: **`345.9 → 275.3 ms` (`-20.4%`)**, verified **100% 0-ULP bit-exact** across all pipeline stage dumps and end-to-end 30B multimodal + DFlash-2 Q&A with 0 bytes leaked.
5. **Mixed Prefill + Decode Scheduler, 2048-Tok Zero-Copy Rollback, Non-Destructive Slots & `osmos-api` Hardening (`tools/serve/`, `tools/api/`, `src/serve/`, `src/mem/`, `src/mg/`, `src/text/`, `src/run/`)**
   - **Mixed Prefill+Decode Scheduler (`multi.c`, `kv_sched.c`, `test_serve_safety.c`)**: Dynamically caps prompt prefill piece size to `OSMOS_MIX_CHUNK` (`256`) whenever active decoders (`n_ans > 0`) are running, snaps back to `4096` when idle (`0%` pure prefill regression), enforces time-budgeted + round-capped decode burst (`OSMOS_MIX_DECODE_MS=320`, `OSMOS_MIX_DECODE_ROUNDS=4`, with `OSMOS_MIX_DECODE_MS=0` properly disabling time budget), cutting **mixed decode MAX ITL `7,269.7 ms → 567.2 ms` (`12.8×`)**, covered by the mixed prefill+decode interleaving test in `test_serve_safety.c`.
   - **2048-Token Zero-Copy Rollback + Non-Destructive Concurrent Slot Reuse (`hip_mg_step.c`, `hip_mg_seq.c`, `hip_mg_draft_make.c`, `conv.c`, `conv_read.c`, `slots_*.c`)**: Raises Muse rollback reach `s->back` and `f->df_ring` pad to `2,048` tokens (with `s->prompt_end` clamped on rollback and unified `conv_user_stop()` between `admit` and `conv_read`); skips forced `n-1` prefill split ONLY when `!apart && max_rollback>=2048 && n<8192 && max_new<=max_rollback` (protecting long `>2048`-tok replies and shallow-rollback families); rewinds evicted sequences to `prompt_len - 1` via zero-copy rollback without poisoning slots; adds non-destructive `slots_read_stream()` + explicit `slots_invalidate()` (`5,279 / 5,297` tokens reused concurrently in **`174–280 ms`** vs `8,872 ms` cold!); accelerates KV checksums with 4-way 64-bit `fast_hash64()` (`MG_STATE_VER = 2u`, ~35 GB/s) and makes runtime `fsync()` opt-in via `OSMOS_SLOTS_FSYNC=1`.
   - **`osmos-api` & Muse Chat Parser Hardening (`reply.h`, `engine*.c`, `chat.c`, `request_messages.c`, `request_family.c`, `loop_fmt.c`, `chat_muse*.c`, `image.c`, `hip_gpu.c`)**: Lowers disconnect poll `WAIT_MS` `500 → 50 ms` for instant cancel/preemption; classifies fast/queue engine errors (`503` / `400 context_length_exceeded`) consistently; immediately flips `/health` to `503` on pipe break; cancels abandoned `engine_image` requests on disconnect; preserves mid-conversation `developer` role for Muse; parses untyped `{}` MCP JSON Schema tool params as proper objects/arrays and accepts generic `to=tool` recipient; handles literal `</atem:invoke>`/`</atem:parameter>` inside code values; retries transient GPU/ACL boot errors (`5×200 ms`).

---

## Patch Environment Variables

- `OSMOS_MG_FAST_PREFILL=1`: Enables cooperative multi-wave prefill attention with fused FQ4 activation quantization (unset = strict 0-ULP exact mode).
- `OSMOS_MG_ATTN_EXACT=1`: Forces strict exact attention mode even if fast prefill is set.
- `OSMOS_DF_CONV_Q8=0`: Opts out of load-time `Q8_0` quantization for DFlash-2 `conv_proj` tensors.
- `OSMOS_DF_HEAD_Q4=0`: Opts out of `Q4_0` draft LM-head quantization on `Q8_0`/`BF16` checkpoints (enabled by default).
- `OSMOS_DF_NO_W4A8=1`: Disables W4A8 FQ4 drafter path (debug/comparison).
- `OSMOS_FQ4_GS_D`, `OSMOS_FQ4_GS_Q`, `OSMOS_FQ4_GS_FF`: Optional FQ4 activation group-size overrides (`64`/`128`/`256`).
- `OSMOS_MIX_CHUNK`, `OSMOS_MIX_DECODE_MS`, `OSMOS_MIX_DECODE_ROUNDS`: Mixed prefill+decode scheduler tuning.
- `OSMOS_SLOTS_FSYNC=1`: Enables per-slot `fsync()` durability on disk prefix cache writes.

---

## How to Apply & Build

```bash
# Unpack upstream libosmos v0.33.0 (https://github.com/mrsirg97-rgb/libosmos)
# Recommended location for osmos-muse-glimmer-1.5.sh: $OPS_DIR/libosmos/osmos-0.33.0 (default ~/gufo-ops/libosmos/osmos-0.33.0)
mkdir -p ~/gufo-ops/libosmos && cd ~/gufo-ops/libosmos
tar -xzf /path/to/osmos-0.33.0.tar.gz
cd osmos-0.33.0

# Apply the gfx1151 optimization patch
patch -p1 < /path/to/rog-flow-z13-strix-halo-ai/patches/libosmos-0.33.0-gfx1151-muse-glimmer.patch

# Build with ROCm (gfx1151, -O3 kernels, -Wall -Werror)
# If using a vendored ROCm tree, export ROCM=/path/to/rocm-root ROCM_PATH=$ROCM HIP_PATH=$ROCM HIP_DEVICE_LIB_PATH=$ROCM/lib/llvm/amdgcn/bitcode
make -j$(nproc) all serve api gpu-build

# Run host & GPU regression suites (0-ULP parity, 1M ctx safety, mixed-scheduler, ViT-G/14)
make tests
make gpu-tests

# Optional: real-model GPU suites accept custom GGUF paths via environment variables
# (note: upstream libosmos test sources keep /home/sirg/Models/... as fallback when unset):
MG_MODEL=/path/to/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf \
MG_MMPROJ=/path/to/mmproj-Muse-Glimmer-1.5-30B-INT4.gguf \
MG_DRAFTER=/path/to/dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf \
./bin/gpu/test_mg_safety_gpu && ./bin/gpu/test_mg_vision_gpu
```
