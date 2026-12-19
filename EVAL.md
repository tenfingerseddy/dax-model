# DAX Authoring Model - What Good Looks Like (Eval)

Run command: `./eval.sh` (exits 0 on pass and prints a single JSON summary line).

## 4 Human Checks

1. **2-minute fresh start:** A stranger can clone the repo, run `./eval.sh` with zero pip installs (Python 3.10+ stdlib only), and follow `README.md` to start `llama-server` or Ollama with either GGUF artifact in under 2 minutes.
2. **Core job works fast and right:**
   - **Offline verifier and benchmark integrity (`./eval.sh` default):** Every gold reference measure in `benchmarks/dax_bench_100.json` passes 100% (`oracle_gold_pass_rate == 1.0`), every buggy baseline is rejected (`buggy_baseline_reject_rate == 1.0`), and all unit and local-HTTP tests pass in under 5 seconds.
   - **Live model evaluation (optional `DAX_EVAL_BASE_URL=http://127.0.0.1:8080 ./eval.sh`):** Evaluates any live OpenAI-compatible server (`llama-server`, Ollama, vLLM) on the same benchmark and records exact `live_pass_rate`, `live_syntax_rate`, `live_zero_iferror_rate`, and `live_median_latency_ms`.
3. **Clear and pleasant to use:** `README.md`, `MODEL_CARD.md`, and runner outputs read in plain English with real examples, exact SHA-256 hashes, zero jargon soup, and zero em/en dashes.
4. **Simple and lean:** Zero weight binaries in git (max tracked file under 1 MiB, zero `.gguf`/`.safetensors`/`.bin` tracked), zero heavy runtime dependencies, and smaller code at equal score is preferred.

## What `./eval.sh` checks on every run

1. **Weight and repo hygiene:** Fails if any model weight file is tracked in git, any tracked file exceeds 1 MiB, or public Markdown docs contain em/en dashes.
2. **Docs, licence, and model card sanity:** Verifies `LICENSE` is Apache-2.0, `PLAN.md`, `EVAL.md`, `README.md`, `MODEL_CARD.md`, `LEADERBOARD.md`, and `CONTRIBUTING.md` exist with zero em/en dashes, and `MODEL_CARD.md` has valid Hugging Face YAML front matter (`license: apache-2.0`) and both artifact SHA-256 hashes. If the local 77 MiB LoRA exists in `~/.cache/dax-specialist/`, verifies its live SHA-256 matches `MODEL_CARD.md`.
3. **Unit tests:** Runs `python3 -m pytest --basetemp ~/.cache/dax-model-pytest -q tests/`.
4. **Benchmark oracle gate:** Runs `python3 -m dax_eval.runner --mode oracle` against `benchmarks/dax_bench_100.json` (requiring `oracle_gold_pass_rate == 1.0` and `buggy_baseline_reject_rate == 1.0`). All 120 gold and baseline formulas in `benchmarks/dax_bench_100.json` are also verified with 0 syntax diagnostics against sibling parser `tenfingerseddy/dax-parser`.
5. **Community leaderboard integrity:** Runs `python3 -m dax_eval.leaderboard validate` to verify every `leaderboard/entries/*.json` submission schema and confirm `LEADERBOARD.md` is rendered cleanly in sync.
6. **DAX-Bench Hard v1 and v2 offline gates:** Runs `python3 -m dax_eval.hard_runner --mode oracle --no-engine` against both `benchmarks/hard/dax_bench_hard_v1.json` (24 tasks) and `benchmarks/hard/dax_bench_hard_v2.json` (18 tasks on the 100-measure + 6-UDF + 3-Calculation-Group 50K-row model), plus dash-free checks on all specs and calibration reports.
7. **Optional live model check:** When `DAX_EVAL_BASE_URL` is set, runs `python3 -m dax_eval.runner --mode live --base-url "$DAX_EVAL_BASE_URL"` (optionally with `DAX_PARSER_SERVER` or `DAX_PARSER_CMD` for strict external grammar verification) and adds live accuracy and latency metrics to the JSON output.

## Keep / Revert Rule

- **Keep:** Benchmark coverage, live model pass rate, or grader accuracy improves without breaking fresh-start or weight hygiene, OR code gets noticeably simpler at equal metrics.
- **Revert:** Any gate fails, tests flake, false positives rise, or complexity grows without clear user value. Log failed ideas in `eval-log.jsonl` so they are not repeated.

## Log format (`eval-log.jsonl`)

One JSON object per run:

```json
{"at":"2026-12-16T10:00:00+10:00","commit":"abc1234","change":"short summary","kept":true,"metrics":{"oracle_gold_pass_rate":1.0,"buggy_baseline_reject_rate":1.0,"items_total":100,"tests_passed":11,"elapsed_ms":1200,"max_tracked_kb":189.8},"note":"why kept or reverted"}
```
