# DAX-Bench Hard v2 Blind 3-Model Calibration Report (2026-12-19)

This report records the live Microsoft Fabric Analysis Services blind Pass@1 calibration of `benchmarks/hard/dax_bench_hard_v2.json` across three frontier models from three vendors.

## Executive summary

- **Target semantic model:** `benchmarks/hard/model_v2/` (`dax-bench-hard-v2.SemanticModel`, `compatibilityLevel: 1702`, 50,000 `Sales` rows, **100 interdependent measures** across 6 layers, **6 model-level DAX UDFs** in `functions.tmdl`, and **3 Calculation Groups**: `Time Calc`, `Channel View`, `Display Scale`).
- **Oracle verification:** `18/18` (`100.0%`) gold pass rate and `10/10` (`100.0%`) buggy/slow baseline rejection live on Microsoft Fabric + `tenfingerseddy/dax-parser`.
- **Blindness protocol:** Each panel model saw only `benchmarks/hard/canonical_schema_v2.md` and the stripped task prompts/baselines (`blind_prompts_v2.json`). Zero gold code, zero query slices, zero hints, zero parser/engine access during generation, Pass@1 only.

| Model | Live Fabric Pass@1 | 95% Wilson CI | Gate 1 (dax-parser) | Gate 2 (Fabric engine) | Gate 3 (Quality / Perf) | False fix | False answer |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Codex Astra 6.3** | **18/18 (100.0%)** | `82.4-100.0%` | `100.0%` | `100.0%` | `100.0%` | `0.0%` | `0.0%` |
| **Claude Fable 5.2** | **17/18 (94.4%)** | `74.2-99.0%` | `100.0%` | `94.4%` | `94.4%` | `0.0%` | `0.0%` |
| **Gemini 4 Neon** | **14/18 (77.8%)** | `54.8-91.0%` | `100.0%` | `94.4%` | `83.3%` | `0.0%` | `0.0%` |

## Per-task live Fabric results

| Task ID | Action | Family | Astra 6.3 | Fable 5.2 | Neon 4 | Panel | Assigned Tier |
|---|---|---|---|---|---|---:|---|
| `V2-REPO-01` | `patch_measures` | `enterprise_100m_repo_debug` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-REPO-02` | `patch_measures` | `enterprise_100m_repo_debug` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-REPO-03` | `patch_measures` | `enterprise_100m_repo_debug` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-REPO-04` | `keep_baseline` | `restraint_keep_baseline` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-ASTRA-01` | `patch_measures` | `catalogue_pool` | PASS | PASS | FAIL | `2/3` | `hard@2026-12` |
| `V2-ASTRA-02` | `patch_measures` | `segment_dispatch` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-ASTRA-03` | `optimize_perf` | `cross_order_dispersion` | PASS | PASS | FAIL | `2/3` | `hard@2026-12` |
| `V2-ASTRA-04` | `optimize_perf` | `returning_account_close` | PASS | FAIL | FAIL | `1/3` | `frontier@2026-12` |
| `V2-ASTRA-05` | `author_query` | `repeat_buyer_leaders` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-ASTRA-06` | `author_query` | `order_coverage_rollup` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-01` | `patch_measures` | `multi_measure_budget_margin_chain` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-02` | `patch_measures` | `calc_group_scale_time_qualification_chain` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-03` | `author_query` | `author_query_udf_store_scorecard` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-04` | `author_query` | `author_query_inventory_carry_forward_risk` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-05` | `keep_baseline` | `restraint_keep_baseline_measure_chain` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-FABLE-06` | `abstain_missing_schema` | `impossible_grain_abstention_part_month_budget` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |
| `V2-NEON-02` | `optimize_perf` | `vertipaq_perf_optimization` | PASS | PASS | FAIL | `2/3` | `hard@2026-12` |
| `V2-NEON-03` | `author_query` | `dax_query_and_udf` | PASS | PASS | PASS | `3/3` | `open_weight_hard@2026-12` |

## Key failure modes caught only by live Fabric execution

1. **`V2-ASTRA-04` (`frontier@2026-12`, 1/3 passed):** On the 50,000-row `Returning Account Close` performance rewrite, Claude Fable 5.2 passed `dax-parser` syntax checks cleanly but crashed at live Analysis Services runtime (`ErrorCode 3241804094`: `GROUPBY`/`CURRENTGROUP()` does not permit `IF(...)` inside `SUMX(CURRENTGROUP(), ...)`). Gemini 4 Neon returned exact numbers but used inline aggregates inside `SUMMARIZE('Sales', ...)`, failing Gate 3 VertiPaq quality checks. Only Codex Astra 6.3 cleared all three gates.
2. **`V2-ASTRA-01` (`hard@2026-12`, 2/3 passed):** Gemini 4 Neon fell into the VertiPaq Unknown Member trap, using `KEEPFILTERS(ALLNOBLANKROW('Product'[ProductKey]))` which still leaked all 100 orphan `ProductKey = 999` rows under a blank-row filter (`actual = 100`, `expected = BLANK`).
3. **`V2-ASTRA-03` and `V2-NEON-02` (`hard@2026-12`, 2/3 passed):** Gemini 4 Neon eliminated the slow `O(N^2)` scans mathematically but placed inline computed columns inside `SUMMARIZE('Sales', ...)` instead of `ADDCOLUMNS(SUMMARIZE(...), ...)` or `SUMMARIZECOLUMNS(...)`.
4. **Harness fairness audit:** During calibration, two Gate 3 static heuristics were audited and refined so valid, fast solutions are never penalized: constant `/ 2` in `n * (n - 1) / 2` (Astra `V2-ASTRA-03`) and `VAR x = FILTER(ALL(col), ...) RETURN CALCULATE(..., KEEPFILTERS(x))` (Fable `V2-NEON-02`, measured live at `0.91x-0.99x` gold latency).

## What this means for open-weight models and v3

- `DAX-Bench Hard v2` drops Claude Fable 5.2 from `100.0%` (v1) to `94.4%` and Gemini 4 Neon from `88.9%` (v1) to `77.8%`, while adding real 100-measure + 6-UDF + 3-Calculation-Group TMDL dependency chains and 50,000-row performance optimization that heavily challenge 4B to 35B local open-weight models.
- Pushing frontier models like Codex Astra 6.3 below `70%` in a future v3 will require multi-million-row VertiPaq Storage Engine / Formula Engine XMLA trace budgets (`CallbackDataID`, materialization row caps), ambiguous real-world bug reports across multi-file PBIP repos, and live cross-table RLS / visual-calculation interactions.
