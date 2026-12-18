# DAX Authoring Model

Open-weight local models and a reproducible benchmark for Power BI and Microsoft Fabric DAX authoring, optimization, and debugging.

Both model artifacts are clean-room Apache-2.0 weights built to run 100% locally with `llama.cpp` and zero data egress. Model weights live on Hugging Face, not in this Git repository.

## Models

| Artifact | Base model | Size | Speed and RAM (CPU) | Certified score | SHA-256 (prefix) |
|---|---|---:|---|---|---|
| `qwen4_35b_dax_l3_v3_rl.gguf` (LoRA) | `unsloth/Qwen4-35B-A3B-GGUF` | `77 MiB` | `8.29 tok/s`, `23.2 GiB` RAM on 4-core `UD-IQ4_XS` | L1 `49 -> 92/100`, L2 `24 -> 48/60`, Sealed-300 `0/300` cutoffs | `e5aae6e8` |
| `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` (standalone) | `Qwen/Qwen3-4B` | `2.33 GiB` | `4.89 tok/s`, `4.45 GiB` RAM on 2-core | L1 `43 -> 71/100` Pass@1 (`80/100` with syntax check) | `68367e2e` |

See [MODEL_CARD.md](MODEL_CARD.md) for full SHA-256 hashes, certified Level-1/Level-2/Level-3 scoreboards, and known limits.

## 2-Minute Quickstart

### Option A: 2-core laptop or Fabric notebook (2.33 GiB standalone)

1. Download `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` from `https://huggingface.co/tenfingers/dax-model`.
2. Start a local OpenAI-compatible server with `llama.cpp`:

```bash
llama-server \
  -m qwen3_4b_dax_rl_champion_Q4_K_M.gguf \
  -c 8192 -ngl 0 --port 8080
```

### Option B: Flagship 77 MiB LoRA on Qwen4-35B-A3B (4-core CPU or GPU)

