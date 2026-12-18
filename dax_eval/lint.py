"""Single-measure and whole-TMDL CLI DAX linter with schema binding checks.

Usage:
  python3 -m dax_eval.lint --dax "CALCULATE(SUM(Sales[Net]), FILTER(Sales, Sales[Net] > 100))"
  python3 -m dax_eval.lint --tmdl-dir ./examples/retail_star < measure.dax
  python3 -m dax_eval.lint --audit-tmdl ./examples/retail_star
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from dax_eval.checker import (
    IFERROR_RE,
    TIME_INTEL_KEEPFILTERS_RE,
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    strip_dax_comments_and_strings,
    strip_measure_header,
)
from dax_eval.tmdl import load_tmdl_measures, load_tmdl_schema

FIX_HINTS: dict[str, str] = {
    "iferror": "Replace IFERROR/ISERROR with DIVIDE(num, den [, alt]) or COALESCE.",
    "raw_div": "Use DIVIDE(num, den) instead of raw `/` to handle zero denominators safely.",
    "full_table_filter": "Replace FILTER(Table, Table[Col] = X) with KEEPFILTERS(Table[Col] = X) inside CALCULATE.",
    "filter_all_overwrites_slicer": "Replace FILTER(ALL(Table[Col]), ...) with KEEPFILTERS(Table[Col] = X) so outer slicers are not overwritten.",
    "countrows_filter": "Replace COUNTROWS(FILTER(Table, Table[Col] = X)) with CALCULATE(COUNTROWS(Table), KEEPFILTERS(...)).",
    "all_bare_table_in_calc": "Replace ALL(Table) inside CALCULATE with ALLSELECTED(Dim[Col]) or REMOVEFILTERS(Dim[Col]) to preserve outer slicers.",
    "iterator_callback": "Remove IF/SWITCH inside SUMX/AVERAGEX/MINX/MAXX to avoid Formula Engine CallbackDataID.",
    "summarize_inline_agg": 'Avoid inline aggregates in SUMMARIZE; use ADDCOLUMNS(VALUES(...), "@Name", CALCULATE(...)).',
    "scalar_var_in_calculate": "Do not pass a scalar VAR inside CALCULATE expecting a filter shift; evaluate the measure inside CALCULATE.",
    "repeated_time_calc": "Hoist repeated time-intelligence CALCULATE calls into a VAR.",
}


def lint_dax(
    expr: str,
    schema: dict[str, Any] | None = None,
    *,
    ignore_rules: set[str] | None = None,
    fail_on: str = "warning",
    strip_header: bool = True,
) -> dict[str, Any]:
    """Lint one DAX measure RHS and return structured findings + plain-English hints."""
    ignored = {r.strip().lower() for r in (ignore_rules or set()) if r.strip()}
    cleaned_expr = strip_measure_header(expr) if strip_header else (expr or "").strip()
    safe_ok, safety_errors = check_dax_safety(cleaned_expr)
    stripped = strip_dax_comments_and_strings(cleaned_expr)
    keepfilters_trap = bool(TIME_INTEL_KEEPFILTERS_RE.search(stripped))
    antipatterns = count_antipatterns(cleaned_expr)

    schema_ok = True
    missing_refs: list[str] = []
    if schema is not None:
        schema_ok, missing_refs = check_schema_refs(cleaned_expr, schema)

    issues: list[dict[str, str]] = []
    for err in safety_errors:
        if err.lower() not in ignored:
            issues.append({
                "code": err,
                "severity": "error",
                "hint": "Provide a single safe DAX measure expression with balanced delimiters.",
            })
    if keepfilters_trap and "keepfilters_time_intel_trap" not in ignored:
        issues.append({
            "code": "keepfilters_time_intel_trap",
            "severity": "error",
            "hint": "Never wrap time-intelligence functions (DATEADD, DATESYTD, SAMEPERIODLASTYEAR) inside KEEPFILTERS.",
        })
    if "missing_schema_ref" not in ignored:
        for ref in missing_refs:
            issues.append({
                "code": "missing_schema_ref",
                "severity": "error",
                "hint": f"Reference not found in schema: {ref}",
            })
    for name, count in antipatterns.items():
        if name == "total" or count <= 0 or name.lower() in ignored:
            continue
        severity = "error" if name in ("iferror", "scalar_var_in_calculate") else "warning"
        issues.append({
            "code": name,
            "severity": severity,
            "hint": FIX_HINTS.get(name, f"Anti-pattern detected: {name}"),
        })

    if fail_on == "error":
        ok = not any(i["severity"] == "error" for i in issues)
    else:
        ok = len(issues) == 0

    return {
        "ok": ok,
        "safe_syntax": safe_ok,
        "schema_ok": schema_ok,
        "keepfilters_time_trap": keepfilters_trap,
        "antipattern_total": antipatterns["total"],
        "issues": issues,
    }


def load_lint_config(search_dir: Path | None = None, config_path: Path | None = None) -> dict[str, Any]:
    """Load optional .daxlint.json settings (fail_on, ignore)."""
    candidates: list[Path] = []
    if config_path is not None:
        candidates.append(Path(config_path))
    elif search_dir is not None:
        d = Path(search_dir)
        candidates.extend([d / ".daxlint.json", d.parent / ".daxlint.json"])

    for p in candidates:
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                fail_on = str(raw.get("fail_on") or "warning").strip().lower()
                if fail_on not in ("warning", "error"):
                    fail_on = "warning"
                ignore = {
                    str(c).strip().lower()
                    for c in (raw.get("ignore") or [])
                    if str(c).strip()
                }
                return {"fail_on": fail_on, "ignore": ignore, "config_file": str(p)}
    return {"fail_on": "warning", "ignore": set(), "config_file": None}


def audit_tmdl_model(
    model_dir: Path,
    *,
    ignore_rules: set[str] | None = None,
    fail_on: str | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Lint every measure and calculation item across all tables/*.tmdl files in a TMDL folder."""
    cfg = load_lint_config(search_dir=model_dir, config_path=config_path)
    effective_ignore = set(cfg["ignore"]) | {r.strip().lower() for r in (ignore_rules or set()) if r.strip()}
    effective_fail_on = fail_on if fail_on is not None else cfg["fail_on"]

    schema = load_tmdl_schema(model_dir)
    measures = load_tmdl_measures(model_dir)
    results: list[dict[str, Any]] = []
    failed = 0
    for m in measures:
        r = lint_dax(
            m["dax"],
            schema=schema,
            ignore_rules=effective_ignore,
            fail_on=effective_fail_on,
            strip_header=False,
        )
        if not r["ok"]:
            failed += 1
        results.append({
            "table": m["table"],
            "measure": m["name"],
            "file": m.get("file", ""),
            "line": m.get("line", 1),
            "ok": r["ok"],
            "issues": r["issues"],
        })
    return {
        "model": schema["name"],
        "measures_total": len(measures),
        "measures_passed": len(measures) - failed,
        "measures_failed": failed,
        "ok": failed == 0,
        "results": results,
    }


