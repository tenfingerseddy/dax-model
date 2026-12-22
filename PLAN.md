# DAX Authoring Model - 1-Page Plan

GitHub: `https://github.com/tenfingerseddy/dax-model` | Hugging Face: `https://huggingface.co/tenfingers/dax-model` | Licence: Apache-2.0

## 1. Problem

General open-weight models fail on real Power BI and Microsoft Fabric DAX. Untrained `Qwen4-35B-A3B` scores 49/100 on real BI optimization and authoring tasks, wraps time intelligence in broken `KEEPFILTERS`, misuses `IFERROR`, invents missing columns, and cuts off on long reasoning traces. Teams that need 100% local, zero-egress DAX help inside Fabric or on a laptop need an open, community-driven home for DAX models of every size and a fair, reproducible benchmark to compare them.

## 2. Target user

Power BI developers, Microsoft Fabric engineers, model trainers, and open-source contributors who want to run local DAX models, compare sizes and quantizations honestly, or publish and benchmark their own open-weight DAX fine-tunes. Within 2 minutes of cloning this repo, anyone can run `./eval.sh`, benchmark any OpenAI-compatible local endpoint, and submit a PR to the public leaderboard.

## 3. Core scope (in)

1. **Open-weight Apache-2.0 reference models (hosted on Hugging Face and GitHub Releases, never in Git):**
   - **Flagship (`77 MiB` LoRA):** `qwen4_35b_dax_l3_v3_rl.gguf` on `unsloth/Qwen4-35B-A3B-GGUF` (`49 -> 92/100` Level-1, `24 -> 48/60` Level-2 enterprise, `0/300` cutoffs on untouched Sealed-300; `8.29 tok/s` on 4-core CPU with `UD-IQ4_XS`).
   - **2-core starter (`2.33 GiB` standalone):** `qwen3_4b_dax_rl_champion_Q4_K_M.gguf` (`43 -> 71/100` Pass@1, `80/100` with 1-turn syntax check; `4.89 tok/s` and `4.45 GiB` RAM on 2-core CPU).
2. **Community Open DAX Leaderboard (`leaderboard/` + `LEADERBOARD.md` + `dax-leaderboard`):** Machine-validated JSON entries per model/size/quant, one-command `dax-leaderboard submit` from live `dax-eval` outputs, automated CI validation, and plain-English contributor guide (`CONTRIBUTING.md`).
3. **Reproducible 100-item DAX benchmark and comparator (`dax_eval/` + `./eval.sh`):** Zero-dependency Python prompt templates, deterministic grader (with optional external `dax-parser` syntax verification hook for strict compiler checking and 1-turn self-repair), 100-item clean-room suite (`benchmarks/dax_bench_100.json`, 120/120 gold + baseline expressions verified with 0 diagnostics in `tenfingerseddy/dax-parser`), head-to-head `dax-compare`, and Ollama `Modelfile` templates.

## 4. Out of scope (for now)

- Storing model weights inside Git or Git LFS (weights live on Hugging Face, Ollama, or GitHub Releases with SHA-256 hashes).
- Standalone TMDL parsers, PBIP linters, or IDE extensions (syntax parsing lives in sibling repo `tenfingerseddy/dax-parser`).
- Proprietary semantic engine binaries or private semantic models.

## 5. Milestones

