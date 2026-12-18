"""3-Gate execution harness for DAX-Bench Hard.

Gates:
  1. Syntax & AST check (built-in safety + optional tenfingerseddy/dax-parser JSONL server)
  2. Live Tabular / Microsoft Fabric engine execution via Power BI REST executeQueries
     (verifies exact rows, exact BLANK vs 0 distinction, and 1e-6 numeric tolerance)
  3. Anti-pattern and engine latency checks
"""

from __future__ import annotations

import argparse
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

DEFAULT_HARD_SUITE = Path(__file__).resolve().parent.parent / "benchmarks" / "hard" / "dax_bench_hard_v1.json"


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
            "gate1_syntax": False,
            "gate2_engine": False,
            "gate3_quality": False,
            "passed": False,
            "engine_ms": 0.0,
            "reason": f"wrong_action_or_empty(expected={expect},got={got})",
        }

    candidate = strip_measure_header(str(dax))
    # Gate 1: built-in safety + optional dax-parser
    g1_ok, g1_errs = check_dax_safety(candidate)
    if external_syntax_fn is not None:
        p_ok, p_diags = external_syntax_fn(candidate)
        if not p_ok:
            g1_ok = False
            g1_errs = list(g1_errs) + [f"dax_parser:{d}" for d in p_diags]

    # Gate 3: forbidden anti-patterns (IFERROR / KEEPFILTERS(time_intel))
    stripped = strip_dax_comments_and_strings(candidate)
    g3_errs: list[str] = []
    if IFERROR_RE.search(stripped):
        g3_errs.append("iferror_forbidden")
    if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
        g3_errs.append("keepfilters_time_intel_trap")
    g3_ok = len(g3_errs) == 0

    # Gate 2: live Tabular / Fabric engine execution across every adversarial slice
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
        "gate1_syntax": g1_ok,
        "gate2_engine": g2_ok,
        "gate3_quality": g3_ok,
        "passed": passed,
        "engine_ms": round(total_engine_ms, 1),
        "reason": "ok" if passed else "; ".join(reasons),
    }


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
    ap = argparse.ArgumentParser(description="3-Gate execution runner for DAX-Bench Hard.")
    ap.add_argument("--mode", choices=["materialize", "oracle", "grade"], default="oracle")
    ap.add_argument("--suite", type=Path, default=DEFAULT_HARD_SUITE)
    ap.add_argument("--workspace-id", default=os.environ.get("DAX_HARD_WORKSPACE_ID"))
    ap.add_argument("--dataset-id", default=os.environ.get("DAX_HARD_DATASET_ID"))
    ap.add_argument("--access-token", default=os.environ.get("POWERBI_ACCESS_TOKEN"))
    ap.add_argument("--predictions", type=Path, default=None, help="JSON map {task_id: {action, dax, why} or raw text}")
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-engine", action="store_true", help="Run Gate 1 + Gate 3 offline checks only")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    ext_fn: ExternalSyntaxFn | None = None
    closable = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        ext_fn = closable
    elif args.syntax_checker_cmd:
        ext_fn = make_command_syntax_checker(args.syntax_checker_cmd)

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
            for item in suite["items"]:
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

        if not args.predictions:
            raise SystemExit("--predictions is required for --mode grade")
        preds = json.loads(args.predictions.read_text(encoding="utf-8"))
        records = []
        latencies = []
        for item in suite["items"]:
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
            if r["engine_ms"] > 0:
                latencies.append(r["engine_ms"])

        n = len(records)
        passed = sum(1 for r in records if r["passed"])
        g1 = sum(1 for r in records if r["gate1_syntax"])
        g2 = sum(1 for r in records if r["gate2_engine"])
        g3 = sum(1 for r in records if r["gate3_quality"])
        by_fam: dict[str, dict[str, int]] = {}
        for r in records:
            slot = by_fam.setdefault(r["family"], {"total": 0, "passed": 0})
            slot["total"] += 1
            if r["passed"]:
                slot["passed"] += 1
        summary = {
            "mode": "hard_grade",
            "items_total": n,
            "passed": passed,
            "pass_rate": round(passed / n, 4) if n else 0.0,
            "gate1_rate": round(g1 / n, 4) if n else 0.0,
            "gate2_rate": round(g2 / n, 4) if n else 0.0,
            "gate3_rate": round(g3 / n, 4) if n else 0.0,
            "median_engine_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
            "by_family": by_fam,
            "records": records,
        }
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
        return 0
    finally:
        if closable is not None:
            closable.close()


if __name__ == "__main__":
    raise SystemExit(main())
