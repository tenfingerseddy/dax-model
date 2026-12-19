# DAX-Bench Hard Specification (v1.0 and v2.0)

Designed jointly by the **DAX-Bench Hard Adversarial Council** (Codex Astra 6.3, Claude Fable 5.2, and Gemini 4 Neon) for [tenfingerseddy/dax-model](https://github.com/tenfingerseddy/dax-model).

## 1. Why a Frontier Hard Suite Exists

Static text and regex benchmarks saturate quickly. Even a single arithmetic mistake such as adding `+ 1` to a share formula passes substring checks if the required function names are present. `DAX-Bench Hard` solves saturation by grading every candidate measure on **real Analysis Services / Microsoft Fabric engine semantics** across adversarial query slices, rather than string similarity.

```mermaid
flowchart LR
    A[Prompt + Canonical Schema] --> B[Blind Pass@1 Candidate]
    B --> C[Gate 1: dax-parser AST]
    C -->|0 diagnostics| D[Gate 2: Live Tabular Engine]
    D -->|All slices exact| E[Gate 3: Anti-pattern + Trace]
    E -->|Pass| F[1 Point]
    C -->|Error| X[0 Points]
    D -->|Cell / BLANK / Row mismatch| X
    E -->|Forbidden / Slow| X
```

## 2. Canonical Executable Synthetic Model (`benchmarks/hard/model/`)

All tasks target a 100% clean-room, self-contained PBIP / TMDL semantic model (`dax-bench-hard`) built with pure inline DAX calculated tables (`DATATABLE` / `CALENDAR`) and **zero external data sources or credentials**. Any user can import and refresh it in Power BI Desktop or Microsoft Fabric in under 10 seconds via `benchmarks/hard/build_model.py`.

```text
Subcategory -> Product ----+----> Sales <---- Customer ----> BridgeCustomerSegment <---- Segment
                           |         ^                          (M2M weighted allocation)
                           |         |
                           |      Store, Date (OrderDate active, ShipDate inactive)
                           |
                           +----> InventorySnapshot <---- Store, Date (SnapshotDate)

Budget, FxRate (SCD2), ThresholdParam                     disconnected tables
Time Calc (precedence 20) wraps Display Scale (10)        calculation groups
```

Built-in VertiPaq traps verified live on every refresh:
- **Unknown / Blank Row:** `Sales` deliberately contains orphan `ProductKey = 999` not present in `Product`, verified by the Unknown Member Probe (`Physical = 8`, `IncludingUnknown = 9`, `WithoutUnknown = 8`, `BlankRows = 2`, `Raw999 = 2`).
- **Snowflake expansion:** `Sales -> Product -> Subcategory` breaks naive `ALLEXCEPT('Product', ...)` and fact-table `ALL` patterns.
- **Inactive and dual dates:** `Sales[OrderDate]` (active) and `Sales[ShipDate]` (inactive) span month and Australian June 30 fiscal boundaries.
- **Many-to-many bridge:** `BridgeCustomerSegment` assigns shared customers across multiple segments with weights summing to `1.0`, while keeping single-direction filtering to `Customer`.
- **Semi-additive gaps and true zeros:** `InventorySnapshot` includes irregular reporting dates, per-store gaps, and genuine `0` stockout rows distinct from `BLANK`.
- **SCD Type 2 FX rates:** `FxRate` shifts NZD-to-AUD rates across effective date windows, creating non-additive weighted currency totals.
- **Calculation group precedence:** `Time Calc` (precedence `20`, including `YoY %` with `0.0%` format string) wraps `Display Scale` (precedence `10`, with `ISSELECTEDMEASURE` exemptions).

## 3. Three-Gate Verification Pipeline

A task earns `1` point only when the candidate clears **all three gates**:

### Gate 1: Full-Fidelity Grammar and Binding (`dax-parser`)
- Every candidate is parsed with sibling project [tenfingerseddy/dax-parser](https://github.com/tenfingerseddy/dax-parser) via `dax_eval.parser_bridge.JsonlSyntaxChecker`.
- Requires zero parser diagnostics, complete token consumption, a single scalar measure expression (no `Measure =` prefix, no `EVALUATE`/`DEFINE` injection), and valid model references.

### Gate 2: Live Tabular / Fabric Engine Execution (`dax_eval.hard_runner`)
- Substitutes the candidate once into trusted `DEFINE MEASURE 'Sales'[__Candidate] = {{CANDIDATE}} EVALUATE ...` slices and runs them via Power BI REST `executeQueries` (`serializerSettings.includeNulls = true`) or XMLA.
- Every slice uses a `KeepRow` guard on matrix queries so all-blank rows never vanish silently.
- **Strict typed comparison:**
  - `BLANK` (`null`), `0`, `false`, empty string, and missing rows NEVER compare equal.
  - Finite numeric cells require relative/absolute tolerance `<= 1e-5` (`NaN` and `Infinity` fail).
  - Row counts, column names, and `ROLLUPADDISSUBTOTAL` flags must match exactly; slices with `ordered: true` enforce exact row order.
- Ground-truth `expected_rows` are materialized by executing each verified `gold_dax` on the live Tabular engine, never guessed by hand.

### Gate 3: Anti-Patterns and Performance Traces
- Rejects `IFERROR`/`ISERROR`, non-deterministic functions (`NOW`, `TODAY`, `RAND`), metadata probes (`INFO.*`), and illegal `KEEPFILTERS(DATEADD/DATESYTD/...)`.
- When isolated capacity traces are enabled, semantically passing candidates are compared against gold in alternating paired runs (1 warm-up + 7 measured pairs) on scaled workloads, flagging regressions where median server CPU exceeds `3x` gold with corroborated storage-engine query or materialization growth.

## 4. Difficulty Tiers and Blind Adversarial Calibration

Tiers are assigned strictly from measured blind performance, never author opinion:

| Tier | Entry rule (blind Pass@1 across 3 frontier models from 3 vendors) | Meaning |
|---|---|---|
| **Dropped** | `3/3` pass on first try | Too easy for `DAX-Bench Hard`; retire or move to the 100-item baseline suite. |
| **Hard** | `2/3` pass on first try | Separates strong models from weaker open weights. |
| **Frontier** | `0/3` or `1/3` pass on first try (`0/3` requires independent human/engine audit) | Even top frontier models fail on first attempt while gold passes 100% live. |

Calibration rules:
1. Blind panel models see only `canonical_schema.md`, the shared 5-action contract (`author`, `fix`, `optimize`, `keep_baseline`, `abstain_missing_schema`), and the task prompt (plus `baseline_dax` when applicable). Zero hints, zero slices, zero engine access, temperature `0`, Pass@1.
2. Tasks are recalibrated whenever a panel model changes or every 6 months. Any task reaching `3/3` retires from active scoring into a regression archive.

## 5. Seven-Check Fairness Rubric

Every task must satisfy all 7 checks before shipping:
1. **Unambiguous semantics:** Every distinct cell behaviour in the slices traces to an explicit sentence in the prompt.
2. **BLANK, zero, and totals explicit:** Prompts state exact rules for missing data, true zeros, subtotals, and grand totals.
3. **Zero function hints:** Prompts describe business rules and schema columns only, never naming specific DAX tricks to use.
4. **Multiple valid implementations:** Grading tests exact result matrices, never one syntactic style.
5. **Closed filter scope:** Slices test only filter contexts declared in the prompt.
6. **Engine neutrality:** Gold produces identical results on Microsoft Fabric and Power BI Desktop.
7. **Verified special actions:** `keep_baseline` tasks prove equivalence via an independent `crosscheck_dax` on live slices; `abstain_missing_schema` tasks explicitly rule out proxies and allocations.

## 6. Anti-Contamination: Public Dev vs Sealed Parametric Splits

- **Public dev split (`seed = 0`):** Published in `benchmarks/hard/dax_bench_hard_v1.json` with canary string `DAX-BENCH-HARD-CANARY-9F4C2B7E-DO-NOT-TRAIN` so anyone can debug and self-report.
- **Sealed held-out split (`seed > 0`):** Generated with structural mutations in `benchmarks/hard/build_model.py --seed N` (independent quantity, price, discount, FX rate, and M2M allocation split perturbations so ratios and ranks genuinely shift, not just constant price multipliers). Sealed seeds rotate quarterly and are published only upon retirement.
- **Contamination flag:** Any model whose public dev score exceeds its sealed score by more than 10 percentage points is flagged for potential contamination.

## 7. Leaderboard Reporting Rules

- **Headline metric:** Pass@1 (single attempt, no tools, no repair) reported with exact counts (for example `7/15`) and a 95% Wilson confidence interval. Overlapping intervals are reported as ties.
- **Separate repair column:** Pass@1 + 1-turn `dax-parser` syntax repair is reported separately and never mixed with Pass@1. Repair turns may show only `dax-parser` diagnostics, never engine output or failing slices.
- **Verification badges:** `Engine verified` (Gate 2 live Tabular run attached) vs `Syntax only` (listed for reference, not ranked).
- **Behaviour metrics:** Report **False fix rate** (revisions on `keep_baseline` tasks) and **False answer rate** (DAX written on `abstain_missing_schema` tasks) alongside Hard and Frontier sub-scores.

## 8. Initial Empirical Calibration (2026-12-18)

Full live-Fabric blind calibration results are recorded in [CALIBRATION_2026-12-18.md](CALIBRATION_2026-12-18.md):
- **Codex Astra 6.3:** `24/24` (`100.0%`) blind Pass@1 across Rounds 1 and 2 on live Fabric Analysis Services.
- **Claude Fable 5.2:** `24/24` (`100.0%`) blind Pass@1 across Rounds 1 and 2 on live Fabric Analysis Services.
- **Gemini 4 Neon:** `16/18` (`88.9%`) blind Pass@1 on Round 1 (failing `ASTRA-01` unknown-row handling and `FABLE-03` multi-measure debugging).

Because December 2026 frontier models already clear well-specified single-measure authoring at 89% to 100%, `dax_bench_hard_v1` is honestly tiered as an **engine-verified open-weight hard suite** (`hard@2026-12` + `open_weight_hard@2026-12`).

## 9. DAX-Bench Hard v2 (100-Measure Enterprise TMDL + UDFs + 50K Perf)

`benchmarks/hard/dax_bench_hard_v2.json` escalates from single measures to a full enterprise TMDL repository and live 50,000-row performance suite (`benchmarks/hard/model_v2/`, generated by `benchmarks/hard/build_model_v2.py` + `benchmarks/hard/enterprise_catalog.py` at `compatibilityLevel: 1702`):

- **100 interdependent measures** across 6 architectural layers (Core Primitives, Channel/DQ Splits, Time Intelligence, FX/M2M Segment/Budget Variance, Semi-Additive Inventory, Executive KPIs) where patching one measure or UDF cascades through downstream KPIs.
- **6 model-level DAX User-Defined Functions (`functions.tmdl`):** `FxConvert`, `SafeRatio`, `MarginGap`, `AllocShare`, `DiscountRate`, and `VarianceStrict`.
- **3 Calculation Groups:** `Time Calc` (precedence `20`), `Channel View` (precedence `15`), and `Display Scale` (precedence `10`).
- **50,000 `Sales` rows** (plus 7,372 `InventorySnapshot` rows, 100 orphan `ProductKey = 999` rows, 500 `Quantity = 0` rows, and 19,500 `BLANK` discount rows) so slow `O(N^2)` iterators and `FILTER('Sales', ...)` scans genuinely degrade on live VertiPaq.
- **5 v2 task actions across 18 live-Fabric-verified tasks:**
  - `patch_measures` (7 tasks, including 3 full 100-measure + 6-UDF blast-radius debugging tasks)
  - `author_query` (5 tasks: full executable `DEFINE FUNCTION` + `EVALUATE ... ORDER BY ...` queries)
  - `optimize_perf` (3 tasks: 50,000-row live VertiPaq speed + AST anti-pattern gate)
  - `keep_baseline` (2 tasks: including a full 100-measure repo restraint audit)
  - `abstain_missing_schema` (1 task: impossible part-month budget grain abstention)
- **Empirical blind 3-model live Fabric calibration (2026-12-19, [CALIBRATION_V2_2026-12-19.md](CALIBRATION_V2_2026-12-19.md)):**
  - **Codex Astra 6.3:** `18/18` (`100.0%`, 95% CI `82.4-100.0%`)
  - **Claude Fable 5.2:** `17/18` (`94.4%`, 95% CI `74.2-99.0%`, runtime crash on `V2-ASTRA-04` `GROUPBY`/`CURRENTGROUP()`)
  - **Gemini 4 Neon:** `14/18` (`77.8%`, 95% CI `54.8-91.0%`, Unknown Member leak on `V2-ASTRA-01` + inline `SUMMARIZE` aggregates on all 3 perf tasks)
