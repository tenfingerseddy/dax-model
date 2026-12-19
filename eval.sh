#!/usr/bin/env bash
# Reproducible local eval for DAX Authoring Model.
# Exits 0 on pass and prints one concise JSON summary line.
# Set DAX_EVAL_BASE_URL=http://127.0.0.1:8080 to also benchmark a live OpenAI-compatible server.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

T0_MS="$(python3 -c 'import time; print(int(time.time()*1000))')"

# 1. Hygiene + docs + model card + optional local LoRA SHA-256 verification
HYGIENE_JSON="$(python3 - "$REPO_ROOT" <<'PY'
import hashlib, json, os, re, subprocess, sys
from pathlib import Path

root = Path(sys.argv[1])
errors = []

# Check tracked and non-ignored files for model weights and oversized files (> 1 MiB)
tracked = subprocess.check_output(
    ["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root, text=True
).splitlines()
forbidden_exts = (".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".onnx")
max_bytes = 0
for rel in tracked:
    p = root / rel
    if not p.is_file():
        continue
    if rel.lower().endswith(forbidden_exts):
        errors.append(f"weight_tracked_in_git:{rel}")
    sz = p.stat().st_size
    if sz > max_bytes:
        max_bytes = sz
    if sz > 1_048_576:
        errors.append(f"file_over_1mib:{rel}:{sz}")

# Check required docs and zero em/en dashes
required_docs = [
    "PLAN.md",
    "EVAL.md",
    "README.md",
    "MODEL_CARD.md",
    "LEADERBOARD.md",
    "CONTRIBUTING.md",
    "benchmarks/hard/SPEC.md",
    "benchmarks/hard/CALIBRATION_2026-12-18.md",
    "benchmarks/hard/CALIBRATION_V2_2026-12-19.md",
    "benchmarks/hard/CALIBRATION_OPEN_WEIGHTS_2026-12-20.md",
    "benchmarks/hard/canonical_schema.md",
    "benchmarks/hard/canonical_schema_v2.md",
]
for name in required_docs:
    p = root / name
    if not p.is_file():
        errors.append(f"missing_doc:{name}")
        continue
    txt = p.read_text(encoding="utf-8")
    if "\u2014" in txt or "\u2013" in txt:
        errors.append(f"em_or_en_dash_in:{name}")

# Check LICENSE is Apache-2.0
lic = (root / "LICENSE").read_text(encoding="utf-8") if (root / "LICENSE").is_file() else ""
if "Apache License" not in lic or "Version 2.0" not in lic:
    errors.append("license_not_apache_2_0")

# Check MODEL_CARD.md YAML front matter + SHA-256 hashes
card = (root / "MODEL_CARD.md").read_text(encoding="utf-8") if (root / "MODEL_CARD.md").is_file() else ""
if not card.startswith("---\n") or "license: apache-2.0" not in card:
    errors.append("model_card_missing_apache2_frontmatter")

expected_q4_sha = "e5aae6e8bb379a1c33812076c36f0a05336700fd18667ed973bcbdd4e39f9c21"
expected_q3_sha = "68367e2e816dbf9069186263aedb0dfdd8147ad0411e5907f3b77db0b6d5b745"
if expected_q4_sha not in card:
    errors.append("model_card_missing_qwen4_sha256")
if expected_q3_sha not in card:
    errors.append("model_card_missing_qwen3_sha256")

# If local 77 MiB LoRA exists in cache, verify its SHA-256 matches MODEL_CARD.md
local_lora = Path.home() / ".cache/dax-specialist/stage7_qwen4_35b_l3_v3_rl1/qwen4_35b_dax_l3_v3_rl.gguf"
lora_verified = "not_present_locally"
if local_lora.is_file():
    h = hashlib.sha256()
    with local_lora.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    actual = h.hexdigest()
    if actual != expected_q4_sha:
        errors.append(f"local_lora_sha_mismatch:{actual}")
        lora_verified = "mismatch"
    else:
        lora_verified = "verified"

out = {
    "hygiene_ok": len(errors) == 0,
    "errors": errors,
    "max_tracked_kb": round(max_bytes / 1024.0, 2),
    "local_lora_sha256": lora_verified,
}
print(json.dumps(out))
sys.exit(0 if len(errors) == 0 else 1)
PY
)"

# 2. Unit tests (always use ~/.cache basetemp, never /tmp)
mkdir -p "$HOME/.cache/dax-model-pytest"
PYTEST_OUT="$(PYTHONPATH="$REPO_ROOT" python3 -m pytest --basetemp "$HOME/.cache/dax-model-pytest" -q tests/)"
TESTS_PASSED="$(python3 -c 'import re,sys; m=re.search(r"(\d+)\s+passed", sys.argv[1]); print(int(m.group(1)) if m else 0)' "$PYTEST_OUT")"

# 3. Offline 100-item oracle benchmark check
ORACLE_JSON="$(PYTHONPATH="$REPO_ROOT" python3 -m dax_eval.runner --mode oracle)"

# 4. Community leaderboard JSON + LEADERBOARD.md sync validation
LEADERBOARD_JSON="$(PYTHONPATH="$REPO_ROOT" python3 -m dax_eval.leaderboard validate)"

# 5. DAX-Bench Hard v1 and v2 offline Gate 1 + Gate 3 oracle validation
HARD_JSON="$(PYTHONPATH="$REPO_ROOT" python3 -m dax_eval.hard_runner --suite "$REPO_ROOT/benchmarks/hard/dax_bench_hard_v1.json" --mode oracle --no-engine)"
HARD_V2_JSON="$(PYTHONPATH="$REPO_ROOT" python3 -m dax_eval.hard_runner --suite "$REPO_ROOT/benchmarks/hard/dax_bench_hard_v2.json" --mode oracle --no-engine)"

# 6. Optional live endpoint check when DAX_EVAL_BASE_URL is provided
LIVE_JSON="null"
if [ -n "${DAX_EVAL_BASE_URL:-}" ]; then
  LIVE_JSON="$(PYTHONPATH="$REPO_ROOT" python3 -m dax_eval.runner \
    --mode live \
    --base-url "$DAX_EVAL_BASE_URL" \
    --model "${DAX_EVAL_MODEL:-dax-model}" \
    --self-repair "${DAX_EVAL_SELF_REPAIR:-0}" \
    --concurrency "${DAX_EVAL_CONCURRENCY:-1}" \
    ${DAX_PARSER_SERVER:+--syntax-checker-server "$DAX_PARSER_SERVER"} \
    ${DAX_PARSER_CMD:+--syntax-checker-cmd "$DAX_PARSER_CMD"} \
    ${DAX_EVAL_API_KEY:+--api-key "$DAX_EVAL_API_KEY"} \
    ${DAX_EVAL_LIMIT:+--limit "$DAX_EVAL_LIMIT"})"
fi

T1_MS="$(python3 -c 'import time; print(int(time.time()*1000))')"
ELAPSED_MS="$((T1_MS - T0_MS))"

python3 - "$HYGIENE_JSON" "$TESTS_PASSED" "$ORACLE_JSON" "$LEADERBOARD_JSON" "$HARD_JSON" "$HARD_V2_JSON" "$LIVE_JSON" "$ELAPSED_MS" <<'PY'
import json, sys

hygiene = json.loads(sys.argv[1])
tests_passed = int(sys.argv[2])
oracle = json.loads(sys.argv[3])
leaderboard = json.loads(sys.argv[4])
hard = json.loads(sys.argv[5])
hard_v2 = json.loads(sys.argv[6])
live = json.loads(sys.argv[7]) if sys.argv[7] != "null" else None
elapsed_ms = int(sys.argv[8])

summary = {
    "ok": hygiene["hygiene_ok"]
    and oracle["oracle_gold_pass_rate"] == 1.0
    and oracle["buggy_baseline_reject_rate"] == 1.0
    and leaderboard["ok"]
    and hard["gold_pass_rate"] == 1.0
    and hard_v2["gold_pass_rate"] == 1.0
    and tests_passed > 0,
    "oracle_gold_pass_rate": oracle["oracle_gold_pass_rate"],
    "buggy_baseline_reject_rate": oracle["buggy_baseline_reject_rate"],
    "items_total": oracle["items_total"],
    "hard_items_total": hard["items_total"],
    "hard_offline_pass_rate": hard["gold_pass_rate"],
    "hard_v2_items_total": hard_v2["items_total"],
    "hard_v2_offline_pass_rate": hard_v2["gold_pass_rate"],
    "leaderboard_entries": leaderboard["entries"],
    "tests_passed": tests_passed,
    "max_tracked_kb": hygiene["max_tracked_kb"],
    "local_lora_sha256": hygiene["local_lora_sha256"],
    "elapsed_ms": elapsed_ms,
}
if live is not None:
    summary["live"] = {
        "model": live["model"],
        "live_pass_rate": live["live_pass_rate"],
        "live_syntax_rate": live["live_syntax_rate"],
        "live_schema_ok_rate": live["live_schema_ok_rate"],
        "live_zero_iferror_rate": live["live_zero_iferror_rate"],
        "live_median_latency_ms": live["live_median_latency_ms"],
    }
print(json.dumps(summary))
sys.exit(0 if summary["ok"] else 1)
PY
