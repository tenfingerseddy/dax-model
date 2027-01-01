"""CLI runner for offline oracle verification and live OpenAI-compatible DAX benchmarks."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import statistics
import time
import urllib.error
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
from dax_eval.grammar import LLGUIDANCE_MODES, compile_request_grammar
from dax_eval.parser_bridge import (
    ExternalSyntaxFn,
    make_command_syntax_checker,
    make_jsonl_syntax_checker,
)
from dax_eval.prompts import build_messages

DEFAULT_BENCHMARK = Path(__file__).resolve().parent.parent / "benchmarks" / "dax_bench_100.json"
TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)


def strip_think_for_history(text: str) -> str:
    """Remove `<think>...</think>` blocks before appending an assistant turn to multi-turn history.

    Prevents 5k-10k token context blowups and HTTP 400 n_ctx overflows on repair/inspection turns
    while preserving the exact JSON answer payload.
    """
    cleaned = _THINK_BLOCK_RE.sub("", text or "").strip()
    return cleaned if cleaned else (text or "").strip()


def _post_json_with_retries(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_s: float,
    retries: int,
    retry_base_s: float,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    last_exc: Exception | None = None
    for attempt in range(max(0, retries) + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in TRANSIENT_HTTP_CODES or attempt >= retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        time.sleep(retry_base_s * (2**attempt))
    assert last_exc is not None
    raise last_exc


def _split_turn_llguidance_completion(
    base_url: str,
    messages: list[dict[str, str]],
    answer_grammar: str,
    *,
    max_tokens: int,
    temperature: float,
    api_key: str | None = None,
    timeout_s: float = 900.0,
    retries: int = 4,
    retry_base_s: float = 2.0,
    top_p: float | None = None,
    presence_penalty: float | None = None,
    seed: int = 42,
) -> tuple[str, float, int]:
    """2-Stage Split-Turn LLGuidance completion for reasoning models with special `</think>` tokens.

    Stage 1 runs native unconstrained thinking via `/apply-template` + `/completion`
    (`stop=["</think>", "<|im_end|>"]`, `cache_prompt=True`). Stage 2 continues strictly after
    `</think>` with the answer-only LLGuidance grammar (`allow_thinking=False`) and 100% KV reuse.
    """
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    root = re.sub(r"/v1/?$", "", base_url.rstrip("/"))
    t0 = time.perf_counter()

    tmpl = _post_json_with_retries(
        f"{root}/apply-template",
        {
            "messages": messages,
            "add_generation_prompt": True,
            "chat_template_kwargs": {"enable_thinking": True},
        },
        headers=headers,
        timeout_s=min(60.0, timeout_s),
        retries=retries,
        retry_base_s=retry_base_s,
    )
    prompt_str = str(tmpl.get("prompt") or "")

    max_answer = min(2560, max(512, max_tokens // 2)) if max_tokens > 1024 else max(256, max_tokens)
    max_think = max(256, max_tokens - max_answer) if max_tokens > 512 else max(256, max_tokens)

    s1_payload: dict[str, Any] = {
        "prompt": prompt_str,
        "n_predict": max_think,
        "temperature": temperature,
        "seed": seed,
        "stop": ["</think>", "<|im_end|>"],
        "cache_prompt": True,
    }
    if top_p is not None:
        s1_payload["top_p"] = top_p
    if presence_penalty is not None:
        s1_payload["presence_penalty"] = presence_penalty

    s1 = _post_json_with_retries(
        f"{root}/completion",
        s1_payload,
        headers=headers,
        timeout_s=timeout_s,
        retries=retries,
        retry_base_s=retry_base_s,
    )
    think_raw = str(s1.get("content") or "")
    s1_tim = s1.get("timings") or {}
    think_toks = int(s1_tim.get("predicted_n") or s1.get("tokens_predicted") or 0)

    stage2_prompt = (
        prompt_str + think_raw + "\n"
        if think_raw.endswith("</think>")
        else prompt_str + think_raw + "</think>\n"
    )
    s2_payload: dict[str, Any] = {
        "prompt": stage2_prompt,
        "n_predict": max_answer,
        "temperature": min(0.2, max(0.0, temperature)),
        "seed": seed,
        "grammar": answer_grammar,
        "stop": ["<|im_end|>"],
        "cache_prompt": True,
    }
    if top_p is not None:
        s2_payload["top_p"] = top_p

    s2 = _post_json_with_retries(
        f"{root}/completion",
        s2_payload,
        headers=headers,
        timeout_s=timeout_s,
        retries=retries,
        retry_base_s=retry_base_s,
    )
    ans_raw = str(s2.get("content") or "").strip()
    s2_tim = s2.get("timings") or {}
    ans_toks = int(s2_tim.get("predicted_n") or s2.get("tokens_predicted") or 0)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    think_clean = think_raw.replace("<think>", "").replace("</think>", "").strip()
    combined = f"<think>\n{think_clean}\n</think>\n{ans_raw}" if think_clean else ans_raw
    return combined, elapsed_ms, think_toks + ans_toks


def detect_split_turn_think_stop(stage1_resp: dict[str, Any], max_think_tokens: int) -> tuple[bool, bool]:
    """Return `(stopped_think, hit_think_limit)` accurately across llama-server versions.

    `llama-server` b13501+ reports `stop_type: "word" | "eos" | "limit"` and `stopped_limit`
    rather than setting legacy `stopped_word: true` on special stop tokens like `</think>`.
    """
    tim = stage1_resp.get("timings") or {}
    think_toks = int(tim.get("predicted_n") or stage1_resp.get("tokens_predicted") or 0)
    stop_type = str(stage1_resp.get("stop_type") or "").strip().lower()
    hit_limit = bool(stage1_resp.get("stopped_limit")) or stop_type == "limit" or (
        max_think_tokens > 0 and think_toks >= max_think_tokens
    )
    stopped_think = (not hit_limit) and (
        bool(stage1_resp.get("stopped_word"))
        or bool(stage1_resp.get("stopped_eos"))
        or stop_type in ("word", "eos")
        or (0 < think_toks < max_think_tokens)
    )
    return stopped_think, hit_limit


def _chat_completion_with_usage(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: str | None = None,
    timeout_s: float = 900.0,
    retries: int = 4,
    retry_base_s: float = 2.0,
    top_p: float | None = None,
    presence_penalty: float | None = None,
    seed: int = 42,
    grammar: str | None = None,
    split_turn_grammar: str | None = None,
) -> tuple[str, float, int]:
    """Send one OpenAI-compatible /v1/chat/completions request with transient retries.

    When `split_turn_grammar` is set, uses llama.cpp's `/apply-template` + 2-stage `/completion`
    split-turn flow so special `</think>` tokens are never masked by LLGuidance regex lexemes.
    Returns (content, elapsed_ms, completion_tokens).
    """
    if split_turn_grammar:
        return _split_turn_llguidance_completion(
            base_url=base_url,
            messages=messages,
            answer_grammar=split_turn_grammar,
            max_tokens=max_tokens,
            temperature=temperature,
            api_key=api_key,
            timeout_s=timeout_s,
            retries=retries,
            retry_base_s=retry_base_s,
            top_p=top_p,
            presence_penalty=presence_penalty,
            seed=seed,
        )
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "seed": seed,
    }
    if top_p is not None:
        payload["top_p"] = top_p
    if presence_penalty is not None:
        payload["presence_penalty"] = presence_penalty
    if grammar:
        payload["grammar"] = grammar
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(payload).encode("utf-8")
    url = f"{base_url.rstrip('/')}/v1/chat/completions"

    last_exc: Exception | None = None
    for attempt in range(max(0, retries) + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            msg = body["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            reasoning = (msg.get("reasoning_content") or "").strip()
            if not content and reasoning:
                content = f"<think>{reasoning}"
            usage = body.get("usage") or {}
            comp_tokens = int(usage.get("completion_tokens") or 0)
            return content, elapsed_ms, comp_tokens
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in TRANSIENT_HTTP_CODES or attempt >= retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        time.sleep(retry_base_s * (2**attempt))

    assert last_exc is not None
    raise last_exc


def chat_completion(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: str | None = None,
    timeout_s: float = 900.0,
) -> tuple[str, float]:
    """Send one OpenAI-compatible /v1/chat/completions request and return (content, elapsed_ms)."""
    content, elapsed_ms, _ = _chat_completion_with_usage(
        base_url=base_url,
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        api_key=api_key,
        timeout_s=timeout_s,
    )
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
            base_res = grade_item(
                item,
                item["expect_action"],
                item["baseline_dax"],
                external_syntax_fn=external_syntax_fn,
            )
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
    stripped = strip_dax_comments_and_strings(candidate)
    if IFERROR_RE.search(stripped):
        issues.append("IFERROR/ISERROR is forbidden; use DIVIDE or COALESCE")
    if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
        issues.append("Never wrap time-intelligence functions inside KEEPFILTERS")
    ap = count_antipatterns(candidate)
    for k, v in ap.items():
        if k != "total" and v > 0 and k != "iferror":
            issues.append(f"anti-pattern: {k}")
    return issues


def _eval_one_live_item(
    item: dict[str, Any],
    *,
    base_url: str,
    model: str,
    max_tokens: int,
    temperature: float,
    api_key: str | None,
    self_repair: int,
    retries: int,
    external_syntax_fn: ExternalSyntaxFn | None,
    llguidance: str = "off",
) -> dict[str, Any]:
    messages = build_messages(item)
    item_grammar, split_grammar = compile_request_grammar("", item=item, mode=llguidance)
    total_ms = 0.0
    total_comp_tokens = 0
    rounds = 0
    action, dax, why = "parse_error", None, ""

    for attempt in range(max(0, self_repair) + 1):
        rounds = attempt + 1
        raw, ms, comp_tokens = _chat_completion_with_usage(
            base_url=base_url,
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            api_key=api_key,
            retries=retries,
            grammar=item_grammar,
            split_turn_grammar=split_grammar,
        )
        total_ms += ms
        total_comp_tokens += comp_tokens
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
            {"role": "assistant", "content": strip_think_for_history(raw)},
            {"role": "user", "content": feedback},
        ]

    grade = grade_item(item, action, dax, external_syntax_fn=external_syntax_fn)
    return {
        "id": item["id"],
        "category": item["category"],
        "rounds": rounds,
        "latency_ms": round(total_ms, 1),
        "completion_tokens": total_comp_tokens,
        "action": action,
        "dax": dax,
        "why": why,
        "grade": grade.to_dict(),
    }


def _summarize_live(
    records: list[dict[str, Any]],
    *,
    base_url: str,
    model: str,
    self_repair: int,
    syntax_checker_cmd: str | None,
) -> dict[str, Any]:
    n = len(records)
    passed = sum(1 for r in records if r["grade"]["passed"])
    safe_ok = sum(1 for r in records if r["grade"]["safe_syntax"])
    schema_ok = sum(1 for r in records if r["grade"]["schema_ok"])
    zero_iferror = sum(1 for r in records if not r["grade"]["iferror_violation"])
    repaired_count = sum(1 for r in records if int(r.get("rounds", 1)) > 1)
    latencies = [float(r["latency_ms"]) for r in records]
    total_tokens = sum(int(r.get("completion_tokens") or 0) for r in records)
    total_s = sum(latencies) / 1000.0
    tok_per_sec = round(total_tokens / total_s, 2) if (total_tokens > 0 and total_s > 0) else None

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
        "live_tok_per_sec": tok_per_sec,
        "by_category": by_cat,
        "records": records,
    }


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
    concurrency: int = 1,
    retries: int = 2,
    checkpoint_path: Path | None = None,
    resume: bool = False,
    llguidance: str = "off",
) -> dict[str, Any]:
    """Evaluate a live OpenAI-compatible model endpoint with optional concurrency, retries, and resume."""
    done_by_id: dict[str, dict[str, Any]] = {}
    if resume and checkpoint_path and checkpoint_path.is_file():
        try:
            prior = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            for rec in prior.get("records", []):
                if isinstance(rec, dict) and "id" in rec and "grade" in rec:
                    done_by_id[rec["id"]] = rec
        except (OSError, json.JSONDecodeError):
            pass

    pending = [it for it in items if it["id"] not in done_by_id]
    order = {it["id"]: idx for idx, it in enumerate(items)}

    def _ordered_records() -> list[dict[str, Any]]:
        return [done_by_id[it["id"]] for it in items if it["id"] in done_by_id]

    def _save_checkpoint() -> None:
        if checkpoint_path is None:
            return
        snap = _summarize_live(
            _ordered_records(),
            base_url=base_url,
            model=model,
            self_repair=self_repair,
            syntax_checker_cmd=syntax_checker_cmd,
        )
        checkpoint_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    workers = max(1, int(concurrency))
    if workers == 1 or len(pending) <= 1:
        for item in pending:
            rec = _eval_one_live_item(
                item,
                base_url=base_url,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                api_key=api_key,
                self_repair=self_repair,
                retries=retries,
                external_syntax_fn=external_syntax_fn,
                llguidance=llguidance,
            )
            done_by_id[item["id"]] = rec
            _save_checkpoint()
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(
                    _eval_one_live_item,
                    item,
                    base_url=base_url,
                    model=model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    api_key=api_key,
                    self_repair=self_repair,
                    retries=retries,
                    external_syntax_fn=external_syntax_fn,
                    llguidance=llguidance,
                ): item["id"]
                for item in pending
            }
            for fut in as_completed(futs):
                rec = fut.result()
                done_by_id[rec["id"]] = rec
                _save_checkpoint()

    records = sorted(_ordered_records(), key=lambda r: order.get(r["id"], 999999))
    return _summarize_live(
        records,
        base_url=base_url,
        model=model,
        self_repair=self_repair,
        syntax_checker_cmd=syntax_checker_cmd,
    )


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
    ap.add_argument("--concurrency", type=int, default=1, help="Concurrent HTTP requests for --mode live")
    ap.add_argument("--retries", type=int, default=2, help="Retries on transient HTTP 429/5xx or network errors")
    ap.add_argument("--resume", action="store_true", help="Resume from an existing --out checkpoint file")
    ap.add_argument(
        "--llguidance",
        choices=list(LLGUIDANCE_MODES),
        default="off",
        help="Optional LLGuidance grammar decoding for llama.cpp (-DLLAMA_LLGUIDANCE=ON); use split_dax_schema/split_json for Qwen4 special </think> tokens",
    )
    ap.add_argument(
        "--syntax-checker-cmd",
        default=os.environ.get("DAX_PARSER_CMD") or None,
        help="Optional one-shot external DAX syntax parser command (reads DAX on stdin, emits JSON {ok, diagnostics})",
    )
    ap.add_argument(
        "--syntax-checker-server",
        default=os.environ.get("DAX_PARSER_SERVER") or None,
        help="Optional persistent JSONL DAX syntax parser command (reads {expr} lines, emits {ok, diagnostics} lines)",
    )
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    external_syntax_fn: ExternalSyntaxFn | None = None
    syntax_label: str | None = None
    closable = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        external_syntax_fn = closable
        syntax_label = args.syntax_checker_server
    elif args.syntax_checker_cmd:
        external_syntax_fn = make_command_syntax_checker(args.syntax_checker_cmd)
        syntax_label = args.syntax_checker_cmd

    try:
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
            syntax_checker_cmd=syntax_label,
            concurrency=args.concurrency,
            retries=args.retries,
            checkpoint_path=args.out,
            resume=args.resume,
            llguidance=args.llguidance,
        )
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        compact = {k: v for k, v in summary.items() if k != "records"}
        print(json.dumps(compact))
        return 0
    finally:
        if closable is not None:
            closable.close()


if __name__ == "__main__":
    raise SystemExit(main())
