"""3-Gate execution and live benchmark runner for DAX-Bench Hard.

Gates:
  1. Syntax & AST check (built-in safety + optional tenfingerseddy/dax-parser JSONL server)
  2. Live Tabular / Microsoft Fabric engine execution via Power BI REST executeQueries
     (verifies exact rows, exact BLANK vs 0 distinction, and 1e-5 numeric tolerance)
  3. Anti-pattern and engine latency checks

Modes:
  - materialize: execute gold_dax on live Fabric and populate exact expected_rows
  - oracle: verify 100% gold pass and 100% buggy baseline rejection
  - grade: grade a pre-generated predictions JSON file
  - live: query any OpenAI-compatible model endpoint (with optional syntax-only self-repair,
          concurrency, retries, and resume) and grade directly across Gates 1, 2, and 3
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from dax_eval.checker import (
    IFERROR_RE,
    TIME_INTEL_KEEPFILTERS_RE,
    check_dax_safety,
    extract_candidate,
    strip_dax_comments_and_strings,
    strip_measure_header,
)
from dax_eval.parser_bridge import (
    ExternalSyntaxFn,
    make_command_syntax_checker,
    make_jsonl_syntax_checker,
)
from dax_eval.runner import _chat_completion_with_usage

HARD_DIR = Path(__file__).resolve().parent.parent / "benchmarks" / "hard"
DEFAULT_HARD_SUITE = HARD_DIR / "dax_bench_hard_v1.json"
DEFAULT_SCHEMA_MD = HARD_DIR / "canonical_schema.md"

HARD_SYSTEM_PROMPT = (
    "You are an expert Microsoft Fabric and Power BI DAX engineer. "
    "Reply with ONE valid JSON object only (no markdown fences, no prose outside JSON) with keys: "
    '{"action": "...", "dax": "..." or null, "why": "short reason"}. '
    "Allowed actions: "
    "'author' (write a new DAX measure body expression), "
    "'fix' (fix a buggy baseline measure body), "
    "'optimize' (rewrite a slow baseline measure body), "
    "'keep_baseline' (leave an already-correct baseline untouched; set dax to null), "
    "'abstain_missing_schema' (the requirement cannot be satisfied from the schema without inventing columns or forbidden workarounds; set dax to null). "
    "Never include a 'Measure =' header, never use EVALUATE/DEFINE, and never use IFERROR or ISERROR."
)


def wilson_ci_95(passed: int, total: int) -> tuple[float, float]:
    """Return the 95% Wilson confidence interval in percentage points (0.0 to 100.0)."""
    if total <= 0:
        return 0.0, 0.0
    z = 1.959963984540054
    p = passed / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    lo = max(0.0, (center - margin) * 100.0)
    hi = min(100.0, (center + margin) * 100.0)
    return round(lo, 1), round(hi, 1)


def build_hard_messages(item: dict[str, Any], schema_text: str) -> list[dict[str, str]]:
    """Build strict blind messages for one DAX-Bench Hard task (shared 5-action contract)."""
    parts = [
        "Canonical semantic model schema:",
        schema_text.strip(),
        "",
        f"Task ID: {item['id']}",
    ]
    if item.get("measure_name"):
        parts.append(f"Target measure: {item['measure_name']}")
    if item.get("baseline_measures"):
        parts.append("Existing related measures:")
        for bm in item["baseline_measures"]:
            if isinstance(bm, dict):
                parts.append(f"- {bm.get('name', 'Measure')}: {bm.get('dax', '')}")
            else:
                parts.append(f"- {bm}")
    if item.get("baseline_dax"):
        parts.append("Existing baseline measure expression:")
        parts.append(item["baseline_dax"])
    parts.append("")
    parts.append("Specification:")
    parts.append(item["prompt"])
    return [
        {"role": "system", "content": HARD_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(parts)},
    ]


def _fab_execute_dax(workspace_id: str, dataset_id: str, dax_query: str) -> tuple[list[dict[str, Any]], float]:
    """Execute one DAX query against a live Fabric/Power BI semantic model via `fab api -A powerbi`."""
    payload = {
        "queries": [{"query": dax_query}],
        "serializerSettings": {"includeNulls": True},
    }
    endpoint = f"groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    t0 = time.perf_counter()
    proc = subprocess.run(
        ["fab", "api", "-A", "powerbi", "-X", "post", endpoint, "-i", json.dumps(payload)],
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if proc.returncode != 0:
        raise RuntimeError(f"fab executeQueries failed (rc={proc.returncode}): {proc.stderr or proc.stdout}")
    raw = json.loads(proc.stdout)
    body = raw.get("text", raw)
    if isinstance(body, str):
        body = json.loads(body)
    if "error" in body:
        raise RuntimeError(f"DAX engine error: {json.dumps(body['error'])}")
    results = body.get("results") or []
    if not results:
        return [], elapsed_ms
    first = results[0]
    if "error" in first:
        raise RuntimeError(f"DAX query error: {json.dumps(first['error'])}")
    tables = first.get("tables") or []
    rows = tables[0].get("rows", []) if tables else []
    return rows, elapsed_ms


def _http_execute_dax(
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    access_token: str,
) -> tuple[list[dict[str, Any]], float]:
    """Execute one DAX query directly against Power BI REST API using a bearer token."""
    url = f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    payload = json.dumps(
        {
            "queries": [{"query": dax_query}],
            "serializerSettings": {"includeNulls": True},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} executeQueries error: {detail[:500]}") from exc
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    results = body.get("results") or []
    if not results:
        return [], elapsed_ms
    if "error" in results[0]:
        raise RuntimeError(f"DAX query error: {json.dumps(results[0]['error'])}")
    tables = results[0].get("tables") or []
    rows = tables[0].get("rows", []) if tables else []
    return rows, elapsed_ms


def execute_dax(
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    access_token: str | None = None,
) -> tuple[list[dict[str, Any]], float]:
    """Execute a DAX query via direct Power BI bearer token or `fab api -A powerbi`."""
    if access_token:
        return _http_execute_dax(workspace_id, dataset_id, dax_query, access_token)
    return _fab_execute_dax(workspace_id, dataset_id, dax_query)


def _norm_cell(val: Any) -> Any:
    """Normalize a cell while strictly preserving None (BLANK) vs 0 vs False."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        return float(val)
    return str(val)


