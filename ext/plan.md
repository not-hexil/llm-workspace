# Plan: VoltaXceed-style speed for Qwen4-35B-A3B on one RTX 5070 Ti

**Halted 2026-12-23.** Basalt and Strata are being tested instead; see `docs/benchmark.md` section 8.

Status before the halt: started 2026-12-22. Done: A1 (MTP n-max 4 best), A2 (DFlash2: no gain over MTP), A3 (ngram-mod: edits 2.4–2.7×), A4 (no gain), B0 (11/11 tests, planner OK), B1 (sm_120a build, kcheck 0 failures), B2 and B3 (see table rows), quality screen. Track A best: `draft-mtp,ngram-mod`, n-max 4, 27 CPU layers. Results in `docs/benchmark.md` section 8. Lossless gate revised: see 4.0.

Source analysed: `~/Projects/VoltaXceed` (was `ext/VoltaXceed`; moved 2026-12-22) (github.com/not-hexil/VoltaXceed, v0.3.7, commit 368e8b3). All VoltaXceed numbers below are the project's own claims from its docs; none are verified here.

## 1. Goal and baseline

Goal: raise single-user decode speed of Qwen4-35B-A3B on this machine without a quality loss (greedy output must match non-speculative output token for token).

Our baseline (llama.cpp b13423, `UD-Q4_K_XL`, from `docs/benchmark.md`):

| Context | CPU expert layers | Prefill tok/s | Decode tok/s |
| --- | --- | --- | --- |
| 64K | 23 | ~1065 | ~67–71 |
| 256K | 29 | ~776 | ~60 |
| 256K + MTP (`draft-mtp`, default 3 drafts) | 31 | ~728 | 55–73, about half the drafts accepted |

VoltaXceed's closest setup is one V100-16GB with the rest of the model in host RAM:

| Mode | Decode tok/s (their claim) |
| --- | --- |
| No speculation ("Raw", FITQ-4.2bpw) | ~90 |
| Lossless DFlash2-B16, prose | ~145 (accepted length E[τ] ≈ 2.5) |
| Lossless DFlash2-B16, code | ~270–290 (E[τ] ≈ 6.5–7) |
| Lossless DFlash2-B16, structured text | ~375–390 (E[τ] ≈ 8) |

Their no-speculation number is only about 30% above ours. Almost all of the headline speed comes from speculative decoding with a strong block drafter, plus an engine built so that verifying 8–16 tokens costs little more than decoding 1.

## 2. How VoltaXceed gets its speed (ranked by impact on a single 16 GB card)

### 2.1 Block drafter plus cheap multi-token verification (largest effect: 1.6–4.3×)
- **Block drafter.** DFlash2-B16 is a 5-layer drafter that proposes a block of up to 16 tokens in one forward pass. It reads hidden states taken from target layers 20/24/28/32/36. Files: `src/spec/dflash2_engine.cuh`, `src/spec/dflash2_cuda.cu`.
- **Tree verification.** Candidate trees are checked in one target pass of R rows (`src/exec/window.h`, `src/spec/spec_step_runtime.cuh`, `src/spec/tree_ops.cuh`). Every weight read is shared by all candidate tokens, so a 16-row window costs much less than 16 single decodes.
- **Multi-row tensor-core kernels.** Decode kernels are built for R = 2..16 rows: `src/kern/dense_tc2*.cuh`, `src/arch/volta/l1x_tc2_volta.cuh`, and `hc3_expert*.cuh` for MoE experts. Without them, verification would be too slow to pay off.
- **Fallback drafters.** When the block drafter fails, cheaper sources fill in: token recycling (`token_recycling.h`), an n-gram/suffix drafter for repetitive text (`prose.cpp`, `suffix_drafter.h`), and a smaller 64K draft vocabulary (`assets/qwen4_en_vocab64k_ids.txt`).
- **Relaxed acceptance (default, not lossless).** The default mode accepts near-miss tokens (`relax 0.30`). We would use only the lossless mode (`--no-relax`).

### 2.2 Placement of individual experts across GPU and CPU (second largest)
- **Per-expert placement.** llama.cpp's `n-cpu-moe` moves all experts of whole layers to the CPU. VoltaXceed instead places individual experts. Hot experts stay in VRAM, ranked by a routing-popularity profile (`assets/qwen4_popularity.txt`). Every remaining byte is priced by the critical-path time it saves: `src/mem/market.*`, `src/offload/market_dyn.*`.
- **Three grades of transfer** (`src/offload/sched.*`):
  - urgent pulls over PCIe;
  - prefetch predicted by router lookahead for the current and next 2 layers;
  - background refills when the link is idle.
