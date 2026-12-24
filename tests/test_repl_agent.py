"""Unit tests for the autonomous DAX Studio REPL agent parser and safety checks."""

from __future__ import annotations

from dax_eval.repl_agent import (
    build_repl_messages,
    execute_repl_tool_query,
    format_repl_table,
    parse_repl_turn,
)


def test_parse_repl_turn_handles_tool_call_and_final_submission() -> None:
    kind, payload = parse_repl_turn(
        '<think>Let me check orphan rows first.</think>{"tool": "run_dax", "query": "EVALUATE ROW(\\"c\\", COUNTROWS(Sales))"}'
    )
    assert kind == "tool_call"
    assert "COUNTROWS(Sales)" in payload["query"]

    kind2, payload2 = parse_repl_turn(
        '```json\n{"action": "author", "dax": "SUM(Sales[Quantity])", "measures": null, "functions": null, "why": "verified live"}\n```'
    )
    assert kind2 == "final"
    assert payload2["action"] == "author"
    assert payload2["dax"] == "SUM(Sales[Quantity])"


def test_execute_repl_tool_query_blocks_dmv_and_missing_evaluate() -> None:
    err1 = execute_repl_tool_query("EVALUATE INFO.TABLES()", workspace_id="w", dataset_id="d")
    assert "disallowed" in err1.lower()
    err2 = execute_repl_tool_query("SUM(Sales[Quantity])", workspace_id="w", dataset_id="d")
    assert "evaluate" in err2.lower()


def test_format_repl_table_preserves_blank_distinct_from_zero() -> None:
    out = format_repl_table([{"[Category]": "Hardware", "[Val]": 0}, {"[Category]": "", "[Val]": None}], 145.2)
    assert "0" in out
    assert "BLANK" in out
    assert "145ms" in out


def test_build_repl_messages_includes_live_tool_instructions() -> None:
    msgs = build_repl_messages(
        {"id": "T1", "prompt": "Write a DEFINE FUNCTION query for total qty", "expect_action": "author_query"},
        "# Schema\nSales(Quantity)",
        max_steps=6,
        udf_guide=True,
    )
    assert len(msgs) == 2
    assert '"tool": "run_dax"' in msgs[0]["content"]
    assert "DEFINE FUNCTION" in msgs[0]["content"]


def test_select_mbr_exec_winner_is_order_invariant_on_clean_ties() -> None:
    from dax_eval.alphadax import select_mbr_exec_winner

    c1 = {
        "action": "author", "dax": "SUM('Sales'[Amount])", "measures": None, "functions": None, "why": "a",
        "compiled": True, "sig": (("grand", ((("[v]", ("NUM", 100.0)),),)),),
        "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False, "raw": "1",
    }
    c2 = {
        "action": "author", "dax": "SUMX('Sales', 'Sales'[Amount])", "measures": None, "functions": None, "why": "b",
        "compiled": True, "sig": (("grand", ((("[v]", ("NUM", 200.0)),),)),),
        "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False, "raw": "2",
    }
    w_fwd = select_mbr_exec_winner([c1, c2])
    w_rev = select_mbr_exec_winner([c2, c1])
    assert w_fwd["dax"] == w_rev["dax"]


def test_patch_measures_probes_align_on_baseline_keys() -> None:
    from dax_eval.alphadax import build_generic_probe_queries

    item = {
        "id": "P1",
        "prompt": "Fix [M_Beta] and [M_Alpha]",
        "baseline_measures": {"M_Alpha": "1", "M_Beta": "2", "M_Gamma": "3"},
        "measure_table": "Sales",
    }
    p1 = build_generic_probe_queries(item, "patch_measures", None, {"M_Alpha": "10"}, None, [("Product", "Category")])
    p2 = build_generic_probe_queries(item, "patch_measures", None, {"M_Beta": "20"}, None, [("Product", "Category")])
    # Both candidates must probe the exact same aligned measure columns
    assert '"M_Alpha", [M_Alpha], "M_Beta", [M_Beta], "M_Gamma", [M_Gamma]' in p1[0][1]
    assert '"M_Alpha", [M_Alpha], "M_Beta", [M_Beta], "M_Gamma", [M_Gamma]' in p2[0][1]


def test_counterexample_winner_keeps_lead_unless_disproved() -> None:
    from dax_eval.repl_agent import build_counterexample_probe_messages, decide_counterexample_winner

    lead = {"action": "author", "dax": "LEAD"}
    chal = {"action": "author", "dax": "CHAL"}
    w1, r1 = decide_counterexample_winner(lead, chal, lead_passed_test=False, challenger_passed_test=True)
    assert w1 is chal and r1 == "counterexample_switch_to_challenger"
    w2, r2 = decide_counterexample_winner(lead, chal, lead_passed_test=True, challenger_passed_test=True)
    assert w2 is lead and r2 == "counterexample_inconclusive_keep_lead"
    w3, r3 = decide_counterexample_winner(lead, chal, lead_passed_test=False, challenger_passed_test=False)
    assert w3 is lead and r3 == "counterexample_both_failed_keep_lead"
    msgs = build_counterexample_probe_messages({"id": "T1", "prompt": "Closing stock per product"}, "# Schema")
    assert "falsifiable" in msgs[0]["content"].lower()
