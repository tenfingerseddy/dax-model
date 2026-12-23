# Open DAX Model Leaderboard

Community directory and benchmark scoreboard for open-weight Power BI and Microsoft Fabric DAX models.

Want to add your own fine-tune, LoRA, quantization, or open baseline? Follow the 3-step guide in [CONTRIBUTING.md](CONTRIBUTING.md) and submit a JSON entry under `leaderboard/entries/`.

## All models

| Model | Size | Quant | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 Pass@1 | Certified L1 / L2 | Speed / RAM | Licence | Contributor |
|---|---|---|---|---|---|---|---|---|---|
| [Codex Astra 6.3 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 18/18 (82-100% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [Claude Fable 5.2 (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 17/18 (74-99% CI, Engine) | 24/24 (86-100% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [Gemini 4 Neon (Frontier reference)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_2026-12-18.md) | API | `API (high effort)` | 14/18 (55-91% CI, Engine) | 16/18 (67-97% CI, Engine) | - | - | - | Proprietary | @tenfingerseddy |
| [AlphaDAX-Debate (gpt-oss-120b + Qwen4-35B GSQ-RCO)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_ALPHADAX_2026-12-21.md) | 152B (8.1B active) | `MXFP4 + GSQ-RCO Q3_K` | - | 12/24 (31-69% CI, Engine) | - | - | 15.03 tok/s, 62.00 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (AlphaDAX-Studio v2 N=3)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_STUDIO_V2_WSP_2026-12-22.md) | 35B (3B active) | `GSQ-RCO Q3_K (k=8) + Shard-2` | 7/18 (20-61% CI, Engine) | 12/24 (31-69% CI, Engine) | - | - | 45.00 tok/s, 20.73 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K + Trained DAX-PLE 128K (285 MB, split_json)](https://huggingface.co/tenfingers/dax-model) | 35B (3B active) | `GSQ-RCO Q3_K + 285 MB Q8_0 DAX-PLE (40.4x smaller Shard-2)` | 5/18 (12-51% CI, Engine) | 12/24 (31-69% CI, Engine) | - | - | 42.60 tok/s, 14.80 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen3.8-27B UD-Q4_K_XL (rb1536, AlphaDAX N=3)](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF) | 27B | `UD-Q4_K_XL` | - | 6/24 (12-45% CI, Engine) | - | - | 16.45 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096, compile-repair@2)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | 35B (3B active) | `GSQ-RCO Q3_K (k=8) + Shard-2` | 4/18 (9-45% CI, Engine) | 11/24 (28-65% CI, Engine) | - | - | 45.92 tok/s, 20.73 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | 35B (3B active) | `GSQ-RCO Q3_K (k=8) + Shard-2` | 4/18 (9-45% CI, Engine) | 9/24 (21-57% CI, Engine) | - | - | 45.92 tok/s, 20.73 GiB | Apache-2.0 | @tenfingerseddy |
| [gpt-oss-120b MXFP4 (medium, AlphaDAX-Studio)](https://huggingface.co/ggml-org/gpt-oss-120b-GGUF) | 117B (5.1B active) | `MXFP4` | 2/18 (3-33% CI, Engine) | 10/24 (24-61% CI, Engine) | - | - | 15.03 tok/s, 62.00 GiB | Apache-2.0 | @tenfingerseddy |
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
| [AlphaDAX-Debate (gpt-oss-120b + Qwen4-35B GSQ-RCO)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_ALPHADAX_2026-12-21.md) | `base` | `openai/gpt-oss-120b + Qwen/Qwen4-35B-A3B` | - | 12/24 (31-69% CI, Engine) | - | - | NVIDIA L4 24 GB + 52 GiB RAM (Colab) | llama.cpp + AlphaDAX-Debate (live 5-slice execution-diff arbitrator) |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (AlphaDAX-Studio v2 N=3)](https://github.com/tenfingerseddy/dax-model/blob/main/benchmarks/hard/CALIBRATION_STUDIO_V2_WSP_2026-12-22.md) | `base` | `Qwen/Qwen4-35B-A3B` | 7/18 (20-61% CI, Engine) | 12/24 (31-69% CI, Engine) | - | - | NVIDIA L4 24 GB (or 4-core CPU 20.7 GiB RAM) | llama.cpp + AlphaDAX-Studio v2 (N=3, --studio-inspect, --spec-probes) |
| [Qwen4-35B-A3B GSQ-RCO Q3_K + Trained DAX-PLE 128K (285 MB, split_json)](https://huggingface.co/tenfingers/dax-model) | `lora` | `Qwen/Qwen4-35B-A3B` | 5/18 (12-51% CI, Engine) | 12/24 (31-69% CI, Engine) | - | - | 2x Tesla T4 30 GB (or 2-core CPU 14.8 GiB RAM) | llama.cpp b13501 + Split-Turn LLGuidance (split_json, temp=0.6) |
| [Qwen3.8-27B UD-Q4_K_XL (rb1536, AlphaDAX N=3)](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF) | `base` | `Qwen/Qwen3.8-27B` | - | 6/24 (12-45% CI, Engine) | - | - | NVIDIA L4 24 GB (16.45 GiB VRAM) | llama.cpp (rb1536, AlphaDAX N=3 R=2) |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096, compile-repair@2)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | `base` | `Qwen/Qwen4-35B-A3B` | 4/18 (9-45% CI, Engine) | 11/24 (28-65% CI, Engine) | - | - | NVIDIA L4 24 GB (or 4-core CPU 20.7 GiB RAM) | llama.cpp (rb4096, 1-turn compile-error repair) |
| [Qwen4-35B-A3B GSQ-RCO Q3_K (rb4096)](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF) | `base` | `Qwen/Qwen4-35B-A3B` | 4/18 (9-45% CI, Engine) | 9/24 (21-57% CI, Engine) | - | - | NVIDIA L4 24 GB (or 4-core CPU 20.7 GiB RAM) | llama.cpp (rb4096, temp=0.6) |
| [gpt-oss-120b MXFP4 (medium, AlphaDAX-Studio)](https://huggingface.co/ggml-org/gpt-oss-120b-GGUF) | `base` | `openai/gpt-oss-120b` | 2/18 (3-33% CI, Engine) | 10/24 (24-61% CI, Engine) | - | - | NVIDIA L4 24 GB + 52 GiB RAM (ncmoe=25) | llama.cpp (medium effort, AlphaDAX-Studio live 5-slice inspect) |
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
