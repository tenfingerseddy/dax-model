"""CLI runner for offline oracle verification and live OpenAI-compatible DAX benchmarks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time
import urllib.request
from typing import Any

from dax_eval.checker import extract_candidate, grade_item
from dax_eval.prompts import build_messages

DEFAULT_BENCHMARK = Path(__file__).resolve().parent.parent / "benchmarks" / "dax_bench_60.json"


def _chat_completion(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: str | None = None,
    timeout_s: float = 180.0,
) -> tuple[str, float]:
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "seed": 42,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    content = (body["choices"][0]["message"].get("content") or "").strip()
    return content, elapsed_ms


def run_oracle(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify every gold answer passes and every buggy baseline is rejected."""
    t0 = time.perf_counter()
    gold_results = []
    buggy_checked = 0
    buggy_rejected = 0
    gold_failures: list[dict[str, Any]] = []
    buggy_survivors: list[str] = []

    for item in items:
        res = grade_item(item, item["expect_action"], item.get("gold_dax"))
        gold_results.append(res)
        if not res.passed:
            gold_failures.append({"id": item["id"], "reason": res.reason})

        if item["expect_action"] in ("optimize", "fix") and item.get("baseline_dax"):
            buggy_checked += 1
            base_res = grade_item(item, item["expect_action"], item["baseline_dax"])
            if not base_res.passed:
                buggy_rejected += 1
            else:
                buggy_survivors.append(item["id"])

    n = len(items)
    gold_passed = sum(1 for r in gold_results if r.passed)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "mode": "oracle",
        "items_total": n,
        "oracle_gold_passed": gold_passed,
        "oracle_gold_pass_rate": round(gold_passed / n, 4) if n else 0.0,
        "buggy_baselines_checked": buggy_checked,
        "buggy_baselines_rejected": buggy_rejected,
        "buggy_baseline_reject_rate": round(buggy_rejected / buggy_checked, 4) if buggy_checked else 1.0,
        "gold_failures": gold_failures,
        "buggy_survivors": buggy_survivors,
        "elapsed_ms": elapsed_ms,
    }


def run_live(
    items: list[dict[str, Any]],
    base_url: str,
    model: str,
    max_tokens: int,
    temperature: float,
    api_key: str | None,
) -> dict[str, Any]:
    """Evaluate a live OpenAI-compatible model endpoint on the benchmark suite."""
    records: list[dict[str, Any]] = []
    latencies: list[float] = []
    for item in items:
        messages = build_messages(item)
        raw, ms = _chat_completion(
            base_url=base_url,
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            api_key=api_key,
        )
        latencies.append(ms)
        action, dax, why = extract_candidate(raw)
        grade = grade_item(item, action, dax)
        records.append(
            {
                "id": item["id"],
                "category": item["category"],
                "latency_ms": round(ms, 1),
                "action": action,
                "dax": dax,
                "why": why,
                "grade": grade.to_dict(),
            }
        )

    n = len(records)
    passed = sum(1 for r in records if r["grade"]["passed"])
    safe_ok = sum(1 for r in records if r["grade"]["safe_syntax"])
    schema_ok = sum(1 for r in records if r["grade"]["schema_ok"])
    zero_iferror = sum(1 for r in records if not r["grade"]["iferror_violation"])

    by_cat: dict[str, dict[str, Any]] = {}
    for r in records:
        c = r["category"]
        by_cat.setdefault(c, {"total": 0, "passed": 0})
        by_cat[c]["total"] += 1
        if r["grade"]["passed"]:
            by_cat[c]["passed"] += 1

    return {
        "mode": "live",
        "base_url": base_url,
        "model": model,
        "items_total": n,
        "live_passed": passed,
        "live_pass_rate": round(passed / n, 4) if n else 0.0,
        "live_syntax_rate": round(safe_ok / n, 4) if n else 0.0,
        "live_schema_ok_rate": round(schema_ok / n, 4) if n else 0.0,
        "live_zero_iferror_rate": round(zero_iferror / n, 4) if n else 0.0,
        "live_median_latency_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "by_category": by_cat,
        "records": records,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the clean-room DAX authoring benchmark.")
    ap.add_argument("--mode", choices=["oracle", "live"], default="oracle")
    ap.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="dax-model")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    suite = json.loads(args.benchmark.read_text(encoding="utf-8"))
    items = list(suite["items"])
    if args.limit > 0:
        items = items[: args.limit]

    if args.mode == "oracle":
        summary = run_oracle(items)
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary))
        ok = (
            summary["oracle_gold_pass_rate"] == 1.0
            and summary["buggy_baseline_reject_rate"] == 1.0
        )
        return 0 if ok else 1

    summary = run_live(
        items=items,
        base_url=args.base_url,
        model=args.model,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        api_key=args.api_key,
    )
    if args.out:
        args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    compact = {k: v for k, v in summary.items() if k != "records"}
    print(json.dumps(compact))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
