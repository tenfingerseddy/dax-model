# DAX Authoring Model - What Good Looks Like (Eval)

Run command: `./eval.sh` (exits 0 on pass and prints a single JSON summary line).

## 4 Human Checks

1. **2-minute fresh start:** A stranger can clone the repo, run `./eval.sh` with zero pip installs (Python 3.10+ stdlib only), and follow `README.md` to start `llama-server` with either GGUF artifact in under 2 minutes.
2. **Core job works fast and right:**
   - **Offline verifier and benchmark integrity (`./eval.sh` default):** Every gold reference measure in `benchmarks/dax_bench_100.json` passes 100% (`oracle_gold_pass_rate == 1.0`), every buggy baseline is rejected (`buggy_baseline_reject_rate == 1.0`), all three bundled TMDL example models (including Calculation Groups) pass `dax_eval.lint --audit-tmdl`, and all unit and local-HTTP tests pass in under 5 seconds.
   - **Live model evaluation (optional `DAX_EVAL_BASE_URL=http://127.0.0.1:8080 ./eval.sh`):** Evaluates any live OpenAI-compatible server (`llama-server`, Ollama, vLLM) on the same benchmark and records exact `live_pass_rate`, `live_syntax_rate`, `live_zero_iferror_rate`, and `live_median_latency_ms`.
3. **Clear and pleasant to use:** `README.md`, `MODEL_CARD.md`, and checker error messages read in plain English with real examples, exact SHA-256 hashes, zero jargon soup, and zero em/en dashes.
4. **Simple and lean:** Zero weight binaries in git (max tracked file under 1 MiB, zero `.gguf`/`.safetensors`/`.bin` tracked), zero heavy runtime dependencies, and smaller code at equal score is preferred.

## What `./eval.sh` checks on every run

1. **Weight and repo hygiene:** Fails if any model weight file is tracked in git, any tracked file exceeds 1 MiB, or public Markdown docs contain em/en dashes.
2. **Docs, licence, and model card sanity:** Verifies `LICENSE` is Apache-2.0, `PLAN.md`, `EVAL.md`, `README.md`, and `MODEL_CARD.md` exist, and `MODEL_CARD.md` has valid Hugging Face YAML front matter (`license: apache-2.0`) and both artifact SHA-256 hashes. If the local 77 MiB LoRA exists in `~/.cache/dax-specialist/`, verifies its live SHA-256 matches `MODEL_CARD.md`.
3. **Unit tests:** Runs `python3 -m pytest --basetemp ~/.cache/dax-model-pytest -q tests/`.
4. **Benchmark oracle and TMDL audit gate:** Runs `python3 -m dax_eval.runner --mode oracle` against `benchmarks/dax_bench_100.json` (requiring `oracle_gold_pass_rate == 1.0` and `buggy_baseline_reject_rate == 1.0`) and runs `dax_eval.lint --audit-tmdl` on `examples/retail_star`, `examples/au_ledger`, and `examples/calc_group_star`.
5. **Optional live model check:** When `DAX_EVAL_BASE_URL` is set, runs `python3 -m dax_eval.runner --mode live --base-url "$DAX_EVAL_BASE_URL"` and adds live accuracy and latency metrics to the JSON output.

## Keep / Revert Rule

- **Keep:** Benchmark coverage, live model pass rate, or static trap detection improves without breaking fresh-start or weight hygiene, OR code gets noticeably simpler at equal metrics.
- **Revert:** Any gate fails, tests flake, false positives rise, or complexity grows without clear user value. Log failed ideas in `eval-log.jsonl` so they are not repeated.

## Log format (`eval-log.jsonl`)

One JSON object per run:

```json
{"at":"2026-12-16T10:00:00+10:00","commit":"abc1234","change":"short summary","kept":true,"metrics":{"oracle_gold_pass_rate":1.0,"buggy_baseline_reject_rate":1.0,"tests_passed":6,"elapsed_ms":1200,"max_tracked_kb":23.1},"note":"why kept or reverted"}
```
