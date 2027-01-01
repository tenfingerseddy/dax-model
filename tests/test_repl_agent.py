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


def test_topn_orderby_missing_comma_trap_and_route_by_shape() -> None:
    from dax_eval.checker import check_dax_compile_traps
    from dax_eval.hard_runner import normalize_action_by_shape

    assert any("missing_comma_before_sort_dir(TOPN)" in t for t in check_dax_compile_traps("TOPN(1, _t, [@Net] ASC, [SKU] DESC)"))
    assert any("missing_comma_before_sort_dir(ORDERBY)" in t for t in check_dax_compile_traps("RANK(DENSE, _t, ORDERBY([Gap] DESC, [Cat] ASC))"))
    # Valid DAX comma-separated sort order and query-level ORDER BY must have zero FP
    assert check_dax_compile_traps("TOPN(1, _t, [@Net], ASC, [SKU], DESC)") == []
    assert check_dax_compile_traps("RANK(DENSE, _t, ORDERBY([Gap], DESC, [Cat], ASC))") == []
    assert check_dax_compile_traps("EVALUATE 'Product' ORDER BY 'Product'[SKU] DESC") == []

    # Route-by-shape normalization preserves restraint and routes query/patch/perf cleanly
    assert normalize_action_by_shape({"id": "Q1", "prompt": "Return table"}, "author", "DEFINE VAR x = 1 EVALUATE ROW(\"v\", x)", None) == "author_query"
    assert normalize_action_by_shape({"id": "P1", "prompt": "Fix", "baseline_measures": {"A": "1"}}, "fix", None, {"A": "2"}) == "patch_measures"
    assert normalize_action_by_shape({"id": "O1", "prompt": "Optimize slow measure", "baseline_dax": "SUMX(Sales, 1)"}, "fix", "SUM(Sales[Qty])", None) == "optimize"
    assert normalize_action_by_shape({"id": "R1", "prompt": "Fix", "baseline_dax": "1"}, "keep_baseline", None, None) == "keep_baseline"


def test_repl_reserved_repair_turns_fire_after_tool_budget_exhausted(monkeypatch) -> None:
    from dax_eval import repl_agent as ra

    responses = [
        '{"tool": "run_dax", "query": "EVALUATE ROW(\\"c\\", 1)"}',
        '{"action": "author", "dax": "TOPN(1, _t, [V] DESC)", "why": "first try"}',
        '{"action": "author", "dax": "SUM(\'Sales\'[Quantity])", "why": "fixed compile error"}',
    ]
    idx = {"i": 0}

    def fake_chat(**kwargs):
        r = responses[min(idx["i"], len(responses) - 1)]
        idx["i"] += 1
        return r, 10.0, 20

    def fake_exec_tool(q, **kwargs):
        return "Query succeeded in 10ms (1 rows): [c] | 1"

    def fake_probes(probes, **kwargs):
        return True, (("grand", ((("[v]", ("NUM", 42.0)),),)),), 15.0, False, False, ""

    monkeypatch.setattr(ra, "_chat_completion_with_usage", fake_chat)
    monkeypatch.setattr(ra, "execute_repl_tool_query", fake_exec_tool)
    monkeypatch.setattr(ra, "execute_candidate_probes", fake_probes)

    res = ra.run_repl_live(
        [{"id": "T1", "prompt": "Total qty", "measure_name": "Q", "measure_table": "Sales"}],
        schema_text="# Schema\n- Sales(Quantity)",
        base_url="http://127.0.0.1:8080",
        model="mock",
        workspace_id="w",
        dataset_id="d",
        n_trajectories=1,
        max_steps=2,
        max_tool_calls=1,
        max_repair_turns=2,
        skip_grading=True,
    )
    assert res["items_total"] == 1
    assert idx["i"] == 3, f"Expected reserved repair turn to fire after tool budget exhausted, got {idx['i']} calls"


def test_var_table_column_ref_and_calculatesummarize_traps() -> None:
    from dax_eval.checker import check_dax_compile_traps

    bad_var_ref = (
        "VAR _lineInvoices = CALCULATETABLE('SubscriptionUsage', REMOVEFILTERS('Plan'))\n"
        "RETURN COUNTROWS(VALUES(_lineInvoices[InvoiceId]))"
    )
    traps = check_dax_compile_traps(bad_var_ref)
    assert any("var_table_column_ref(_lineInvoices[InvoiceId])" in t for t in traps)

    good_var_iter = (
        "VAR _lineInvoices = CALCULATETABLE('SubscriptionUsage', REMOVEFILTERS('Plan'))\n"
        "RETURN COUNTROWS(FILTER(_lineInvoices, [InvoiceId] <> BLANK()))"
    )
    assert not any("var_table_column_ref" in t for t in check_dax_compile_traps(good_var_iter))

    bad_fn = "VAR _t = CALCULATESUMMARIZE('Sales', 'Sales'[StoreKey], REMOVEFILTERS('Store'))\nRETURN COUNTROWS(_t)"
    assert any("unresolved_dax_func(CALCULATESUMMARIZE)" in t for t in check_dax_compile_traps(bad_fn))


