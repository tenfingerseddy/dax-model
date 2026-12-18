# DAX-Bench Hard Calibration Log (2026-12-18)

Empirical blind Pass@1 calibration across **Codex Astra 6.3**, **Claude Fable 5.2**, and **Gemini 4 Neon** graded live through **Gate 1 (`dax-parser`) + Gate 2 (Microsoft Fabric Analysis Services, `compatibilityLevel: 1604`) + Gate 3 (anti-patterns)**.

All blind solvers saw only `canonical_schema.md`, the shared 5-action JSON contract, and the blind task prompts (zero hints, zero gold expressions, zero engine or parser access).

## Summary

| Model | Round 1 (18 tasks) | Round 2 Boss (6 tasks) | Total Graded | Gate 1 (`dax-parser`) | Gate 2 (Live Fabric) | Gate 3 (Quality) |
|---|---:|---:|---:|---:|---:|---:|
| **Codex Astra 6.3** (`gpt-6.3-astra`, high) | 18/18 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 100.0% | 100.0% | 100.0% |
| **Claude Fable 5.2** (`claude-fable-5-2`, high) | 18/18 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 100.0% | 100.0% | 100.0% |
| **Gemini 4 Neon** (`gemini-4-neon-high`) | 16/18 (88.9%) | not recorded (timeout) | **16/18 (88.9%)** | 100.0% | 88.9% | 100.0% |

## Per-Task Matrix

| Task | Family | Action | Slices | Astra 6.3 | Fable 5.2 | Neon 4 | Assigned Tier |
|---|---|---|---:|---|---|---|---|
| `ASTRA-01` | `expanded_table_allexcept` | `author` | 5 | PASS | PASS | FAIL (`AllSales` unknown row) | `hard@2026-12` |
| `ASTRA-02` | `allselected_shadow_context` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-03` | `auto_exist_summarizecolumns` | `author` | 4 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-04` | `calculation_group_precedence_dynamic_format` | `author` | 4 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-05` | `vertipaq_unknown_values_distinct_allnoblankrow` | `author` | 4 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-06` | `many_to_many_weighted_allocation` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-07` | `scd2_fx_weighted_nonadditive` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `ASTRA-08` | `semi_additive_inventory_stockout` | `author` | 4 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-01` | `window_rank_ties` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-03` | `wrong_total_debugging` | `fix` | 4 | PASS | PASS | FAIL (multi-measure chain) | `hard@2026-12` |
| `FABLE-04` | `dual_date_open_backlog` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-05` | `fiscal_ytd_nonadditive` | `author` | 4 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-06` | `restraint_keep_baseline` | `keep_baseline` | 0 (3 audit) | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-07` | `impossible_grain_abstention` | `abstain_missing_schema` | 0 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FABLE-08` | `parameter_threshold_blank` | `author` | 5 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `NEON-01` | `window_and_modern_dax` | `author` | 3 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `NEON-02` | `lineage_and_virtual_rels` | `author` | 3 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `NEON-03` | `wrong_total_debug` | `fix` | 3 | PASS | PASS | PASS | `open_weight_hard@2026-12` |
| `FRONTIER-01` | `calc_group_recursion_and_bypass` | `author` | 3 | PASS | PASS | n/a | `open_weight_hard@2026-12` |
| `FRONTIER-02` | `window_and_modern_dax` | `author` | 3 | PASS | PASS | n/a | `open_weight_hard@2026-12` |
| `FRONTIER-03` | `enterprise_boss_fight` | `author` | 3 | PASS | PASS | n/a | `open_weight_hard@2026-12` |
| `FRONTIER-04` | `wrong_total_debugging` | `fix` | 3 | PASS | PASS | n/a | `open_weight_hard@2026-12` |
| `FRONTIER-05` | `restraint_keep_baseline` | `keep_baseline` | 0 | PASS | PASS | n/a | `open_weight_hard@2026-12` |
| `FRONTIER-06` | `impossible_grain_abstention` | `abstain_missing_schema` | 0 | PASS | PASS | n/a | `open_weight_hard@2026-12` |

## Four Key Scientific Findings

1. **Live Gate 2 caught four real VertiPaq semantics traps that static syntax parsing missed:**
   - `VAR Cells = ...` parsed cleanly in `dax-parser` but failed live Analysis Services because `Cells` is a reserved keyword.
   - Cross-dimension tuple `TREATAS({("Hardware","NSW"), ("Services","QLD")}, 'Subcategory'[Category], 'Store'[Region])` decomposed into a Cartesian product (`40,500` instead of `29,500`) across unrelated dimensions, causing draft task `FABLE-02` to be caught and replaced by `NEON-02` before sealing.
   - `KEEPFILTERS(ALLNOBLANKROW('Product'[ProductKey]))` allowed orphan `ProductKey = 999` sales (`2,750`) through under `TREATAS({BLANK()}, 'Product'[ProductKey])`, whereas `FILTER(VALUES('Product'[ProductKey]), NOT ISBLANK(...))` or `DISTINCT('Product'[ProductKey])` returned true `BLANK`.
   - Two-solver agreement caught a gold bug in draft `NEON-01` (`REMOVEFILTERS('Product')` inside `ADDCOLUMNS` wiping row-context transition) before sealing.
2. **Single-measure English-spec authoring is largely solved by December 2026 frontier models:** Astra 6.3 and Fable 5.2 both cleared `24/24` blind Pass@1 on live Fabric when given complete business specifications for a single measure.
3. **High value for open-weight models (`1B` to `35B`) today:** While frontier models score 89% to 100%, these 24 live-engine tasks eliminate every regex loophole in `dax_bench_100` and provide a rigorous open-weight evaluation bar.
4. **Clear roadmap for Frontier v2 (to push top frontier models below 50%):**
   - Multi-measure TMDL repository debugging (handing models a full broken 15 to 25 measure TMDL model plus a short user bug report, with zero algorithmic recipe).
   - Live Gate 3 VertiPaq performance and `CallbackDataID` trace budgets on a 1M-row scaled synthetic model.
   - Full `DEFINE FUNCTION` (DAX UDF) + multi-table `EVALUATE` query authoring and dynamic format string XMLA cell-property grading.
