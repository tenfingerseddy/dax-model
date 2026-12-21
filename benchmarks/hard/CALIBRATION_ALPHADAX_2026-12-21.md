# DAX-Bench Hard Live Calibration: AlphaDAX, Cross-Family Debate, and Heavyweight Open Models (2026-12-21)

All runs below were executed live on Microsoft Fabric (`DEV-EXP-Nexwave.Workspace`) with persistent JSONL `tenfingerseddy/dax-parser` Gate 1 AST checks, live Tabular Engine Gate 2 cell verification (`1e-5` tolerance, strict `BLANK` vs `0`), and Gate 3 anti-pattern and performance checks. Zero benchmark slices or expected answers were ever shown to any model; all live execution probes use only generic schema dimensions (`Grand Total`, `Date[FiscalYear]`, `Subcategory[Category]`, `Store[Region]`, and an empty filter slice).

## Verified Live Fabric Scoreboard (DAX-Bench Hard v1, 24 tasks)

| Model / System | Licence | Mode | Hard v1 Pass | 95% Wilson CI | Gate 1 Syntax | Gate 3 Quality | False Answer |
|---|---|---|---:|---|---:|---:|---:|
| **AlphaDAX-Debate (`gpt-oss-120b` + `Qwen4-35B-GSQ-RCO`)** | **Apache-2.0** | **Cross-family execution-diff arbitrator** | **12/24 (50.0%)** | **31.4-68.6%** | **100.0%** | **100.0%** | **0.0%** |
| `Qwen4-35B-A3B GSQ-RCO Q3_K` | Apache-2.0 | Non-leaking compile-repair@2 | 11/24 (45.8%) | 27.9-64.9% | 95.8% | 100.0% | 0.0% |
| `gpt-oss-120b-MXFP4 (medium)` | Apache-2.0 | AlphaDAX-Studio (live 5-slice self-inspect) | 10/24 (41.7%) | 24.5-61.2% | 95.8% | 95.8% | 50.0% |
| `Open-Ensemble (gpt-oss-120b + Qwen4 + Qwen3.8)` | Apache-2.0 | Unweighted MBR-Exec clustering | 10/24 (41.7%) | 24.5-61.2% | 100.0% | 100.0% | 0.0% |
| `Qwen4-35B-A3B GSQ-RCO Q3_K` | Apache-2.0 | Blind Pass@1 (`rb4096`) | 9/24 (37.5%) | 21.2-57.3% | 87.5% | 95.8% | 0.0% |
| `Qwen4-35B-A3B GSQ-RCO Q3_K` | Apache-2.0 | AlphaDAX-REPL (`N=1, T=5` live `run_dax`) | 7/24 (29.2%) | 14.9-49.2% | 87.5% | 100.0% | 0.0% |
| `gpt-oss-120b-MXFP4 (medium)` | Apache-2.0 | Blind Pass@1 (`15.0 tok/s` on L4) | 6/24 (25.0%) | 12.0-44.9% | 87.5% | 91.7% | 50.0% |
| `Qwen3.8-27B-UD-Q4_K_XL` | Apache-2.0 | AlphaDAX (`N=3, R=2`, `rb1536`) | 6/24 (25.0%) | 12.0-44.9% | 87.5% | 91.7% | 0.0% |
| `Qwen3.8-27B-UD-Q4_K_XL` | Apache-2.0 | Blind Pass@1 (`rb1536`) | 5/24 (20.8%) | 9.2-40.5% | 91.7% | 100.0% | 0.0% |

## Verified Live Fabric Scoreboard (DAX-Bench Hard v2, 18 tasks, 100-measure + 6-UDF model)

| Model / System | Licence | Mode | Hard v2 Pass | 95% Wilson CI | Gate 1 Syntax | Notes |
|---|---|---|---:|---|---:|---|
| `Qwen4-35B-A3B GSQ-RCO Q3_K` | Apache-2.0 | Blind Pass@1 / Compile-Repair@2 | **4/18 (22.2%)** | 9.0-45.2% | 88.9% | Best open-weight v2 score |
| `gpt-oss-120b-MXFP4 (medium)` | Apache-2.0 | AlphaDAX-Studio (`N=1, R=2`) | 2/18 (11.1%) | 3.1-32.8% | 83.3% | Pre-2026 training lacked DAX UDF syntax |
| `gpt-oss-120b-MXFP4 (medium)` | Apache-2.0 | Blind Pass@1 | 1/18 (5.6%) | 1.0-25.8% | 77.8% | Passed `V2-FABLE-06` abstention |

## Key Engineering Findings

1. **First open-weight system to reach 50% on DAX-Bench Hard v1 (`12/24`, `100%` syntax, `100%` quality, `0%` false answers):**
   - `AlphaDAX-Debate` pairs two independent Apache-2.0 families (`OpenAI gpt-oss-120b-MXFP4` and `Alibaba Qwen4-35B-A3B GSQ-RCO`) through live generic 1-query `UNION` 5-slice execution.
   - When both independent families compiled and produced the exact same 5-slice output table (`9/24` consensus fast-path), precision was **`8/9` (`88.9%`)** with zero extra inference calls.
   - On the `15/24` disagreements, the execution-diff arbitrator resolved `ASTRA-07` (SCD2 FX), `FABLE-05` (Fiscal YTD), `FRONTIER-01` (Calculation Group recursion bypass), and `FRONTIER-06` (impossible-grain abstention).
2. **Live 5-slice execution self-inspection (`AlphaDAX-Studio`) gave `gpt-oss-120b` a `+16.7pp` single-model jump (`6/24` -> `10/24`):**
   - `gpt-oss-120b` solved 4 frontier Hard v1 tasks that no Qwen model solved (`ASTRA-06` M2M weighted allocation, `ASTRA-07` SCD2 FX, `FRONTIER-01` calc-group bypass, and `FRONTIER-02` modern `WINDOW`), creating a `15/24` (`62.5%`) open-family oracle union.
   - Our automated `baseline_parity` anomaly flag caught that its `FRONTIER-05` rewrite matched the unmodified baseline across all 5 generic slices and flipped it cleanly to `keep_baseline`.
3. **Why correlated same-family voting fails in MBR-Exec:**
   - Pooling `Qwen4-35B` and `Qwen3.8-27B` together caused correlated Qwen bugs to outvote `gpt-oss-120b` on `ASTRA-07`, `FRONTIER-01`, and `FRONTIER-02`. Only genuinely independent model families decorrelate DAX bugs.
4. **Why `AlphaDAX-REPL` (`N=1, T=5`) dropped `Qwen4-35B` from `37.5%` to `29.2%`:**
   - Every trajectory (`24/24`) autonomously called live `run_dax` diagnostic queries, burning all 4 exploratory turns and submitting on Turn 5 with zero compile-repair turns remaining (`12/24` uncompiled submissions). Future REPL budgets must reserve explicit post-submission compile-repair turns.
5. **Where the `50% -> 80%+` gap lives:**
   - Across all open models tested up to 120B, 9 Hard v1 tasks (`ASTRA-01`, `ASTRA-02`, `ASTRA-03`, `ASTRA-05`, `ASTRA-08`, `FABLE-06`, `NEON-01`, `FRONTIER-03`, `FRONTIER-04`) remained unsolved even with live engine feedback. Closing that gap requires newer 2026 heavyweight open backbones (with native DAX UDF knowledge for v2) plus multi-turn online RLVR trained on live Tabular execution rewards rather than small Attention-only LoRAs.