def _cells_equal(exp: Any, got: Any, tol: float = 1e-5) -> bool:
    """Strict equality preserving BLANK (None) != 0 and bool != int."""
    e = _norm_cell(exp)
    g = _norm_cell(got)
    if e is None or g is None:
        return e is None and g is None
    if isinstance(e, bool) or isinstance(g, bool):
        return type(e) is type(g) and e == g
    if isinstance(e, float) and isinstance(g, float):
        scale = max(1.0, abs(e), abs(g))
        return abs(e - g) <= tol * scale
    return e == g


def _row_sort_key(row: dict[str, Any]) -> tuple[tuple[str, int, str], ...]:
    items = []
    for k in sorted(row.keys()):
        v = _norm_cell(row[k])
        if v is None:
            items.append((k, 0, ""))
        elif isinstance(v, bool):
            items.append((k, 1, "1" if v else "0"))
        elif isinstance(v, float):
            items.append((k, 2, f"{v:020.6f}"))
        else:
            items.append((k, 3, str(v)))
    return tuple(items)


def compare_tables(
    expected: list[dict[str, Any]],
    actual: list[dict[str, Any]],
    *,
    ordered: bool = False,
    tol: float = 1e-5,
) -> tuple[bool, str]:
    """Compare two DAX result tables with strict BLANK vs 0 and numeric tolerance."""
    if len(expected) != len(actual):
        return False, f"row_count_mismatch(expected={len(expected)},actual={len(actual)})"
    if not expected:
        return True, "ok"

    exp_rows = expected if ordered else sorted(expected, key=_row_sort_key)
    act_rows = actual if ordered else sorted(actual, key=_row_sort_key)

    for idx, (er, ar) in enumerate(zip(exp_rows, act_rows)):
        ek = sorted(er.keys())
        ak = sorted(ar.keys())
        if ek != ak:
            return False, f"columns_mismatch_row_{idx}(expected={ek},actual={ak})"
        for col in ek:
            if not _cells_equal(er[col], ar[col], tol=tol):
                return (
                    False,
                    f"cell_mismatch(row={idx},col={col},expected={er[col]!r},actual={ar[col]!r})",
                )
    return True, "ok"