def audit_report_to_sarif(report: dict[str, Any]) -> dict[str, Any]:
    """Convert an audit_tmdl_model() report into SARIF 2.1.0 for GitHub Code Scanning."""
    rules_seen: dict[str, dict[str, Any]] = {}
    sarif_results: list[dict[str, Any]] = []
    for item in report.get("results", []):
        uri = item.get("file") or f"tables/{item['table']}.tmdl"
        line = max(1, int(item.get("line") or 1))
        for issue in item.get("issues", []):
            rule_id = issue["code"]
            if rule_id not in rules_seen:
                rules_seen[rule_id] = {
                    "id": rule_id,
                    "shortDescription": {"text": FIX_HINTS.get(rule_id, rule_id)},
                }
            level = "error" if issue.get("severity") == "error" else "warning"
            sarif_results.append({
                "ruleId": rule_id,
                "level": level,
                "message": {"text": f"{item['table']}[{item['measure']}]: {issue['hint']}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": line},
                        }
                    }
                ],
            })

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "dax-model-lint",
                        "informationUri": "https://github.com/tenfingerseddy/dax-model",
                        "rules": list(rules_seen.values()),
                    }
                },
                "results": sarif_results,
            }
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lint a DAX measure or audit an entire TMDL semantic model folder.")
    ap.add_argument("--dax", default=None, help="DAX expression string (reads stdin if omitted)")
    ap.add_argument("--tmdl-dir", type=Path, default=None, help="Optional TMDL model directory for schema checks")
    ap.add_argument("--audit-tmdl", type=Path, default=None, help="Audit every measure inside a TMDL model directory")
    ap.add_argument("--sarif", type=Path, default=None, help="Write SARIF 2.1.0 findings file (use with --audit-tmdl)")
    ap.add_argument(
        "--fail-on",
        choices=["warning", "error"],
        default=None,
        help="Exit non-zero on warnings and errors (default) or errors only (overrides .daxlint.json)",
    )
    ap.add_argument(
        "--ignore",
        default="",
        help="Comma-separated rule codes to suppress (merged with .daxlint.json)",
    )
    ap.add_argument("--config", type=Path, default=None, help="Optional path to .daxlint.json config")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)

    ignore_rules = {c.strip().lower() for c in args.ignore.split(",") if c.strip()}

    if args.audit_tmdl is not None:
        report = audit_tmdl_model(
            args.audit_tmdl,
            ignore_rules=ignore_rules,
            fail_on=args.fail_on,
            config_path=args.config,
        )
        if args.sarif is not None:
            args.sarif.write_text(json.dumps(audit_report_to_sarif(report), indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(report))
        else:
            print(
                f"Model {report['model']}: {report['measures_passed']}/{report['measures_total']} measures clean."
            )
            for item in report["results"]:
                if not item["ok"]:
                    loc = f"{item['file']}:{item['line']} " if item.get("file") else ""
                    print(f"  {loc}{item['table']}[{item['measure']}]:")
                    for issue in item["issues"]:
                        print(f"    [{issue['severity'].upper()}] {issue['code']}: {issue['hint']}")
        return 0 if report["ok"] else 1

    cfg = load_lint_config(search_dir=args.tmdl_dir, config_path=args.config)
    effective_ignore = set(cfg["ignore"]) | ignore_rules
    effective_fail_on = args.fail_on if args.fail_on is not None else cfg["fail_on"]
    expr = args.dax if args.dax is not None else sys.stdin.read()
    schema = load_tmdl_schema(args.tmdl_dir) if args.tmdl_dir else None
    result = lint_dax(expr, schema=schema, ignore_rules=effective_ignore, fail_on=effective_fail_on)

    if args.json:
        print(json.dumps(result))
    else:
        if result["ok"]:
            print("OK: zero DAX errors or anti-patterns detected.")
        else:
            for issue in result["issues"]:
                print(f"[{issue['severity'].upper()}] {issue['code']}: {issue['hint']}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
