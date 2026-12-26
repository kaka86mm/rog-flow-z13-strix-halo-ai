# `libosmos v0.37.1` gfx1151 (RDNA 3.5) Muse Glimmer 1.5 Optimization Patch Notes

`patches/libosmos-0.37.1-gfx1151-muse-glimmer.patch` is a clean unified diff against upstream **`libosmos v0.37.1`** (`ec56a64`) targeting **Meta Muse Glimmer 1.5 (30B Dense hybrid SWA-2048 / Global-NoPE + DFlash-2 `B=16` + ViT-G/14 Vision, 1M context)** on **AMD Radeon 8060S (`gfx1151`, RDNA 3.5, 40 CUs)**.

> **Rebased onto `libosmos v0.37.1` (2026-12)**: Preserves 100% of upstream `v0.34.0`–`v0.37.1` improvements — including **`v0.37.1`'s** `RN==2` deferred scales + coalesced `uint4` stores (`12 waves/SIMD`), burst GEN coalescing (`OSMOS_SAMPLE_MAX=576`), `cache_prompt: false` + **per-token SSE burst streaming**, `auto_stream_ngram`, unified `512T select_lanes_kernel` / `1024T conv_add_rms_wide_kernel`, single-pass checkpointing (`osmos_can_mark_back`), and GCC 15 `_FORTIFY_SOURCE=3` fixes, plus **`v0.36.1`'s 27.9× W4A8 KLD accuracy fix** (`FQ4_ACT_GROUP=32` + quantized integer `xsum`, verified `mean_KLD=0.000402` vs `0.0112` on `v0.33.0`, `top1=16/16`), **4096-token Vision OCR** + PNG alpha compositing + Lanczos-3 + EXIF orientation (`v0.36.0`), **4-tier 128K+ prefill** (`v0.35.4`), zero-extra-VRAM W4A8 drafter activation carving, non-fsync pinned async DMA KV slots, and `--adapter` / `kCbQ4K` drafter support — while layering all of our unique `gfx1151` & Muse Glimmer 1.5 optimizations on top (**incl. Wave 2 `512T` coalesced `select_lanes_kernel`, `fa_mg16_tree_kernel` spill elimination, and `65..512 → split_rm2<32>` SwiGLU dispatch; Wave 3 Contextual Band Draft Shortlist `-75.6%` draft `lm_head` tiles and `512T` coalesced `tree_scores_kernel`**) with **0 warnings, `fq4.o` `40/40 SCR=0`, `q4x_dflash.o` `57/57 SCR=0`, `fa_mg16_tree_kernel` `NW=8` `6/6 SCR=0` / `NW=16` `SCR 288 → 8–32 B`, 0 leaked GPU bytes, and 100% 0-ULP determinism**.
>
> **Note on `kv_tokens` & `kv_q8` sizing in `v0.37.1`**: When `kv_tokens` is omitted from `osmos.json`, `v0.37.1` auto-allocates `parallel × max_context` (`4 × 1M = 4M tokens = 16.25 GiB` in `Q4_1` or `27.6 GiB` in `Q8_0`). Setting `"kv_tokens": 1048576` (included in `services/scripts/osmos*.json.example`) keeps the shared 1M-token global KV pool at **`6.91 GiB`** with `"kv_q8": true` (`~27.7 GiB` total Muse footprint, default in `osmos-meta-int4.json.example` for `15.6×` lower Global KV KLD) or **`4.06 GiB`** with `"kv_q8": false` (`~24.9 GiB` total), ideal for dual-residency alongside `Qwen4-35B-A3B`.

---

## Summary of Optimizations & Hardening