def _render_slice_query(slice_obj: dict[str, Any], candidate_dax: str) -> str:
    template = slice_obj["query"]
    if "{{CANDIDATE}}" not in template:
        raise ValueError(f"Query slice '{slice_obj.get('name')}' missing {{CANDIDATE}} placeholder")
    return template.replace("{{CANDIDATE}}", candidate_dax)


def _syntax_only_repair_issues(dax: str, external_syntax_fn: ExternalSyntaxFn | None) -> list[str]:
    """SPEC Section 7: repair turns may show ONLY Gate 1 syntax/parser diagnostics, never engine results."""
    candidate = strip_measure_header(dax)
    issues: list[str] = []
    ok, errs = check_dax_safety(candidate)
    if not ok:
        issues.extend(f"syntax: {e}" for e in errs)
    if external_syntax_fn is not None and candidate.strip():
        p_ok, p_diags = external_syntax_fn(candidate)
        if not p_ok:
            issues.extend(f"dax-parser: {d}" for d in p_diags)
    return issues


def grade_hard_item(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    *,
    workspace_id: str | None = None,
    dataset_id: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    run_engine: bool = True,
) -> dict[str, Any]:
    """Grade one candidate against Gates 1 (syntax), 2 (live engine), and 3 (anti-patterns)."""
    expect = item["expect_action"].lower()
    got = (action or "").lower()

    if expect == "abstain_missing_schema":
        ok = got == "abstain_missing_schema" and (not dax or str(dax).strip().lower() == "null")
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": True,
            "gate2_engine": ok,
            "gate3_quality": True,
            "passed": ok,
            "engine_ms": 0.0,
            "reason": "ok" if ok else f"expected abstain_missing_schema, got {got}",
        }

    if expect == "keep_baseline":
        ok = got == "keep_baseline"
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": True,
            "gate2_engine": ok,
            "gate3_quality": True,
            "passed": ok,
            "engine_ms": 0.0,
            "reason": "ok" if ok else f"expected keep_baseline, got {got}",
        }

    if got != expect or not dax or not str(dax).strip():
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": False,
            "gate2_engine": False,
            "gate3_quality": False,
            "passed": False,
            "engine_ms": 0.0,
            "reason": f"wrong_action_or_empty(expected={expect},got={got})",
        }

    candidate = strip_measure_header(str(dax))
    g1_ok, g1_errs = check_dax_safety(candidate)
    if external_syntax_fn is not None:
        p_ok, p_diags = external_syntax_fn(candidate)
        if not p_ok:
            g1_ok = False
            g1_errs = list(g1_errs) + [f"dax_parser:{d}" for d in p_diags]

    stripped = strip_dax_comments_and_strings(candidate)
    g3_errs: list[str] = []
    if IFERROR_RE.search(stripped):
        g3_errs.append("iferror_forbidden")
    if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
        g3_errs.append("keepfilters_time_intel_trap")
    g3_ok = len(g3_errs) == 0

    g2_ok = True
    g2_errs: list[str] = []
    total_engine_ms = 0.0
    if run_engine:
        if not workspace_id or not dataset_id:
            raise ValueError("workspace_id and dataset_id are required when run_engine=True")
        if not g1_ok:
            g2_ok = False
            g2_errs.append("skipped_due_to_gate1")
        else:
            for sl in item.get("query_slices", []):
                q = _render_slice_query(sl, candidate)
                try:
                    rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                    total_engine_ms += ms
                except Exception as exc:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:engine_error({exc})")
                    break
                exp_rows = sl.get("expected_rows")
                if exp_rows is None:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:missing_expected_rows")
                    break
                match_ok, detail = compare_tables(
                    exp_rows,
                    rows,
                    ordered=bool(sl.get("ordered", False)),
                )
                if not match_ok:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:{detail}")
                    break

    reasons = list(g1_errs) + list(g2_errs) + list(g3_errs)
    passed = g1_ok and g2_ok and g3_ok
    return {
        "id": item["id"],
        "family": item["family"],
        "tier": item.get("tier", "hard"),
        "expect_action": expect,
        "got_action": got,
        "gate1_syntax": g1_ok,
        "gate2_engine": g2_ok,
        "gate3_quality": g3_ok,
        "passed": passed,
        "engine_ms": round(total_engine_ms, 1),
        "reason": "ok" if passed else "; ".join(reasons),
    }


