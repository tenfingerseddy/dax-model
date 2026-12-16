"""Unit tests for the local DAX evaluation harness."""

from __future__ import annotations

import json
from pathlib import Path

from dax_eval.checker import (
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
)
from dax_eval.prompts import build_messages
from dax_eval.runner import DEFAULT_BENCHMARK, run_oracle


def test_safety_allows_valid_rhs_and_blocks_injection() -> None:
    ok, errs = check_dax_safety("DIVIDE(SUM(Sales[Net Amount]), SUM(Sales[Qty]))")
    assert ok and errs == []

    bad, errs = check_dax_safety("EVALUATE SUMMARIZE(Sales, Sales[Net Amount]);")
    assert not bad
    assert "semicolon_forbidden" in errs
    assert "multi_statement_keyword_forbidden" in errs

    bad2, errs2 = check_dax_safety("CALCULATE(SUM(Sales[Net Amount]), Calendar[Date] = TODAY())")
    assert not bad2
    assert "nondeterministic_function_forbidden" in errs2


def test_schema_binder_catches_hallucinated_columns() -> None:
    schema = {
        "name": "Demo",
        "tables": {
            "Sales": {"columns": ["Net Amount", "Qty"], "measures": ["Revenue"]},
            "Calendar": {"columns": ["Date", "Year"], "measures": []},
        },
    }
    ok, missing = check_schema_refs("CALCULATE(SUM(Sales[Net Amount]), DATESYTD('Calendar'[Date]))", schema)
    assert ok and missing == []

    bad, missing = check_schema_refs("SUM(Sales[Fake Margin]) + SUM(Ghost[Amt])", schema)
    assert not bad
    assert any("Fake Margin" in m for m in missing)
    assert any("Ghost[Amt]" in m for m in missing)


def test_antipattern_detector_distinguishes_single_vs_two_col_filter() -> None:
    single = count_antipatterns('CALCULATE(SUM(Sales[Net]), FILTER(Sales, Sales[Net] > 100))')
    assert single["full_table_filter"] == 1

    two_col = count_antipatterns("SUMX(FILTER(Sales, Sales[Net] < Sales[Gross]), Sales[Gross] - Sales[Net])")
    assert two_col["full_table_filter"] == 0
    assert two_col["total"] == 0


def test_extract_candidate_handles_think_tags_and_fences() -> None:
    raw = '<think>Check schema first.</think>\n```json\n{"action": "author", "dax": "[Rev] = SUM(Sales[Net])", "why": "clean"}\n```'
    action, dax, why = extract_candidate(raw)
    assert action == "author"
    assert dax == "SUM(Sales[Net])"
    assert why == "clean"


def test_grade_rejects_iferror_and_keepfilters_time_trap() -> None:
    item = {
        "id": "t1",
        "category": "time_intel_au_fy",
        "mode": "author",
        "expect_action": "author",
        "schema": {
            "name": "Demo",
            "tables": {
                "Sales": {"columns": ["Net"], "measures": ["Revenue"]},
                "Calendar": {"columns": ["Date"], "measures": []},
            },
        },
        "required_patterns": ["CALCULATE"],
        "forbidden_patterns": [],
    }
    res_iferr = grade_item(item, "author", "CALCULATE(IFERROR(SUM(Sales[Net]) / 1, 0))")
    assert not res_iferr.passed
    assert res_iferr.iferror_violation

    res_kf = grade_item(item, "author", "CALCULATE([Revenue], KEEPFILTERS(SAMEPERIODLASTYEAR('Calendar'[Date])))")
    assert not res_kf.passed
    assert res_kf.keepfilters_time_trap


def test_oracle_passes_all_24_gold_and_rejects_all_buggy_baselines() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    items = suite["items"]
    assert len(items) == 24
    for item in items:
        msgs = build_messages(item)
        assert len(msgs) == 2 and msgs[0]["role"] == "system" and msgs[1]["role"] == "user"

    summary = run_oracle(items)
    assert summary["oracle_gold_pass_rate"] == 1.0, summary["gold_failures"]
    assert summary["buggy_baseline_reject_rate"] == 1.0, summary["buggy_survivors"]