- **CPU computes cold experts in parallel.** A pinned CPU worker pool runs the cold experts with int8 AVX2 kernels while the GPU pulls others over PCIe (`src/offload/cpu_lane.*`, `cpu_kernels.cpp`, `e2cpu/`). Their claim: about 50% of misses go each way.
- **Work stealing.** Each CPU chunk carries an atomic claim word, and the GPU steals chunks the CPU has not started, so a slow CPU thread never stalls the step (`src/exec/lane.h`, `src/offload/moe_stage_gpu.cuh`).
- **"100% VRAM cliff".** Their rule: a model that fits fully in VRAM is 35–45% faster than one at 98%. Choose the quantization tier with that in mind.

### 2.3 Quantization formats designed around the kernels
- **Precision split.** Dense projections stay in Q8_0, routers in BF16, and routed experts get 2.2–5.1 bpw custom codecs:
  - VTQ (Volta tensor-core direct): `src/kern/vtq_direct.cuh`, `src/quant/vtq.h`;
  - FITQ (Hadamard plus trellis): `src/kern/fitq_kernels.cuh`.
- **Per-layer embeddings (PLE)** live in host RAM, not VRAM.

### 2.4 Kernels and runtime
- **Volta kernels** (`src/arch/volta/`): FP16 tensor-core GEMV/GEMM using the `mma.m8n8k4` instruction, fused gate+up+SiLU MoE prefill, FlashAttention-2 prefill, and a parallel WY recurrence for the Gated DeltaNet (GDN) linear-attention layers.
- **Captured CUDA graphs** per row bucket.
- **A self-selecting kernel registry** (`src/kern/registry.*`) with exact/lossy grading checked by KL against a CPU FP32 reference.
- **Startup hardware probe and planner** (`src/probe`, `src/plan`). They measure bandwidths and choose the residency plan with dynamic programming.

### 2.5 Portability: what is Volta-only and what is not
- **Arch packs.** The engine is a fork of an upstream ("CUDAXceed") with pluggable architecture packs (`cmake/arch_pack.cmake`).
  - `src/arch/volta/` holds the Volta-only kernels (about 8K lines).
  - `src/arch/portable/` is a generic pack for sm_61 to sm_121a.
- **Existing Blackwell code.** The core already has sm_80+ tensor-core decode kernels (`dense_tc2_16816.cuh`, `mma.m16n8k16`). It also has sm_120 code: a native NVFP4 decode path and an FP4 MMA feature flag in `src/gpu/arch_policy.cuh`.
- **CPU kernels.** AVX-512 variants exist as an opt-in (`VX_CPU_ISA=avx512|avx512vnni`).
- **Model compatibility.** Our `UD-Q4_K_XL` GGUF has `general.architecture = qwen4exp`, the architecture the engine targets. Standard formats (Q4_K, Q5_K, Q6_K, Q8_0, IQ*) are in its list of 44 supported formats.
- **Toolchain.** CUDA 13 drops sm_70 but supports sm_75+, so our CUDA 13.5 can build an sm_120 target.
- **Size and caveats.** The codebase is large (about 200K lines, very large single-file CUDA modules) and comes from a single maintainer. Its models and drafters are a Korean fine-tune (KO-LoRA merged at m=0.15).

## 3. Hardware comparison

| | Tesla V100-16GB (their target) | RTX 5070 Ti (ours) | Effect |
| --- | --- | --- | --- |
| Architecture | sm_70 | sm_120 | Volta pack unusable as is; portable pack plus sm_80/sm_120 paths apply |
| Memory bandwidth | ~900 GB/s HBM2 | ~896 GB/s GDDR7 | Same decode ceiling for resident weights |
| L2 cache | 6 MB | 48 MB | Activations, router tables and draft state stay in L2 |
| Tensor cores | FP16 only | FP16/BF16/FP8/FP4 (NVFP4 block scale) | Expert kernels can read 4-bit weights directly |
| Host link | PCIe 3.0 x16 (~12 GB/s) | PCIe 5.0 x16 (~50 GB/s) | Expert pulls about 4× cheaper: favours GPU pulls over CPU compute |
| CPU | Their rig: EPYC, AVX2 path | Ryzen 7 9700X, 8 Zen5 cores, full AVX-512 | Fewer cores, but wider SIMD |
| Host RAM | Large DDR4 | 48 GB DDR5 dual channel | Cold experts plus PLE must fit in 48 GB |
| SMs | 80 | 70 | Kernel launch geometry needs retuning |

Takeaway: on bandwidth alone we should match their numbers. The faster PCIe link should shift the CPU/GPU split for cold experts toward GPU pulls, so their planner must re-probe rather than reuse their V100 defaults.

## 4. Strategy: two tracks, cheapest first

