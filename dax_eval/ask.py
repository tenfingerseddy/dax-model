"""One-command local DAX assistant CLI for llama-server, Ollama, or OpenAI-compatible endpoints.

Reads a Power BI / Microsoft Fabric TMDL folder (or *.SemanticModel PBIP root), calls your
local DAX model, lints the returned DAX against the real schema, and optionally runs static-linter
repair turns. Also supports read-only whole-model batch fix suggestions via `--audit-tmdl`.

Usage:
  python3 -m dax_eval.ask --tmdl-dir examples/retail_star --mode author \\
    --table Sales --name "AU FY YTD Revenue" \\
    --ask "Australian July-June financial year-to-date Revenue by Ship Date"

  python3 -m dax_eval.ask --audit-tmdl ./MyModel.SemanticModel --base-url http://127.0.0.1:8080
"""

from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path
from typing import Any

from dax_eval.checker import extract_candidate
from dax_eval.lint import audit_tmdl_model, lint_dax
from dax_eval.prompts import build_messages
from dax_eval.runner import chat_completion
from dax_eval.tmdl import load_tmdl_measures, load_tmdl_schema


def format_repair_feedback(lint_report: dict[str, Any]) -> str:
    """Format linter issues into a concise repair turn for the model."""
    lines = [
        "Your previous DAX failed local static verification. Fix every issue below and reply with ONE valid JSON object only:"
    ]
    for issue in lint_report.get("issues", []):
        lines.append(f"- [{issue['severity']}] {issue['code']}: {issue['hint']}")
    return "\n".join(lines)


def ask_model(
    *,
    item: dict[str, Any],
    base_url: str,
    model: str,
    api_key: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    self_repair: int = 0,
) -> dict[str, Any]:
    """Call an OpenAI-compatible server, lint the DAX against schema, and optionally repair."""
    messages = build_messages(item)
    total_ms = 0.0
    rounds = 0
    action, dax, why = "parse_error", None, ""
    lint_report: dict[str, Any] = {"ok": True, "issues": []}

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

        if action in ("keep_baseline", "abstain_missing_schema"):
            lint_report = {"ok": True, "issues": []}
            break

        if action == "parse_error" or not dax:
            lint_report = {
                "ok": False,
                "issues": [
                    {
                        "code": "invalid_json",
                        "severity": "error",
                        "hint": "Return one valid JSON object with action, dax, and why.",
                    }
                ],
            }
        else:
            lint_report = lint_dax(dax, schema=item["schema"])

        if lint_report["ok"] or attempt >= self_repair:
            break

        messages = list(messages) + [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": format_repair_feedback(lint_report)},
        ]

    return {
        "action": action,
        "dax": dax,
        "why": why,
        "lint": lint_report,
        "rounds": rounds,
        "latency_ms": round(total_ms, 1),
    }


def audit_and_suggest_fixes(
    *,
    model_dir: Path,
    base_url: str,
    model: str,
    api_key: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    self_repair: int = 1,
) -> dict[str, Any]:
    """Audit every measure in a TMDL model and request verified fixes for flagged measures only."""
    schema = load_tmdl_schema(model_dir)
    measures = load_tmdl_measures(model_dir)
    audit = audit_tmdl_model(model_dir)
    by_key = {(m["table"], m["name"]): m for m in measures}

    suggestions: list[dict[str, Any]] = []
    fixed_clean = 0
    for row in audit["results"]:
        if row["ok"]:
            continue
        src = by_key[(row["table"], row["measure"])]
        has_error = any(i["severity"] == "error" for i in row["issues"])
        mode = "debug" if has_error else "optimize"
        symptom = "; ".join(f"{i['code']}: {i['hint']}" for i in row["issues"])
        item: dict[str, Any] = {
            "id": f"audit_{row['table']}_{row['measure']}",
            "category": "tmdl_audit",
            "mode": mode,
            "expect_action": "fix" if mode == "debug" else "optimize",
            "table": row["table"],
            "measure_name": row["measure"],
            "schema": schema,
            "baseline_dax": src["dax"],
            "bug_symptom": symptom,
        }
        res = ask_model(
            item=item,
            base_url=base_url,
            model=model,
            api_key=api_key,
            max_tokens=max_tokens,
            temperature=temperature,
            self_repair=self_repair,
        )
        if res["lint"]["ok"]:
            fixed_clean += 1
        suggestions.append({
            "table": row["table"],
            "measure": row["measure"],
            "file": row.get("file", ""),
            "line": row.get("line", 1),
            "before_dax": src["dax"],
            "before_issues": row["issues"],
            "after_action": res["action"],
            "after_dax": res["dax"],
            "why": res["why"],
            "after_lint_ok": res["lint"]["ok"],
            "after_issues": res["lint"]["issues"],
            "rounds": res["rounds"],
            "latency_ms": res["latency_ms"],
        })

    return {
        "model": schema["name"],
        "measures_total": audit["measures_total"],
        "measures_already_clean": audit["measures_passed"],
        "measures_flagged": audit["measures_failed"],
        "suggestions_lint_clean": fixed_clean,
        "ok": fixed_clean == audit["measures_failed"],
        "suggestions": suggestions,
    }


