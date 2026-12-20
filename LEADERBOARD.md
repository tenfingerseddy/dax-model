# Open DAX Model Leaderboard

Community directory and benchmark scoreboard for open-weight Power BI and Microsoft Fabric DAX models.

Want to add your own fine-tune, LoRA, quantization, or open baseline? Follow the 3-step guide in [CONTRIBUTING.md](CONTRIBUTING.md) and submit a JSON entry under `leaderboard/entries/`.

## All models

| Model | Size | Quant | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 Pass@1 | Certified L1 / L2 | Speed / RAM | Licence | Contributor |
|---|---|---|---|---|---|---|---|---|---|
| [Codex Astra 6.3 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 18/18 (82-100% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [Claude Fable 5.2 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 17/18 (74-99% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [Gemini 4 Neon (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 14/18 (55-91% CI, Engine) | 16/18 (67-97% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096, compile-repair@2)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | 35B (3B active) | `GSQ-RCO Q3_K (k=8) + Shard-2` | 4/18 (9-45% CI, Engine) | 11/24 (28-65% CI, Engine) | - | - | 45.92 tok/s, 20.73 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | 35B (3B active) | `GSQ-RCO Q3_K (k=8) + Shard-2` | 4/18 (9-45% CI, Engine) | 9/24 (21-57% CI, Engine) | - | - | 45.92 tok/s, 20.73 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B (untrained base)](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) | 35B (3B active) | `UD-IQ4_XS` | 2/18 (3-33% CI, Engine) | 5/24 (9-40% CI, Engine) | - | 49/100 / 24/60 | 8.29 tok/s, 23.20 GiB | Apache-2.0 | @tenfingerseddy |
| [Nemotron-Labs-Cascade-3-30B-A3B (rb4096)](https://huggingface.co/Jpluethe/Nemotron-Labs-Cascade-3-30B-A3B-GGUF) | 30B (3B active) | `Q4_K_M` | 1/18 (1-26% CI, Engine) | 4/24 (7-36% CI, Engine) | - | - | 38.05 tok/s, 26.35 GiB | OpenMDW-1.1 | @tenfingerseddy |
| [dax-model Qwen4-35B-A3B LoRA v3](https://huggingface.co/tenfingers/dax-model) | 35B (3B active) | `UD-IQ4_XS + 77 MiB LoRA` | 1/18 (1-26% CI, Engine) | 4/24 (7-36% CI, Engine) | - | 92/100 / 48/60 | 8.29 tok/s, 23.20 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen3-4B (untrained base)](https://huggingface.co/Qwen/Qwen3-4B) | 4B | `Q4_K_M` | 0/18 (0-18% CI, Engine) | 0/24 (0-14% CI, Engine) | - | 43/100 / - | 4.89 tok/s, 4.45 GiB | Apache-2.0 | @tenfingerseddy |
| [dax-model Qwen3-4B Starter](https://huggingface.co/tenfingers/dax-model) | 4B | `Q4_K_M (2.33 GiB)` | 0/18 (0-18% CI, Engine) | 0/24 (0-14% CI, Engine) | - | 71/100 / - | 4.89 tok/s, 4.45 GiB | Apache-2.0 | @tenfingerseddy |

## By size class

### Edge and laptop (<= 4B total)

| Model | Type | Base | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 | Certified L1 | Hardware | Runtime |
|---|---|---|---|---|---|---|---|---|
| [Qwen3-4B (untrained base)](https://huggingface.co/Qwen/Qwen3-4B) | `base` | `Qwen/Qwen3-4B` | 0/18 (0-18% CI, Engine) | 0/24 (0-14% CI, Engine) | - | 43/100 | 2-core CPU (4.45 GiB RAM) | llama.cpp |
| [dax-model Qwen3-4B Starter](https://huggingface.co/tenfingers/dax-model) | `standalone` | `Qwen/Qwen3-4B` | 0/18 (0-18% CI, Engine) | 0/24 (0-14% CI, Engine) | - | 71/100 | 2-core CPU (4.45 GiB RAM) | llama.cpp |

### Flagship (> 16B total)

| Model | Type | Base | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 | Certified L1 | Hardware | Runtime |
|---|---|---|---|---|---|---|---|---|
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096, compile-repair@2)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | `base` | `Qwen/Qwen4-35B-A3B` | 4/18 (9-45% CI, Engine) | 11/24 (28-65% CI, Engine) | - | - | NVIDIA L4 24 GB (or 4-core CPU 20.7 GiB RAM) | llama.cpp (rb4096, 1-turn compile-error repair) |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | `base` | `Qwen/Qwen4-35B-A3B` | 4/18 (9-45% CI, Engine) | 9/24 (21-57% CI, Engine) | - | - | NVIDIA L4 24 GB (or 4-core CPU 20.7 GiB RAM) | llama.cpp (rb4096, temp=0.6) |
| [Qwen4-35B-A3B (untrained base)](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) | `base` | `unsloth/Qwen4-35B-A3B-GGUF` | 2/18 (3-33% CI, Engine) | 5/24 (9-40% CI, Engine) | - | 49/100 | 4-core CPU (23.2 GiB RAM) | llama.cpp |
| [Nemotron-Labs-Cascade-3-30B-A3B (rb4096)](https://huggingface.co/Jpluethe/Nemotron-Labs-Cascade-3-30B-A3B-GGUF) | `base` | `nvidia/Nemotron-Labs-Cascade-3-30B-A3B` | 1/18 (1-26% CI, Engine) | 4/24 (7-36% CI, Engine) | - | - | NVIDIA L4 24 GB (partial offload) / 4-core CPU | llama.cpp (rb4096, temp=0.6) |
| [dax-model Qwen4-35B-A3B LoRA v3](https://huggingface.co/tenfingers/dax-model) | `lora` | `unsloth/Qwen4-35B-A3B-GGUF` | 1/18 (1-26% CI, Engine) | 4/24 (7-36% CI, Engine) | - | 92/100 | 4-core CPU (23.2 GiB RAM) | llama.cpp |

### Frontier / API reference

| Model | Type | Base | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 | Certified L1 | Hardware | Runtime |
|---|---|---|---|---|---|---|---|---|
| [Codex Astra 6.3 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | `api` | `gpt-6.3-astra` | 18/18 (82-100% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | Cloud API | Codex CLI |
| [Claude Fable 5.2 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | `api` | `claude-fable-5-2` | 17/18 (74-99% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | Cloud API | Claude Code |
| [Gemini 4 Neon (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | `api` | `gemini-4-neon-high` | 14/18 (55-91% CI, Engine) | 16/18 (67-97% CI, Engine) | - | - | Cloud API | Antigravity CLI |

## How scores are verified

- **DAX-Bench Hard v2 (100-measure enterprise TMDL + UDFs + 50K-row perf):** Live Microsoft Fabric execution across multi-measure/UDF blast-radius repo debugging, 50,000-row VertiPaq speed optimization, full `DEFINE FUNCTION` + `EVALUATE` queries, and restraint/abstention (`benchmarks/hard/dax_bench_hard_v2.json`).
- **DAX-Bench Hard v1:** Live Tabular / Microsoft Fabric engine execution across 24 adversarial single-measure tasks (80 query slices, exact BLANK vs 0) via `python3 -m dax_eval.hard_runner --mode live --out hard.json`. Reported with 95% Wilson confidence intervals and `Engine` vs `Syntax` badges (see [benchmarks/hard/SPEC.md](benchmarks/hard/SPEC.md)).
- **dax-bench-100:** Generated directly from `python3 -m dax_eval.runner --mode live --out run.json` on the 100-item clean-room suite (`benchmarks/dax_bench_100.json`), then packaged with `python3 -m dax_eval.leaderboard submit`.
- **Certified L1 / L2:** Maintainer-certified live Tabular semantic engine scores documented in [MODEL_CARD.md](MODEL_CARD.md).
- **CI checks:** `./eval.sh` runs `python3 -m dax_eval.leaderboard validate` on every pull request so every JSON entry and this table stay valid and in sync.