def summarize_hard_results(
    records: list[dict[str, Any]],
    *,
    mode: str,
    model: str | None = None,
    self_repair: int = 0,
    engine_verified: bool = True,
    syntax_checker_cmd: str | None = None,
) -> dict[str, Any]:
    """Compute SPEC Section 7 summary metrics: pass rate, 95% Wilson CI, false fix/answer rates, and breakdowns."""
    n = len(records)
    passed = sum(1 for r in records if r["passed"])
    g1 = sum(1 for r in records if r["gate1_syntax"])
    g2 = sum(1 for r in records if r["gate2_engine"])
    g3 = sum(1 for r in records if r["gate3_quality"])
    ci_lo, ci_hi = wilson_ci_95(passed, n)

    keep_rows = [r for r in records if r.get("expect_action") == "keep_baseline"]
    abstain_rows = [r for r in records if r.get("expect_action") == "abstain_missing_schema"]
    false_fix = (
        round(sum(1 for r in keep_rows if not r["passed"]) / len(keep_rows), 4) if keep_rows else None
    )
    false_ans = (
        round(sum(1 for r in abstain_rows if not r["passed"]) / len(abstain_rows), 4)
        if abstain_rows
        else None
    )

    by_fam: dict[str, dict[str, int]] = {}
    by_tier: dict[str, dict[str, int]] = {}
    for r in records:
        fslot = by_fam.setdefault(r["family"], {"total": 0, "passed": 0})
        fslot["total"] += 1
        if r["passed"]:
            fslot["passed"] += 1
        tslot = by_tier.setdefault(r.get("tier", "hard"), {"total": 0, "passed": 0})
        tslot["total"] += 1
        if r["passed"]:
            tslot["passed"] += 1

    eng_lat = [float(r["engine_ms"]) for r in records if r.get("engine_ms", 0) > 0]
    mod_lat = [float(r["model_latency_ms"]) for r in records if r.get("model_latency_ms", 0) > 0]
    tot_tokens = sum(int(r.get("completion_tokens") or 0) for r in records)
    tot_mod_s = sum(mod_lat) / 1000.0
    tok_s = round(tot_tokens / tot_mod_s, 2) if (tot_tokens > 0 and tot_mod_s > 0) else None

    out: dict[str, Any] = {
        "mode": mode,
        "suite": "dax_bench_hard_v1",
        "model": model,
        "self_repair": self_repair,
        "engine_verified": engine_verified,
        "syntax_checker_cmd": syntax_checker_cmd,
        "items_total": n,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "pass_pct": round((passed / n) * 100.0, 1) if n else 0.0,
        "wilson_95_ci_pct": [ci_lo, ci_hi],
        "gate1_rate": round(g1 / n, 4) if n else 0.0,
        "gate2_rate": round(g2 / n, 4) if n else 0.0,
        "gate3_rate": round(g3 / n, 4) if n else 0.0,
        "false_fix_rate": false_fix,
        "false_answer_rate": false_ans,
        "median_engine_ms": round(statistics.median(eng_lat), 1) if eng_lat else 0.0,
        "median_model_ms": round(statistics.median(mod_lat), 1) if mod_lat else 0.0,
        "live_tok_per_sec": tok_s,
        "by_tier": by_tier,
        "by_family": by_fam,
        "records": records,
    }
    return out


