"""Offline unit tests for DAX-Bench Hard TMDL generator and 3-gate execution harness."""

from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks" / "hard"))
from build_model import build_tmdl_model  # noqa: E402
from dax_eval.hard_runner import compare_tables, grade_hard_item  # noqa: E402


def test_compare_tables_preserves_blank_vs_zero_and_tolerance() -> None:
    # Exact match within 1e-5 relative tolerance
    ok, _ = compare_tables(
        [{"A": "NSW", "Val": 1000.0}, {"A": "VIC", "Val": None}],
        [{"A": "VIC", "Val": None}, {"A": "NSW", "Val": 1000.0001}],
    )
    assert ok

    # BLANK (None) MUST NEVER equal 0
    ok_blank, reason_blank = compare_tables(
        [{"A": "NSW", "Val": None}],
        [{"A": "NSW", "Val": 0.0}],
    )
    assert not ok_blank and "cell_mismatch" in reason_blank

    # Ordered mode rejects swapped rows
    ok_ord, reason_ord = compare_tables(
        [{"Rank": 1, "Val": 10}, {"Rank": 2, "Val": 5}],
        [{"Rank": 2, "Val": 5}, {"Rank": 1, "Val": 10}],
        ordered=True,
    )
    assert not ok_ord and "cell_mismatch" in reason_ord


def test_build_tmdl_model_deterministic_and_parametric_seeds(tmp_path: Path) -> None:
    m0 = build_tmdl_model(tmp_path / "seed0", seed=0)
    m1 = build_tmdl_model(tmp_path / "seed7", seed=7)

    assert (m0 / "definition" / "model.tmdl").is_file()
    assert (m0 / "definition" / "relationships.tmdl").is_file()
    assert (m0 / "definition" / "tables" / "Time Calc.tmdl").is_file()
    assert (m0 / "definition" / "tables" / "Display Scale.tmdl").is_file()
    assert "discourageImplicitMeasures" in (m0 / "definition" / "model.tmdl").read_text(encoding="utf-8")
    # Parametric seed mutates numeric prices/sales while preserving exact table structure
    sales0 = (m0 / "definition" / "tables" / "Sales.tmdl").read_text(encoding="utf-8")
    sales1 = (m1 / "definition" / "tables" / "Sales.tmdl").read_text(encoding="utf-8")
    assert sales0 != sales1
    assert "999" in sales0 and "999" in sales1


def test_grade_hard_item_offline_gates_abstain_restraint_and_iferror() -> None:
    abstain_item = {
        "id": "HARD-ABS",
        "family": "restraint_and_abstention",
        "expect_action": "abstain_missing_schema",
        "query_slices": [],
    }
    assert grade_hard_item(abstain_item, "abstain_missing_schema", None, run_engine=False)["passed"]
    assert not grade_hard_item(abstain_item, "author", "SUM('Sales'[Quantity])", run_engine=False)["passed"]

    restraint_item = {
        "id": "HARD-KEEP",
        "family": "restraint_and_abstention",
        "expect_action": "keep_baseline",
        "query_slices": [],
    }
    assert grade_hard_item(restraint_item, "keep_baseline", None, run_engine=False)["passed"]
    assert not grade_hard_item(restraint_item, "optimize", "SUM('Sales'[Quantity])", run_engine=False)["passed"]

    author_item = {
        "id": "HARD-AUTH",
        "family": "expanded_tables",
        "expect_action": "author",
        "query_slices": [],
    }
    bad_res = grade_hard_item(
        author_item,
        "author",
        "IFERROR([Net Sales] / [Total Units], 0)",
        run_engine=False,
    )
    assert not bad_res["passed"]
    assert not bad_res["gate3_quality"]
    assert "iferror_forbidden" in bad_res["reason"]

    good_res = grade_hard_item(
        author_item,
        "author",
        "DIVIDE([Net Sales], [Total Units])",
        run_engine=False,
    )
    assert good_res["passed"]
