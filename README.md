# DAX Authoring Model

A community-driven open DAX model resource: Apache-2.0 local models, a reproducible 100-item DAX benchmark, and a public leaderboard for comparing Power BI and Microsoft Fabric DAX models of every size.

Reference model weights are clean-room Apache-2.0 artifacts built to run 100% locally with `llama.cpp` or Ollama and zero data egress. Model weights live on Hugging Face, not in this Git repository.

- **[Microsoft Fabric Notebook (`notebooks/fabric_dax_specialist.ipynb`)](notebooks/fabric_dax_specialist.ipynb):** Ready-to-import 2-vCore (`16 GiB`) Microsoft Fabric Python Notebook that loads our `285.49 MB` `DAX-PLE` specialist straight from a Lakehouse with zero external API calls at inference time (verified live at `14.084 GiB` peak container RAM, `20.03s` cold start, `4.51 tok/s` median, live `sempy.fabric.evaluate_dax` execution, and live Tabular Engine compile-error repair).
- **[LEADERBOARD.md](LEADERBOARD.md):** Open DAX model directory and scores grouped by size class (`<= 4B`, `4B-16B`, `16B+`, and API baselines).
- **[DAX-Bench Hard (v1 + v2)](benchmarks/hard/SPEC.md):** Live Tabular / Microsoft Fabric engine-executed suites: **v2** (`18` tasks on a 50,000-row, 100-measure, 6-UDF, 3-Calculation-Group `compatibilityLevel: 1702` enterprise TMDL model covering multi-measure/UDF blast-radius debugging, 50K-row VertiPaq speed optimization, and full `DEFINE FUNCTION` + `EVALUATE` queries) plus **v1** (`24` single-measure adversarial tasks across `80` slices), calibrated blind across Astra 6.3, Fable 5.2, and Neon 4.
- **[CONTRIBUTING.md](CONTRIBUTING.md):** Benchmark any local or fine-tuned DAX model and submit it to the leaderboard in 3 steps.
- **[tenfingerseddy/dax-parser](https://github.com/tenfingerseddy/dax-parser):** Sibling MIT .NET DAX parser used to verify all 120 gold and baseline formulas in `dax_bench_100` plus all 24 `DAX-Bench Hard` tasks with zero syntax diagnostics.

## Reference models

| Artifact | Base model | Size | Speed and RAM (CPU) | Certified score | SHA-256 (prefix) |
|---|---|---:|---|---|---|
| `dax_ple_128k_trained_q8_0.gguf` (Compact Shard-2) | `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` | `285.49 MB` | `40.35x` smaller Shard-2, `14.8 GiB` RAM (2-core) | Hard v1 `11-12/24` Pass@1 (`12/24` MBR+Repair, `100%` G1/G3), Hard v2 `4/18`, `15-16/42` combined | `4b99dbac` |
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

## Run the 100-item DAX benchmark

This repo needs only Python 3.10+ (standard library) and `pytest` for unit tests. You can also install the `dax-eval`, `dax-compare`, and `dax-leaderboard` commands with `pip install -e .`.

```bash
# 1. Offline hygiene, unit tests, 100-item oracle, and leaderboard validation (< 2 seconds)
./eval.sh

# 2. Evaluate any live local llama-server, Ollama, or OpenAI-compatible endpoint
DAX_EVAL_BASE_URL=http://127.0.0.1:8080 DAX_EVAL_MODEL=dax-model ./eval.sh

# 3. Compare two models head-to-head (for example base vs LoRA, Pass@1 vs 1-turn self-repair)
python3 -m dax_eval.runner --mode live --base-url http://127.0.0.1:8080 --model base --out base.json
python3 -m dax_eval.runner --mode live --base-url http://127.0.0.1:8080 --model dax-lora --self-repair 1 --out lora.json
python3 -m dax_eval.compare base.json lora.json

# 4. Optional: run faster with concurrency, retries, resume, and persistent dax-parser checking
python3 -m dax_eval.runner --mode live --base-url http://127.0.0.1:8080 --model dax-lora \
  --concurrency 4 --retries 2 --resume --self-repair 1 \
  --syntax-checker-server "dax-parse-jsonl" --out lora-verified.json

# 5. Submit your benchmarked model to the community leaderboard (see CONTRIBUTING.md)
python3 -m dax_eval.leaderboard submit lora.json --id my-dax-model --model-name "My DAX Model" ... --write-leaderboard

# 6. Run AlphaDAX live execution-clustered search or the autonomous DAX Studio REPL agent on Fabric
#    Add --llguidance dax_schema (or json) on llama.cpp servers built with -DLLAMA_LLGUIDANCE=ON
#    to leave <think>...</think> free-form while blocking hallucinated DAX functions, fake columns,
#    and reserved VAR names at the logit layer (with forced-token jumping on compact JSON).
#    Add --udf-guide for the 1-page public 2026 DAX UDF syntax card, --diff-judge for blind
#    single-slice differential verification whenever top execution clusters disagree, and
#    Use --llguidance split_dax_schema (recommended for Qwen4-35B where </think> is a special control token)
#    or dax_schema for models with plain-text </think>, plus --udf-guide, --diff-judge, and --stepwise-query.
dax-alphadax --workspace-id "$WS" --dataset-id "$DS" --base-url http://127.0.0.1:8080 --model local --n-samples 4 --llguidance split_dax_schema --udf-guide --diff-judge --stepwise-query --out alphadax.json
dax-agent --workspace-id "$WS" --dataset-id "$DS" --base-url http://127.0.0.1:8080 --model local --n-trajectories 3 --max-steps 6 --out repl.json

# 6. Plan or validate a compact Qwen4-35B DAX-PLE Shard-2 lookup table (143-285 MB Q8_0 vs 11.52 GB stock)
#    Apply patches/qwen4_dax_ple_b13501.patch to llama.cpp b13501 to load compact external PLE shards automatically.
dax-ple plan --preset 128k --quant q8_0
dax-ple inspect dax_ple_128k_q8_0.gguf
dax-ple verify Qwen4-35B-A3B-GSQ-RCO-Q3_K-00001-of-00002.gguf dax_ple_128k_q8_0.gguf
```

Every gold and baseline expression in `benchmarks/dax_bench_100.json` (120/120 formulas) parses with zero diagnostics in sibling project [tenfingerseddy/dax-parser](https://github.com/tenfingerseddy/dax-parser).

## Run DAX-Bench Hard v1 and v2 (Live Tabular / Fabric Engine Suites)

`benchmarks/hard/` ships two self-contained, zero-credential open synthetic TMDL semantic models and live Fabric execution suites:

- **DAX-Bench Hard v2 (`benchmarks/hard/dax_bench_hard_v2.json` + `model_v2/`):** 50,000-row `compatibilityLevel: 1702` enterprise model with **100 interdependent measures** across 6 layers, **6 model-level DAX UDFs** (`functions.tmdl`), and **3 Calculation Groups** (`Time Calc`, `Channel View`, `Display Scale`). Covers 18 tasks across multi-measure/UDF blast-radius repo patching (`patch_measures`), 50,000-row VertiPaq performance optimization (`optimize_perf`), full `DEFINE FUNCTION` + `EVALUATE` queries (`author_query`), restraint (`keep_baseline`), and abstention (`abstain_missing_schema`).
- **DAX-Bench Hard v1 (`benchmarks/hard/dax_bench_hard_v1.json` + `model/`):** 24 single-measure adversarial tasks across 80 query slices (expanded tables, `ALLSELECTED` shadow contexts, Auto-Exist, Calculation Groups, Unknown/Blank rows, M2M bridge, SCD2 FX, semi-additive stockouts, restraint, and abstention).

```bash
# 1. Build (or mutate with --seed N) the 50,000-row 100-measure + 6-UDF v2 TMDL model
python3 benchmarks/hard/build_model_v2.py --out benchmarks/hard/model_v2 --seed 0

# 2. Import and refresh in your Microsoft Fabric workspace (or open in Power BI Desktop)
fab import "<YourWorkspace>.Workspace/dax-bench-hard-v2.SemanticModel" -i benchmarks/hard/model_v2 -f

# 3. Run any live OpenAI-compatible model directly through Gate 1 (dax-parser) + Gate 2 (live Fabric) + Gate 3
#    (--schema is auto-detected from the suite JSON; add --prune-context to shrink 100-measure TMDL prompts to the exact dependency DAG; for thinking models like Qwen4-35B, pass --temperature 0.6 --top-p 0.95 --presence-penalty 0.2 and start llama-server with --reasoning-budget 4096)
python3 -m dax_eval.hard_runner \
  --suite benchmarks/hard/dax_bench_hard_v2.json \
  --mode live \
  --prune-context \
  --base-url http://127.0.0.1:8080 \
  --model dax-model \
  --temperature 0.6 --top-p 0.95 --presence-penalty 0.2 --max-tokens 6144 \
  --workspace-id <WORKSPACE_ID> \
  --dataset-id <DATASET_ID> \
  --syntax-checker-server "dax-parse-jsonl" \
  --out hard_v2_run.json

# 4. Compare two DAX-Bench Hard runs head-to-head (Pass@1, 95% Wilson CI, Gate 1/2/3, tiers, fixed/regressed IDs)
python3 -m dax_eval.compare hard_v2_base.json hard_v2_run.json

# 5. Submit your live DAX-Bench Hard v2 result directly to LEADERBOARD.md
python3 -m dax_eval.leaderboard submit hard_v2_run.json --id my-dax-model ... --write-leaderboard
```

Read [benchmarks/hard/SPEC.md](benchmarks/hard/SPEC.md), [benchmarks/hard/CALIBRATION_V2_2026-12-19.md](benchmarks/hard/CALIBRATION_V2_2026-12-19.md), and [benchmarks/hard/CALIBRATION_OPEN_WEIGHTS_2026-12-20.md](benchmarks/hard/CALIBRATION_OPEN_WEIGHTS_2026-12-20.md) for the full 3-gate architecture, 7-check fairness rubric, parametric anti-contamination rules, and live Microsoft Fabric calibration across both frontier APIs (`Astra 6.3`, `Fable 5.2`, `Neon 4`) and all four local open-weight models (`Qwen4-35B-A3B LoRA v3`, `Qwen3-4B Starter`, and both untrained bases).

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
