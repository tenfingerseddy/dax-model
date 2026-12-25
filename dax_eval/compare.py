"""Head-to-head comparison CLI for dax_eval.runner and dax_eval.hard_runner JSON result files.

Usage:
  python3 -m dax_eval.compare base_results.json lora_results.json
  python3 -m dax_eval.compare hard_v2_base.json hard_v2_cand.json --json
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
from typing import Any

from dax_eval.hard_runner import wilson_ci_95

RESTRAINT_ACTIONS = frozenset({"keep_baseline", "abstain_missing_schema"})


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


def _summarize_gate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize either a multi-draft Gate60 report or raw rolls/records payload."""
    if "total_passes" in payload and "by_action" in payload and "restraint_task_counts" in payload:
        return {
            "label": str(payload.get("label") or payload.get("model") or "run"),
            "total_rolls": int(payload.get("total_rolls") or 0),
            "total_passes": int(payload["total_passes"]),
            "restraint_fails": int(payload.get("restraint_fails") or 0),
            "restraint_total": int(payload.get("restraint_total") or 0),
            "syntax_or_unknown_fn_errors": int(payload.get("syntax_or_unknown_fn_errors") or 0),
            "median_raw_chars": int(payload.get("median_raw_chars") or 0),
            "by_action": {
                k: int(v["passed"] if isinstance(v, dict) else v)
                for k, v in (payload.get("by_action") or {}).items()
            },
            "restraint_task_counts": {
                str(k): int(v) for k, v in (payload.get("restraint_task_counts") or {}).items()
            },
        }

    rolls = payload.get("rolls") or payload.get("records") or []
    by_act: Counter[str] = Counter()
    rest_task_passes: defaultdict[str, int] = defaultdict(int)
    rest_task_total: defaultdict[str, int] = defaultdict(int)
    rest_fails = 0
    rest_total = 0
    syntax_errs = 0
    lengths: list[int] = []

    for r in rolls:
        act = str(r.get("expect_action") or r.get("action") or r.get("family") or "unknown")
        passed = bool(r.get("passed"))
        by_act.setdefault(act, 0)
        if passed:
            by_act[act] += 1
        if act in RESTRAINT_ACTIONS:
            rest_total += 1
            tid = str(r.get("id") or "")
            rest_task_total[tid] += 1
            if passed:
                rest_task_passes[tid] += 1
            else:
                rest_fails += 1
        if r.get("syntax_or_unknown_fn"):
            syntax_errs += 1
        elif not passed:
            low = str(r.get("reason") or "").lower()
            if any(k in low for k in ("syntax", "unknown function", "parse_error", "interface not implemented")):
                syntax_errs += 1
        raw_len = r.get("raw_chars")
        if raw_len is None:
            raw_len = len(str(r.get("raw") or r.get("dax") or ""))
        lengths.append(int(raw_len))

    return {
        "label": str(payload.get("label") or payload.get("model") or "run"),
        "total_rolls": len(rolls),
        "total_passes": sum(1 for r in rolls if r.get("passed")),
        "restraint_fails": rest_fails,
        "restraint_total": rest_total,
        "syntax_or_unknown_fn_errors": syntax_errs,
        "median_raw_chars": int(statistics.median(lengths)) if lengths else 0,
        "by_action": dict(by_act),
        "restraint_task_counts": {tid: rest_task_passes[tid] for tid in rest_task_total},
    }


