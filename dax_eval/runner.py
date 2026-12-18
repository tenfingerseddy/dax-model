"""CLI runner for offline oracle verification and live OpenAI-compatible DAX benchmarks."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import time
import urllib.request
from typing import Any

from dax_eval.checker import (
    IFERROR_RE,
    TIME_INTEL_KEEPFILTERS_RE,
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
    strip_dax_comments_and_strings,
    strip_measure_header,
)
from dax_eval.parser_bridge import ExternalSyntaxFn, make_command_syntax_checker
from dax_eval.prompts import build_messages

DEFAULT_BENCHMARK = Path(__file__).resolve().parent.parent / "benchmarks" / "dax_bench_100.json"


def chat_completion(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: str | None = None,
    timeout_s: float = 180.0,
) -> tuple[str, float]:
    """Send one OpenAI-compatible /v1/chat/completions request and return (content, elapsed_ms)."""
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


def run_oracle(
    items: list[dict[str, Any]],
    external_syntax_fn: ExternalSyntaxFn | None = None,
) -> dict[str, Any]:
    """Verify every gold answer passes and every buggy baseline is rejected."""
    t0 = time.perf_counter()
    gold_results = []
    buggy_checked = 0
    buggy_rejected = 0
    gold_failures: list[dict[str, Any]] = []
    buggy_survivors: list[str] = []

    for item in items:
        res = grade_item(item, item["expect_action"], item.get("gold_dax"), external_syntax_fn=external_syntax_fn)
        gold_results.append(res)
        if not res.passed:
            gold_failures.append({"id": item["id"], "reason": res.reason})

        if item["expect_action"] in ("optimize", "fix") and item.get("baseline_dax"):
            buggy_checked += 1
            base_res = grade_item(item, item["expect_action"], item["baseline_dax"], external_syntax_fn=external_syntax_fn)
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


def _static_repair_issues(
    dax: str,
    schema: dict[str, Any],
    external_syntax_fn: ExternalSyntaxFn | None = None,
) -> list[str]:
    """Return concise static-check and optional external parser issues for one live self-repair turn."""
    issues: list[str] = []
    candidate = strip_measure_header(dax)
    safe_ok, safety_errors = check_dax_safety(candidate)
    if not safe_ok:
        issues.extend(f"syntax/safety: {e}" for e in safety_errors)
    if external_syntax_fn is not None and candidate.strip():
        ext_ok, ext_diags = external_syntax_fn(candidate)
        if not ext_ok:
            issues.extend(f"dax-parser: {d}" for d in ext_diags)
    schema_ok, missing_refs = check_schema_refs(candidate, schema)
    if not schema_ok:
        issues.extend(f"missing schema ref: {r}" for r in missing_refs)
    stripped = strip_dax_comments_and_strings(dax)
    if IFERROR_RE.search(stripped):
        issues.append("IFERROR/ISERROR is forbidden; use DIVIDE or COALESCE")
    if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
        issues.append("Never wrap time-intelligence functions inside KEEPFILTERS")
    ap = count_antipatterns(dax)
    for k, v in ap.items():
        if k != "total" and v > 0 and k != "iferror":
            issues.append(f"anti-pattern: {k}")
    return issues


def run_live(
    items: list[dict[str, Any]],
    base_url: str,
    model: str,
    max_tokens: int,
    temperature: float,
    api_key: str | None,
    self_repair: int = 0,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
) -> dict[str, Any]:
    """Evaluate a live OpenAI-compatible model endpoint on the benchmark suite."""
    records: list[dict[str, Any]] = []
    latencies: list[float] = []
    repaired_count = 0

    for item in items:
        messages = build_messages(item)
        total_ms = 0.0
        rounds = 0
        action, dax, why = "parse_error", None, ""

        for attempt in range(max(0, self_repair) + 1):
            rounds = attempt + 1
            raw, ms = chat_completion(
                base_url=base_url,
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                api_key=api_key,
            )
            total_ms += ms
            action, dax, why = extract_candidate(raw)

            if attempt >= self_repair or action in ("keep_baseline", "abstain_missing_schema"):
                break

            if action == "parse_error" or not dax:
                issues = ["Return one valid JSON object with action, dax, and why."]
            else:
                issues = _static_repair_issues(dax, item["schema"], external_syntax_fn=external_syntax_fn)

            if not issues:
                break

            feedback = (
                "Your previous DAX failed local verification. Fix every issue below and reply with ONE valid JSON object only:\n"
                + "\n".join(f"- {msg}" for msg in issues)
            )
            messages = list(messages) + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": feedback},
            ]

        if rounds > 1:
            repaired_count += 1
        latencies.append(total_ms)
        grade = grade_item(item, action, dax, external_syntax_fn=external_syntax_fn)
        records.append(
            {
                "id": item["id"],
                "category": item["category"],
                "rounds": rounds,
                "latency_ms": round(total_ms, 1),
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
        "self_repair": self_repair,
        "syntax_checker_cmd": syntax_checker_cmd,
        "repaired_count": repaired_count,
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
    ap.add_argument("--self-repair", type=int, default=0, help="Max static-check repair turns (0 = strict Pass@1)")
    ap.add_argument(
        "--syntax-checker-cmd",
        default=os.environ.get("DAX_PARSER_CMD") or None,
        help="Optional external DAX syntax parser command (reads DAX on stdin, emits JSON {ok, diagnostics})",
    )
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    external_syntax_fn = (
        make_command_syntax_checker(args.syntax_checker_cmd) if args.syntax_checker_cmd else None
    )

    suite = json.loads(args.benchmark.read_text(encoding="utf-8"))
    items = list(suite["items"])
    if args.limit > 0:
        items = items[: args.limit]

    if args.mode == "oracle":
        summary = run_oracle(items, external_syntax_fn=external_syntax_fn)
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
        self_repair=args.self_repair,
        external_syntax_fn=external_syntax_fn,
        syntax_checker_cmd=args.syntax_checker_cmd,
    )
    if args.out:
        args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    compact = {k: v for k, v in summary.items() if k != "records"}
    print(json.dumps(compact))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
