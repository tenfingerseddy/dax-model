---
license: apache-2.0
language:
  - en
pipeline_tag: text-generation
library_name: gguf
base_model:
  - unsloth/Qwen4-35B-A3B-GGUF
  - Qwen/Qwen3-4B
tags:
  - dax
  - power-bi
  - microsoft-fabric
  - vertipaq
  - llama-cpp
  - lora
  - gguf
---

# DAX Authoring Model (Open-Weight Specialist for Power BI & Microsoft Fabric)

Two clean-room Apache-2.0 GGUF models trained for local Power BI and Microsoft Fabric DAX authoring, optimization, and debugging with zero data egress.

## Release artifacts

| File | Type | Base model | Size | SHA-256 |
|---|---|---|---:|---|
| `qwen4_35b_dax_l3_v3_rl.gguf` | Single-file GGUF LoRA (`r=32`) | `unsloth/Qwen4-35B-A3B-GGUF` | `77 MiB` | `e5aae6e8bb379a1c33812076c36f0a05336700fd18667ed973bcbdd4e39f9c21` |
| `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` | Standalone merged `Q4_K_M` GGUF | `Qwen/Qwen3-4B` | `2.33 GiB` | `68367e2e816dbf9069186263aedb0dfdd8147ad0411e5907f3b77db0b6d5b745` |

Verify downloads locally before running:

```bash
sha256sum qwen4_35b_dax_l3_v3_rl.gguf
sha256sum qwen3_4b_dax_rl_champion_Q4_K_M.gguf
```

## Certified benchmark results

All scores below come from blind held-out exams verified with zero data leakage between training and test pools. Level-3 runs executed live against Microsoft Fabric Tabular (AU East).

### Flagship: `qwen4_35b_dax_l3_v3_rl.gguf` (77 MiB LoRA on `Qwen4-35B-A3B`)

| Benchmark suite | Untrained `Qwen4-35B-A3B` | + `77 MiB` DAX LoRA (`UD-Q4_K_M`) | + `77 MiB` DAX LoRA (`UD-IQ4_XS` 4-core) |
|---|---:|---:|---:|
| **Level-1 (100 BI opt + authoring)** | `49/100` (49%) | `92/100` (92%, 100% syntax, 30/30 authoring) | `91/100` (87% Pass@1, 99% syntax) |
| **Level-2 (60 enterprise DAX)** | `24/60` (40.0%) | `48/60` (80.0%, 100% syntax, 0 `IFERROR`) | `48/60` (80.0%, 73.3% Pass@1, 0 `IFERROR`) |
| **Level-3 Sealed-300 (live Fabric)** | `55/300` strict / `171/300` worlds (`102/300` cutoffs) | `80/300` strict / `183/300` worlds (`0/300` cutoffs, 3.77x faster) | n/a |

Live 4-core CPU runtime on `UD-IQ4_XS`: `8.29 tok/s`, `23.23 GiB` peak RAM, `18.94 s` warm average latency.

### Starter: `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` (2.33 GiB standalone `Qwen3-4B`)

| Benchmark suite | Untrained `Qwen3-4B` | `Qwen3-4B` DAX Starter (`Q4_K_M`) |
|---|---:|---:|
| **Level-1 (100 BI opt + authoring)** | `43/100` (43%) | `71/100` Pass@1 (`80/100` with local syntax check, 95% valid syntax) |

Live 2-core CPU runtime: `4.89 tok/s`, `4.45 GiB` peak RAM, `0` cutoffs.

## How to run (`llama.cpp`)

Flagship 77 MiB LoRA on 4-core CPU (`UD-IQ4_XS`):

```bash
llama-server \
  -m Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf \
  --lora qwen4_35b_dax_l3_v3_rl.gguf \
  -c 8192 -fa on --port 8080
```

2-core starter (`2.33 GiB` standalone):

```bash
llama-server \
  -m qwen3_4b_dax_rl_champion_Q4_K_M.gguf \
  -c 8192 -ngl 0 --port 8080
```

## What these models are good at

1. Rewriting slow `FILTER(Fact, ...)` and `SUMX(..., IF(...))` measures into Storage Engine `KEEPFILTERS` and `VAR` patterns without breaking outer slicers.
2. Authoring clean enterprise DAX for Australian July-June fiscal calendars (`"6/30"`), inactive date relationships (`USERELATIONSHIP`), `TREATAS` budget tables, `ALLSELECTED` shares, and semi-additive snapshots.
3. Zero `IFERROR`/`ISERROR` violations and strong restraint when a measure is already optimal or when the requested column does not exist in the model.

## Honest limits

1. The `77 MiB` attention-only LoRA edits `0.1%` of `Qwen4-35B-A3B` weights. It handles 80 to 92% of real-world BI and enterprise DAX locally, while unseen PhD-level SQLBI engine edge cases plateau around `61%` live worlds (`26.7%` strict) on Sealed-300.
2. Always validate generated measures against your real semantic model before deploying to production.
3. Never use `KEEPFILTERS` around time-intelligence functions; the bundled local harness in `dax_eval/` checks for this and other common traps automatically.

## Training and licence

- Trained on clean-room synthetic semantic models and verifiable DAX execution rewards (no client models, no proprietary datasets).
- Released under Apache-2.0, matching the upstream `Qwen4-35B-A3B` and `Qwen3-4B` base model licences.
