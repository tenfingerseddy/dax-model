"""Deterministic DAX failure-taxonomy diagnostics for DAX-Bench Hard runs.

Classifies every failed record in a DAX-Bench Hard v1/v2 run JSON into actionable
Tabular Engine and syntax buckets (such as multi-table REMOVEFILTERS, unresolved
function/column names, reserved keyword VAR names, non-column aggregators,
dax-parser syntax errors, cell mismatches, false fixes, and false answers),
computes the compile/syntax-repairable ceiling, and optionally compares two runs
head-to-head. Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from typing import Any

from dax_eval.hard_runner import _extract_fabric_error_text

REPAIRABLE_BUCKETS = {
    "multi_table_removefilters",
    "removefilters_or_keepfilters_misuse",
    "unresolved_name",
    "reserved_keyword_var",
    "non_column_agg",
    "bare_column_no_row_context",
    "natural_join_error",
    "udf_interface_not_implemented",
    "table_or_addcolumns_api",
    "values_or_groupby_api",
    "dax_parser_syntax",
    "perf_antipattern",
    "parse_error",
    "other_engine_error",
}


def classify_hard_failure(record: dict[str, Any]) -> tuple[str, str]:
    """Classify one DAX-Bench Hard record into (bucket, short_detail)."""
    if record.get("passed"):
        return ("passed", "ok")

    exp_act = str(record.get("expect_action") or "").lower()
    got_act = str(record.get("got_action") or "").lower()
    why = str(record.get("why") or "").lower()
    reason = str(record.get("reason") or "")
    rl = reason.lower()

    if why == "truncated_thinking" or "truncated_thinking" in rl:
        return ("truncated_thinking", "Unclosed thinking trace cut off before final JSON")

    if exp_act == "abstain_missing_schema" and got_act != exp_act:
        return ("false_answer", f"Expected abstain_missing_schema, got {got_act or 'missing'}")

    if exp_act == "keep_baseline" and got_act != exp_act:
        return ("false_fix", f"Expected keep_baseline, got {got_act or 'missing'}")

    if got_act == "parse_error" or "got=parse_error" in rl:
        return ("parse_error", "Malformed or truncated JSON output (increase max_answer_tokens or use split_json)")

    if "wrong_action(" in rl or (exp_act and got_act and got_act != exp_act and not (
        {exp_act, got_act} <= {"optimize", "optimize_perf"}
    )):
        return ("wrong_action", f"Expected {exp_act}, got {got_act}")

    if not record.get("gate1_syntax", True):
        return ("dax_parser_syntax", reason.replace("; skipped_due_to_gate1", "")[:180])

    if "perf_antipattern" in rl:
        return ("perf_antipattern", reason[:180])

    if "engine_error" in rl:
        msg = _extract_fabric_error_text(reason)
        ml = msg.lower()
        if "multiple table arguments" in ml or "must be from the same table" in ml:
            return ("multi_table_removefilters", msg[:180])
        if "removefilters function cannot be used as a table" in ml or "keepfilters function can only be used" in ml:
            return ("removefilters_or_keepfilters_misuse", msg[:180])
        if "a single value for column" in ml:
            return ("bare_column_no_row_context", msg[:180])
        if "naturalinnerjoin" in ml or "naturalleftouterjoin" in ml or "no common join columns" in ml:
            return ("natural_join_error", msg[:180])
        if "interface not implemented" in ml:
            return ("udf_interface_not_implemented", msg[:180])
        if "base table is expected" in ml or "cannot add column" in ml:
            return ("table_or_addcolumns_api", msg[:180])
        if "failed to resolve name" in ml or "cannot be found" in ml or "cannot find table" in ml or "was not found in the input table" in ml:
            return ("unresolved_name", msg[:180])
        if "the syntax for '" in ml:
            return ("reserved_keyword_var", msg[:180])
        if "only accepts a column reference" in ml:
            return ("non_column_agg", msg[:180])
        if any(k in ml for k in ("groupby", "too many arguments were passed to the values", "values function expects", "true/false expression", "treatas")):
            return ("values_or_groupby_api", msg[:180])
        return ("other_engine_error", msg[:180])

    if "cell_mismatch" in rl or "row_count_mismatch" in rl:
        return ("cell_mismatch", reason[:180])

    return ("other", reason[:180] or "unknown_failure")


def diagnose_run(run_data: dict[str, Any]) -> dict[str, Any]:
    """Summarize failure taxonomy and compile-repairable headroom for a Hard run."""
    records = list(run_data.get("records") or [])
    counts: Counter[str] = Counter()
    by_bucket: dict[str, list[dict[str, str]]] = {}

    for rec in records:
        bucket, detail = classify_hard_failure(rec)
        counts[bucket] += 1
        if bucket != "passed":
            by_bucket.setdefault(bucket, []).append({"id": str(rec.get("id", "")), "detail": detail})

    total = len(records)
    passed = counts.get("passed", 0)
    failed = total - passed
    repairable = sum(counts.get(b, 0) for b in REPAIRABLE_BUCKETS)
    semantic = counts.get("cell_mismatch", 0)

    return {
        "model": run_data.get("model"),
        "suite": run_data.get("suite"),
        "items_total": total,
        "passed": passed,
        "failed": failed,
        "pass_pct": round(100.0 * passed / total, 1) if total else 0.0,
        "repairable_failures": repairable,
        "repairable_ceiling_pct": round(100.0 * (passed + repairable) / total, 1) if total else 0.0,
        "semantic_mismatches": semantic,
        "taxonomy": {k: v for k, v in counts.most_common() if k != "passed"},
        "by_bucket": by_bucket,
    }


def compare_diagnostics(base_run: dict[str, Any], cand_run: dict[str, Any]) -> dict[str, Any]:
    """Compare failure taxonomies and task-level flips between two Hard runs."""
    d_base = diagnose_run(base_run)
    d_cand = diagnose_run(cand_run)
    b_map = {str(r.get("id")): bool(r.get("passed")) for r in base_run.get("records") or []}
    c_map = {str(r.get("id")): bool(r.get("passed")) for r in cand_run.get("records") or []}

    new_wins = [tid for tid in b_map if not b_map[tid] and c_map.get(tid, False)]
    regressions = [tid for tid in b_map if b_map[tid] and not c_map.get(tid, False)]
    all_buckets = sorted(set(d_base["taxonomy"]) | set(d_cand["taxonomy"]))
    tax_delta = {
        b: d_cand["taxonomy"].get(b, 0) - d_base["taxonomy"].get(b, 0)
        for b in all_buckets
        if d_cand["taxonomy"].get(b, 0) != d_base["taxonomy"].get(b, 0)
    }

    return {
        "suite": d_cand.get("suite") or d_base.get("suite"),
        "baseline_model": d_base.get("model"),
        "candidate_model": d_cand.get("model"),
        "baseline_passed": d_base["passed"],
        "candidate_passed": d_cand["passed"],
        "delta_passed": d_cand["passed"] - d_base["passed"],
        "new_wins": new_wins,
        "regressions": regressions,
        "taxonomy_delta": tax_delta,
        "baseline": d_base,
        "candidate": d_cand,
    }


def format_markdown(diag: dict[str, Any]) -> str:
    """Format a single diagnostic report as plain-English Markdown."""
    lines = [
        f"## Failure Diagnostics: {diag.get('model') or 'model'} ({diag.get('suite') or 'suite'})",
        "",
        f"- Passed: **{diag['passed']}/{diag['items_total']} ({diag['pass_pct']}%)**",
        f"- Compile/syntax/perf repairable failures: **{diag['repairable_failures']}** "
        f"(ceiling: **{diag['repairable_ceiling_pct']}%**)",
        f"- Semantic cell mismatches: **{diag['semantic_mismatches']}**",
        "",
        "| Failure bucket | Count | Task IDs |",
        "|---|---:|---|",
    ]
    for bucket, cnt in diag["taxonomy"].items():
        ids = ", ".join(x["id"] for x in diag["by_bucket"].get(bucket, []))
        lines.append(f"| `{bucket}` | {cnt} | {ids} |")
    if not diag["taxonomy"]:
        lines.append("| (none) | 0 | All tasks passed |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnose DAX-Bench Hard failure taxonomy and compare runs.")
    ap.add_argument("run_json", type=Path, help="Primary (or baseline) DAX-Bench Hard run JSON")
    ap.add_argument("candidate_json", type=Path, nargs="?", default=None, help="Optional candidate run JSON to compare")
    ap.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = ap.parse_args(argv)

    run_a = json.loads(args.run_json.read_text(encoding="utf-8"))
    if args.candidate_json is not None:
        run_b = json.loads(args.candidate_json.read_text(encoding="utf-8"))
        cmp = compare_diagnostics(run_a, run_b)
        if args.format == "json":
            print(json.dumps(cmp, indent=2))
        else:
            print(
                f"## Diagnostic Diff ({cmp['suite']})\n\n"
                f"- Baseline: **{cmp['baseline_model']}** (`{cmp['baseline_passed']}` passed)\n"
                f"- Candidate: **{cmp['candidate_model']}** (`{cmp['candidate_passed']}` passed, "
                f"delta `{cmp['delta_passed']:+d}`)\n"
                f"- New wins: {', '.join(cmp['new_wins']) or 'none'}\n"
                f"- Regressions: {', '.join(cmp['regressions']) or 'none'}\n"
                f"- Taxonomy delta: `{json.dumps(cmp['taxonomy_delta'])}`\n"
            )
        return 0

    diag = diagnose_run(run_a)
    if args.format == "json":
        print(json.dumps(diag, indent=2))
    else:
        print(format_markdown(diag))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