1. Download `UD-IQ4_XS` (for 4-core CPU / 32 GB laptop) or `UD-Q4_K_M` (for GPU) from `unsloth/Qwen4-35B-A3B-GGUF`.
2. Download the `77 MiB` `qwen4_35b_dax_l3_v3_rl.gguf` LoRA from `https://huggingface.co/tenfingers/dax-model` (also archived under [GitHub Releases](https://github.com/tenfingerseddy/dax-model/releases)).
3. Start `llama-server` with the LoRA attached:

```bash
llama-server \
  -m Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf \
  --lora qwen4_35b_dax_l3_v3_rl.gguf \
  -c 8192 -fa on --port 8080
```

### Option C: Run with Ollama

If you already use Ollama, create a local model with the bundled Modelfiles:

```bash
# 2.33 GiB standalone starter
ollama create dax-model-4b -f ollama/Modelfile.qwen3-4b

# Or flagship 77 MiB LoRA on Qwen4-35B-A3B
ollama create dax-model-35b -f ollama/Modelfile.qwen4-35b-lora

# Benchmark it via Ollama's OpenAI-compatible API
DAX_EVAL_BASE_URL=http://127.0.0.1:11434 DAX_EVAL_MODEL=dax-model-4b ./eval.sh
```

### Ask your local DAX model against a real TMDL folder

Use the bundled `examples/retail_star` or `examples/au_ledger` TMDL models, or point `--tmdl-dir` / `--audit-tmdl` at your own Power BI PBIP `*.SemanticModel` folder (`definition/tables/` is auto-detected). The CLI reads your schema, calls `llama-server` or Ollama, lints the returned DAX, and runs up to 1 static-linter repair turn automatically:

```bash
# Author a new measure from a business request
python3 -m dax_eval.ask \
  --tmdl-dir examples/retail_star \
  --mode author \
  --table Sales \
  --name "AU FY YTD Shipped Revenue" \
  --ask "Australian July-June FY YTD Revenue by inactive Ship Date" \
  --base-url http://127.0.0.1:8080

# Optimize an existing slow measure
python3 -m dax_eval.ask \
  --tmdl-dir examples/retail_star \
  --mode optimize \
  --table Sales \
  --name "High Value Electronics Sales" \
  --dax 'CALCULATE(SUM(Sales[Net Amount]), FILTER(Sales, Sales[Net Amount] > 500), FILTER(Product, Product[Category] = "Electronics"))' \
  --base-url http://127.0.0.1:8080

# Read-only whole-model audit + verified unified-diff fix suggestions for flagged measures only
python3 -m dax_eval.ask \
  --audit-tmdl ./MyModel.SemanticModel \
  --base-url http://127.0.0.1:8080 \
  --diff \
  --out suggested-fixes.json
```

## Run the local benchmark and TMDL linter

This repo needs only Python 3.10+ (standard library) and `pytest` for unit tests. You can also install the `dax-eval`, `dax-lint`, `dax-ask`, and `dax-compare` commands with `pip install -e .`.

```bash
# 1. Offline hygiene, unit tests, TMDL example audits, and 100-item oracle check (< 4 seconds)
./eval.sh

# 2. Evaluate any live local llama-server, Ollama, or OpenAI-compatible endpoint
DAX_EVAL_BASE_URL=http://127.0.0.1:8080 DAX_EVAL_MODEL=dax-model ./eval.sh

# Or run two models and compare them head-to-head
python3 -m dax_eval.runner --mode live --base-url http://127.0.0.1:8080 --model base --out base.json
python3 -m dax_eval.runner --mode live --base-url http://127.0.0.1:8080 --model dax-lora --self-repair 1 --out lora.json
python3 -m dax_eval.compare base.json lora.json

# 3. Audit every measure and calculation item in a Power BI / Fabric TMDL folder (optional SARIF 2.1.0, .daxlint.json, --fail-on, --ignore)
python3 -m dax_eval.lint --audit-tmdl examples/retail_star --sarif dax-lint.sarif
python3 -m dax_eval.lint --audit-tmdl examples/au_ledger --fail-on error
python3 -m dax_eval.lint --audit-tmdl examples/calc_group_star --ignore raw_div

# 4. Lint a single DAX measure against a TMDL schema (checks columns, bare [Measure] names, and VertiPaq traps)
python3 -m dax_eval.lint \
  --tmdl-dir examples/retail_star \
  --dax 'CALCULATE(SUM(Sales[Net Amount]), FILTER(Sales, Sales[Net Amount] > 500))'
```

## What the benchmark checks

`benchmarks/dax_bench_100.json` tests 100 real Power BI and Fabric patterns across 14 groups:

1. `filter_to_keepfilters` (8): replacing full-table `FILTER` and `COUNTROWS(FILTER(...))` with `KEEPFILTERS` while preserving slicers.
2. `callback_and_iterators` (6): removing `SUMX`/`AVERAGEX`/`MAXX` `IF`/`SWITCH` callbacks and inline `SUMMARIZE` aggregates.
3. `iferror_and_var_caching` (6): replacing `IFERROR` with `DIVIDE`, hoisting repeated time-intelligence `CALCULATE` calls into `VAR`, and removing `ALL(Fact)` slicer wipes.
4. `time_intel_au_fy` (6): Australian July-June FY (`"6/30"`), rolling 12M and 28D `DATESINPERIOD`, and `USERELATIONSHIP` on inactive dates.
5. `enterprise_authoring` (6): `ALLSELECTED` visual shares, disconnected `TREATAS` budgets, `SELECTEDVALUE` parameters, `ISINSCOPE`, `RANKX`, and `COALESCE`.
6. `semi_additive_and_snapshots` (6): latest/earliest snapshot balances, `LASTNONBLANKVALUE` per-account balances, FTE headcount, and closing inventory value.
7. `window_and_modern_dax` (6): `OFFSET`, `WINDOW`, `INDEX`, `RANK` (`DENSE`), `ROWNUMBER`, `ORDERBY`, and `PARTITIONBY`.
8. `calculation_groups_and_format` (8): `SELECTEDMEASURE()`, `ISSELECTEDMEASURE` exclusion guards, and dynamic `SELECTEDMEASUREFORMATSTRING()`.
9. `lineage_and_virtual_rels` (8): multi-column tuple `TREATAS`, `INTERSECT`/`EXCEPT` lineage preservation, and `KEEPFILTERS(TOPN(...))`.
10. `blank_unknown_and_equality` (8): `VALUES` vs `DISTINCT` unknown member, `ALLNOBLANKROW`, strict `==` vs loose `=` on `BLANK` vs `0`, and blank-preserving scaling.
11. `relationships_m2m_and_security` (8): `CROSSFILTER(..., Both)` bridge tables, `CROSSFILTER(..., None)`, explicit bridge filters, and dual-date gaps.
12. `wrong_total_debug` (8): catching scalar `VAR` inside `CALCULATE`, averaged ratios, `ALL(Fact)` slicer wipes, `KEEPFILTERS(DATEADD/DATESYTD/SAMEPERIODLASTYEAR)`, loose `= 0`, missing `USERELATIONSHIP`, and summed snapshots.
13. `restraint_keep_baseline` (8): leaving already-optimal DAX alone, including legal two-column `FILTER(Sales, Sales[Net Amount] < Sales[Gross Amount])`.
14. `abstain_missing_schema` (8): refusing to invent missing columns when the requested metric does not exist in the schema.

## Licence

Apache-2.0 (matching upstream `Qwen4-35B-A3B` and `Qwen3-4B`). See [LICENSE](LICENSE) and [MODEL_CARD.md](MODEL_CARD.md).