### 4.0 Gate revision (2026-12-22, after A1)
Token-for-token parity with no-spec output is not achievable in llama.cpp. Plain decoding is deterministic for a fixed setup, but moving 2 expert layers to the CPU already flips near-tie tokens, and MTP verification flips some moderate-margin ones too. So "greedy output identical" is replaced by:
- **Quality:** a planner/coder bench subset with speculation scores within noise of the same subset without it.
- **Divergence:** a divergence report (top-2 probabilities at each first divergence) that shows only near-tie or moderate-margin flips.

The same applies to Track B, whose own lossless claim must be checked the same way.

### Track A: get most of the effect inside llama.cpp (days, low risk)
Our llama.cpp already supports `--spec-type draft-dflash2` and tree-free block drafting.

| Step | Work | Gate to pass |
| --- | --- | --- |
| A1 | Re-run the MTP speed test with `--spec-draft-n-max` 4, 6 and 8. We only tested the default 3. | **Done 2026-12-22:** n-max 4 best: 1.5–1.7× code/JSON, 1.4× at 16K, prose −5…−29 %. n-max 3 safer for prose. |
| A2 | Check that `RadixArk/Qwen4-35B-A3B-Dflash2` exists and what it is (reported: 395M params, 5 layers, block 8). If it does, convert it with `convert_hf_to_gguf.py --target-model-dir` and run `--spec-type draft-dflash2 --spec-draft-n-max 7`. | **Done 2026-12-22, failed:** converts and runs, ties MTP n-max 4 on code, worse at 16K and on prose |
| A3 | Add `ngram-mod` / `ngram-cache` speculation as a second source for code edits and structured output. | **Done 2026-12-22, passed:** ngram-mod 2.4–2.7× on edits, no loss elsewhere, 9/9 identical to no-spec; best with MTP n-max 4 |
| A4 | Free VRAM for more experts: q8_0 KV cache, smaller `-ub`, and the drafter's KV in q8. Re-fit `n-cpu-moe` after each change. | **Done 2026-12-22, failed:** `-ub 256` + q8 draft KV still 15.1 GB at 25 layers; no gain |
| A5 | Per-expert hot placement is not possible with the stock `-ot` flag: one tensor holds all experts of a layer. Note it as the gap Track B covers; do not patch llama.cpp in Track A. | — |

Expected result: 1.5–2.5× on code and structured text, much less on prose. This matches the VoltaXceed pattern at their lower E[τ] values.

### Track B: run VoltaXceed itself on sm_120 (weeks, higher risk, higher ceiling)

| Step | Work | Gate to pass |
| --- | --- | --- |
| B0 | Read the build files and code we would run (done: CMake has no network fetches). Build host-only (`-DVX_CUDA=OFF`) inside the sandbox; run `ctest` and `vx plan` against our GGUF. | **Done 2026-12-22:** 11/11; plan: 47 % of expert bytes in VRAM, predicted hit rate 0.94 |
| B1 | Build the GPU engine with the portable pack: `-DCX_ARCH_PACK=portable -DCX_CUDA_ARCH=120a-real` (the `a` enables the FP4/NVFP4 paths). Run `vx probe` and `vx gpu-kcheck` on our GGUF. | All selected kernels pass kcheck; probe reports PCIe 5 and 48 MB L2 |
| B2 | Decode with no speculation (`--draft 0`) at 4K and 64K context and compare with llama.cpp. | Within ±15% of llama.cpp. If much slower, the portable kernels are the bottleneck (go to B4). **Done 2026-12-22:** default (lossy) 1.5–1.8× on code/JSON, 0.8–1.1× on prose/edits; reproducible 0.47–0.69× (fail); exact refuses sm_120 |
| B3 | Speculation with the embedded MTP (`@embedded`), then with the RadixArk DFlash2 drafter if VoltaXceed can load it. Otherwise test their KO DFlash2-B16 to measure acceptance on English and code. | Greedy parity vs `--draft 0`; E[τ] and tok/s per domain. **Done 2026-12-22:** MTP best, 157-266 tok/s in default mode (2.2-3.7x live, 1.4-3.1x best Track A); parity 9/9 in reproducible mode, not in default. 20-task quality screen: planner equal, extraction F1 -0.013. Full gate (planner + coder, thinking on): vx 30/34, llama.cpp MTP 29/34, no MTP 29/34 |
| B4 | Write `src/arch/blackwell/`, a new pack modelled on `src/arch/volta/` (only if B2/B3 show the engine design is worth it). See below. | Each kernel beats its portable version in `gpu-kcheck` microbenchmarks with exact output |
| B5 | Retune the planner for our machine: re-probe, find the CPU vs PCIe split under Gen5, use `VX_CPU_ISA=avx512vnni`, size pinned RAM inside 48 GB, and fix the CPU worker count for 8 cores. | Higher decode than B3 at the same E[τ] |
| B6 | Only if acceptance on our base model is poor: distill a drafter for the base (non-KO) Qwen4. VoltaXceed's DMTP recipe used 3,500 on-policy sequences. | E[τ] on code ≥ 6 |