- **v1.0 (Models + Benchmarks focus):** Lean Apache-2.0 repo focused strictly on the two Hugging Face GGUFs, Ollama/llama.cpp runbooks, 100-item benchmark, and `dax-compare`.
- **v1.1 (Community Open DAX Model Resource):** Machine-validated community model registry (`leaderboard/entries/` + `LEADERBOARD.md`), `dax-leaderboard` CLI, `CONTRIBUTING.md` + PR template, and optional `--syntax-checker-cmd` bridge for `dax-parser`.
- **v1.2 (Production runner and fast parser):** Concurrent/resumable runner (`--concurrency`, `--retries`, `--resume`), automatic `tok/s` capture, 77x faster persistent JSONL `dax-parser` mode, and unclosed `<think>` truncation guard.
- **v1.3 (DAX-Bench Hard v1.0):** Live Tabular / Microsoft Fabric engine-executed 24-task adversarial suite (`80` query slices, self-contained open synthetic TMDL model, 3-gate `dax-parser` + VertiPaq + anti-pattern runner `dax-hard-eval`), designed and blind-calibrated by Codex Astra 6.3, Claude Fable 5.2, and Gemini 4 Neon.
- **v1.4 (Live Hard Runner + Leaderboard):** One-command live OpenAI `hard_runner`, 95% Wilson CIs, false-fix/false-answer reporting, and unified `LEADERBOARD.md`.
- **v2.0 (DAX-Bench Hard v2):** 50,000-row, 100-measure, 6-UDF, 3-Calculation-Group (`compatibilityLevel: 1702`) enterprise TMDL model + 18-task live-Fabric suite (`patch_measures`, `optimize_perf`, `author_query`, `keep_baseline`, `abstain_missing_schema`) calibrated blind across Astra 6.3 (`18/18`), Fable 5.2 (`17/18`), and Neon 4 (`14/18`).
- **v2.1 (Live v2 ergonomics and Hard compare):** Auto-detect v1/v2 canonical schema in `dax-hard-eval --mode live`, first-class DAX UDF syntax self-repair and checkpoint persistence for `patch_measures`, and head-to-head `dax-compare` support for `DAX-Bench Hard` runs (95% Wilson CI, gate deltas, tier/family deltas, flipped IDs).
- **v2.2 (Blind export and multi-suite leaderboard merge):** Leak-checked `dax-hard-eval --mode export-prompts` for reproducible offline/batch evaluations, `dax-leaderboard submit --merge` to combine `dax-bench-100` + `DAX-Bench Hard v1/v2` scores without clobbering, and parametric anti-contamination seed verification for `model_v2`.
- **v2.3 (Live Fabric open-weight calibration):** Scored all 4 open-weight models (`Qwen4-35B-A3B LoRA v3`, `Qwen3-4B Starter`, and both untrained bases) blind on Colab L4 and live on Fabric (`CALIBRATION_OPEN_WEIGHTS_2026-12-20.md`, all 7 `LEADERBOARD.md` entries now live-engine verified on v1 and v2), plus bracketed measure-key normalization in `patch_measures`.
- **v2.4 (Thinking-mode sampling + open-weight shootout):** Added `--top-p`, `--presence-penalty`, `--seed`, and `reasoning_content` cutoff detection to `dax-hard-eval`; verified `Qwen4-35B-A3B GSQ-RCO Q3_K (k=8, rb4096)` as the new zero-retrain open-weight leader (`9/24` v1 / `4/18` v2 = `13/42`, `2.6x` ahead of `Cascade-3-30B-A3B` `5/42`, `0/42` cutoffs) and focused active hill-climbing on `Qwen4-35B-A3B`.
- **v2.5 (Dependency-graph context pruning for 100-measure models):** Added `dax_eval/context_pruner.py` and `--prune-context` in `dax-hard-eval` to automatically slice 100-measure + UDF TMDL prompts to the exact upstream/downstream blast-radius DAG (`-55%` to `-59%` prompt size, `100%` gold recall).
- **v2.6 (Non-leaking compile-error repair):** Added opt-in `--repair-engine-errors` with action-preserving feedback in `dax-hard-eval`, lifting zero-retrain `Qwen4-35B-A3B GSQ-RCO Q3_K` to `11/24` (`45.8%`) Hard v1 / `15/42` combined (`95.8%` Gate 1, `100%` Gate 3, `0%` false answers).
- **v2.7 (Failure-taxonomy diagnostics CLI):** Added `dax-diagnose` (`dax_eval/diagnose.py`) to classify Hard v1/v2 failures into actionable Tabular Engine, syntax, perf, and restraint buckets and report exact repairable headroom and run-to-run diffs.
- **v2.8 (Offline Tabular Engine compile-trap preflight):** Added deterministic `check_dax_compile_traps` in `dax_eval/checker.py` and wired it into `dax-hard-eval --self-repair` to catch multi-table `REMOVEFILTERS`, misspelled `SELECTVALUE`/`KEEPVALUES`/`CURRENTROW`, multi-arg `VALUES`, reserved keyword `VAR` names, and non-column `SUM`/`MIN`/`MAX` locally in `<1 ms` with zero false positives across all 142 gold benchmarks.
- **v2.9 (AlphaDAX test-time search, DAX Studio REPL agent, and 50% Hard v1 open-weight record):** Shipped `dax-alphadax` (`dax_eval/alphadax.py`: 1-query 5-slice generic `UNION` live probes, live execution anomaly flags, MBR-Exec clustering, cross-family MBR-Exec, and execution-diff pairwise debate) plus `dax-agent` (`dax_eval/repl_agent.py`: autonomous read-only `run_dax` REPL). Verified Apache-2.0 `AlphaDAX-Debate` (`gpt-oss-120b` + `Qwen4-35B-GSQ-RCO`) at a new open-weight Hard v1 record of `12/24` (`50.0%`, `100%` syntax, `100%` quality, `0%` false answers) and `gpt-oss-120b` `AlphaDAX-Studio` (`6/24` -> `10/24`, `+16.7pp`), plus 3 more zero-FP compile-trap rules (`NOTBLANK`, `ISEMPTY(column)`, multi-arg `OR`/`AND`).
- **v2.10 to v2.11 (AlphaDAX-Studio v2 and Hard v2 probing fixes):** Added lenient JSON/DAX escape recovery, non-baseline `keep_baseline` guard, SQL `NOT IN` / 2-arg `SELECTCOLUMNS` compile traps, fixed Hard v2 `patch_measures` `DEFINE` + UDF probing, universal Gate-3 anti-pattern repair, and zero-leak `--spec-probes`.
- **v3.0 (Open-weight Hard v2 record 38.9% and 50% single-model Hard v1 record):** Verified `Qwen4-35B-A3B GSQ-RCO Q3_K + AlphaDAX-Studio v2 (N=3, --spec-probes)` live on Microsoft Fabric at `7/18` (`38.9%`, `44.4%` live engine exactness, `+16.7pp` over prior `4/18` open record) on Hard v2 and `12/24` (`50.0%`, `+25.0pp` over same-run Pass@1) on Hard v1 (`19/42 = 45.2%` combined open-weight record), plus Cross-Family `AlphaDAX-Debate v2` cracking `ASTRA-02` (`17/24 = 70.8%` Hard v1 open union) and documented closed-form Weight-Space Programming null-space surgery (`CALIBRATION_STUDIO_V2_WSP_2026-12-22.md`).
- **v3.1 (Next frontier leap toward 65%+):** Scale multi-turn online live-Fabric RLVR specifically targeting 2026 DAX UDF syntax (`DEFINE FUNCTION`) and Calculation Group semantics on top of `AlphaDAX-Studio v2`.