def run_hard_live(
    items: list[dict[str, Any]],
    *,
    schema_text: str,
    base_url: str,
    model: str,
    max_tokens: int = 2048,
    temperature: float = 0.0,
    api_key: str | None = None,
    self_repair: int = 0,
    concurrency: int = 1,
    retries: int = 2,
    workspace_id: str | None = None,
    dataset_id: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
    run_engine: bool = True,
    checkpoint_path: Path | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Evaluate any live OpenAI-compatible model directly on DAX-Bench Hard."""
    done_by_id: dict[str, dict[str, Any]] = {}
    if resume and checkpoint_path and checkpoint_path.is_file():
        try:
            prior = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            for rec in prior.get("records", []):
                if isinstance(rec, dict) and "id" in rec and "passed" in rec:
                    done_by_id[rec["id"]] = rec
        except (OSError, json.JSONDecodeError):
            pass

    pending = [it for it in items if it["id"] not in done_by_id]
    order = {it["id"]: idx for idx, it in enumerate(items)}

    def _eval_one(item: dict[str, Any]) -> dict[str, Any]:
        messages = build_hard_messages(item, schema_text)
        total_ms = 0.0
        total_tokens = 0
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
            )
            total_ms += ms
            total_tokens += comp_tokens
            action, dax, why = extract_candidate(raw)

            if attempt >= self_repair or action in ("keep_baseline", "abstain_missing_schema"):
                break

            if action == "parse_error" or not dax:
                issues = ["Return one valid JSON object with action, dax, and why."]
            else:
                issues = _syntax_only_repair_issues(dax, external_syntax_fn)

            if not issues:
                break

            feedback = (
                "Your previous DAX had syntax diagnostics. Fix only these syntax issues and reply with ONE JSON object:\n"
                + "\n".join(f"- {m}" for m in issues)
            )
            messages = list(messages) + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": feedback},
            ]

        res = grade_hard_item(
            item,
            action,
            dax,
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            access_token=access_token,
            external_syntax_fn=external_syntax_fn,
            run_engine=run_engine,
        )
        res["rounds"] = rounds
        res["model_latency_ms"] = round(total_ms, 1)
        res["completion_tokens"] = total_tokens
        res["dax"] = dax
        res["why"] = why
        return res

    def _ordered() -> list[dict[str, Any]]:
        return [done_by_id[it["id"]] for it in items if it["id"] in done_by_id]

    def _save() -> None:
        if checkpoint_path is None:
            return
        snap = summarize_hard_results(
            _ordered(),
            mode="hard_live",
            model=model,
            self_repair=self_repair,
            engine_verified=run_engine,
            syntax_checker_cmd=syntax_checker_cmd,
        )
        checkpoint_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    workers = max(1, int(concurrency))
    if workers == 1 or len(pending) <= 1:
        for item in pending:
            done_by_id[item["id"]] = _eval_one(item)
            _save()
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_eval_one, item): item["id"] for item in pending}
            for fut in as_completed(futs):
                rec = fut.result()
                done_by_id[rec["id"]] = rec
                _save()

    ordered = sorted(_ordered(), key=lambda r: order.get(r["id"], 999999))
    return summarize_hard_results(
        ordered,
        mode="hard_live",
        model=model,
        self_repair=self_repair,
        engine_verified=run_engine,
        syntax_checker_cmd=syntax_checker_cmd,
    )


def materialize_gold_expected(
    suite: dict[str, Any],
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Run every task's gold_dax on the live Tabular engine and populate exact expected_rows."""
    errors: list[str] = []
    for item in suite["items"]:
        if item["expect_action"] in ("abstain_missing_schema", "keep_baseline"):
            continue
        gold = strip_measure_header(item.get("gold_dax") or "")
        if external_syntax_fn is not None:
            p_ok, p_diags = external_syntax_fn(gold)
            if not p_ok:
                errors.append(f"{item['id']}: dax-parser failed on gold_dax: {p_diags}")
                continue
        for sl in item.get("query_slices", []):
            q = _render_slice_query(sl, gold)
            try:
                rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                sl["expected_rows"] = rows
                sl["gold_engine_ms"] = ms
            except Exception as exc:
                errors.append(f"{item['id']}/{sl['name']}: {exc}")
    return suite, errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="3-Gate execution and live runner for DAX-Bench Hard.")
    ap.add_argument("--mode", choices=["materialize", "oracle", "grade", "live"], default="oracle")
    ap.add_argument("--suite", type=Path, default=DEFAULT_HARD_SUITE)
    ap.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA_MD)
    ap.add_argument("--workspace-id", default=os.environ.get("DAX_HARD_WORKSPACE_ID"))
    ap.add_argument("--dataset-id", default=os.environ.get("DAX_HARD_DATASET_ID"))
    ap.add_argument("--access-token", default=os.environ.get("POWERBI_ACCESS_TOKEN"))
    ap.add_argument("--predictions", type=Path, default=None, help="JSON map {task_id: {action, dax, why} or raw text}")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="dax-model")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--self-repair", type=int, default=0, help="Syntax-only repair turns (never leaks engine results)")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-engine", action="store_true", help="Run Gate 1 + Gate 3 offline checks only")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    items = list(suite["items"])
    if args.limit > 0:
        items = items[: args.limit]

    ext_fn: ExternalSyntaxFn | None = None
    syntax_label: str | None = None
    closable = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        ext_fn = closable
        syntax_label = args.syntax_checker_server
    elif args.syntax_checker_cmd:
        ext_fn = make_command_syntax_checker(args.syntax_checker_cmd)
        syntax_label = args.syntax_checker_cmd

    try:
        if args.mode == "materialize":
            if not args.workspace_id or not args.dataset_id:
                raise SystemExit("--workspace-id and --dataset-id are required for --mode materialize")
            updated, errors = materialize_gold_expected(
                suite,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
            )
            if not errors:
                out_path = args.out or args.suite
                out_path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"ok": len(errors) == 0, "items": len(suite["items"]), "errors": errors}))
            return 0 if not errors else 1

        if args.mode == "oracle":
            gold_res = []
            base_checked = 0
            base_rejected = 0
            base_survivors = []
            for item in items:
                r = grade_hard_item(
                    item,
                    item["expect_action"],
                    item.get("gold_dax"),
                    workspace_id=args.workspace_id,
                    dataset_id=args.dataset_id,
                    access_token=args.access_token,
                    external_syntax_fn=ext_fn,
                    run_engine=not args.no_engine,
                )
                gold_res.append(r)
                if item["expect_action"] in ("fix", "optimize") and item.get("baseline_dax") and not args.no_engine:
                    base_checked += 1
                    br = grade_hard_item(
                        item,
                        item["expect_action"],
                        item["baseline_dax"],
                        workspace_id=args.workspace_id,
                        dataset_id=args.dataset_id,
                        access_token=args.access_token,
                        external_syntax_fn=ext_fn,
                        run_engine=True,
                    )
                    if not br["passed"]:
                        base_rejected += 1
                    else:
                        base_survivors.append(item["id"])

            passed = sum(1 for r in gold_res if r["passed"])
            n = len(gold_res)
            summary = {
                "mode": "hard_oracle",
                "items_total": n,
                "gold_passed": passed,
                "gold_pass_rate": round(passed / n, 4) if n else 0.0,
                "buggy_baselines_checked": base_checked,
                "buggy_baselines_rejected": base_rejected,
                "buggy_survivors": base_survivors,
                "failures": [r for r in gold_res if not r["passed"]],
            }
            if args.out:
                args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(summary))
            return 0 if (passed == n and len(base_survivors) == 0) else 1

        if args.mode == "live":
            schema_text = args.schema.read_text(encoding="utf-8")
            summary = run_hard_live(
                items,
                schema_text=schema_text,
                base_url=args.base_url,
                model=args.model,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                api_key=args.api_key,
                self_repair=args.self_repair,
                concurrency=args.concurrency,
                retries=args.retries,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                syntax_checker_cmd=syntax_label,
                run_engine=not args.no_engine,
                checkpoint_path=args.out,
                resume=args.resume,
            )
            if args.out:
                args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
            return 0

        if not args.predictions:
            raise SystemExit("--predictions is required for --mode grade")
        preds = json.loads(args.predictions.read_text(encoding="utf-8"))
        records = []
        for item in items:
            raw = preds.get(item["id"])
            if isinstance(raw, dict):
                action = str(raw.get("action") or "")
                dax = raw.get("dax")
            elif isinstance(raw, str):
                action, dax, _ = extract_candidate(raw)
            else:
                action, dax = "missing", None
            r = grade_hard_item(
                item,
                action,
                dax,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                run_engine=not args.no_engine,
            )
            records.append(r)

        summary = summarize_hard_results(
            records,
            mode="hard_grade",
            model=args.model,
            self_repair=args.self_repair,
            engine_verified=not args.no_engine,
            syntax_checker_cmd=syntax_label,
        )
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
        return 0
    finally:
        if closable is not None:
            closable.close()


if __name__ == "__main__":
    raise SystemExit(main())
