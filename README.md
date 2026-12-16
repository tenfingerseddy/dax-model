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

1. Download `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` from `https://huggingface.co/tenfingerseddy/dax-model`.
2. Start a local OpenAI-compatible server with `llama.cpp`:

```bash
llama-server \
  -m qwen3_4b_dax_rl_champion_Q4_K_M.gguf \
  -c 8192 -ngl 0 --port 8080
```

### Option B: Flagship 77 MiB LoRA on Qwen4-35B-A3B (4-core CPU or GPU)

1. Download `UD-IQ4_XS` (for 4-core CPU / 32 GB laptop) or `UD-Q4_K_M` (for GPU) from `unsloth/Qwen4-35B-A3B-GGUF`.
2. Download the `77 MiB` `qwen4_35b_dax_l3_v3_rl.gguf` LoRA from [GitHub Releases](https://github.com/tenfingerseddy/dax-model/releases/latest) or `https://huggingface.co/tenfingerseddy/dax-model`.
3. Start `llama-server` with the LoRA attached:

```bash
llama-server \
  -m Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf \
  --lora qwen4_35b_dax_l3_v3_rl.gguf \
  -c 8192 -fa on --port 8080
```

### Send a DAX request

```bash
curl -s http://127.0.0.1:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "dax-model",
    "temperature": 0,
    "messages": [
      {"role": "system", "content": "Reply with one JSON object: {\"action\": \"optimize\" | \"keep_baseline\", \"dax\": \"...\", \"why\": \"...\"}"},
      {"role": "user", "content": "Model: RetailStar\n- Table Sales: columns=[Net Amount, Product Key]\n- Table Product: columns=[Product Key, Category]\nOptimize:\nCALCULATE(SUM(Sales[Net Amount]), FILTER(Sales, Sales[Net Amount] > 500), FILTER(Product, Product[Category] = \"Electronics\"))"}
    ]
  }'
```

## Run the local benchmark

This repo needs only Python 3.10+ (standard library) and `pytest` for unit tests.

```bash
# 1. Offline hygiene, unit tests, and 24-item oracle benchmark check (< 2 seconds)
./eval.sh

# 2. Evaluate any live local llama-server, Ollama, or OpenAI-compatible endpoint
DAX_EVAL_BASE_URL=http://127.0.0.1:8080 DAX_EVAL_MODEL=dax-model ./eval.sh

# Or invoke the runner directly and save per-item results
python3 -m dax_eval.runner \
  --mode live \
  --base-url http://127.0.0.1:8080 \
  --model dax-model \
  --out results.json
```

## What the benchmark checks

`benchmarks/dax_bench_24.json` tests 24 real Power BI and Fabric patterns across 6 groups:

1. `filter_to_keepfilters`: replacing full-table `FILTER` with `KEEPFILTERS` while preserving slicers.
2. `callback_and_perf`: removing `SUMX(..., IF(...))` callbacks, `IFERROR`, inline `SUMMARIZE` aggregates, and repeated `CALCULATE` calls.
3. `time_intel_au_fy`: Australian July-June FY (`"6/30"`), `DATESINPERIOD`, and `USERELATIONSHIP` on inactive dates.
4. `enterprise_authoring`: `ALLSELECTED` visual shares, disconnected `TREATAS` budgets, `SELECTEDVALUE` parameters, and semi-additive snapshots.
5. `wrong_total_debug`: catching scalar `VAR` inside `CALCULATE`, averaged ratios, `ALL(Fact)` slicer wipes, and `KEEPFILTERS(SAMEPERIODLASTYEAR(...))`.
6. `restraint_and_abstain`: leaving already-optimal DAX alone (including legal two-column `FILTER`) and abstaining when required columns do not exist in the schema.

## Licence

Apache-2.0 (matching upstream `Qwen4-35B-A3B` and `Qwen3-4B`). See [LICENSE](LICENSE) and [MODEL_CARD.md](MODEL_CARD.md).