def evaluate_checkpoint_gate(
    control: dict[str, Any],
    candidate: dict[str, Any],
    *,
    min_gain: int = 9,
    max_extra_restraint_fails: int = 1,
    max_family_drop: int = 2,
    max_length_ratio: float = 1.05,
    drafts_per_task: int = 3,
) -> dict[str, Any]:
    """Evaluate a trained checkpoint against its frozen control using the 5-rule acceptance gate.

    All five rules must pass for ACCEPT:
      1. Total passes >= control + min_gain (default +9 across 180 rolls).
      2. Restraint (keep_baseline + abstain_missing_schema) has <= max_extra_restraint_fails
         and zero full collapses (drafts_per_task/drafts_per_task -> 0).
      3. No action family loses more than max_family_drop passes.
      4. Syntax and unknown-function errors do not rise.
      5. Median output length stays within max_length_ratio of control.
    """
    ctrl = _summarize_gate_payload(control)
    cand = _summarize_gate_payload(candidate)

    delta_total = cand["total_passes"] - ctrl["total_passes"]
    r1_ok = delta_total >= min_gain

    delta_rest_fails = cand["restraint_fails"] - ctrl["restraint_fails"]
    collapses = sorted(
        tid
        for tid, c_cnt in ctrl["restraint_task_counts"].items()
        if c_cnt >= drafts_per_task and cand["restraint_task_counts"].get(tid, 0) == 0
    )
    r2_ok = (delta_rest_fails <= max_extra_restraint_fails) and (len(collapses) == 0)

    all_acts = sorted(set(ctrl["by_action"]) | set(cand["by_action"]))
    family_deltas = {act: cand["by_action"].get(act, 0) - ctrl["by_action"].get(act, 0) for act in all_acts}
    worst_drop = min(family_deltas.values()) if family_deltas else 0
    r3_ok = worst_drop >= -max_family_drop

    delta_syntax = cand["syntax_or_unknown_fn_errors"] - ctrl["syntax_or_unknown_fn_errors"]
    r4_ok = delta_syntax <= 0

    ctrl_len = ctrl["median_raw_chars"]
    cand_len = cand["median_raw_chars"]
    r5_ok = True if ctrl_len <= 0 else (cand_len <= ctrl_len * max_length_ratio)

    verdict = "ACCEPT" if (r1_ok and r2_ok and r3_ok and r4_ok and r5_ok) else "REJECT"
    return {
        "kind": "checkpoint_gate",
        "verdict": verdict,
        "control_label": ctrl["label"],
        "candidate_label": cand["label"],
        "total_rolls": cand["total_rolls"] or ctrl["total_rolls"],
        "rule_1_total_gain": {
            "ok": r1_ok,
            "required_min_gain": min_gain,
            "delta": delta_total,
            "control": ctrl["total_passes"],
            "candidate": cand["total_passes"],
        },
        "rule_2_restraint": {
            "ok": r2_ok,
            "max_extra_fails": max_extra_restraint_fails,
            "extra_fails": delta_rest_fails,
            "control_fails": ctrl["restraint_fails"],
            "candidate_fails": cand["restraint_fails"],
            "collapses_to_zero": collapses,
        },
        "rule_3_family_floor": {
            "ok": r3_ok,
            "max_allowed_drop": max_family_drop,
            "worst_drop": worst_drop,
            "deltas": family_deltas,
        },
        "rule_4_syntax_errors": {
            "ok": r4_ok,
            "delta": delta_syntax,
            "control": ctrl["syntax_or_unknown_fn_errors"],
            "candidate": cand["syntax_or_unknown_fn_errors"],
        },
        "rule_5_output_length": {
            "ok": r5_ok,
            "max_ratio": max_length_ratio,
            "control_median_chars": ctrl_len,
            "candidate_median_chars": cand_len,
        },
    }


def format_gate_markdown(gate: dict[str, Any]) -> str:
    """Render a plain-English Markdown checkpoint gate verdict."""
    r1 = gate["rule_1_total_gain"]
    r2 = gate["rule_2_restraint"]
    r3 = gate["rule_3_family_floor"]
    r4 = gate["rule_4_syntax_errors"]
    r5 = gate["rule_5_output_length"]
    s1 = "+" if r1["delta"] >= 0 else ""
    lines = [
        f"## Checkpoint Gate Verdict: **{gate['verdict']}** ({gate['control_label']} -> {gate['candidate_label']})",
        "",
        "| Rule | Result | Details |",
        "|---|---|---|",
        f"| 1. Total passes (>= +{r1['required_min_gain']}) | {'PASS' if r1['ok'] else 'FAIL'} | {r1['control']} -> {r1['candidate']} ({s1}{r1['delta']} of {gate['total_rolls']} rolls) |",
        f"| 2. Restraint (<= +{r2['max_extra_fails']} fail, 0 collapses) | {'PASS' if r2['ok'] else 'FAIL'} | fails {r2['control_fails']} -> {r2['candidate_fails']} (collapses: {len(r2['collapses_to_zero'])}) |",
        f"| 3. Family floor (>= -{r3['max_allowed_drop']}) | {'PASS' if r3['ok'] else 'FAIL'} | worst family delta: {r3['worst_drop']} |",
        f"| 4. Syntax/unknown-fn errors (<= 0) | {'PASS' if r4['ok'] else 'FAIL'} | {r4['control']} -> {r4['candidate']} ({r4['delta']:+d}) |",
        f"| 5. Median length (<= {r5['max_ratio']:.2f}x) | {'PASS' if r5['ok'] else 'FAIL'} | {r5['control_median_chars']} -> {r5['candidate_median_chars']} chars |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Compare two live dax_eval.runner or dax_eval.hard_runner JSON result files."
    )
    ap.add_argument("base_json", type=Path, help="Baseline results JSON produced by dax_eval.runner or hard_runner --out")
    ap.add_argument("cand_json", type=Path, help="Candidate results JSON produced by dax_eval.runner or hard_runner --out")
    ap.add_argument("--json", action="store_true", help="Emit JSON output instead of Markdown")
    ap.add_argument("--gate", action="store_true", help="Run the 5-rule paired checkpoint acceptance gate")
    ap.add_argument("--min-gain", type=int, default=9, help="Minimum extra passing rolls required for --gate ACCEPT")
    ap.add_argument("--strict-exit", action="store_true", help="Return exit code 1 when --gate verdict is REJECT")
    args = ap.parse_args(argv)

    base = json.loads(args.base_json.read_text(encoding="utf-8"))
    cand = json.loads(args.cand_json.read_text(encoding="utf-8"))
    if args.gate:
        gate = evaluate_checkpoint_gate(base, cand, min_gain=args.min_gain)
        if args.json:
            print(json.dumps(gate, indent=2))
        else:
            print(format_gate_markdown(gate))
        return 1 if (args.strict_exit and gate["verdict"] != "ACCEPT") else 0

    diff = compare_runs(base, cand)

    if args.json:
        print(json.dumps(diff, indent=2))
    else:
        print(format_markdown(diff))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
