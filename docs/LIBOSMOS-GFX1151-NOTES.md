# `libosmos v0.37.0` gfx1151 (RDNA 3.5) Muse Glimmer 1.5 Optimization Patch Notes

`patches/libosmos-0.37.0-gfx1151-muse-glimmer.patch` is a clean unified diff against upstream **`libosmos v0.37.0`** (`7ba3141`) targeting **Meta Muse Glimmer 1.5 (30B Dense hybrid SWA-2048 / Global-NoPE + DFlash-2 `B=16` + ViT-G/14 Vision, 1M context)** on **AMD Radeon 8060S (`gfx1151`, RDNA 3.5, 40 CUs)**.

> **Rebased onto `libosmos v0.37.0` (2026-12)**: Preserves 100% of upstream `v0.34.0`–`v0.37.0` improvements — including **`v0.36.1`'s 27.9× W4A8 KLD accuracy fix** (`FQ4_ACT_GROUP=32` + quantized integer `xsum`, verified `mean_KLD=0.000402` vs `0.0112` on `v0.33.0`, `top1=16/16`), **4096-token Vision OCR** + PNG alpha compositing + Lanczos-3 + EXIF orientation (`v0.36.0`), **4-tier 128K+ prefill** (`v0.35.4`), zero-extra-VRAM W4A8 drafter activation carving, non-fsync pinned async DMA KV slots, and `--adapter` / `kCbQ4K` drafter support — while layering all of our unique `gfx1151` & Muse Glimmer 1.5 optimizations on top with **0 warnings, 0 target kernel spills, 0 leaked GPU bytes, and 100% 0-ULP determinism**.
>
> **Note on `kv_tokens` sizing in `v0.37.0`**: When `kv_tokens` is omitted from `osmos.json`, `v0.37.0` auto-allocates `parallel × max_context` (`4 × 1M = 4M tokens = 16.25 GiB`). Setting `"kv_tokens": 1048576` (included in `services/scripts/osmos*.json.example`) keeps the shared 1M-token global KV pool at `4.06 GiB` (`~24.9 GiB` total Muse footprint), ideal for dual-residency alongside `Qwen4-35B-A3B`.

---

## Summary of Optimizations & Hardening