def format_suggestion_diff(suggestion: dict[str, Any]) -> str:
    """Render a unified diff between before_dax and after_dax for one measure suggestion."""
    label = f"{suggestion['table']}[{suggestion['measure']}]"
    before = (suggestion.get("before_dax") or "").splitlines()
    after = (suggestion.get("after_dax") or "").splitlines()
    return "\n".join(
        difflib.unified_diff(
            before,
            after,
            fromfile=f"before/{label}",
            tofile=f"after/{label}",
            lineterm="",
        )
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ask a local DAX model against a real TMDL folder.")
    ap.add_argument("--tmdl-dir", type=Path, default=None, help="Path to TMDL folder or *.SemanticModel PBIP root")
    ap.add_argument(
        "--audit-tmdl",
        type=Path,
        default=None,
        help="Read-only whole-model audit: ask local model to fix only flagged measures",
    )
    ap.add_argument("--mode", choices=["author", "optimize", "debug"], default="author")
    ap.add_argument("--table", default="Sales", help="Target table name")
    ap.add_argument("--name", default="New Measure", help="Measure name")
    ap.add_argument("--ask", default="", help="Business request (for --mode author)")
    ap.add_argument("--dax", default="", help="Existing DAX expression (for --mode optimize or debug)")
    ap.add_argument("--bug", default="", help="Reported bug symptom (for --mode debug)")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080", help="OpenAI-compatible server URL")
    ap.add_argument("--model", default="dax-model", help="Model name served by llama-server or Ollama")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--self-repair", type=int, default=1, help="Max static-linter repair turns (default 1)")
    ap.add_argument("--diff", action="store_true", help="Print unified diffs for --audit-tmdl suggestions")
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON file path to save output")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)

    if args.audit_tmdl is not None:
        report = audit_and_suggest_fixes(
            model_dir=args.audit_tmdl,
            base_url=args.base_url,
            model=args.model,
            api_key=args.api_key,
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            self_repair=args.self_repair,
        )
        if args.out is not None:
            args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(
                f"Model {report['model']}: {report['measures_already_clean']}/{report['measures_total']} already clean, "
                f"{report['suggestions_lint_clean']}/{report['measures_flagged']} flagged measures fixed cleanly."
            )
            for s in report["suggestions"]:
                loc = f"{s['file']}:{s['line']} " if s.get("file") else ""
                status = "CLEAN" if s["after_lint_ok"] else "NEEDS_REVIEW"
                print(f"\n[{status}] {loc}{s['table']}[{s['measure']}] ({s['rounds']} round(s), {s['latency_ms']} ms)")
                if args.diff and s["after_dax"]:
                    print(format_suggestion_diff(s))
                elif s["after_dax"]:
                    print(s["after_dax"])
                if s["why"]:
                    print(f"Why: {s['why']}")
        return 0 if report["ok"] else 1

    if args.tmdl_dir is None:
        ap.error("Provide either --tmdl-dir (single measure) or --audit-tmdl (whole model).")

    schema = load_tmdl_schema(args.tmdl_dir)
    item: dict[str, Any] = {
        "id": "cli_ask",
        "category": "cli",
        "mode": args.mode,
        "expect_action": args.mode if args.mode != "debug" else "fix",
        "table": args.table,
        "measure_name": args.name,
        "schema": schema,
        "business_ask": args.ask,
        "baseline_dax": args.dax,
        "bug_symptom": args.bug,
    }
    res = ask_model(
        item=item,
        base_url=args.base_url,
        model=args.model,
        api_key=args.api_key,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        self_repair=args.self_repair,
    )
    if args.out is not None:
        args.out.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Action:  {res['action']} ({res['rounds']} round(s), {res['latency_ms']} ms)")
        if res["dax"]:
            print(f"DAX:\n{res['dax']}")
        if res["why"]:
            print(f"Why:     {res['why']}")
        if res["lint"]["ok"]:
            print("Lint:    PASS (0 issues)")
        else:
            print("Lint:    WARN/FAIL")
            for issue in res["lint"]["issues"]:
                print(f"  - [{issue['severity'].upper()}] {issue['code']}: {issue['hint']}")
    return 0 if res["lint"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
