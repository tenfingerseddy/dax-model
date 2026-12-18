## What does this PR add or change?

- [ ] New model benchmark entry in `leaderboard/entries/` + updated `LEADERBOARD.md`
- [ ] New benchmark item(s) in `benchmarks/dax_bench_100.json`
- [ ] Benchmark harness, comparator, or Modelfile improvement
- [ ] Documentation update

## Verification checklist

- [ ] `./eval.sh` passes locally (zero errors, `LEADERBOARD.md` in sync)
- [ ] No model weight files (`*.gguf`, `*.safetensors`, `*.bin`) committed to Git
- [ ] No proprietary client names, private schemas, or credentials included
- [ ] If submitting a leaderboard entry: `model_url`, `quant`, `license`, `hardware`, and `reproduce_cmd` are accurate
