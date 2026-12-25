from __future__ import annotations

import json
from pathlib import Path

from dax_eval.compare import evaluate_checkpoint_gate, format_gate_markdown, main as compare_main


def _base_summary() -> dict:
    return {
        "label": "control_285mb",
        "total_rolls": 180,
        "total_passes": 87,
        "restraint_total": 36,
        "restraint_fails": 6,
        "syntax_or_unknown_fn_errors": 13,
        "median_raw_chars": 10000,
        "by_action": {
            "abstain_missing_schema": {"passed": 15, "total": 15},
            "author": {"passed": 10, "total": 21},
            "author_query": {"passed": 2, "total": 42},
            "fix": {"passed": 14, "total": 21},
            "keep_baseline": {"passed": 15, "total": 21},
            "optimize_perf": {"passed": 5, "total": 24},
            "patch_measures": {"passed": 26, "total": 36},
        },
        "restraint_task_counts": {"R1": 3, "R2": 3, "R3": 2, "R4": 0},
    }


def test_checkpoint_gate_accept_and_reject_rules() -> None:
    ctrl = _base_summary()
    cand_ok = json.loads(json.dumps(ctrl))
    cand_ok["label"] = "round_a_lora"
    cand_ok["total_passes"] = 99
    cand_ok["by_action"]["author_query"]["passed"] = 10
    cand_ok["by_action"]["optimize_perf"]["passed"] = 9
    cand_ok["syntax_or_unknown_fn_errors"] = 11
    cand_ok["median_raw_chars"] = 9800

    res = evaluate_checkpoint_gate(ctrl, cand_ok)
    assert res["verdict"] == "ACCEPT"
    md = format_gate_markdown(res)
    assert "ACCEPT" in md and "+12 of 180 rolls" in md

    # Rule 2 fail: restraint 3/3 -> 0/3 collapse rejects even with +12 total gain
    cand_collapse = json.loads(json.dumps(cand_ok))
    cand_collapse["restraint_task_counts"]["R1"] = 0
    res_col = evaluate_checkpoint_gate(ctrl, cand_collapse)
    assert res_col["verdict"] == "REJECT"
    assert res_col["rule_2_restraint"]["ok"] is False
    assert res_col["rule_2_restraint"]["collapses_to_zero"] == ["R1"]

    # Rule 3 fail: one action family drops by 3
    cand_fam = json.loads(json.dumps(cand_ok))
    cand_fam["by_action"]["fix"]["passed"] = 11
    res_fam = evaluate_checkpoint_gate(ctrl, cand_fam)
    assert res_fam["verdict"] == "REJECT"
    assert res_fam["rule_3_family_floor"]["ok"] is False

    # Rule 4 fail: syntax errors rise
    cand_syn = json.loads(json.dumps(cand_ok))
    cand_syn["syntax_or_unknown_fn_errors"] = 14
    assert evaluate_checkpoint_gate(ctrl, cand_syn)["verdict"] == "REJECT"

    # Rule 5 fail: output length bloats > 5%
    cand_len = json.loads(json.dumps(cand_ok))
    cand_len["median_raw_chars"] = 11000
    assert evaluate_checkpoint_gate(ctrl, cand_len)["verdict"] == "REJECT"


def test_checkpoint_gate_raw_rolls_and_cli_strict_exit(tmp_path: Path, capsys) -> None:
    base_p = tmp_path / "base.json"
    cand_p = tmp_path / "cand.json"
    base_rolls = [
        {"id": "A1", "expect_action": "author", "passed": False, "raw_chars": 500},
        {"id": "R1", "expect_action": "keep_baseline", "passed": True, "raw_chars": 400},
    ]
    cand_rolls = [
        {"id": "A1", "expect_action": "author", "passed": True, "raw_chars": 480},
        {"id": "R1", "expect_action": "keep_baseline", "passed": True, "raw_chars": 410},
    ]
    base_p.write_text(json.dumps({"model": "ctrl", "rolls": base_rolls}), encoding="utf-8")
    cand_p.write_text(json.dumps({"model": "cand", "rolls": cand_rolls}), encoding="utf-8")

    rc_acc = compare_main([str(base_p), str(cand_p), "--gate", "--min-gain", "1", "--json", "--strict-exit"])
    assert rc_acc == 0
    out_acc = json.loads(capsys.readouterr().out)
    assert out_acc["verdict"] == "ACCEPT"

    rc_rej = compare_main([str(base_p), str(cand_p), "--gate", "--min-gain", "5", "--strict-exit"])
    assert rc_rej == 1
    assert "REJECT" in capsys.readouterr().out
