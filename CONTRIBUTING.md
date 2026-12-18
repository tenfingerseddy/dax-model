# Contributing to DAX Authoring Model

`dax-model` is a community-driven home for open-weight Power BI and Microsoft Fabric DAX models of every size (from 1B laptop models to 35B+ workhorses) and a fair, reproducible benchmark to compare them.

We welcome three kinds of pull requests:

1. **New model benchmarks or fine-tunes** (any size, quantization, LoRA, or open base model)
2. **New clean-room benchmark traps** (real DAX bugs, anti-patterns, or missing-schema cases)
3. **Runbooks and Modelfiles** (Ollama, `llama.cpp`, vLLM, or Fabric Notebook recipes)

## Submit a model to the leaderboard (3 steps)

### 1. Run the full 100-item benchmark against your model

Start any OpenAI-compatible server (`llama-server`, Ollama, vLLM, LM Studio, or an API endpoint) and run `dax-eval`:

```bash
python3 -m dax_eval.runner \
  --mode live \
  --base-url http://127.0.0.1:8080 \
  --model my-dax-7b \
  --out my-dax-7b-run.json
```

Optional:
- Add `--concurrency 4 --resume` to run faster against GPU or API endpoints and checkpoint after every item so interrupted runs never lose progress.
- Add `--self-repair 1` to benchmark 1-turn syntax and static-check repair.
- Add `--syntax-checker-server "<cmd>"` (persistent JSONL worker) or `--syntax-checker-cmd "<cmd>"` (one-shot stdin) around [tenfingerseddy/dax-parser](https://github.com/tenfingerseddy/dax-parser) to enforce full compiler grammar checks during grading and self-repair.

### 2. Generate your leaderboard entry and update `LEADERBOARD.md`

```bash
python3 -m dax_eval.leaderboard submit my-dax-7b-run.json \
  --id my-dax-7b-q4km \
  --model-name "My DAX 7B" \
  --model-url "https://huggingface.co/your-handle/my-dax-7b" \
  --base-model "Qwen/Qwen2.5-7B-Instruct" \
  --artifact-type standalone \
  --params-total-b 7 \
  --quant "Q4_K_M" \
  --license "Apache-2.0" \
  --hardware "Apple M3 16 GB" \
  --runtime "llama.cpp" \
  --contributor "@your-github-handle" \
  --reproduce-cmd "llama-server -m my-dax-7b-q4km.gguf -c 8192 --port 8080" \
  --write-leaderboard
```

This creates `leaderboard/entries/my-dax-7b-q4km.json` and updates [LEADERBOARD.md](LEADERBOARD.md) automatically.

### 3. Validate locally and open a pull request

```bash
./eval.sh
```

`./eval.sh` runs all unit tests, validates the 100-item benchmark oracle, checks your leaderboard JSON schema, and verifies that `LEADERBOARD.md` matches `leaderboard/entries/`.

## Contribution rules

- **Never commit model weights to Git or Git LFS.** Host GGUF, safetensors, or LoRA files on Hugging Face, Ollama, or GitHub Releases, and link them in `model_url` (plus optional `sha256`).
- **Keep benchmark items clean-room.** Never include proprietary client schemas, table names, or production business data.
- **Disclose hardware, quantization, and licence honestly.** State whether a score is Pass@1 (`--self-repair 0`) or includes repair turns (`--self-repair 1`), and whether a score used `dax-parser` syntax checks.
- **Keep prose plain and direct.** Follow the simple everyday English style used across `README.md`, `PLAN.md`, and `LEADERBOARD.md`.
