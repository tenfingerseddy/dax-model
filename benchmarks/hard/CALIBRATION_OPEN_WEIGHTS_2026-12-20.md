# Open-Weight Live Fabric Calibration Report (2026-12-20)

This report records blind Pass@1 scores for all four open-weight reference models (`Qwen4-35B-A3B LoRA v3`, `Qwen3-4B Starter`, and both untrained bases) on `DAX-Bench Hard v1` (24 tasks) and `DAX-Bench Hard v2` (18 tasks, 100 measures + 6 UDFs + 3 Calculation Groups + 50,000 rows).

## Evaluation setup

- **Inference:** `llama-server` (`llama.cpp b13523`, CUDA 12.8) on a single NVIDIA L4 24 GB GPU (`-c 16384 -ngl 99 -fa on -ctk q8_0 -ctv q8_0`, `temperature = 0.0`, `max_tokens = 4096`).
- **Prompt packs:** Exported with `dax-hard-eval --mode export-prompts` (strictly blind, zero gold code, zero query slices, zero hints, zero repair turns).
- **Grading:** Live Microsoft Fabric Analysis Services (`dax-bench-hard` for v1, `dax-bench-hard-v2` `compatibilityLevel: 1702` for v2) plus `tenfingerseddy/dax-parser` Gate 1 and Gate 3 checks.

## Full scoreboard (frontier API vs open weights)

| Model | Hard v2 (18) | Hard v1 (24) | v1 Gate 1 Syntax | v2 Gate 1 Syntax | v1 False Fix / Answer | Cutoffs (42) | L4 Latency (v1) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Codex Astra 6.3 (API)** | **18/18 (100.0%)** | **24/24 (100.0%)** | `100.0%` | `100.0%` | `0% / 0%` | `0/42` | API |
| **Claude Fable 5.2 (API)** | **17/18 (94.4%)** | **24/24 (100.0%)** | `100.0%` | `100.0%` | `0% / 0%` | `0/42` | API |
| **Gemini 4 Neon (API)** | **14/18 (77.8%)** | **16/18 (88.9%)** | `100.0%` | `100.0%` | `0% / 0%` | `0/42` | API |
| **dax-model Qwen4-35B-A3B LoRA v3** | **1/18 (5.6%)** | **4/24 (16.7%)** | `95.8%` | `61.1%` | `0% / 100%` | `1/42` | 11.1 s (51.2 tok/s) |
| **Qwen4-35B-A3B (untrained base)** | **2/18 (11.1%)** | **5/24 (20.8%)** | `25.0%` | `16.7%` | `50% / 0%` | `34/42` | 74.7 s (54.5 tok/s) |
| **dax-model Qwen3-4B Starter** | **0/18 (0.0%)** | **0/24 (0.0%)** | `50.0%` | `38.9%` | `100% / 100%` | `9/42` | 3.5 s (69.5 tok/s) |
| **Qwen3-4B (untrained base)** | **0/18 (0.0%)** | **0/24 (0.0%)** | `25.0%` | `16.7%` | `100% / 100%` | `28/42` | 64.0 s (64.3 tok/s) |

## Zero-retrain uncapped thinking shootout (2026-12-20)

Greedy decoding (`temperature = 0.0`) with a hard `4,096`-token cap caused `34/42` thinking cutoffs on untrained `Qwen4-35B-A3B` base, even though it passed `7/8` (`87.5%`) of the prompts it completed. Re-running with `llama-server --jinja --reasoning-budget 4096` and official thinking sampling (`temperature = 0.6`, `top_p = 0.95`, `top_k = 20`, `presence_penalty = 0.2`, `max_tokens = 6144`, `-c 24576`) eliminated cutoffs completely (`0/84`) and more than doubled the best open-weight score before any v4 retraining:

| Model (`--reasoning-budget 4096`) | Hard v2 (18) | Hard v1 (24) | Total (42) | v1 / v2 Gate 1 Syntax | v1 False Fix / Answer | Cutoffs (42) | L4 Speed |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`Qwen4-35B-A3B GSQ-RCO Q3_K` (`k=8`, `Apache-2.0`)** | **4/18 (22.2%)** | **9/24 (37.5%)** | **13/42 (31.0%)** | `91.7% / 77.8%` | `50% / 0%` | `0/42` | `45.9 tok/s` (`20.7 GiB`) |
| **`Nemotron-Labs-Cascade-3-30B-A3B` (`Q4_K_M`, `OpenMDW-1.1`)** | **1/18 (5.6%)** | **4/24 (16.7%)** | **5/42 (11.9%)** | `37.5% / 22.2%` | `50% / 50%` | `0/42` | `38.1 tok/s` (`26.4 GiB`) |

