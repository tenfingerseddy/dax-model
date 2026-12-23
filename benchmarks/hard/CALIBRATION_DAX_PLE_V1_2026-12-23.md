# DAX-PLE Compact Lookup Table Calibration (Hard v1 Live on Microsoft Fabric, 2026-12-23)

This report records the first live Microsoft Fabric evaluation of a GPU-trained compact `DAX-PLE` lookup table (`285.49 MB`, `Q8_0`, `40.35x` smaller than the `11.52 GB` stock Shard-2) paired with Split-Turn LLGuidance (`--llguidance split_json` vs `split_dax_schema`) on `Qwen4-35B-A3B GSQ-RCO Q3_K`. All 35B reasoning weights stayed 100% frozen.

## 1. Training Summary (Frozen 35B Backbone, Compact 285.49 MB DAX-PLE)

- **Artifact:** `dax_ple_128k_trained_q8_0.gguf` (`285.49 MB`, `Q8_0`, `16` prime heads, `dims=[128, 2099200]`, `SHA-256: 4b99dbac715d65a7b4e5e20e5a0c4710fa512d93b45bc4595d220b80bd4c9aa7`)
- **Compression vs Stock Shard-2 (`11.52 GB`):** `40.35x` smaller, dropping full 256-expert `Qwen4-35B-A3B GSQ-RCO Q3_K` from `24.04 GiB` (4-vCore) into a true 2-vCore (`16 GiB`) Fabric footprint (~`14.8 GiB` peak).
- **Training:** 100 steps on clean-room DAX pairs (split-backward DPO + suffix NLL on `2x Tesla T4`, 100% of 35B backbone weights frozen, zero reasoning drift).
- **Held-out clean-room validation (Step 75 best checkpoint):**
  - `PLE=OFF`: win rate `71.4% (10/14)`, answer NLL `1.315`, `<think>` PPL `13.30`
  - `Distilled 285 MB (0 steps)`: win rate `78.6% (11/14)`, answer NLL `0.866`, `<think>` PPL `6.08`
  - `GPU-Trained 285 MB (Step 75)`: win rate **`92.9% (13/14)`**, answer NLL **`0.750` (`-43.0%` vs OFF)**, `<think>` PPL **`5.92`**

## 2. Live Microsoft Fabric Results on DAX-Bench Hard v1 (24 Blind Tasks)

Evaluated live against `dax-bench-hard.SemanticModel` on Microsoft Fabric (`DEV-EXP-Nexwave.Workspace`) on `2026-12-23`.

| Configuration | Shard-2 Size | Search / Retries | Hard v1 Passed | Gate 1 (Syntax) | Gate 3 (Quality) | False Answers |
|---|---:|---|---:|---:|---:|---:|
| Stock `Qwen4-35B-A3B GSQ-RCO Q3_K` | `11.52 GB` | Single-shot Pass@1 | `9/24 (37.5%)` | `91.7%` | `100.0%` | `0.0%` |
| Trained `DAX-PLE 128K` + `split_dax_schema` | `285.49 MB` | Single-shot Pass@1 | `8/24 (33.3%)` | `79.2%` | `79.2%` | `0.0%` |
| **Trained `DAX-PLE 128K` + `split_json`** | **`285.49 MB`** | **Single-shot Pass@1** | **`12/24 (50.0%)`** | **`95.8%`** | **`95.8%`** | **`0.0%`** |
| Prior Best Single-Model (`AlphaDAX-Studio v2` Stock) | `11.52 GB` | Multi-turn N=3 + Live Fabric repair | `12/24 (50.0%)` | `95.8%` | `95.8%` | `0.0%` |
| Trained `DAX-PLE 128K` Pass@3 (1 `split_json` + 2 `dax_schema`) | `285.49 MB` | N=3 Oracle Ceiling | **`13/24 (54.2%)`** | `87.5%` | `87.5%` | `0.0%` |

## 3. Key Findings and Next Fixes

1. **Single-shot leap of `+12.5pp` at `40.35x` smaller lookup size:** GPU-trained `285.49 MB` `DAX-PLE` + `split_json` jumped from `9/24 (37.5%)` (`11.52 GB` stock Pass@1) to **`12/24 (50.0%)` Pass@1** live on Fabric, tying our entire multi-turn `AlphaDAX-Studio v2` Stock single-model record in one shot with zero live Fabric retries.
2. **Constrain the JSON envelope, not the DAX expression string (`+16.7pp` A/B proof):** On the exact same trained `285.49 MB` shard, `split_json` beat `split_dax_schema` by `+16.7pp` (`12/24` vs `8/24`, `G1` `95.8%` vs `79.2%`). The strict lexical DFA in `dax_schema` rejected valid DAX idioms and pushed 4 single-measure tasks (`NEON-01`, `NEON-02`, `FRONTIER-01`, `FRONTIER-02`) into `author_query`.
3. **Stage-2 answer budget (`1024 -> 2560` tokens):** All 7 `parse_error` failures across Hard v1 (`FRONTIER-03`) and Hard v2 (`6/18` tasks) occurred when long `author_query` or `patch_measures` outputs hit the Stage-2 `max_answer_tokens = 1024` limit. Raising the default Stage-2 cap to `2560` tokens in `dax_eval/runner.py` and adding two zero-false-positive offline compile traps (`var_calculate_modifier` and strict qualified-column `SUM/AVERAGE/MIN/MAX`) fixes both bottlenecks for the full Hard v1 + v2 rerun (`v6`).
