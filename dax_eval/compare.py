"""Head-to-head comparison CLI for dax_eval.runner and dax_eval.hard_runner JSON result files.

Usage:
  python3 -m dax_eval.compare base_results.json lora_results.json
  python3 -m dax_eval.compare hard_v2_base.json hard_v2_cand.json --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from dax_eval.hard_runner import wilson_ci_95


def _is_hard_payload(payload: dict[str, Any]) -> bool:
    mode = str(payload.get("mode") or "")
    if mode in ("hard_live", "hard_grade"):
        return True
    recs = payload.get("records") or []
    return bool(recs and isinstance(recs[0], dict) and "passed" in recs[0] and "grade" not in recs[0])


def compare_runs(base: dict[str, Any], cand: dict[str, Any]) -> dict[str, Any]:
    """Compare two dax_eval.runner or dax_eval.hard_runner result payloads."""
    is_hard = _is_hard_payload(base) or _is_hard_payload(cand)
    base_records = {r["id"]: r for r in base.get("records", [])}
    cand_records = {r["id"]: r for r in cand.get("records", [])}
    shared_ids = sorted(set(base_records) & set(cand_records))

    fixed: list[str] = []
    regressed: list[str] = []
    both_pass = 0
    both_fail = 0
    by_category: dict[str, dict[str, int]] = {}
    by_tier: dict[str, dict[str, int]] = {}

    for item_id in shared_ids:
        br = base_records[item_id]
        cr = cand_records[item_id]
        if is_hard:
            cat = cr.get("family") or br.get("family") or "unknown"
            bp = bool(br.get("passed"))
            cp = bool(cr.get("passed"))
            tier = cr.get("tier") or br.get("tier") or "unknown"
            tslot = by_tier.setdefault(tier, {"total": 0, "base_passed": 0, "cand_passed": 0})
            tslot["total"] += 1
            if bp:
                tslot["base_passed"] += 1
            if cp:
                tslot["cand_passed"] += 1
        else:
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

    if is_hard:
        base_rate = float(base.get("pass_rate", 0.0))
        cand_rate = float(cand.get("pass_rate", 0.0))
        base_lat = float(base.get("median_model_ms") or base.get("median_engine_ms") or 0.0)
        cand_lat = float(cand.get("median_model_ms") or cand.get("median_engine_ms") or 0.0)
        base_passed = int(base.get("passed", sum(1 for i in shared_ids if base_records[i].get("passed"))))
        cand_passed = int(cand.get("passed", sum(1 for i in shared_ids if cand_records[i].get("passed"))))
        base_total = int(base.get("items_total", len(shared_ids)))
        cand_total = int(cand.get("items_total", len(shared_ids)))
        return {
            "kind": "hard",
            "suite": cand.get("suite") or base.get("suite") or "dax_bench_hard",
            "base_model": base.get("model", "base"),
            "cand_model": cand.get("model", "candidate"),
            "shared_items": len(shared_ids),
            "base_passed": base_passed,
            "base_total": base_total,
            "cand_passed": cand_passed,
            "cand_total": cand_total,
            "base_wilson_95_ci_pct": list(base.get("wilson_95_ci_pct") or wilson_ci_95(base_passed, base_total)),
            "cand_wilson_95_ci_pct": list(cand.get("wilson_95_ci_pct") or wilson_ci_95(cand_passed, cand_total)),
            "base_pass_rate": round(base_rate, 4),
            "cand_pass_rate": round(cand_rate, 4),
            "pass_rate_delta_pp": round((cand_rate - base_rate) * 100.0, 2),
            "base_gates": {
                "gate1": round(float(base.get("gate1_rate", 0.0)) * 100.0, 1),
                "gate2": round(float(base.get("gate2_rate", 0.0)) * 100.0, 1),
                "gate3": round(float(base.get("gate3_rate", 0.0)) * 100.0, 1),
            },
            "cand_gates": {
                "gate1": round(float(cand.get("gate1_rate", 0.0)) * 100.0, 1),
                "gate2": round(float(cand.get("gate2_rate", 0.0)) * 100.0, 1),
                "gate3": round(float(cand.get("gate3_rate", 0.0)) * 100.0, 1),
            },
            "base_false_fix_rate": base.get("false_fix_rate"),
            "cand_false_fix_rate": cand.get("false_fix_rate"),
            "base_false_answer_rate": base.get("false_answer_rate"),
            "cand_false_answer_rate": cand.get("false_answer_rate"),
            "base_median_latency_ms": round(base_lat, 1),
            "cand_median_latency_ms": round(cand_lat, 1),
            "fixed_count": len(fixed),
            "regressed_count": len(regressed),
            "both_pass": both_pass,
            "both_fail": both_fail,
            "fixed": fixed,
            "regressed": regressed,
            "by_tier": by_tier,
            "by_category": by_category,
        }

    base_rate = float(base.get("live_pass_rate", 0.0))
    cand_rate = float(cand.get("live_pass_rate", 0.0))
    base_lat = float(base.get("live_median_latency_ms", 0.0))
    cand_lat = float(cand.get("live_median_latency_ms", 0.0))

    return {
        "kind": "baseline",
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
    if diff.get("kind") == "hard":
        bci = diff["base_wilson_95_ci_pct"]
        cci = diff["cand_wilson_95_ci_pct"]
        bg = diff["base_gates"]
        cg = diff["cand_gates"]
        lines = [
            f"## {diff['base_model']} vs {diff['cand_model']} on `{diff['suite']}` ({diff['shared_items']} shared tasks)",
            "",
            (
                f"- Pass@1: {diff['base_passed']}/{diff['base_total']} ({diff['base_pass_rate']*100:.1f}%, 95% CI {bci[0]:.1f}-{bci[1]:.1f}%) "
                f"-> {diff['cand_passed']}/{diff['cand_total']} ({diff['cand_pass_rate']*100:.1f}%, 95% CI {cci[0]:.1f}-{cci[1]:.1f}%) "
                f"({sign}{diff['pass_rate_delta_pp']:.1f} pp)"
            ),
            (
                f"- Gates: G1 {bg['gate1']:.1f}% -> {cg['gate1']:.1f}% | "
                f"G2 {bg['gate2']:.1f}% -> {cg['gate2']:.1f}% | "
                f"G3 {bg['gate3']:.1f}% -> {cg['gate3']:.1f}%"
            ),
            f"- Median latency: {diff['base_median_latency_ms']:.1f} ms -> {diff['cand_median_latency_ms']:.1f} ms",
            f"- Fixed: {diff['fixed_count']} | Regressed: {diff['regressed_count']}",
            "",
        ]
        if diff.get("by_tier"):
            lines.extend(["| Tier | Base | Candidate | Delta |", "|---|---:|---:|---:|"])
            for tier in sorted(diff["by_tier"]):
                row = diff["by_tier"][tier]
                d = row["cand_passed"] - row["base_passed"]
                ds = f"+{d}" if d > 0 else str(d)
                lines.append(f"| {tier} | {row['base_passed']}/{row['total']} | {row['cand_passed']}/{row['total']} | {ds} |")
            lines.append("")
        lines.extend(["| Family | Base | Candidate | Delta |", "|---|---:|---:|---:|"])
        for cat in sorted(diff["by_category"]):
            row = diff["by_category"][cat]
            d = row["cand_passed"] - row["base_passed"]
            ds = f"+{d}" if d > 0 else str(d)
            lines.append(f"| {cat} | {row['base_passed']}/{row['total']} | {row['cand_passed']}/{row['total']} | {ds} |")
    else:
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
    ap = argparse.ArgumentParser(
        description="Compare two live dax_eval.runner or dax_eval.hard_runner JSON result files."
    )
    ap.add_argument("base_json", type=Path, help="Baseline results JSON produced by dax_eval.runner or hard_runner --out")
    ap.add_argument("cand_json", type=Path, help="Candidate results JSON produced by dax_eval.runner or hard_runner --out")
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