Key findings from the shootout:
- **`Qwen4-35B-A3B GSQ-RCO Q3_K` (`k=8`) is the clear open-weight leader:** Beats `Cascade-3-30B-A3B` by `2.6x` (`13/42` vs `5/42`), beats our old `LoRA v3` (`5/42`) by `+19.1 pp` with zero retraining, clears `2/3` of the full 100-measure + 6-UDF enterprise repo blast-radius tasks (`V2-REPO-*`), and keeps `0%` false answers across all 3 abstention tasks (`FABLE-07`, `FRONTIER-06`, `V2-FABLE-06`).
- **Flagship focus going forward:** Active hill-climbing now focuses exclusively on `Qwen4-35B-A3B` (leaving 4B archived as a historical edge reference).

## Honest findings and v4 training lessons

1. **Zero saturation for open-weight models:** Every open-weight model tested (4B dense and 35B-A3B MoE, trained and untrained) scores between `0%` and `21%` on live-engine `DAX-Bench Hard v1/v2`. The benchmark gives the community real, honest headroom.
2. **What LoRA v3 fixed decisively:** Compared to the untrained `Qwen4-35B-A3B` base, our `77 MiB` LoRA v3 cut thinking cutoffs from `34/42` down to `1/42`, jumped `dax-parser` Gate 1 syntax from `25.0% -> 95.8%` on v1 and `16.7% -> 61.1%` on v2, jumped Gate 3 anti-pattern quality from `25.0% -> 100.0%`, cut false fixes on restraint tasks (`50% -> 0%`), and ran `6.7x` faster (`74.7s -> 11.1s` median on L4).
3. **What LoRA v3 traded away on Hard:** Because v3 was trained on single-measure L1/L2 tasks with tight token discipline, it compressed reasoning too tightly (~450 tokens) and over-answered impossible-grain abstention tasks (`0% -> 100%` false answer rate). The untrained 35B base got `5/24` on v1 and `2/18` on v2 strictly on the few prompts where it finished before the 4,096-token cutoff (including `3/3` abstention tasks).
4. **Clear blueprint for LoRA v4:** Next-generation open DAX training should mix live-Fabric-verified Hard trajectories (expanded tables, `ALLSELECTED` shadow contexts, Unknown Member handling, SCD2 FX, `WINDOW`/`RANK`, multi-measure `patch_measures`, and `DEFINE FUNCTION` UDFs) with explicit abstention tasks and adaptive thinking length.

## Non-leaking compile-error repair and v4-r1 off-policy SFT lesson (2026-12-20)

Inspecting all 29 failures of the `13/42` zero-retrain `GSQ-RCO Q3_K (rb4096)` leader revealed that `18/29` (`62%`) were pure DAX API or syntax errors (multi-table `REMOVEFILTERS`, misspelled `SELECTVALUE`/`KEEPVALUES`/`STOREVALUE`/`CURRENTROW`, reserved variable names like `VAR Cells` or `VAR Rows`, non-column `MIN`/`SUM`, `dax-parser` syntax errors, and inline `SUMMARIZE` aggregations), while only `8/42` were genuine semantic cell mismatches.

| Run | Hard v2 (18) | Hard v1 (24) | Combined (42) | v1 Gate 1 / Gate 3 | Notes |
|---|---:|---:|---:|---:|---|
| **`GSQ-RCO Q3_K (rb4096, compile-repair@2)`** | **4/18 (22.2%)** | **11/24 (45.8%)** | **15/42 (35.7%)** | `95.8% / 100.0%` | 1 turn of non-leaking Tabular Engine / `dax-parser` compile-error feedback (`--self-repair 1 --repair-engine-errors`, never discloses expected answers) |
| **`GSQ-RCO Q3_K (rb4096, Pass@1)`** | **4/18 (22.2%)** | **9/24 (37.5%)** | **13/42 (31.0%)** | `91.7% / 95.8%` | Zero-retrain blind Pass@1 open-weight leader |
| **`LoRA v4-r1` off-policy SFT (reverted)** | **4/18 (22.2%)** | **5/24 (20.8%)** | **9/42 (21.4%)** | `83.3% / 95.8%` | Beat old `LoRA v3` (`5/42`) by `+4` tasks but trailed clean base (`13/42`); reverted per keep-if-better rule |

Key takeaway: off-policy SFT on foreign teacher `<think>` traces drifted `Qwen4-35B-A3B`'s native reasoning without penalizing Tabular Engine compile errors. Active hill-climbing (`v4-r2`) now uses on-policy live-Fabric RPO/DPO directly from clean base so the model keeps its native reasoning while eliminating recurring DAX compiler traps inside the weights.
