# Open DAX Model Leaderboard

Community directory and benchmark scoreboard for open-weight Power BI and Microsoft Fabric DAX models.

Want to add your own fine-tune, LoRA, quantization, or open baseline? Follow the 3-step guide in [CONTRIBUTING.md](CONTRIBUTING.md) and submit a JSON entry under `leaderboard/entries/`.

## All models

| Model | Size | Quant | dax-bench-100 Pass@1 | +1-turn repair | Certified L1 / L2 | Speed / RAM | Licence | Contributor |
|---|---|---|---|---|---|---|---|---|
| [dax-model Qwen4-35B-A3B LoRA v3](https://huggingface.co/tenfingers/dax-model) | 35B (3B active) | `UD-IQ4_XS + 77 MiB LoRA` | - | - | 92/100 / 48/60 | 8.29 tok/s, 23.20 GiB | Apache-2.0 | @tenfingerseddy |
| [dax-model Qwen3-4B Starter](https://huggingface.co/tenfingers/dax-model) | 4B | `Q4_K_M (2.33 GiB)` | - | - | 71/100 / - | 4.89 tok/s, 4.45 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen4-35B-A3B (untrained base)](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) | 35B (3B active) | `UD-IQ4_XS` | - | - | 49/100 / 24/60 | 8.29 tok/s, 23.20 GiB | Apache-2.0 | @tenfingerseddy |
| [Qwen3-4B (untrained base)](https://huggingface.co/Qwen/Qwen3-4B) | 4B | `Q4_K_M` | - | - | 43/100 / - | 4.89 tok/s, 4.45 GiB | Apache-2.0 | @tenfingerseddy |

## By size class

### Edge and laptop (<= 4B total)

| Model | Type | Base | dax-bench-100 | Certified L1 | Hardware | Runtime |
|---|---|---|---|---|---|---|
| [dax-model Qwen3-4B Starter](https://huggingface.co/tenfingers/dax-model) | `standalone` | `Qwen/Qwen3-4B` | - | 71/100 | 2-core CPU (4.45 GiB RAM) | llama.cpp |
| [Qwen3-4B (untrained base)](https://huggingface.co/Qwen/Qwen3-4B) | `base` | `Qwen/Qwen3-4B` | - | 43/100 | 2-core CPU (4.45 GiB RAM) | llama.cpp |

### Flagship (> 16B total)

| Model | Type | Base | dax-bench-100 | Certified L1 | Hardware | Runtime |
|---|---|---|---|---|---|---|
| [dax-model Qwen4-35B-A3B LoRA v3](https://huggingface.co/tenfingers/dax-model) | `lora` | `unsloth/Qwen4-35B-A3B-GGUF` | - | 92/100 | 4-core CPU (23.2 GiB RAM) | llama.cpp |
| [Qwen4-35B-A3B (untrained base)](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) | `base` | `unsloth/Qwen4-35B-A3B-GGUF` | - | 49/100 | 4-core CPU (23.2 GiB RAM) | llama.cpp |

## How scores are verified

- **dax-bench-100:** Generated directly from `python3 -m dax_eval.runner --mode live --out run.json` on the 100-item clean-room suite (`benchmarks/dax_bench_100.json`), then packaged with `python3 -m dax_eval.leaderboard submit`.
- **Certified L1 / L2:** Maintainer-certified live Tabular semantic engine scores documented in [MODEL_CARD.md](MODEL_CARD.md).
- **CI checks:** `./eval.sh` runs `python3 -m dax_eval.leaderboard validate` on every pull request so every JSON entry and this table stay valid and in sync.