B4 kernel list, in order of expected gain:
1. MoE expert GEMV/GEMM for R = 1..16 rows using `mma.m16n8k16` (FP16) or native NVFP4/FP8 block-scaled MMA. Start from `hc3_expert*.cuh` and `dense_tc2_16816.cuh`.
2. Fused gate+up+SiLU for MoE prefill (port of `arch_pf_gemm_hook.cuh`), using `cp.async`/TMA loads, which Volta lacks.
3. Tree-verification attention and GDN steps for R rows.
4. FlashAttention-2 prefill (port `pf_flash_attn_volta.cuh`, or wrap a proven sm_120 kernel).
5. Optional: an expert format re-encoded to NVFP4, so cold experts transfer 4-bit over PCIe and feed FP4 tensor cores directly.

## 5. Measurement protocol
- Reuse `bench/bench.py speed` for prefill and decode at depths 873, 13.7K and 157K.
- Add a decode suite modelled on theirs: code, structured text, English prose and JSON. Use 4 prompts each, `--max-tokens 256`, greedy, best of 3 after a warm-up.
- Report per domain: tok/s, E[τ] (mean accepted length), time to first token, and peak VRAM.
- Lossless check: greedy speculative output must equal `--draft 0` output token for token on all prompts.
- Record every result in `docs/benchmark.md` under a new "Qwen4 speed" section.

## 6. Risks
- **Unverified claims.** Every VoltaXceed number is self-reported, on Korean-tuned models, mostly on multi-GPU rigs. Treat 1×V100 numbers as an upper bound, not a promise.
- **Drafter mismatch.** Their drafters were distilled on the KO fine-tune. Acceptance on the base model may be lower; B6 covers that.
- **Size and maintainability.** The engine is about 200K lines from one maintainer, with 569 internal env knobs. Debugging a port could take weeks; Track A gives value even if Track B stops at B2.
- **Their offload host is much bigger than ours.** VoltaXceed's 1- and 2-GPU offload results ran on one AMD EPYC Zen2 socket: 30 AVX2 cores, 8-channel DDR4 (about 205 GB/s peak) and 1 TiB of RAM. Our 9700X has 8 cores and dual-channel DDR5 (about 96 GB/s peak if DDR5-6000). That is roughly half the RAM bandwidth and a quarter of the cores for the CPU expert lane. Expect lower offload numbers than theirs, and a split that leans harder on GPU pulls over PCIe 5.
- **48 GB host RAM limit.** Cold experts, PLE and pinned buffers must fit beside the OS. Their 1-card setups assumed at least 32 GB just for the model side.
- **GPU contention.** Benchmarks cannot run while the coder run is using the GPU. Schedule Track A and Track B GPU steps after it finishes.

## 7. Security
- **Untrusted code.** VoltaXceed is third-party code. Build and run it only in the bwrap sandbox used for the benchmark models: no network (the engine's `vx pull` must not run), read-only model directory, writable scratch only, and the GPU device nodes passed through.
- **Server.** Its HTTP server binds to 127.0.0.1 only.
- **Downloads.** Fetch drafters with our own download script, outside the sandbox, after checking the repo on Hugging Face.
- **No privileged actions.** Do not run its clock-tuning or `volta-doctor` steps. They are Volta-specific and change GPU clocks.

### 4.1 State after the quality gate (2026-12-23)
- llama.cpp MTP is dropped as a candidate for the live entry: no gain on thinking-heavy work. `ngram-mod` alone stays a candidate.
- VoltaXceed default + MTP passes the gate within noise. Open: longer coder answers, and out-of-memory with automatic settings.
- Expert skipping off costs 7-22 % speed and matches the strict mode on 7/9 prompts. Use it as the base for tuning.
- B5 done: use `--ctx 65536` with skipping off (mean 222 tok/s, 3.1x live). Open: locking the PLE table in RAM needs a higher locked-memory limit.
- Going live, if approved: llama-swap starts VoltaXceed through a launcher and its own sandboxed systemd service; llama.cpp stays for the other models.
- Roadmap: (1) B5 tuning, done; (2) `coder-mini` on tuned VoltaXceed, current VoltaXceed and plain llama.cpp; (3) profile, and do B4 only if the kernels are the bottleneck; (4) full `coder` suite once on the winner, then decide on going live.

## 8. Order of work
1. After the coder run: A1, then A2 (needs the RadixArk drafter download, about 0.8 GB), then A3 and A4.
2. In parallel, with no GPU needed: B0.
3. Then B1–B3, on a day the GPU is free.
4. Decide on B4–B6 from the numbers: continue only if VoltaXceed beats the best Track A result by at least 30% at equal quality.
