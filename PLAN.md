# DAX Authoring Model - 1-Page Plan

GitHub: `https://github.com/tenfingerseddy/dax-model` | Hugging Face: `https://huggingface.co/tenfingers/dax-model` | Licence: Apache-2.0

## 1. Problem

General open-weight models fail on real Power BI and Microsoft Fabric DAX. Untrained `Qwen4-35B-A3B` scores 49/100 on real BI optimization and authoring tasks, wraps time intelligence in broken `KEEPFILTERS`, misuses `IFERROR`, invents missing columns, and cuts off on long reasoning traces. Teams that need 100% local, zero-egress DAX help inside Fabric or on a laptop need an open-weight DAX specialist with a reproducible benchmark.

## 2. Target user

Power BI developers, Microsoft Fabric engineers, and BI consultants who want private, local DAX authoring, optimization, and debugging. Within 2 minutes of cloning this repo, a user can download one GGUF file, start `llama-server` locally, ask for a DAX measure against a schema, and run `./eval.sh` to verify behavior on real DAX traps.

## 3. Core scope (in)

1. **Two clean-room Apache-2.0 GGUF artifacts (hosted on Hugging Face and GitHub Releases, never in Git):**
   - **Flagship (`77 MiB` LoRA):** `qwen4_35b_dax_l3_v3_rl.gguf` on `unsloth/Qwen4-35B-A3B-GGUF` (`49 -> 92/100` Level-1, `24 -> 48/60` Level-2 enterprise, `55 -> 80/300` strict and `183/300` live worlds on untouched Sealed-300 with `0/300` cutoffs; runs at `8.29 tok/s` on 4-core CPU with `UD-IQ4_XS`).
   - **2-core starter (`2.33 GiB` standalone):** `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` (`43 -> 71/100` Pass@1, `80/100` with syntax check; runs at `4.89 tok/s` and `4.45 GiB` RAM on 2-core CPU).
2. **Reproducible local eval harness, TMDL linter, and CLI (`dax_eval/` + `./eval.sh`):** Zero-dependency Python checker (columns, bare `[Measure]` binder, balanced `FILTER` scanner), TMDL folder auditor with SARIF 2.1.0 output (`dax_eval.lint --audit-tmdl --sarif`), local DAX assistant CLI (`dax_eval.ask` with self-repair), head-to-head benchmark comparator (`dax_eval.compare`), self-contained 100-item real-world DAX benchmark (`benchmarks/dax_bench_100.json` across 14 categories), bundled TMDL example models (`examples/`), Ollama `Modelfile` templates, and live `--base-url` OpenAI-compatible evaluation mode.
3. **2-minute quickstart and honest model card (`README.md` + `MODEL_CARD.md`):** Plain-English setup for `llama.cpp`, exact SHA-256 hashes, certified L1/L2/L3 scoreboards, and known ceilings.

## 4. Out of scope (for now)

- Storing model weights inside Git or Git LFS (weights live on Hugging Face and GitHub Releases only).
- Custom UI, VS Code extension, or multi-model router wrappers.
- Proprietary semantic engine binaries or private semantic models.

## 5. Milestones

- **v0.1 (First public release):** Apache-2.0 repo live at `github.com/tenfingerseddy/dax-model` (with `77 MiB` LoRA release asset) and both verified GGUF artifacts + `MODEL_CARD.md` on `huggingface.co/tenfingers/dax-model`.
- **v0.2+ (Iterative improvements):** Expand the public clean-room benchmark pack (toward full L1-100 and L2-60 synthetic schemas), add Ollama `Modelfile` support, and improve local static checks and authoring accuracy.