1. **Lossless `gs=32` W4A8 FQ4 Prefill (`RM=2`) & Verify WMMA + BLDS Kernels & `mg_qk_rope_kv_split4` (`kernels/fq4.hip`, `include/osmos/gpu/fq4.h`, `src/mg/hip_mg_bufs.c`)**
   - **Full-Block Single-Buffered `RM=2, RN=4` (`BM=256, BN=64`) Kernels for `gs=32` (`fq4_wmma_blds_rm2_kernel<16>` & `fq4_gate_up_swiglu_split_rm2<32>`)**: Preserves 100% lossless `v0.36.1` `gs=32` W4A8 precision (`mean_KLD=0.000402`, `top1=16/16`, strict 0-ULP bit-exactness) while achieving **`0` VGPR spills (`SCR=0`) across all 25 kernels in `fq4.o`** and full **8 waves/SIMD (`≤192 VGPRs`, `19.0 KB` union LDS)**:
     - Reuses a single `sb[4]` (`32 VGPRs`) sequentially across `rm=0` and `rm=1` separated by `__builtin_amdgcn_sched_barrier(0)`, halving `aq + asx + axsum` global DRAM/L2 traffic across 16 output tiles/CTA (`fq4_wmma_blds_rm2_kernel`) and assigning each gate/up wave 1 complete 32-row sub-block (`fq4_gate_up_swiglu_split_rm2`), eliminating `sh.e.sw_odd` LDS + 1 barrier per `rn`.
     - Cross-parity VOPD FMA pairing `(rn, 2k)` + `(rn+1, 2k+1)` with `fq4_neg_nofold(dm)`, shift-before-mask nibble unpack, and `fq4_silu_scalar` (preventing AMDGPU SLP vectorization of `expf` into `<8 x float>` VGPR spills) increases `v_dual_fmac_f32` pairing `>10×` per block.
     - Eliminates `RN=2` (`BN=32`) dispatch regression for `33 ≤ n ≤ 512`, keeps `NW=4` (`BM=64`) `fq4_wmma_blds_m16_kernel` for `n≤16, total_tiles≤640`, and adds 4-CTA/token `mg_qk_rope_kv_split4[_ctrl]_kernel` (`64` threads, `SCR=0`) for `8 ≤ n ≤ 32` (`64` CTAs at `M=16` saturating 40 CUs).
   - **Measured `gs=32` Prefill Gains (Equal-Thermal Live HTTP on ROG Flow Z13, Native Meta INT4, 1M ctx)**:
     - `prefill_10k_cold` (13.2K tok): `469.9 → 505.6 tok/s` (**`+7.6%`**, engine `506.7 tok/s`, TTFT `-2.0 s` `28.06 → 26.08 s`, decode **`82.0 tok/s`**).
     - `code_edit_greedy` (1,950→512 tok): prefill `492.3 → 528.8 tok/s` (**`+7.4%`**, engine `539.4 tok/s`), decode **`165.0 tok/s`**, total **`6.78 s`** (faster end-to-end than `v0.33.0`'s `7.03 s`!).
     - Short/medium prompts: `code_greedy` (189 tok) engine prefill `431.5 → 472.7 tok/s` (**`+9.5%`**); `prose_sampled` (179 tok) engine prefill `451.2 → 503.2 tok/s` (**`+11.5%`**); `prefill_10k_cached` TTFT **`249.6 ms`** (`53.0K` eff tok/s, **`-18.5%`** vs `v0.33.0`).
     - Isolated 30B `gs=32` GEMM microbench (`fq4_microbench`): `M=189` `551.3 → 601.4 tok/s` (**`+9.1%`**), `M=2048` `597.0 → 616.6 tok/s`; realistic random-input `gate_up_swiglu` `M=2048` **`+9.7%`** (`44.59 → 40.65 ms`), `ffn_down` `M=512` **`+12.4%`**.
   - **Verified** with `test_fq4_gpu` (incl. `split4` `nt=16`, MultiSpec straddling `48/128/144`, non-256-multiple `3888/4016` partial/OOB canary checks & poisoned tail), `test_mg_attn_gpu`, `test_mg_parity_gpu` (`mean_KLD=0.000402`, 0-ULP prefill == M=1 decode / rollback / concurrent `S=2`), and `test_mg_dflash_gpu` (`89.93 tok/s` 15-node sampled tree, `135.84 agg tok/s` `S=4`, 0-ULP exact).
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
   - Fixes missing `!L->k`/`!L->v` `mm_need` check and double-multiplied `df_gw->block * 16` workspace calculation in `hip_mg_bufs.c`, tightens `f->x16` to `3.25 MiB` when drafter weights are FQ4 (**`-126.8 MiB` VRAM**), decouples DFlash-2 last-layer `fuse_out` (`launch_conv_add_rms<false, true>`) from `use_x16`, and adds `isfinite(inv)` subnormal overflow guards on `fa_mg16_prefill_kernel<FUSE_FQ4>` & KV stores.
4. **ViT-G/14 Vision Encoder Full-Pipeline `Q4_1` / `Q8_0` Fusion (`include/osmos/gpu/vit_ops.h`, `kernels/vit.hip`, `src/vision/hip_vision_muse.c`)**
   - Vectorized `decode_h<kQ4_1>` + fused `qk_rope_muse_gemm_kernel` & `v_tile_muse_gemm_kernel` (`Q4_1`/`Q8_0`/`BF16`, eliminating 5.66 GB F32 QKV round-trip), fused `up_bias_act_gemm_kernel<kQ4_1, Shape<64,4,4>>` (`vit_up_bias_act_typed`, `spill=0`), fused `out_residual_gemm_kernel<kQ4_1/kBF16, Shape<64,4,4>>` (`vit_out_residual_typed`, eliminating 50 `vit_residual` launches + `v->a` traffic), and `down_dual_residual_kernel<kQ8_0/kQ4_1/kBF16>` (`vit_down_residual_typed` with `decode_hn<4>` + 4-bank conflict-minimum XOR-swizzled 32 KB LDS, halving 50 layers of `Q8_0` `down_w` reads = `-730 MB` DRAM).
   - Full 50-layer `mmproj` `448×448` image encode: **`345.9 → 275.3 ms` (`-20.4%`)**, verified **100% 0-ULP bit-exact** across all pipeline stage dumps and end-to-end 30B multimodal + DFlash-2 Q&A with 0 bytes leaked.
5. **Mixed Prefill + Decode Scheduler, 2048-Tok Zero-Copy Rollback, Non-Destructive Slots & `osmos-api` Hardening (`tools/serve/`, `tools/api/`, `src/serve/`, `src/mem/`, `src/mg/`, `src/text/`, `src/run/`)**
   - **Mixed Prefill+Decode Scheduler (`multi.c`, `kv_sched.c`, `test_serve_safety.c`)**: Dynamically caps prompt prefill piece size to `OSMOS_MIX_CHUNK` (`256`) whenever active decoders (`n_ans > 0`) are running, snaps back to `4096` when idle (`0%` pure prefill regression), enforces time-budgeted + round-capped decode burst (`OSMOS_MIX_DECODE_MS=320`, `OSMOS_MIX_DECODE_ROUNDS=4`, with `OSMOS_MIX_DECODE_MS=0` properly disabling time budget), cutting **mixed decode MAX ITL `7,269.7 ms → 567.2 ms` (`12.8×`)**, covered by the mixed prefill+decode interleaving test in `test_serve_safety.c`.
   - **2048-Token Zero-Copy Rollback + Non-Destructive Concurrent Slot Reuse (`hip_mg_step.c`, `hip_mg_seq.c`, `hip_mg_draft_make.c`, `conv.c`, `conv_read.c`, `slots_*.c`)**: Raises Muse rollback reach `s->back` and `f->df_ring` pad to `2,048` tokens (with `s->prompt_end` clamped on rollback and unified `conv_user_stop()` between `admit` and `conv_read`); skips forced `n-1` prefill split ONLY when `!apart && max_rollback>=2048 && n<8192 && max_new<=max_rollback` (protecting long `>2048`-tok replies and shallow-rollback families); rewinds evicted sequences to `prompt_len - 1` via zero-copy rollback without poisoning slots; adds non-destructive `slots_read_stream()` + explicit `slots_invalidate()` (`5,279 / 5,297` tokens reused concurrently in **`174–280 ms`** vs `8,872 ms` cold!); accelerates KV checksums with 4-way 64-bit `fast_hash64()` (`MG_STATE_VER = 2u`, ~35 GB/s) and makes runtime `fsync()` opt-in via `OSMOS_SLOTS_FSYNC=1`.
   - **`osmos-api` & Muse Chat Parser Hardening (`reply.h`, `engine*.c`, `chat.c`, `request_messages.c`, `request_family.c`, `loop_fmt.c`, `chat_muse*.c`, `image.c`, `hip_gpu.c`)**: Lowers disconnect poll `WAIT_MS` `500 → 50 ms` for instant cancel/preemption; classifies fast/queue engine errors (`503` / `400 context_length_exceeded`) consistently; immediately flips `/health` to `503` on pipe break; cancels abandoned `engine_image` requests on disconnect; preserves mid-conversation `developer` role for Muse; parses untyped `{}` MCP JSON Schema tool params as proper objects/arrays and accepts generic `to=tool` recipient; handles literal `</atem:invoke>`/`</atem:parameter>` inside code values; retries transient GPU/ACL boot errors (`5×200 ms`).
6. **Gufo-Inspired Hybrid Decode & Native Meta Original INT4 Safetensors Support (`src/model/meta_int4.*`, `tools/serve/prompt_lookup.*`, `kernels/attn_core_mg16.h`, `kernels/q4x_dflash.hip`, `kernels/fq4.hip`)**
   - **Native Meta Original INT4 Safetensors Loader (`src/model/meta_int4.c`, `include/osmos/model/meta_int4.h`, `src/model/gguf.c`, `src/mg/hip_mg_make.c`, `src/vision/mmproj.c`)**: Directly loads Meta's official 4-shard `INT4/` (`fractional_q4`, `gs=256`) + `assistant/` DFlash-2 safetensors + Shard-4 ViT-G/14 vision encoder + `tokenizer.json` into native `FQ4` via 1-pass GPU `fq4_repack_meta_int4` (with HF half-split → adjacent-pair RoPE row permutation on main `q_proj`/`k_proj`, direct `fq4_embed`, and exact `attn_q_norm = qk_scale`, `attn_k_norm = 1.0`). Zero GGUF re-quantization drift, **100% 0-ULP bit-exact ViT-G/14 hash (`4d68604cc50a68b2`)**, **`8.66 s` cold boot** (vs `10.71 s` GGUF, `-19.1%`), **`23.85 GiB` total GPU footprint at 1M context** (vs `26.99 GiB` on Gufo `0.44 + franzmoca v0.1.1`, **`-3.14 GiB` saved**), while preserving 100% GGUF backward compatibility.
   - **Prompt Lookup Speculative Decoding (`tools/serve/prompt_lookup.{h,c}`, `round_plan.c`, `round.c`)**: Runs zero-GPU-cost exact-prefix n-gram lookup over committed conversation history before DFlash-2 (guarded against negative vision `gen_key` sentinels, out-of-vocab IDs, Muse-only Harmony/ATEM framing tokens `>= 200000`, and LFM3 YaRN/LSA boundaries via `oseq_draft_cap`; opt-out via `--no-prompt-lookup` or `OSMOS_NO_PROMPT_LOOKUP=1`), lifting `code_edit_greedy` on GGUF `127.1 → 133.2 tok/s` (`+4.8%`, `7.07 s` total tying Gufo).
   - **Shared-Uniform Coupled Sampled DFlash-2 (`kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_draft.c`, `src/run/hip_engine_mg.c`)**: Couples DFlash-2 lattice selection (`select_lanes_kernel<BF16, true>`) with target `ops_sample_batch` via exact ascending-token-ID CDF order and shared splitmix64 uniform `u(seed, pos0 + j)` (opt-out via `OSMOS_NO_SAMPLED_DRAFT=1`). Fixed-seed (`seed=42, temp=1.0`) A/B achieves **`+15.8%`** on prose (`36.4 → 42.2 tok/s`) with **100% 0-ULP identical output**.
   - **Fused Decode/Verify Attention-to-FQ4 (`kernels/attn_core_mg16.h`, `kernels/attn_core.hip`)**: Fuses `fa_mg16_merge_fq4_kernel` and in-register `nc==1` `emit_fq4_regs` directly into `f->act_q` (`int8` + `sx` + `xsum`), eliminating `52` `fq4_quant_x` kernel launches and `52` FP32 `f->att` DRAM round-trips per decode/verify step (opt-out via `OSMOS_MG_NO_FUSE_DEC_FQ4=1`, 0-ULP bit-exact across all SWA/Global paths).
7. **Tier-1 Lossless Engine Upgrades: `v0.35.1` Hardening, Descending-CDF Coupling, 15-Node Branching Tree, Dynamic Shortlist & 4-Shard Parallel Loader (`kernels/{fq4,attn_core_mg16,attn_core_draft_g16,ops_sample,q4x_dflash}.*`, `src/{dflash,mg,model,run,vision}/*`, `tools/serve/*`)**
   - **Backported `libosmos v0.35.1` 0-ULP Hardening**: Uniform-wave WMMA loops (zero `tok_ok` divergence around `v_wmma_i32_16x16x16_iu8`), 16-byte aligned `int4 sB` + rolled sub-block loops in `fq4_gate_up_swiglu_wmma`, double-buffered `sXs[2][BN+1]`, full-wave uniform `fa_df16_merge_kernel`, and poisoned-tail NaN/canary GPU regression tests.
   - **Exact Descending-Probability CDF Sampler + Adaptive Draft Backoff (`kernels/ops_sample.hip`, `kernels/q4x_dflash.hip`, `tools/serve/round*.c`)**: Opt-in `OSMOS_SAMPLE_DESC_CDF=1` (enabled by default in `osmos-muse-glimmer-1.5.sh`) executes an exact 3-pass 10-bit fixed-point `uint64_t` descending-probability radix CDF search with ascending-ID tie-breaking identically in `ops_sample`, `ops_sample_batch`, and `q4x_df_select_lanes_samp` / `df_build_tree_cpu`. Per-lane adaptive backoff (`draft_backoff_observe`, opt-out via `OSMOS_NO_DRAFT_BACKOFF=1`) temporarily skips DFlash-2 (`2→4→8` rounds) after sustained zero-hit runs (`zero_streak >= 4 && ema < 0.22`) while keeping zero-cost Prompt Lookup always active.
   - **DFlash-2 15-Node Branching Tree Speculative Verification (`kernels/attn_core_mg16.h`, `kernels/fq4.hip`, `kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_{layer,step,seq,draft}.c`, `tools/serve/round*.c`)**: Parallel `[rows][16][16]` bigram score lattice (`q4x_df_tree_scores`) + best-first CPU tree expansion (both greedy and shared-uniform coupled sampled trees; default `OSMOS_TREE_NODES=15`, `OSMOS_TREE_SAMPLED=1`), verified in a single `BN=16` WMMA target pass via 0-ULP `fa_mg16_tree_kernel` (page-boundary-safe `phys_row_lane`, zero extra LDS via union-aliased `tree_v`, fused Attention-to-FQ4) and compacted in one race-free GPU launch (`mg_compact_kv_taps` across SWA rings, paged Global Q4_1/Q8_0/F16 KV, and DFlash-2 taps). Multi-lane concurrent batches stay on linear chains. Verified **100% 0-ULP / SHA-256 byte-exact** (`plain == chain == tree`, greedy and seeded sampling) on both Native Meta INT4 (`69.00` greedy / `71.99 tok/s` T=0.7 in `test_mg_dflash_gpu`) and GGUF (`75.92` greedy / `88.79 tok/s` T=0.7, **`6.03×`** over plain!).
   - **Dynamic Session-Aware Draft LM-Head Tile Shortlist + Drafter Micro-Fusions (`kernels/fq4.hip`, `kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_{draft*,seq,step}.c`)**: Zero-duplication tile-indexed `fq4_mat_tiles` + `q4x_df_topk_fast_prob_remap` scores the base 163,840 BPE rows + all 2,112 Harmony/special rows + every rare token tile (`tok >> 4`) seen in the active prompt/session (auto-fallback to full 202K above 93% coverage; target always evaluates full 202,048 vocab -> 0-ULP lossless; opt-out `OSMOS_DF_SHORTLIST=0`, base override `OSMOS_DF_SHORTLIST_BASE`), paired with fused `fq4_df_conv_quant`, `x16_non_fq4` reuse on `conv_proj`/`sel_proj`, and single-quantize paired K/V seeding in `df_seed_lanes` (cutting drafter latency from `12.9 → 10.8 ms`, ~96% of physical DRAM bandwidth with 0 acceptance loss).
   - **4-Shard Interleaved Parallel Meta INT4 Upload, Multi-Core ViT Repack & Binary Tokenizer Cache (`src/mg/hip_mg_make.c`, `src/model/meta_int4.c`, `src/vision/hip_vision.c`)**: 4-worker × 4-slot shard-interleaved NVMe+GPU staging pipeline with `POSIX_FADV_SEQUENTIAL` and unzeroed FQ4 allocations (zeroing only trailing 16 B `GPU_BUFS_PAD`), `cpu_par_rows` parallel `META_VIS_Q4_1`/`Q8_0` repack (ViT-G/14 2.0 GiB load drops to **`803.5 ms`**, 0 bytes leaked), and stat+`fast_hash64` validated binary tokenizer cache in `~/.cache/osmos/tok_*.bin` (`0.041 s → 0.010 s`, opt-out `OSMOS_NO_TOK_CACHE=1`), slashing full 1M-ctx Meta INT4 cold boot from **`8.66 s → 5.39 s` (`-37.8%`)**.

### `libosmos v0.37.0` (Optimized `gs=32` `RM=2`) vs `v0.33.0` Equal-Thermal Live A/B (ROG Flow Z13, Native Meta INT4, 1M Context)

| Metric / Workload | `osmos-0.33.0` (`gs=256`, `73→84°C`, `71.9W`) | `osmos-0.37.0` Pre-RM2 (`gs=32`, `82→83°C`, `67.7W`) | **`osmos-0.37.0` + `RM=2`** (`gs=32`, `75→82°C`, `67.5W`) | Delta / Verification |
|---|---:|---:|---:|---|
| **W4A8 + F16 KV Precision (`test_mg_parity_gpu`)** | `mean_KLD ≈ 0.0112` | `mean_KLD = 0.000402` | **`mean_KLD = 0.000402`** (`top1=16/16`) | **`27.9×` lower KLD**, lossless (`Q8_0 KV`: `0.000526`) |
| **Cold Boot Time (1M Ctx, `kv_tokens=1M`)** | `5.37 s` | `5.96 s` | **`5.48 s`** | **`-8.1%`** vs pre-RM2 (`24.9 GiB` total) |
| **Max Vision Resolution** | `1024 tok/image` | `4096 tok/image` | **`4096 tok/image`** (`299.6 ms` `448×448`) | **`4×` OCR detail** + PNG alpha + Lanczos-3 + EXIF |
| **15-Node Tree Decode (`test_mg_dflash_gpu`, T=0.7)** | `71.99` (INT4) / `88.79 tok/s` (GGUF) | `89.34` (INT4) / `89.54 tok/s` (GGUF) | **`89.93 tok/s`** (`6.07×` INT4) | **`+24.9%` vs `0.33.0`**, **0-ULP EXACT** (`plain == chain == tree`) |
| **Batched `S=4` Drafted (`test_mg_dflash_gpu`)** | — | `133.1 tok/s` | **`135.84 agg tok/s`** | **`+2.1%`**, **0-ULP == S=1 plain** |
| **HTTP `code_greedy` (189→512)** | `449.3` pp (`478.6` eng) / `50.6` dec | `354.1` pp (`431.5` eng) / `44.2` dec | **`386.4` pp (`472.7` eng) / `46.2` dec** | **`+9.5%` eng prefill** (matches `0.33.0`), 0-ULP exact |
| **HTTP `code_sampled` (T=1.0, 512 tok)** | `36.6 tok/s` (`14.10 s`) | `41.8 tok/s` (`12.37 s`) | **`54.4 tok/s`** (`9.55 s`) | **`+48.6%` vs `0.33.0`** |
| **HTTP `code_edit_greedy` (2K→512, Prompt Lookup)** | `607.0` pp / `134.0` dec (`7.03 s`) | `492.3` pp / `161.2` dec (`7.13 s`) | **`528.8` pp (`539.4` eng) / `165.0` dec (`6.78 s`)** | **`+7.4%` pp, `+23.1%` dec**, **beats `0.33.0` total time!** |
| **HTTP `prose_sampled` (179→384)** | `442.4` pp (`570.1` eng) / `27.9` dec | `367.1` pp (`451.2` eng) / `25.7` dec | **`402.7` pp (`503.2` eng) / `27.2` dec** | **`+11.5%` eng prefill**, `+5.8%` decode |
| **HTTP `prefill_10k_cold` (13.2K→118)** | `584.2` pp / `72.4` dec | `469.9` pp / `79.0` dec | **`505.6` pp (`506.7` eng) / `82.0` dec** | **`+7.6%` pp (`-2.0 s` TTFT)**, **`+13.3%` dec vs `0.33.0`** |
| **HTTP `prefill_10k_cached` TTFT (13.2K tok)** | `306.2 ms` (`238.4` eng) | `259.2 ms` (`312.3` eng) | **`249.6 ms`** (`327.7` eng, `53.0K` eff) | **`-18.5%` TTFT vs `0.33.0`** |
| **GPU Ledger & Kernel Spills** | `0 B` leaked / `0` spills | `0 B` leaked / `0` target spills | **`0 B` leaked / `0` spills (all 25 `fq4.o` kernels)** | Verified `llvm-readelf --notes` (`SCR=0`) & `test_fq4_gpu` |

### Same-TDP Isolated A/B (Historical `v0.33.0` Tier-1 Upgrade Progression, Native Meta INT4)

| Workload | Pre-Upgrade Baseline (Linear Chain, Asc CDF) | Upgraded Plan B (15-Node Tree, Desc CDF, 164K Shortlist, 4-Shard Load) | Delta / Parity |
|---|---:|---:|---|
| **Cold Boot Time (1M Ctx)** | `8.66 s` (previous) / `5.44 s` (w/ 4-shard, no tok cache) | **`5.39 s`** | **`-37.8%`** vs `8.66 s` |
| **1M-Ctx GPU Memory** | `23.85 GiB` | **`23.85 GiB`** | **`+0.00 GiB`** (zero extra VRAM) |
| **`code_greedy` (300 tok, HTTP)** | `43.01 tok/s` (`6.98 s`) | **`56.18 tok/s`** (`5.34 s`) | **`+30.6%`**, **SHA-256 EXACT** vs plain (`14.63 tok/s`, `3.84×`) |
| **`code_sampled` (300 tok, T=0.7, seed=42)** | `43.19 tok/s` (`6.95 s`) | **`45.18 tok/s`** (`6.64 s`) | **`+4.6%`**, **SHA-256 EXACT** vs plain (`14.61 tok/s`, `3.09×`) |
| **`code_edit_greedy` (320 tok, Prompt Lookup)** | `202.48 tok/s` (`1.58 s`) | **`192.70 tok/s`** (`1.66 s`) | **`13.1×`** vs plain, **SHA-256 EXACT** |
| **`prose_sampled` (256 tok, T=0.8, seed=42)** | `35.48 tok/s` (`7.21 s`) | **`36.86 tok/s`** (`6.95 s`) | **`+3.9%`**, **SHA-256 EXACT** vs plain (`14.76 tok/s`, `2.50×`) |
| **`pp10k` Cold (11.1K tok)** | `568.04 tok/s` | **`598.37 tok/s`** (live) | **`+5.3%`**, cached slot hit **`97.7 ms`** |
| **Real-Model Kernel Bench (`test_mg_dflash_gpu`, T=0.7 `min_p=0.05`)** | `62.77 tok/s` (linear) | **`69.00`** greedy / **`71.99 tok/s`** sampled (INT4) · **`75.92`** / **`88.79 tok/s`** (GGUF) | **0-ULP EXACT** (`4.90×` INT4 / **`6.03×`** GGUF) |

### Same-TDP 4-Way Engine A/B (Pre-Tier-1 Linear-Chain Baseline, ROG Flow Z13, 60/75/80W Performance, 1M Context, Isolated Idle GPU)

| Workload | Baseline `libosmos` (GGUF) | Gufo 0.44 + `franzmoca v0.1.1` (Meta INT4) | Upgraded `libosmos` (GGUF) | Upgraded `libosmos` (Native Meta INT4) |
|---|---:|---:|---:|---:|
| **1M-Ctx GPU Memory** | `23.88 GiB` | `26.99 GiB` | `23.89 GiB` | **`23.85 GiB`** (`-3.14 GiB` vs Gufo) |
| **Cold Boot Time** | — | — | `10.71 s` | **`8.66 s`** (`-19.1%` vs GGUF) |
| **`code_greedy` (512 tok)** | `40.3 tok/s` (`13.09 s`) | `39.0 tok/s` (`13.62 s`) | `40.7 tok/s` (`12.97 s`) | **`42.2 tok/s`** (**`12.50 s`**, **#1**) |
| **`code_edit_greedy` (2K→512)** | `127.1 tok/s` (`7.16 s`) | `141.7 tok/s` (`7.07 s`) | `133.2 tok/s` (**`7.07 s`**) | `120.0 tok/s` (prefill **`629.2 tok/s`**, **#1 TTFT**) |
| **`prose_sampled` (384 tok)** | `24.5 tok/s` (`16.05 s`) | `22.8 tok/s` (`17.42 s`) | **`24.5 tok/s`** (`16.01 s`) | `23.0 tok/s` (`17.02 s`, fixed-seed **`+15.8%`** vs old) |
| **`prefill_10k_cold` (13.2K)** | `590.2` pp / `76.5` dec (`23.84 s`) | `557.3` pp / `84.5` dec (`25.05 s`) | `571.1` pp / `75.8` dec (`24.61 s`) | **`587.3` pp / `82.7` dec (`23.87 s`)** |
| **`prefill_10k_cached` (13.2K)** | `313.7 ms` TTFT (`1.28 s`, drift) | `408.9 ms` TTFT (`1.01 s`, exact) | `315.7 ms` TTFT (`1.28 s`, drift) | **`317.3 ms` TTFT (`1.20 s`, exact)** |

---

## Patch Environment Variables

- `OSMOS_MG_FAST_PREFILL=1`: Enables cooperative multi-wave prefill attention with fused FQ4 activation quantization (unset = strict 0-ULP exact mode).
- `OSMOS_MG_ATTN_EXACT=1`: Forces strict exact attention mode even if fast prefill is set.
- `OSMOS_MG_NO_FUSE_DEC_FQ4=1`: Disables fused decode/verify Attention-to-FQ4 epilogue (debug/A-B comparison).
- `OSMOS_SAMPLE_DESC_CDF=1`: Enables exact 3-pass fixed-point descending-probability CDF sampling across `ops_sample`, `ops_sample_batch`, and DFlash-2 coupled chain/tree selectors (set by default in `osmos-muse-glimmer-1.5.sh`).
- `OSMOS_TREE_NODES` (default `15`, `0` disables) / `OSMOS_TREE_SAMPLED` (default `1`) / `OSMOS_TREE_TEMP` (default `1.35`) / `OSMOS_TREE_BETA` (default `-0.10`): Controls single-lane DFlash-2 branching tree speculative verification.
- `OSMOS_NO_DRAFT_BACKOFF=1`: Disables per-lane adaptive DFlash-2 backoff on sustained zero-hit high-entropy stretches.
- `OSMOS_DF_SHORTLIST=0` / `OSMOS_DF_SHORTLIST_BASE` (default `163840`): Disables or tunes the dynamic session-aware FQ4 tile shortlist for the drafter LM-head (target always uses full 202K vocab).
- `OSMOS_NO_TOK_CACHE=1`: Disables the stat+hash validated binary tokenizer cache under `~/.cache/osmos/tok_*.bin`.
- `OSMOS_NO_SAMPLED_DRAFT=1`: Disables shared-uniform coupled sampled DFlash-2 drafting (reverts to greedy drafting for A/B comparison).
- `OSMOS_NO_PROMPT_LOOKUP=1` / `--no-prompt-lookup`: Disables Prompt Lookup speculation before DFlash-2 (env var or `osmos-serve` CLI flag).
- `OSMOS_DF_CONV_Q8=0`: Opts out of load-time `Q8_0` quantization for DFlash-2 `conv_proj` tensors.
- `OSMOS_DF_HEAD_Q4=0`: Opts out of `Q4_0` draft LM-head quantization on `Q8_0`/`BF16` checkpoints (enabled by default).
- `OSMOS_DF_NO_W4A8=1`: Disables W4A8 FQ4 drafter path on GGUF checkpoints (debug/comparison; native Meta INT4 stays FQ4).
- `OSMOS_MIX_CHUNK`, `OSMOS_MIX_DECODE_MS`, `OSMOS_MIX_DECODE_ROUNDS`: Mixed prefill+decode scheduler tuning.

---

## How to Apply & Build

```bash
# Clone upstream libosmos v0.37.0 WITH submodules (required for third_party/libevt)
# Recommended location for osmos-muse-glimmer-1.5.sh: $OPS_DIR/libosmos/osmos-0.37.0 (default ~/gufo-ops/libosmos/osmos-0.37.0)
mkdir -p ~/gufo-ops/libosmos && cd ~/gufo-ops/libosmos
git clone --recurse-submodules --branch v0.37.0 https://github.com/mrsirg97-rgb/libosmos osmos-0.37.0
cd osmos-0.37.0

# Apply the gfx1151 optimization patch
patch -p1 < /path/to/rog-flow-z13-strix-halo-ai/patches/libosmos-0.37.0-gfx1151-muse-glimmer.patch

# Build with ROCm (gfx1151, -O3 kernels, -Wall -Werror)
# If using a vendored ROCm tree, pass ROCM=/path/to/rocm-root and DEVICE_LIB_PATH=$ROCM/lib/llvm/amdgcn/bitcode (do NOT export HIP_PATH)
make -j$(nproc) all serve api gpu-build

# Run host & GPU regression suites (0-ULP parity, 1M ctx safety, mixed-scheduler, ViT-G/14)
make tests
make gpu-tests

# Optional: real-model GPU suites accept custom GGUF/Meta INT4 paths via exported environment variables
# (note: upstream libosmos test sources keep /home/sirg/Models/... as fallback when unset):
export OSMOS_MG_MODEL=/path/to/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf
export MG_MODEL=/path/to/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf
export MG_MMPROJ=/path/to/mmproj-Muse-Glimmer-1.5-30B-INT4.gguf
export MG_DRAFTER=/path/to/dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf
./bin/gpu/test_mg_parity_gpu && ./bin/gpu/test_mg_dflash_gpu && ./bin/gpu/test_mg_safety_gpu && ./bin/gpu/test_mg_vision_gpu
```
