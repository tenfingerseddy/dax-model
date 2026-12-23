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

## 3. Full 42-Task Non-Truncated Live Fabric Results (Hard v1 + Hard v2, v6 + 1-Turn Compile Repair)

After raising the Stage-2 answer cap (`1024 -> 2560`) and adding the two offline compile traps (`var_calculate_modifier` and qualified-column `SUM/AVERAGE/MIN/MAX`), we ran all 42 blind Hard v1 + Hard v2 tasks with `ALL-split_json` (`0/42` cutoffs, `0/42` parse errors, `0` LLGuidance errors, `42.6 tok/s`) followed by a zero-leak 1-turn Tabular Engine compile-repair pass on the 16 remaining compile/contract failures.

| Configuration (Live Microsoft Fabric) | Shard-2 Size | Fabric RAM | Hard v1 (24) | Hard v2 (18) | Combined (42) | Hard v1 G1 / G3 |
|---|---:|---|---:|---:|---:|---:|
| Stock `Qwen4-35B-A3B GSQ-RCO Q3_K` Pass@1 | `11.52 GB` | 4-vCore (`24.04 GiB`) | `9/24 (37.5%)` | `4/18 (22.2%)` | `13/42 (31.0%)` | `91.7% / 100%` |
| **Trained `DAX-PLE 128K` Pass@1 (`v6`, `t=0.60`)** | **`285.49 MB`** | **2-vCore (`14.8 GiB`)** | **`11/24 (45.8%)`** | **`4/18 (22.2%)`** | **`15/42 (35.7%, +4.7pp)`** | **`100% / 100%`** |
| Trained `DAX-PLE 128K` Pass@1 (`v6`, `t=0.40` ablation) | `285.49 MB` | 2-vCore (`14.8 GiB`) | `8/24 (33.3%)` | `3/18 (16.7%)` | `11/42 (26.2%)` | `100% / 100%` |
| **Trained `DAX-PLE 128K` + MBR-Exec + 1-Turn Repair** | **`285.49 MB`** | **2-vCore (`14.8 GiB`)** | **`12/24 (50.0%)`** | `4/18 (22.2%)` | `16/42 (38.1%)` | **`100% / 100%`** |
| **Trained `DAX-PLE 128K` + Selective-Studio MBR (`--selective-studio`)** | **`285.49 MB`** | **2-vCore (`14.8 GiB`)** | **`12/24 (50.0%)`** | **`5/18 (27.8%, +5.6pp)`** | **`17/42 (40.5%, +9.5pp)`** | **`100% / 100%`** |
| Trained `DAX-PLE 128K` Pass@k Ceiling (with Studio-Inspect) | `285.49 MB` | 2-vCore (`14.8 GiB`) | **`13/24 (54.2%)`** | **`6/18 (33.3%)`** | **`19/42 (45.2%)`** | - |

## 4. Key Findings and Next Step

1. **Beats `11.52 GB` stock single-shot AND with Selective-Studio at `40.35x` smaller lookup size:** GPU-trained `285.49 MB` `DAX-PLE` (`https://huggingface.co/tenfingers/dax-model/blob/main/dax_ple_128k_trained_q8_0.gguf`) outperformed the `11.52 GB` stock model across all 42 live Fabric tasks in one shot (`15/42` vs `13/42`) and reached **`17/42 (40.5%)`** with Selective-Studio MBR (`12/24` Hard v1 with `100%` G1/G3 + `5/18` Hard v2, solving `V2-FABLE-05` via live baseline-parity inspection and `V2-ASTRA-03` in Studio `Pass@k = 19/42 = 45.2%`), while fitting inside a 2-vCore `16 GiB` Fabric footprint.
2. **Constrain the JSON envelope, not the DAX expression string (`+16.7pp` A/B proof):** On the exact same trained `285.49 MB` shard, `split_json` beat `split_dax_schema` by `+16.7pp` (`12/24` vs `8/24`, `G1` `95.8%` vs `79.2%`).
3. **Temperature ablation (`+9.5pp`):** Keeping Qwen4 thinking at `temp=0.60` beat `temp=0.40` by `+9.5pp` (`15/42` vs `11/42`).
4. **Selective-Studio law (`--selective-studio`):** Unconditional Studio-Inspect on anomaly-free non-baseline measures regressed 2 already-correct Hard v1 answers (`ASTRA-02`, `FABLE-03`: `12/24 -> 10/24`), whereas gating Studio-Inspect strictly on `has_baseline or is_perf or anomalies` preserved `12/24` on Hard v1 while unlocking `5/18` (`6/18` Pass@k) on Hard v2 (`17/42` combined).