def test_enrich_engine_error_hints_table_and_scalar() -> None:
    from dax_eval.repl_agent import _enrich_engine_error_hint

    h_tbl = _enrich_engine_error_hint("Cannot find table '_lineInvoices'.")
    assert "VAR table variable" in h_tbl and "varName[Column]" in h_tbl

    h_sc = _enrich_engine_error_hint("A single value for column 'FiscalYear' in table 'Calendar' cannot be determined.")
    assert "SELECTEDVALUE" in h_sc and "row context" in h_sc


def test_crossfilter_direction_userrelationship_and_datesytd_traps() -> None:
    from dax_eval.checker import check_dax_compile_traps

    traps_cf = check_dax_compile_traps(
        "CALCULATE([Total Freight Spend], CROSSFILTER('Shipments'[DeliveryDate], 'Date'[Date], ONE))"
    )
    assert any("invalid_crossfilter_direction(ONE)" in t for t in traps_cf)
    assert not check_dax_compile_traps(
        "CALCULATE([Total Freight Spend], CROSSFILTER('Shipments'[DeliveryDate], 'Date'[Date], OneWay))"
    )

    traps_ur = check_dax_compile_traps(
        "CALCULATE([Total Freight Spend], USERRELATIONSHIP('Shipments'[DeliveryDate], 'Date'[Date]))"
    )
    assert any("unresolved_dax_func(USERRELATIONSHIP)" in t for t in traps_ur)

    traps_ytd = check_dax_compile_traps(
        "CALCULATE([Total Freight Spend], DATESYTD('Date'[Date], DATE(YEAR(MAX('Date'[Date])), 6, 30)))"
    )
    assert any("dynamic_datesytd_yearend" in t for t in traps_ytd)
    assert not check_dax_compile_traps(
        'CALCULATE([Total Freight Spend], DATESYTD(\'Date\'[Date], "6/30"))'
    )


def test_window_abs_zero_and_offset_blanks_traps() -> None:
    from dax_eval.checker import check_dax_compile_traps

    traps_win = check_dax_compile_traps(
        "WINDOW(0, ABS, 0, REL, ALLSELECTED('Date'[YearMonth]), ORDERBY('Date'[YearMonth], ASC))"
    )
    assert any("invalid_window_abs_zero" in t for t in traps_win)
    assert not check_dax_compile_traps(
        "WINDOW(1, ABS, 0, REL, ALLSELECTED('Date'[YearMonth]), ORDERBY('Date'[YearMonth], ASC))"
    )

    traps_off = check_dax_compile_traps(
        "OFFSET(-1, ALLSELECTED('Date'[YearMonth]), ORDERBY('Date'[YearMonth], ASC), PARTITIONBY('Date'[FiscalYear]))"
    )
    assert any("invalid_offset_blanks" in t for t in traps_off)
    assert not check_dax_compile_traps(
        "OFFSET(-1, ALLSELECTED('Date'[YearMonth]), ORDERBY('Date'[YearMonth], ASC), DEFAULT, PARTITIONBY('Date'[FiscalYear]))"
    )


def test_iterator_arity_summarize_min_arity_and_reserved_udf_param_traps() -> None:
    from dax_eval.checker import check_dax_compile_traps

    traps_sx = check_dax_compile_traps("SUMX('Sales', 'Sales'[Qty], 'Sales'[Price])")
    assert any("iterator_arity_error(SUMX)" in t for t in traps_sx)
    assert not check_dax_compile_traps("SUMX('Sales', 'Sales'[Qty] * 'Sales'[Price])")

    traps_sum = check_dax_compile_traps("COUNTROWS(SUMMARIZE('Sales'))")
    assert any("summarize_min_arity" in t for t in traps_sum)
    assert not check_dax_compile_traps("COUNTROWS(SUMMARIZE('Sales', 'Sales'[StoreKey]))")

    bad_udf = (
        "DEFINE\n"
        "    FUNCTION CreditedAUD = (net : NUMERIC VAL, weight : NUMERIC VAL) => net * weight\n"
        "EVALUATE ROW(\"X\", CreditedAUD(10, 0.5))"
    )
    traps_udf = check_dax_compile_traps(bad_udf)
    assert any("reserved_udf_param_name(CreditedAUD:weight)" in t for t in traps_udf)

    good_udf = (
        "DEFINE\n"
        "    FUNCTION CreditedAUD = (net : NUMERIC VAL, weightPct : NUMERIC VAL) => net * weightPct\n"
        "EVALUATE ROW(\"X\", CreditedAUD(10, 0.5))"
    )
    assert not check_dax_compile_traps(good_udf)




