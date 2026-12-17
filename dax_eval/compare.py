"""Head-to-head comparison CLI for two live dax_eval.runner JSON result files.

Usage:
  python3 -m dax_eval.compare base_results.json lora_results.json
  python3 -m dax_eval.compare base_results.json lora_results.json --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def compare_runs(base: dict[str, Any], cand: dict[str, Any]) -> dict[str, Any]:
    """Compare two run_live() result payloads and report gains, regressions, and category deltas."""
    base_records = {r["id"]: r for r in base.get("records", [])}
    cand_records = {r["id"]: r for r in cand.get("records", [])}
    shared_ids = sorted(set(base_records) & set(cand_records))

    fixed: list[str] = []
    regressed: list[str] = []
    both_pass = 0
    both_fail = 0
    by_category: dict[str, dict[str, int]] = {}

    for item_id in shared_ids:
        br = base_records[item_id]
        cr = cand_records[item_id]
        cat = cr.get("category") or br.get("category") or "unknown"
        bp = bool(br["grade"]["passed"])
        cp = bool(cr["grade"]["passed"])

        slot = by_category.setdefault(cat, {"total": 0, "base_passed": 0, "cand_passed": 0})
        slot["total"] += 1
        if bp:
            slot["base_passed"] += 1
        if cp:
            slot["cand_passed"] += 1

        if not bp and cp:
            fixed.append(item_id)
        elif bp and not cp:
            regressed.append(item_id)
        elif bp and cp:
            both_pass += 1
        else:
            both_fail += 1

    base_rate = float(base.get("live_pass_rate", 0.0))
    cand_rate = float(cand.get("live_pass_rate", 0.0))
    base_lat = float(base.get("live_median_latency_ms", 0.0))
    cand_lat = float(cand.get("live_median_latency_ms", 0.0))

    return {
        "base_model": base.get("model", "base"),
        "cand_model": cand.get("model", "candidate"),
        "shared_items": len(shared_ids),
        "base_pass_rate": round(base_rate, 4),
        "cand_pass_rate": round(cand_rate, 4),
        "pass_rate_delta_pp": round((cand_rate - base_rate) * 100.0, 2),
        "base_median_latency_ms": round(base_lat, 1),
        "cand_median_latency_ms": round(cand_lat, 1),
        "fixed_count": len(fixed),
        "regressed_count": len(regressed),
        "both_pass": both_pass,
        "both_fail": both_fail,
        "fixed": fixed,
        "regressed": regressed,
        "by_category": by_category,
    }


def format_markdown(diff: dict[str, Any]) -> str:
    """Render a plain-English Markdown comparison table."""
    sign = "+" if diff["pass_rate_delta_pp"] >= 0 else ""
    lines = [
        f"## {diff['base_model']} vs {diff['cand_model']} ({diff['shared_items']} shared items)",
        "",
        f"- Overall pass rate: {diff['base_pass_rate']*100:.1f}% -> {diff['cand_pass_rate']*100:.1f}% ({sign}{diff['pass_rate_delta_pp']:.1f} pp)",
        f"- Median latency: {diff['base_median_latency_ms']:.1f} ms -> {diff['cand_median_latency_ms']:.1f} ms",
        f"- Fixed: {diff['fixed_count']} | Regressed: {diff['regressed_count']}",
        "",
        "| Category | Base | Candidate | Delta |",
        "|---|---:|---:|---:|",
    ]
    for cat in sorted(diff["by_category"]):
        row = diff["by_category"][cat]
        d = row["cand_passed"] - row["base_passed"]
        ds = f"+{d}" if d > 0 else str(d)
        lines.append(f"| {cat} | {row['base_passed']}/{row['total']} | {row['cand_passed']}/{row['total']} | {ds} |")

    if diff["fixed"]:
        lines.append("")
        lines.append(f"Fixed IDs: {', '.join(diff['fixed'])}")
    if diff["regressed"]:
        lines.append(f"Regressed IDs: {', '.join(diff['regressed'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare two live dax_eval.runner JSON result files.")
    ap.add_argument("base_json", type=Path, help="Baseline results JSON produced by dax_eval.runner --out")
    ap.add_argument("cand_json", type=Path, help="Candidate results JSON produced by dax_eval.runner --out")
    ap.add_argument("--json", action="store_true", help="Emit JSON output instead of Markdown")
    args = ap.parse_args(argv)

    base = json.loads(args.base_json.read_text(encoding="utf-8"))
    cand = json.loads(args.cand_json.read_text(encoding="utf-8"))
    diff = compare_runs(base, cand)

    if args.json:
        print(json.dumps(diff, indent=2))
    else:
        print(format_markdown(diff))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
