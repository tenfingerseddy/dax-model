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
        {"id": "T1", "prompt": "Write total qty", "expect_action": "author"},
        "# Schema\nSales(Quantity)",
        max_steps=6,
    )
    assert len(msgs) == 2
    assert '"tool": "run_dax"' in msgs[0]["content"]