1. **Lossless `gs=32` W4A8 FQ4 Prefill (`RM=2`) & Verify WMMA + BLDS Kernels & `mg_qk_rope_kv_split4` (`kernels/fq4.hip`, `include/osmos/gpu/fq4.h`, `src/mg/hip_mg_bufs.c`)**
   - **Full-Block Single-Buffered `RM=2, RN=4` (`BM=256, BN=64`) Kernels for `gs=32` (`fq4_wmma_blds_rm2_kernel<16>` & `fq4_gate_up_swiglu_split_rm2<32>`)**: Preserves 100% lossless `v0.36.1` `gs=32` W4A8 precision (`mean_KLD=0.000402`, `top1=16/16`, strict 0-ULP bit-exactness) while achieving **`0` VGPR spills (`SCR=0`) across all 40 kernels in `fq4.o`** (up from `25` in `v0.37.0`) and full **8 waves/SIMD (`≤192 VGPRs`, `19.0 KB` union LDS)**:
     - Reuses a single `sb[4]` (`32 VGPRs`) sequentially across `rm=0` and `rm=1` separated by `__builtin_amdgcn_sched_barrier(0)`, halving `aq + asx + axsum` global DRAM/L2 traffic across 16 output tiles/CTA (`fq4_wmma_blds_rm2_kernel`) and assigning each gate/up wave 1 complete 32-row sub-block (`fq4_gate_up_swiglu_split_rm2`), eliminating `sh.e.sw_odd` LDS + 1 barrier per `rn`.
     - Cross-parity VOPD FMA pairing `(rn, 2k)` + `(rn+1, 2k+1)` with `fq4_neg_nofold(dm)`, shift-before-mask nibble unpack, and `fq4_silu_scalar` (preventing AMDGPU SLP vectorization of `expf` into `<8 x float>` VGPR spills) increases `v_dual_fmac_f32` pairing `>10×` per block.
     - Eliminates `RN=2` (`BN=32`) dispatch regression for `33 ≤ n ≤ 512`, keeps `NW=4` (`BM=64`) `fq4_wmma_blds_m16_kernel` for `n≤16, total_tiles≤640`, and adds 4-CTA/token `mg_qk_rope_kv_split4[_ctrl]_kernel` (`64` threads, `SCR=0`) for `8 ≤ n ≤ 32` (`64` CTAs at `M=16` saturating 40 CUs).
   - **Measured `gs=32` Prefill Gains (Equal-Thermal Live HTTP on ROG Flow Z13, Native Meta INT4, 1M ctx)**:
     - `prefill_10k_cold` (13.2K tok): `469.9 → 505.6 tok/s` (**`+7.6%`**, engine `506.7 tok/s`, TTFT `-2.0 s` `28.06 → 26.08 s`, decode **`82.0 tok/s`**).
     - `code_edit_greedy` (1,950→512 tok): prefill `492.3 → 528.8 tok/s` (**`+7.4%`**, engine `539.4 tok/s`), decode **`165.0 tok/s`**, total **`6.78 s`** (faster end-to-end than `v0.33.0`'s `7.03 s`!).
     - Short/medium prompts: `code_greedy` (189 tok) engine prefill `431.5 → 472.7 tok/s` (**`+9.5%`**); `prose_sampled` (179 tok) engine prefill `451.2 → 503.2 tok/s` (**`+11.5%`**); `prefill_10k_cached` TTFT **`249.6 ms`** (`53.0K` eff tok/s, **`-18.5%`** vs `v0.33.0`).
     - Isolated 30B `gs=32` GEMM microbench (`fq4_microbench`): `M=189` `551.3 → 601.4 tok/s` (**`+9.1%`**), `M=2048` `597.0 → 616.6 tok/s`; realistic random-input `gate_up_swiglu` `M=2048` **`+9.7%`** (`44.59 → 40.65 ms`), `ffn_down` `M=512` **`+12.4%`**.
   - **Verified** with `test_fq4_gpu` (incl. `split4` `nt=16`, MultiSpec straddling `48/128/144`, non-256-multiple `3888/4016` partial/OOB canary checks & poisoned tail), `test_mg_attn_gpu`, `test_mg_parity_gpu` (`mean_KLD=0.000402`, 0-ULP prefill == M=1 decode / rollback / concurrent `S=2`), and `test_mg_dflash_gpu` (`89.93 tok/s` 15-node sampled tree, `135.84 agg tok/s` `S=4`, 0-ULP exact).
2. **Packed FP16×2 `Q4_1` / `Q8_0` Dequant & 4-Tier 1M Long-Context Global/SWA Attention (`kernels/port.h`, `kernels/quant_f16.h`, `kernels/attn_core.hip`, `kernels/attn_core_mg16.h`, `kernels/attn_core_draft_g16.h`)**
   - Packed `v_pk_fma_f16` `Q4_1` dequant (`osmos_q4_1_dequant4_u32` with exponent-gap guard `q4_1_fast_ok` for 100% 0-ULP bit-exactness across all FP16 ranges), dedicated 2-wave single-token `fa_mg16_one_kernel`, hoisted `one_page` lookup, explicitly-scoped `d.mg16` flag for `ATTN_ROWS_Q8_0` (keeping MiniCPM5 safely on `attn_core_dec16.h`), `pv_accum16_masked` on `fa_df16_part_kernel` eliminating `0 * V` WMMA boundary hazards, and 16-wave cooperative `fa_mg16_prefill_kernel<16>` for both Global (`>8K`) and SWA (`n>=1024`, halving 39-layer SWA KV reads).
   - **4-Tier Fixed Absolute Chunking (`[0,4K):128`, `[4K,32K):1024`, `[32K,128K):4096`, `[128K,∞):8192`) + `prefill_min` (`256 → 64` at `pos0 >= 16384`)**: Slashes 1M-context split-KV scratch from `2.06 GiB` down to `~112 MiB` (keeping base 1M-context `Q4_1` held VRAM at `18.41 GiB`), preserves exact chunk-prefix invariance across arbitrary lengths (verified 0-ULP in `test_mg_attn_gpu` `test_tier3_32k` on 73 shuffled pages across `32768`/`36864` and `test_tree_extra_paths` at `pos0=4092` for both `Q4_1` and `Q8_0`), and accelerates medium-delta continuations at long contexts.
   - Cooperative multi-wave prefill attention with fused FQ4 activation quantization is enabled via `OSMOS_MG_FAST_PREFILL=1` for `M >= 256` (or `>= 64` at `pos0 >= 16384`) across SWA and Global Muse-Glimmer layers (hashed into `compute_identity`; defaults to strict 0-ULP exact mode when unset and leaves non-MG `dec16` models unaffected).
   - Isolated `gfx1151` Global attention gains:
     - `Q4_1 decode M=1 @64K`: `0.268 → 0.092 ms` (**`2.91×` faster**, beats `Q8_0` `0.148 ms` by `1.61×`).
     - `Q4_1 verify M=16 @64K`: `1.179 → 0.955 ms` (**`+23.5%`**, beats `Q8_0` `0.962–0.989 ms`).
     - `Q4_1 prefill @64K (FAST_PREFILL=1, n=4096)`: `198.49 → 151.72 ms` (**`+30.8%`**, beats `Q8_0` `153.27 ms`).
     - `Q8_0 prefill @64K (FAST_PREFILL=1, n=4096)`: `188.42 → 153.27 ms` (**`+22.9%`**); `@16K` `Q4_1` `+22.7%` / `Q8_0` `+18.0%`.
3. **Fused LM-Head Softcap, Lossless `Q8_0` DFlash-2 `conv_proj` & Buffer/Drafter Hardening (`include/osmos/gpu/fq4.h`, `kernels/fq4.hip`, `src/mg/hip_mg_step.c`, `src/mg/hip_mg_bufs.c`, `src/mg/hip_mg_draft*.c`, `src/mg/hip_mg_make.c`)**
   - `fq4_mat_softcap` fuses `logit_scale + tanh softcap` directly into the target LM-head epilogue (0-ULP exact, saves `25.8 MiB/verify` DRAM roundtrip).
   - Load-time `Q8_0` quantization (`gpu_q8_rows`, opt-out via `OSMOS_DF_CONV_Q8=0`) of the 10 dense `BF16` `conv_proj` tensors (`211 → 112 MiB`, **`-99 MiB` VRAM**), plus `df_seed_all_fq4` bypasses unnecessary `seed_mm_min`/`seed_mm_retry` fallback when all drafter weights are FQ4.
   - Upstream `v0.37.1` already handles `!L->k`/`!L->v` `mm_need`, `df_gw->block * 16`, `f->x16` sizing, and `launch_conv_add_rms<false, true>` decoupling; our patch adds `.mg16 = true` scoping in `src/mg/hip_mg_bufs.c` plus `isfinite(inv)` subnormal overflow guards on `fa_mg16_prefill_kernel<FUSE_FQ4>` & KV stores.
4. **ViT-G/14 Vision Encoder Full-Pipeline `Q4_1` / `Q8_0` Fusion (`include/osmos/gpu/vit_ops.h`, `kernels/vit.hip`, `src/vision/hip_vision_muse.c`)**
   - Vectorized `decode_h<kQ4_1>` + fused `qk_rope_muse_gemm_kernel` & `v_tile_muse_gemm_kernel` (`Q4_1`/`Q8_0`/`BF16`, eliminating 5.66 GB F32 QKV round-trip), fused `up_bias_act_gemm_kernel<kQ4_1, Shape<64,4,4>>` (`vit_up_bias_act_typed`, `spill=0`), fused `out_residual_gemm_kernel<kQ4_1/kBF16, Shape<64,4,4>>` (`vit_out_residual_typed`, eliminating 50 `vit_residual` launches + `v->a` traffic), and `down_dual_residual_kernel<kQ8_0/kQ4_1/kBF16>` (`vit_down_residual_typed` with `decode_hn<4>` + 4-bank conflict-minimum XOR-swizzled 32 KB LDS, halving 50 layers of `Q8_0` `down_w` reads = `-730 MB` DRAM).
   - Full 50-layer `mmproj` `448×448` image encode: **`345.9 → 275.3 ms` (`-20.4%`)**, verified **100% 0-ULP bit-exact** across all pipeline stage dumps and end-to-end 30B multimodal + DFlash-2 Q&A with 0 bytes leaked.
5. **Mixed Prefill + Decode Scheduler, 2048-Tok Zero-Copy Rollback & `osmos-api` Hardening (`tools/serve/`, `tools/api/`, `src/mg/`, `src/text/`, `src/run/`)**
   - **Mixed Prefill+Decode Scheduler (`multi.c`, `kv_sched.c`, `test_serve_safety.c`)**: Dynamically caps prompt prefill piece size to `OSMOS_MIX_CHUNK` (`256`) whenever active decoders (`n_ans > 0`) are running, snaps back to `4096` when idle (`0%` pure prefill regression), enforces time-budgeted + round-capped decode burst (`OSMOS_MIX_DECODE_MS=320`, `OSMOS_MIX_DECODE_ROUNDS=4`, with `OSMOS_MIX_DECODE_MS=0` properly disabling time budget), cutting **mixed decode MAX ITL `7,269.7 ms → 567.2 ms` (`12.8×`)**, covered by the mixed prefill+decode interleaving test in `test_serve_safety.c`.
   - **2048-Token Zero-Copy Rollback & Upstream Non-Destructive Slots (`hip_mg_step.c`, `hip_mg_seq.c`, `hip_mg_draft_make.c`)**: Raises Muse rollback reach `s->back` and `f->df_ring` pad to `2,048` tokens (with `s->prompt_end` clamped on rollback and clearing stale `ctx_bits` when rolling back past `step_pos0`); preserves upstream `v0.37.1`'s non-destructive pinned async DMA KV slots (`slots_read_stream`, `slots_pin`, `MG_STATE_VER = 1u` compatibility; `5,279 / 5,297` tokens reused concurrently in **`174–280 ms`** vs `8,872 ms` cold!).
   - **`osmos-api` & Muse Chat Parser Hardening (`reply.h`, `engine*.c`, `chat.c`, `request_messages.c`, `request_family.c`, `loop_match.c`, `chat_muse_parse.c`, `image.c`, `hip_gpu.c`)**: Lowers disconnect poll `REPLY_WAIT_MS` `500 → 50` for instant cancel/preemption; classifies fast/queue engine errors (`503` / `400 context_length_exceeded`) consistently; immediately flips `/health` to `503` on pipe break; cancels abandoned `engine_image` requests on disconnect; preserves mid-conversation `developer` role for Muse; parses untyped `{}` MCP JSON Schema tool params as proper objects/arrays and accepts generic `to=tool` recipient; handles literal `</atem:invoke>`/`</atem:parameter>` inside code values; retries transient GPU/ACL boot errors (`5×200 ms`).
6. **Gufo-Inspired Hybrid Decode & Native Meta Original INT4 Safetensors Support (`src/model/meta_int4.*`, `tools/serve/prompt_lookup.*`, `kernels/attn_core_mg16.h`, `kernels/q4x_dflash.hip`, `kernels/fq4.hip`)**
   - **Native Meta Original INT4 Safetensors Loader (`src/model/meta_int4.c`, `include/osmos/model/meta_int4.h`, `src/model/gguf.c`, `src/mg/hip_mg_make.c`, `src/vision/mmproj.c`)**: Directly loads Meta's official 4-shard `INT4/` (`fractional_q4`, `gs=256`) + `assistant/` DFlash-2 safetensors + Shard-4 ViT-G/14 vision encoder + `tokenizer.json` into native `FQ4` via 1-pass GPU `fq4_repack_meta_int4` (with HF half-split → adjacent-pair RoPE row permutation on main `q_proj`/`k_proj`, direct `fq4_embed`, and exact `attn_q_norm = qk_scale`, `attn_k_norm = 1.0`). Zero GGUF re-quantization drift, **100% 0-ULP bit-exact ViT-G/14 hash (`4d68604cc50a68b2`)**, **`8.66 s` cold boot** (vs `10.71 s` GGUF, `-19.1%`), **`23.85 GiB` total GPU footprint at 1M context** (vs `26.99 GiB` on Gufo `0.44 + franzmoca v0.1.1`, **`-3.14 GiB` saved**), while preserving 100% GGUF backward compatibility.
   - **Prompt Lookup Speculative Decoding (`tools/serve/prompt_lookup.{h,c}`, `round_plan.c`, `round.c`)**: Runs zero-GPU-cost exact-prefix n-gram lookup over committed conversation history before DFlash-2 (guarded against negative vision `gen_key` sentinels, out-of-vocab IDs, Muse-only Harmony/ATEM framing tokens `>= 200000`, and LFM3 YaRN/LSA boundaries via `oseq_draft_cap`; opt-out via `--no-prompt-lookup` or `OSMOS_NO_PROMPT_LOOKUP=1`), lifting `code_edit_greedy` on GGUF `127.1 → 133.2 tok/s` (`+4.8%`, `7.07 s` total tying Gufo).
   - **Shared-Uniform Coupled Sampled DFlash-2 (`kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_draft.c`, `src/run/hip_engine_mg.c`)**: Couples DFlash-2 lattice selection (`select_lanes_kernel<BF16, true>`) with target `ops_sample_batch` via exact ascending-token-ID CDF order and shared splitmix64 uniform `u(seed, pos0 + j)` (opt-out via `OSMOS_NO_SAMPLED_DRAFT=1`). Fixed-seed (`seed=42, temp=1.0`) A/B achieves **`+15.8%`** on prose (`36.4 → 42.2 tok/s`) with **100% 0-ULP identical output**.
   - **Fused Decode/Verify Attention-to-FQ4 (`kernels/attn_core_mg16.h`, `kernels/attn_core.hip`)**: Fuses `fa_mg16_merge_fq4_kernel` and in-register `nc==1` `emit_fq4_regs` directly into `f->act_q` (`int8` + `sx` + `xsum`), eliminating `52` `fq4_quant_x` kernel launches and `52` FP32 `f->att` DRAM round-trips per decode/verify step (opt-out via `OSMOS_MG_NO_FUSE_DEC_FQ4=1`, 0-ULP bit-exact across all SWA/Global paths).
7. **Tier-1 Lossless Engine Upgrades: `v0.35.1` Hardening, Descending-CDF Coupling, 15-Node Branching Tree, Dynamic Shortlist & 4-Shard Parallel Loader (`kernels/{fq4,attn_core_mg16,attn_core_draft_g16,ops_sample,q4x_dflash}.*`, `src/{dflash,mg,model,run,vision}/*`, `tools/serve/*`)**
   - **Backported `libosmos v0.35.1` 0-ULP Hardening**: Uniform-wave WMMA loops (zero `tok_ok` divergence around `v_wmma_i32_16x16x16_iu8`), 16-byte aligned `int4 sB` + rolled sub-block loops in `fq4_gate_up_swiglu_wmma`, double-buffered `sXs[2][BN+1]`, full-wave uniform `fa_df16_merge_kernel`, and poisoned-tail NaN/canary GPU regression tests.
   - **Exact Descending-Probability CDF Sampler + Adaptive Draft Backoff (`kernels/ops_sample.hip`, `kernels/q4x_dflash.hip`, `tools/serve/round*.c`)**: Opt-in `OSMOS_SAMPLE_DESC_CDF=1` (enabled by default in `osmos-muse-glimmer-1.5.sh`) executes an exact 3-pass 10-bit fixed-point `uint64_t` descending-probability radix CDF search with ascending-ID tie-breaking identically in `ops_sample`, `ops_sample_batch`, and `q4x_df_select_lanes_samp` / `df_build_tree_cpu`. Per-lane adaptive backoff (`draft_backoff_observe`, opt-out via `OSMOS_NO_DRAFT_BACKOFF=1`) temporarily skips DFlash-2 (`2→4→8` rounds) after sustained zero-hit runs (`zero_streak >= 4 && ema < 0.22`) while keeping zero-cost Prompt Lookup always active.
   - **DFlash-2 15-Node Branching Tree Speculative Verification (`kernels/attn_core_mg16.h`, `kernels/fq4.hip`, `kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_{layer,step,seq,draft}.c`, `tools/serve/round*.c`)**: Parallel `[rows][16][16]` bigram score lattice (`q4x_df_tree_scores`) + best-first CPU tree expansion (both greedy and shared-uniform coupled sampled trees; default `OSMOS_TREE_NODES=31`, was `15` prior to §8; `OSMOS_TREE_SAMPLED=1`), verified in a single `BN=16` WMMA target pass via 0-ULP `fa_mg16_tree_kernel` (page-boundary-safe `phys_row_lane`, zero extra LDS via union-aliased `tree_v`, fused Attention-to-FQ4) and compacted in one race-free GPU launch (`mg_compact_kv_taps` across SWA rings, paged Global Q4_1/Q8_0/F16 KV, and DFlash-2 taps). Multi-lane concurrent batches stay on linear chains. Verified **100% 0-ULP / SHA-256 byte-exact** (`plain == chain == tree`, greedy and seeded sampling) on both Native Meta INT4 (`69.00` greedy / `71.99 tok/s` T=0.7 in `test_mg_dflash_gpu`) and GGUF (`75.92` greedy / `88.79 tok/s` T=0.7, **`6.03×`** over plain!).
   - **Dynamic Session-Aware Draft LM-Head Tile Shortlist + Drafter Micro-Fusions (`kernels/fq4.hip`, `kernels/q4x_dflash.hip`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_{draft*,seq,step}.c`)**: Zero-duplication tile-indexed `fq4_mat_tiles` + `q4x_df_topk_fast_prob_remap` scores the base BPE rows (initially `163,840`, lowered to **`32,768` + contextual bands in §11 Wave 3**; `163,840` fallback when `OSMOS_DF_BAND_TILES=0`) + all 2,112 Harmony/special rows + every rare token tile (`tok >> 4`) seen in the active prompt/session (auto-fallback to full 202K above 93% coverage; target always evaluates full 202,048 vocab -> 0-ULP lossless; opt-out `OSMOS_DF_SHORTLIST=0`, base override `OSMOS_DF_SHORTLIST_BASE`), paired with fused `fq4_df_conv_quant`, `x16_non_fq4` reuse on `conv_proj`/`sel_proj`, and single-quantize paired K/V seeding in `df_seed_lanes` (cutting drafter latency from `12.9 → 10.8 ms`, ~96% of physical DRAM bandwidth with 0 acceptance loss).
   - **4-Shard Interleaved Parallel Meta INT4 Upload, Multi-Core ViT Repack & Binary Tokenizer Cache (`src/mg/hip_mg_make.c`, `src/model/meta_int4.c`, `src/vision/hip_vision.c`)**: 4-worker × 4-slot shard-interleaved NVMe+GPU staging pipeline with `POSIX_FADV_SEQUENTIAL` and unzeroed FQ4 allocations (zeroing only trailing 16 B `GPU_BUFS_PAD`), `cpu_par_rows` parallel `META_VIS_Q4_1`/`Q8_0` repack (ViT-G/14 2.0 GiB load drops to **`803.5 ms`**, 0 bytes leaked), and stat+`fast_hash64` validated binary tokenizer cache in `~/.cache/osmos/tok_*.bin` (`0.041 s → 0.010 s`, opt-out `OSMOS_NO_TOK_CACHE=1`), slashing full 1M-ctx Meta INT4 cold boot from **`8.66 s → 5.39 s` (`-37.8%`)**.
8. **EMA-Gated 15↔31-Node Cost-Aware Adaptive Tree & Hybrid Prompt Lookup × DFlash-2 Tree Overlay (`include/osmos/{run/engine,dflash/dflash_core,gpu/attn_core,gpu/fq4}.h`, `kernels/{fq4,attn_core}.hip`, `kernels/attn_core_mg16.h`, `src/dflash/hip_dflash_core.c`, `src/mg/hip_mg_{step,seq,draft}.c`, `tools/serve/{multi.h,multi.c,round_plan.c,round.c}`)**
   - **32-Node Branching Tree Infrastructure (`OSMOS_TREE_MAX=32`, `0` extra VRAM, `0` extra LDS)**: Reuses existing `MG_LOGIT_ROWS=64` and `attn_core_scratch` (`64*max_nc`); splits `fa_mg16_tree_kernel` into 1 (`nt<=16`) or 2 (`nt=17..32`) slices of `MgTreeSlice` (`depth[16]`, `anc[16][16]`, `LDS=13328 B`, `SCR=0` `NW=8` / `8–32 B` `NW=16` after Wave 2 `s_td` + `q_pair`); extends `mg_qk_rope_kv_split4` (`n_tok <= 32`) and `mg_compact_kv_taps` (`path[i] < 32`); verified 0-ULP exact in `test_mg_attn_gpu` across all 32 tree nodes × 4 page boundaries + node-29 compaction.
   - **Cost-Aware + Live EMA-Gated `15↔31` Switching**: Because `M=16 → M=32` verify crosses from 1 to 2 `BN=16` WMMA tiles (`~+16.1%` round time, `82.7 → 96.0 ms`), unconditionally expanding to 31 nodes hurts low-acceptance reasoning/prose while speeding up high-acceptance structured generation. Combining calibrated `T=1.0` `node_prob` cutoff (`OSMOS_TREE_BIG_RATIO=1.165`) inside `df_build_tree_cpu` with live verified acceptance EMA gating (`OSMOS_TREE_EMA_GATE=4.5`) in `round_plan.c` keeps hard reasoning/prose on the fast `M=16` tier (**0% regression**: `code_greedy` exact `46.2 tok/s` / `11.54 s`) while automatically bursting to 31 nodes on high-acceptance coding/templates (`test_mg_dflash_gpu` greedy **`74.94 → 80.57 tok/s`, `+7.5%`, `5.52×`**; 100% 0-ULP exact across `plain == 15-node == 31-node` for both greedy and seeded `T=0.7` / `T=1.0` sampling).
   - **Hybrid Prompt Lookup × DFlash-2 Tree (`pl_overlay_tree`, opt-out `OSMOS_NO_HYBRID_TREE=1`)**: Overlays short 6..15-token historical matches (below pure Prompt Lookup's 12-token threshold) directly onto DFlash-2's branching tree at `0 ms` GPU cost inside the active verify tier (`16` or `32`), protecting top-8 DFlash-2 nodes + ancestor path and removing only childless tail leaves to preserve strict topological order; arms `pl.resume` via `pl_observe` when an overlaid branch wins. Fixed-seed (`seed=42`) 5-way HTTP sweep confirmed `100%` character-exact output parity across all 5 configs (`15_nohyb`, `15_hyb`, `31_r1.25/1.35/1.45`) and `+3.3%` on `code_greedy` (`15_hyb` `46.4` vs `15_nohyb` `44.9 tok/s`).
   - **`kv_q8: true` (`Q8_0` Global KV) Live HTTP A/B**: Enabling `"kv_q8": true` in `osmos.json` costs only **`+2.84 GiB`** GPU memory at full 1M context (`63.76 → 66.60 GiB`, KV pool `4.06 → 6.91 GiB`, `36.73 GiB` RAM still free) and `~2.5%` cold prefill at 60W (`512.4 → 499.4 tok/s`, fully offset to **`557.0 tok/s`** at `75/90/93W + CO -25`), while reducing Global KV quantization KLD **`15.6×`** (`0.008196 → 0.000526`, `top1=16/16`). Enabled by default in `services/scripts/osmos-meta-int4.json.example` (flip to `"kv_q8": false` if running on 64GB systems or prioritizing minimum VRAM).

### 9. `libosmos v0.37.1` Rebase, Two New `gfx1151` `fq4.hip` Upgrades & Muse `S=3..4` Floor Tuning (`kernels/fq4.hip`, `tools/serve/round_plan.c`)

- **`fq4_wmma_blds_m16_kernel<4,4>` (`M=2..16`, 15-node verify across 48 layers + 202K `lm_head`)**: Deferred `d0..dm1` scale loads into `if (is_blk_end)` and added a zero-extra-LDS union-LDS (`float out[16][NW * kTile]`) coalesced `float4` global store epilogue (`VGPR 120 → 103`, **`12 → 14 waves/SIMD`**, `LDS=5040 B`, `SCR=0`, `TILE_LIST` `VGPR=101`; verified 0-ULP in `test_fq4_gpu` including non-64-aligned `rows=32/48` `cta_tiles < 4` canary checks).
- **`fq4_gate_up_swiglu_split_rm2<32>` (`M>64`, 1-pass `gs=32 RM=2` prefill FFN)**: Replaced 16 scalar byte stores with register-packed `osmos_shfl_xor_u32` + `osmos_perm` coalesced `uint4` 16-byte stores (`VGPR=192, LDS=18992 B, SCR=0`, 0 extra LDS, 0-ULP exact).
- **Upstream `v0.37.1` (`b615b36`) `RN==2` Occupancy**: `fq4_wmma_blds_kernel<2,4,8>` (`VGPR 144 → 128`, `10 → 12 waves/SIMD`, `SCR=0`) and `fq4_gate_up_swiglu_split<2,4,16>` (`VGPR 134 → 120`, `10 → 12 waves/SIMD`, `SCR=0`).
- **Muse `S=3..4` `draft_cum` Refinement (`tools/serve/round_plan.c`)**: Passing `m->sv->discrete || m->sv->is_muse` keeps `S=1` (`0.0`) and `S=2` (`0.001`, inside the `M<=32` 12-wave sweet spot) while keeping Muse `S=3..8` at `0.30` (leaving `include/osmos/run/draft.h` and `test_draft.c` untouched). Restores and beats `v0.37.0` `S=4` concurrent throughput (`139.1 → 154.1 tok/s`, **`+10.8%`** vs upstream `0.001` default, **`+6.9%`** vs `v0.37.0`'s `144.2 tok/s`).

#### `fq4.o` ISA Audit (`gfx1151`, `clang-offload-bundler` + `llvm-readobj --notes`, 40/40 kernels `SCR=0` after Wave 3)

| Kernel | VGPR | SGPR | LDS (B) | SCR | Waves/SIMD |
|---|---:|---:|---:|---:|---:|
| `fq4_wmma_blds_m16_kernel<4,4,0,0>` | **103** (was 120) | 34 | 5040 | **0** | **14** (was 12) |
| `fq4_wmma_blds_m16_kernel<4,4,0,1>` (`TILE_LIST`) | **101** | 31 | 5040 | **0** | **14** |
| `fq4_gate_up_swiglu_wmma<1,1>` (`M=2..16`) | **113** | 39 | 5120 | **0** | — |
| `fq4_wmma_blds_kernel<2,4,8>` (`M=17..32`) | **128** (was 144) | 33 | 9776 | **0** | **12** (was 10) |
| `fq4_gate_up_swiglu_split<2,4,16>` (`M=17..32`) | **120** (was 134) | 38 | 9776 | **0** | **12** (was 10) |
| `fq4_gate_up_swiglu_split_rm2<32>` (`M>32`, `uint4`) | **192** | 42 | 18992 | **0** | **8** |

### 10. Wave 2 `gfx1151` Kernel & Dispatch Optimizations (`kernels/q4x_dflash.hip`, `kernels/attn_core_mg16.h`, `kernels/fq4.hip`)

- **`select_lanes_kernel` 512T Coalesced Burst + LDS Sampling Scratch (`kernels/q4x_dflash.hip`)**: Upgraded HIP `select_lanes_kernel<CB, HAS_SAMP>` from 32T single-warp to 16-warp (`512T`) coalesced `succ[cand]` LDS burst (preserving exact ascending `i=0..rank-1` accumulation and `desc_cdf`/ascending-ID coupled sampling) and moved `HAS_SAMP` scratch arrays (`sh_lid`, `sh_ord`, `sh_p`, `sh_pbits`, `sh_kord`, `sh_qm`) into `__shared__`. Eliminates all 3 spills in `q4x_dflash.o` (**`57/57 SCR=0`**; `HAS_SAMP=true` `VGPR 243 → 67–72, SCR 272 → 0`).
- **`fa_mg16_tree_kernel` Spill Elimination & `SWA` Specialization (`kernels/attn_core_mg16.h`)**: Added `__shared__ MgTreeSlice s_td`, replaced dynamic `qa[2 * blk]` / `qa[2 * blk + 1]` indexing inside `#pragma unroll 1` with a 4-case `q_pair` switch (eliminating the 256 B `qa[8]` stack spill identified via disassembly), and specialized `if constexpr (SWA)` around `pre_row_off` / `phys_row_lane`. Cuts `attn_core.o` total spills **`97 → 91`**: all 6 `NW=8` tree kernels hit **`SCR=0`** (`VGPR 213–217 → 205–213`), and all 6 `NW=16` tree kernels drop **`SCR 288 → 8–32 B`** (`-89%` to `-97%`, `VGPR=192, LDS=13328 B`).
- **`fq4_gate_up_swiglu` `65..512` Dispatch → `split_rm2<32>` (`kernels/fq4.hip`)**: Changed `if (n <= 32u || (n > 64u && n <= 512u))` to `if (n <= 32u)` so `n ∈ [65, 512]` routes to `uint4`-coalesced `fq4_gate_up_swiglu_split_rm2<32>`. Verified via `MG_PROFILE=2` on `3 × pf_250` (`ptok=373`): `read steps` **`758.284 → 740.594 ms` (`-2.3%`)**, `ffn` **`550.612 → 532.383 ms` (`-3.3%`)**, **`test_fq4_gpu` 0-ULP PASS**, `fq4.o` **`37/37 SCR=0`** (Wave 2 milestone; **`40/40`** after Wave 3).
- **Tested & Reverted (`fq4_gate_up_swiglu_split_m16<4>`)**: Prototype 1-pass `ob×4` CTA kernel for `n≤16` (`VGPR=107, LDS=6144 B, SCR=0`, 0-ULP exact) was **reverted** after `MG_PROFILE=1/2` showed zero `ffn` improvement (`64.484 → 64.499 ms`, pure DRAM bandwidth ceiling) and `+0.4%–0.6%` launch overhead from extra `sum8_xsum_kernel` calls (`decode steps 72.858 → 73.138 ms` on `zh`, `76.230 → 76.725 ms` on `s4`).

#### Wave 2 `q4x_dflash.o` & `fa_mg16_tree_kernel` ISA Audit (`gfx1151`, `clang-offload-bundler` + `llvm-readobj --notes`)

| Object / Kernel | VGPR | SGPR | LDS (B) | SCR | Notes |
|---|---:|---:|---:|---:|---|
| `q4x_dflash.o`: `select_lanes_kernel<0/1/2, false>` | `42 / 36 / 45` | `43 / 45 / 43` | `5764 / 9348 / 3460` | **0** | 16-warp `512T` coalesced |
| `q4x_dflash.o`: `select_lanes_kernel<0/1/2, true>` | **`71 / 72 / 67`** (was 243) | `66 / 67 / 66` | `6216 / 9800 / 3912` | **0** (was 272) | **`57/57` kernels `SCR=0`** |
| `attn_core.o`: `fa_mg16_tree_kernel<8u, Fmt=0/1/2, SWA=1>` | **`205 / 211 / 209`** | 98 | 13328 | **0** (was 288) | `q_pair` + `s_td` + `SWA` |
| `attn_core.o`: `fa_mg16_tree_kernel<8u, Fmt=0/1/2, SWA=0>` | **`205 / 213 / 208`** | 102 | 13328 | **0** (was 288) | `6/6` `NW=8` `SCR=0` |
| `attn_core.o`: `fa_mg16_tree_kernel<16u, Fmt=0/1/2, SWA=1>` | 192 | 98 | 13328 | **`32 / 8 / 8`** (was 288) | **`-89%` to `-97%`** |
| `attn_core.o`: `fa_mg16_tree_kernel<16u, Fmt=0/1/2, SWA=0>` | 192 | 102 | 13328 | **`32 / 20 / 20`** (was 288) | `attn_core.o` spills `97 → 91` |

#### Wave 2 `MG_PROFILE=1/2` Stage Ablation & STAPM-Stabilized Fixed-Prompt A/B (`cache_prompt: false`, `kv_q8: true`, `ai-75w-uv25`)

| Workload / Stage | `v371-prev` | **`v371-final` (Wave 2)** | Delta |
|---|---:|---:|---|
| **`pf_250` (`ptok=373`, `MG_PROFILE=2` `read steps`)** | `758.284 ms` (`ffn 550.612 ms`) | **`740.594 ms`** (`ffn 532.383 ms`) | **`-2.3%` (`ffn -3.3%`)** |
| **`pf_250` (`ptok=373`, HTTP n=3, STAPM-stab)** | `542.7 tok/s` (`0.687 s`) | **`552.8 tok/s`** (`0.675 s`) | **`+1.9%`** (rev-order `+9.0%`) |
| **`pf_2k` (`ptok=2573`, sym mean of fwd+rev)** | `555.5 tok/s` (`569.3 / 541.6`) | **`560.8 tok/s`** (`555.6 / 565.9`) | **`+1.0%`** (chassis-soak canceled) |
| **`pf_13k` (`ptok=16103`, sym mean of fwd+rev)** | `552.3 tok/s` (`552.2 / 552.4`) | **`550.0 tok/s`** (`542.7 / 557.2`) | `-0.4%` (tie; cold `556.5 vs 556.9`) |
| **`code_edit` decode (256 tok, identical prompt)** | `92.9 tok/s` (`2.756 s`) | **`92.9 tok/s`** (`2.757 s`) | `0.0%` |
| **`json_reason` decode (256 tok, identical prompt)** | `50.8 tok/s` (`5.043 s`) | **`50.8 tok/s`** (`5.038 s`) | `0.0%` |
| **`zh_prose` decode (256 tok, identical prompt)** | `58.4 tok/s` (`4.384 s`) | **`58.3 tok/s`** (`4.388 s`) | `-0.1%` |
| **`s4` `dflash draft` (`MG_PROFILE=2`)** | `18.642 ms` | **`18.451 ms`** | **`-1.0%`** |
| **`s4_3run_avg` (STAPM-stab, `4×192 tok`)** | `120.5 tok/s` (`[122.9, 122.5, 116.3]`) | **`123.3 tok/s`** (`[114.9, 127.5, 127.4]`) | **`+2.3%`** (`fixed`: `123.1 → 125.8`, `+2.2%`) |

### 11. Wave 3 (Combo A): Contextual Band Draft Shortlist & `512T` Coalesced `tree_scores_kernel` (`kernels/fq4.hip`, `kernels/q4x_dflash.hip`, `src/mg/*.c`)

- **Contextual Band Draft Shortlist (`include/osmos/gpu/fq4.h`, `kernels/fq4.hip`, `src/mg/{mg_impl.h,hip_mg_draft_make.c,hip_mg_seq.c,hip_mg_step.c,hip_mg_draft.c,hip_mg_make.c}`)**: Shrinks Muse DFlash-2's drafter `lm_head` shortlist from static `163,840` + `2,112` special rows (`10,374/12,628` tiles, `587 MB` FQ4) down to **`32,768` base + `2,112` special + GPU-selected band-argmax & `hot_delta` tiles** computed directly from the target's `f->logits` inside `step_impl` (zero extra host syncs, `~76 KB` device/mapped buffers, clean fallback when `!s->has_ctx`; target always scores the full `202,048` vocab for 100% 0-ULP losslessness).
  - `logits_tile_max_kernel` scans full `[0, total_tiles)` for the global peak (`gmax_ord_buf`) while recording `tile_max_buf` for `[tile_lo, tile_hi)`, preventing base-vocab peaks in `[0, 32K)` from causing false full-vocab fallback.
  - Tuned default for Muse `final_logit_softcapping = 20.0`: **`OSMOS_DF_BAND_TILES=32`, `OSMOS_DF_BAND_DELTA=8.0`, `OSMOS_DF_SHORTLIST_BASE=32768`** (beat `BAND_TILES=16` on all 4 workloads in tuning sweep: `94.9 / 51.2 / 59.9 / 129.3` vs `94.6 / 51.2 / 59.9 / 128.2`). Active tiles drop **`10,374 → 2,532/12,628` (`40.5K` rows, `144 MB`, `-75.6%`)** on S=1 and **`3,159/12,628` (`50.5K` rows, `179 MB`)** on S=4, cutting `MG_PROFILE=1` `dflash draft` avg latency by **`1.84–2.23 ms`** (`code_edit` `12.38 → 10.49 ms`, `json_reason` `11.43 → 9.59 ms`, `zh_prose` `11.86 → 9.63 ms`, `s4` `17.78 → 15.86 ms`).
  - Added `avg_tiles` reporting to `MG_PROFILE` and unit test `test_fq4_logits_band_tiles()` (Case A/B base-vocab peak, `n_rows=1/15`, NaN/Inf, bounds guards).
- **`512T` 16-Warp Coalesced `tree_scores_kernel<CB>` (`kernels/q4x_dflash.hip`)**: Upgraded single-stream branching-tree scorer from `32T` uncoalesced scalar loads to `512T` 16-warp coalesced LDS burst matching `select_lanes_kernel` (`SCR=0`, ABBA `draft` tied `12.46 vs 12.53 ms`). Verified in `test_q4x_dflash_ops_gpu` `tree_scores_parity()`: 0-ULP bit-exact at `cap=0`, 0-ULP vs `ops_softcap` at `cap=30` (host rel err `1.25e-07`), and exact greedy-path parity vs `q4x_df_select_lanes_typed` across `Q8_0`/`BF16`/`Q4_K`.
- **Tested & Reverted (`fq4_gate_up_swiglu_wmma_m16`)**: Prototype 1-pass `ob=78` CTA kernel for `n≤16` (`VGPR=179, SGPR=33, LDS=5476, SCR=0`, 0-ULP exact) was **reverted** after ABBA thermal-equalized testing on `code_edit` showed **`+0.36%` slower `decode steps`** (`72.39 / 72.28 ms` vs `72.07 / 72.09 ms`) and **`+0.37%` slower `MG_PROFILE=2 ffn`** (`72.283 ms` vs `72.013 ms`). Both call sites restored to `fq4_gate_up_swiglu_wmma<1, 1>`.

#### Wave 3 ISA Audit (`gfx1151`, `clang-offload-bundler` + `llvm-readobj --notes`)

| Object / Kernel | VGPR | SGPR | LDS (B) | SCR | Notes |
|---|---:|---:|---:|---:|---|
| `fq4.o`: `clear_band_bufs_kernel` | 5 | 10 | 0 | **0** | **`40/40` kernels `SCR=0`** |
| `fq4.o`: `logits_tile_max_kernel` | 14 | 14 | 64 | **0** | Full-vocab `gmax_ord_buf` scan |
| `fq4.o`: `logits_band_mark_kernel` | 11 | 14 | 0 | **0** | Per-band argmax + `hot_delta` |
| `q4x_dflash.o`: `tree_scores_kernel<0/1/2>` | `29 / 29 / 36` | `28 / 29 / 27` | `5632 / 9216 / 3328` | **0** | **`57/57` kernels `SCR=0`** |

#### Wave 3 STAPM-Stabilized Equal-Thermal A/B: `w3_final` vs `w2_base` (`cache_prompt: false`, `kv_q8: true`, `ai-75w-uv25`)

| Workload | `w2_base` | **`w3_final` (`b32_d8_32k`)** | Delta |
|---|---:|---:|---|
| **`code_edit` decode (256 tok)** | `92.8 tok/s` (`2.757 s`) | **`95.0 tok/s`** (`2.696 s`) | **`+2.29%`** |
| **`json_reason` decode (256 tok)** | `50.6 tok/s` (`5.059 s`) | **`51.4 tok/s`** (`4.983 s`) | **`+1.52%`** |
| **`zh_prose` decode (256 tok)** | `58.4 tok/s` (`4.380 s`) | **`59.9 tok/s`** (`4.277 s`) | **`+2.41%`** |
| **`s4_3run_avg` (`4×192 tok`)** | `118.0 tok/s` (`[115.4, 123.1, 115.4]`) | **`120.5 tok/s`** (`[122.3, 121.9, 117.4]`) | **`+2.14%`** |
| **`pf_250` (`ptok=373`, reverse-order)** | `550.5 tok/s` (`0.678 s`) | **`550.6 tok/s`** (`0.678 s`) | **`+0.02%`** |
| **`pf_450` (`ptok=593`, reverse-order)** | `522.0 tok/s` (`1.136 s`) | **`520.1 tok/s`** (`1.140 s`) | `-0.37%` |
| **`pf_2k` (`ptok=2573`, reverse-order)** | `553.3 tok/s` (`4.651 s`) | **`552.5 tok/s`** (`4.657 s`) | `-0.14%` |
| **`pf_13k` (`ptok=16103`, reverse-order)** | `541.4 tok/s` (`29.744 s`) | **`540.3 tok/s`** (`29.803 s`) | `-0.20%` |

#### Equal-Thermal HTTP A/B: `osmos-0.37.1+opt` vs `osmos-0.37.0` (ROG Flow Z13, `ai-75w-uv25`, `kv_q8: true`, `edge 50.0°C / Tctl 52.8°C`)

| Workload | `osmos-0.37.0` | **`osmos-0.37.1 + opt`** | Delta |
|---|---:|---:|---|
| **`prefill_13k` (18,133 tok)** | `552.6 tok/s` (`32.814 s`) | **`554.6 tok/s`** (`32.696 s`) | **`+0.4%`** |
| **`prefill_2k` (2,881 tok)** | `556.3 tok/s` (`5.178 s`) | **`558.4 tok/s`** (`5.159 s`) | **`+0.4%`** |
| **`code_edit` decode (256 tok)** | `101.0 tok/s` (`57` chunks) | **`102.3 tok/s`** (`253` chunks) | **`+1.3%`** |
| **`json_reason` decode (256 tok)** | `49.8 tok/s` (`84` chunks) | **`60.0 tok/s`** (`253` chunks) | **`+20.5%`** |
| **`zh_prose` decode (256 tok)** | `59.7 tok/s` (`54` chunks) | **`70.6 tok/s`** (`253` chunks) | **`+18.3%`** |
| **`s4_concur` (3-run avg, `4×192 tok`)** | `144.2 tok/s` (`cum=0.30`) | **`154.1 tok/s`** (`[154.0, 158.3, 149.9]`, `muse S=3..4 cum=0.30`) | **`+6.9%`** (`+10.8%` vs `0.001` default `139.1`) |
| **`sse_cadence` (128 tok)** | `18` chunks (`ratio 0.14`) | **`125` chunks (`ratio 0.98`)** | **`7.0×` smoother** |
| **`cache_prompt: false`** | ignored (`138 reused`) | **`0 reused (none)`** × 2 | verified |
| **GTT Used (co-resident)** | `65.06 GiB` | **`65.05 GiB`** | `-0.01 GiB` |

### Historical `libosmos v0.37.0` (`gs=32` `RM=2` + EMA-Gated `15↔31` Hybrid Tree) vs `v0.33.0` Equal-Thermal Live A/B (Native Meta INT4, 1M Context)

| Metric / Workload | `osmos-0.33.0` (`gs=256`, `73→84°C`, `71.9W`) | `osmos-0.37.0` Pre-RM2 (`gs=32`, `82→83°C`, `67.7W`) | **`osmos-0.37.0` + `RM=2` + Hybrid `15↔31`** (`gs=32`, `kv_q8=false`) | Delta / Verification |
|---|---:|---:|---:|---|
| **W4A8 + F16 KV Precision (`test_mg_parity_gpu`)** | `mean_KLD ≈ 0.0112` | `mean_KLD = 0.000402` | **`mean_KLD = 0.000402`** (`top1=16/16`) | **`27.9×` lower KLD**, lossless (`kv_q8=true`: `0.000526`, `+2.84 GiB`) |
| **Cold Boot Time (1M Ctx, `kv_tokens=1M`)** | `5.37 s` | `5.96 s` | **`5.44 s`** (`+0.00 GiB` vs 15-node) | **`-8.7%`** vs pre-RM2 (`24.9 GiB` total) |
| **Max Vision Resolution** | `1024 tok/image` | `4096 tok/image` | **`4096 tok/image`** (`299.6 ms` `448×448`) | **`4×` OCR detail** + PNG alpha + Lanczos-3 + EXIF |
| **Tree Decode (`test_mg_dflash_gpu`, INT4)** | `69.0` g / `72.0` s (15-node) | `74.9` g / `89.3` s (15-node) | **`80.57` g (`5.52×`, 31-node) / `90.14` s (`6.13×`, 15-node)** | **`+7.5%` greedy vs 15-node**, **`+25.2%` sampled vs `0.33.0`**, **0-ULP EXACT** |
| **Batched `S=4` Drafted (`test_mg_dflash_gpu`)** | — | `133.1 tok/s` | **`133.8–135.8 agg tok/s`** | **0-ULP == S=1 plain** |
| **HTTP `code_greedy` (189→512)** | `449.3` pp (`478.6` eng) / `50.6` dec | `354.1` pp (`431.5` eng) / `44.2` dec | **`392.7` pp (`482.3` eng) / `46.2` dec (`11.54 s`)** | **`+11.8%` eng prefill**, 0% EMA-gate regression, 0-ULP exact |
| **HTTP `code_sampled` (T=1.0, 512 tok)** | `36.6 tok/s` (`14.10 s`) | `41.8 tok/s` (`12.37 s`) | **`54.4–59.0 tok/s`** (`8.81–9.55 s`) | **`+48.6–61.2%` vs `0.33.0`** |
| **HTTP `code_edit_greedy` (2K→512, Prompt Lookup)** | `607.0` pp / `134.0` dec (`7.03 s`) | `492.3` pp / `161.2` dec (`7.13 s`) | **`522.3–528.8` pp / `163.8–170.6` dec (`6.68–6.85 s`)** | **`+7.4%` pp, `+22–27%` dec**, **beats `0.33.0` total time!** |
| **HTTP `structured_json_greedy` (512 tok)** | — | — | **`183.1 tok/s`** (`3.41 s`, `12.5×`) | Prompt Lookup + Hybrid Tree, 0-ULP exact |
| **HTTP `prose_sampled` (179→384)** | `442.4` pp (`570.1` eng) / `27.9` dec | `367.1` pp (`451.2` eng) / `25.7` dec | **`399.7–402.7` pp (`498–503` eng) / `26.1–27.2` dec** | **`+10.4–11.5%` eng prefill** |
| **HTTP `prefill_10k_cold` (13.2K→118)** | `584.2` pp / `72.4` dec | `469.9` pp / `79.0` dec | **`500.7–512.4` pp / `82.0–84.6` dec** | **`+7.6–9.0%` pp (`-2.0 s` TTFT)**, **`+16.9%` dec vs `0.33.0`** |
| **HTTP `prefill_10k_cached` TTFT (13.2K tok)** | `306.2 ms` (`238.4` eng) | `259.2 ms` (`312.3` eng) | **`249.6–251.1 ms`** (`326–328` eng, `52.7–53.0K` eff) | **`-18.5%` TTFT vs `0.33.0`** |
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
- `OSMOS_TREE_NODES` (default `31`, `0` disables, `15` forces 15-node) / `OSMOS_TREE_EMA_GATE` (default `4.5`, live verified acceptance EMA threshold to unlock 31-node `M=32` tier; `0` always eligible) / `OSMOS_TREE_BIG_RATIO` (default `1.165`, calibrated `T=1.0` expected-token cutoff ratio for 31 vs 15 nodes) / `OSMOS_TREE_SAMPLED` (default `1`) / `OSMOS_TREE_TEMP` (default `1.35`) / `OSMOS_TREE_BETA` (default `-0.10`): Controls single-lane DFlash-2 adaptive branching tree speculative verification.
- `OSMOS_NO_HYBRID_TREE=1`: Disables Hybrid Prompt Lookup × DFlash-2 Tree overlay for short (6..15-token) historical matches.
- `OSMOS_NO_DRAFT_BACKOFF=1`: Disables per-lane adaptive DFlash-2 backoff on sustained zero-hit high-entropy stretches.
- `OSMOS_DF_SHORTLIST=0` / `OSMOS_DF_BAND_TILES` (default `32`, `0` disables contextual bands) / `OSMOS_DF_BAND_DELTA` (default `8.0`, logits below global peak) / `OSMOS_DF_SHORTLIST_BASE` (default `32768` when bands enabled, `163840` when `BAND_TILES=0`): Disables or tunes the dynamic session-aware + contextual band FQ4 tile shortlist for the drafter LM-head (target always uses full 202K vocab).
- `OSMOS_NO_TOK_CACHE=1`: Disables the stat+hash validated binary tokenizer cache under `~/.cache/osmos/tok_*.bin`.
- `OSMOS_NO_SAMPLED_DRAFT=1`: Disables shared-uniform coupled sampled DFlash-2 drafting (reverts to greedy drafting for A/B comparison).
- `OSMOS_NO_PROMPT_LOOKUP=1` / `--no-prompt-lookup`: Disables Prompt Lookup speculation before DFlash-2 (env var or `osmos-serve` CLI flag).
- `OSMOS_DF_CONV_Q8=0`: Opts out of load-time `Q8_0` quantization for DFlash-2 `conv_proj` tensors.
- `OSMOS_DF_HEAD_Q4=0`: Opts out of `Q4_0` draft LM-head quantization on `Q8_0`/`BF16` checkpoints (enabled by default).
- `OSMOS_DF_NO_W4A8=1`: Disables W4A8 FQ4 drafter path on GGUF checkpoints (debug/comparison; **native Meta INT4 fails startup** if set, as it requires FQ4/W4A8).
- `OSMOS_MIX_CHUNK`, `OSMOS_MIX_DECODE_MS`, `OSMOS_MIX_DECODE_ROUNDS`: Mixed prefill+decode scheduler tuning.

---

## How to Apply & Build

```bash
# Clone upstream libosmos v0.37.1 WITH submodules (required for third_party/libevt)
# Recommended location for osmos-muse-glimmer-1.5.sh: $OPS_DIR/libosmos/osmos-0.37.1 (default ~/gufo-ops/libosmos/osmos-0.37.1)
mkdir -p ~/gufo-ops/libosmos && cd ~/gufo-ops/libosmos
git clone --recurse-submodules --branch v0.37.1 https://github.com/mrsirg97-rgb/libosmos osmos-0.37.1
cd osmos-0.37.1

# Apply the gfx1151 optimization patch
patch -p1 < /path/to/rog-flow-z13-strix-halo-ai/patches/libosmos-0.37.1-gfx1151-muse-glimmer.patch

# Build with ROCm (gfx1151, -O3 kernels, -Wall -Werror)
# If using a vendored ROCm tree, pass ROCM=/path/to/rocm-root and DEVICE_LIB_PATH=$ROCM/lib/llvm/amdgcn/bitcode (do NOT export HIP_PATH)
# Note: gpu-build already includes serve
make -j$(nproc) all api gpu-build

# Run host, API & GPU regression suites (0-ULP parity, 1M ctx safety, mixed-scheduler, ViT-G/14)
make tests api-test
make gpu-tests

# Optional: real-model GPU suites accept custom GGUF or Meta INT4 paths via exported environment variables
# (note: upstream libosmos test sources keep /home/sirg/Models/... as fallback when unset):
export OSMOS_MG_MODEL=/path/to/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf   # or /path/to/muse-glimmer-1.5-int4/INT4
export MG_MODEL=/path/to/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf         # or /path/to/muse-glimmer-1.5-int4/INT4
export MG_MMPROJ=/path/to/mmproj-Muse-Glimmer-1.5-30B-INT4.gguf      # or /path/to/muse-glimmer-1.5-int4/INT4
export MG_DRAFTER=/path/to/dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf # or /path/to/muse-glimmer-1.5-int4/assistant
./bin/gpu/test_mg_parity_gpu && ./bin/gpu/test_mg_dflash_gpu && ./bin/gpu/test_mg_safety_gpu && ./bin/gpu/test_mg_vision_gpu
```
