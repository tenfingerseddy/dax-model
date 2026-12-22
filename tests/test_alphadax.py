"""Unit tests for AlphaDAX MBR-Exec execution clustering and deterministic invariants."""

from __future__ import annotations

from dax_eval.alphadax import (
    build_debate_messages,
    build_generic_probe_queries,
    build_spec_probe_planner_messages,
    build_studio_inspection_feedback,
    canonicalize_table,
    canonicalize_value,
    compile_spec_probe_queries,
    detect_probe_anomalies,
    format_execution_diff,
    infer_generic_probe_dims,
    parse_spec_probes,
    select_cross_family_mbr_winner,
    select_mbr_exec_winner,
)


def test_canonicalize_value_preserves_blank_vs_zero_and_inf() -> None:
    assert canonicalize_value(None) != canonicalize_value(0)
    assert canonicalize_value(None) == ("BLANK",)
    assert canonicalize_value(0) == ("NUM", 0.0)
    assert canonicalize_value(1.23451) == canonicalize_value(1.23454)
    assert canonicalize_value("Infinity")[0] == "INF_STR"


def test_mbr_exec_selects_largest_numeric_equivalence_cluster_and_breaks_ties_by_speed() -> None:
    sig_right = (("grand", canonicalize_table([{"[v]": 42.5}])),)
    sig_wrong1 = (("grand", canonicalize_table([{"[v]": 10.0}])),)
    sig_wrong2 = (("grand", canonicalize_table([{"[v]": 99.0}])),)

    cands = [
        {"action": "author", "dax": "WRONG1", "compiled": True, "sig": sig_wrong1, "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        {"action": "author", "dax": "RIGHT_SLOW", "compiled": True, "sig": sig_right, "engine_ms": 800.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        {"action": "author", "dax": "WRONG2", "compiled": True, "sig": sig_wrong2, "engine_ms": 40.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        {"action": "author", "dax": "RIGHT_FAST", "compiled": True, "sig": sig_right, "engine_ms": 120.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
    ]
    winner = select_mbr_exec_winner(cands)
    assert winner["dax"] == "RIGHT_FAST"
    assert "exec_cluster(2/4" in winner["mbr_reason"]


def test_mbr_exec_penalizes_infinity_and_boosts_deterministic_baseline_parity() -> None:
    sig_base = (("grand", canonicalize_table([{"[v]": 100.0}])),)
    sig_inf = (("grand", canonicalize_table([{"[v]": "Infinity"}])),)

    # Infinity cluster should lose to a clean numeric candidate
    w1 = select_mbr_exec_winner([
        {"action": "author", "dax": "BAD_DIV", "compiled": True, "sig": sig_inf, "engine_ms": 10.0, "antipatterns": 0, "has_inf_nan": True, "all_blank": False},
        {"action": "author", "dax": "GOOD_DIVIDE", "compiled": True, "sig": sig_base, "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
    ])
    assert w1["dax"] == "GOOD_DIVIDE"

    # When compiled fixes match unmodified baseline across all slices, keep_baseline wins deterministically
    w2 = select_mbr_exec_winner(
        [
            {"action": "fix", "dax": "SAME_AS_BASE_1", "compiled": True, "sig": sig_base, "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "fix", "dax": "SAME_AS_BASE_2", "compiled": True, "sig": sig_base, "engine_ms": 60.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "keep_baseline", "dax": None, "compiled": True, "sig": None, "engine_ms": 0.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
        baseline_sig=sig_base,
        has_baseline=True,
        is_perf_task=False,
    )
    assert w2["action"] == "keep_baseline"


def test_infer_generic_probe_dims_extracts_distinct_table_columns() -> None:
    md = "### Date\n- Year\n- FiscalYear\n- YearMonth\n### Subcategory\n- Category\n### Store\n- Region\n"
    dims = infer_generic_probe_dims(md)
    assert dims == [("Date", "FiscalYear"), ("Subcategory", "Category"), ("Store", "Region")]


def test_mbr_exec_prefers_fix_over_author_when_baseline_present() -> None:
    sig = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 42.0}])),)
    winner = select_mbr_exec_winner(
        [
            {"action": "author", "dax": "FAST_WRONG_ACT", "compiled": True, "sig": sig, "engine_ms": 10.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "fix", "dax": "SLOWER_FIX_ACT", "compiled": True, "sig": sig, "engine_ms": 200.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
        has_baseline=True,
    )
    assert winner["action"] == "fix"
    assert winner["dax"] == "SLOWER_FIX_ACT"


def test_detect_probe_anomalies_flags_empty_zero_and_baseline_parity() -> None:
    sig = (
        (
            "union5",
            canonicalize_table([
                {"[slice]": "grand", "[k]": "ALL", "[v]": 100.0},
                {"[slice]": "dim0", "[k]": "FY2025", "[v]": 100.0},
                {"[slice]": "dim1", "[k]": "Hardware", "[v]": 100.0},
                {"[slice]": "empty", "[k]": "NONE", "[v]": 0.0},
            ]),
        ),
    )
    flags = detect_probe_anomalies(sig, has_baseline=True, baseline_sig=sig)
    assert any("EXACT SAME numbers as the unmodified baseline" in f for f in flags)
    assert any("Empty filter slice returned 0" in f for f in flags)
    assert any("EXACT SAME constant value" in f for f in flags)
    fb = build_studio_inspection_feedback("fix", sig, flags)
    assert "Live Tabular Engine output" in fb
    assert "FY2025" in fb


def test_cross_family_mbr_winner_prefers_independent_family_agreement() -> None:
    sig_right = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 77.5}])),)
    sig_corr = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 12.0}])),)
    # Model A has 3 correlated wrong samples, 1 right; Model B has 1 right agreeing with A's 1 right!
    winner = select_cross_family_mbr_winner({
        "qwen4": [
            {"action": "author", "dax": "W1", "compiled": True, "sig": sig_corr, "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "author", "dax": "W2", "compiled": True, "sig": sig_corr, "engine_ms": 55.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "author", "dax": "W3", "compiled": True, "sig": sig_corr, "engine_ms": 60.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "author", "dax": "RIGHT_A", "compiled": True, "sig": sig_right, "engine_ms": 80.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
        "gpt-oss-120b": [
            {"action": "author", "dax": "RIGHT_B", "compiled": True, "sig": sig_right, "engine_ms": 70.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
    })
    assert winner["dax"] == "RIGHT_B"
    assert "fams=2" in winner["mbr_reason"]


def test_execution_diff_and_debate_messages_highlight_disagreements() -> None:
    sig_a = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}, {"[slice]": "empty", "[k]": "NONE", "[v]": None}])),)
    sig_b = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}, {"[slice]": "empty", "[k]": "NONE", "[v]": 0.0}])),)
    diff = format_execution_diff(sig_a, sig_b)
    assert "empty|NONE" in diff
    assert "BLANK" in diff and "0.0" in diff
    msgs = build_debate_messages(
        {"id": "T1", "prompt": "Total qty", "expect_action": "author"},
        "# Schema\nSales(Quantity)",
        {"action": "author", "dax": "SUM(Sales[Quantity])", "compiled": True, "sig": sig_a},
        {"action": "author", "dax": "SUM(Sales[Quantity]) + 0", "compiled": True, "sig": sig_b},
    )
    assert len(msgs) == 2
    assert "Option A" in msgs[1]["content"] and "Option B" in msgs[1]["content"]
    assert "empty|NONE" in msgs[1]["content"]


def test_studio_feedback_and_mbr_block_keep_baseline_without_baseline() -> None:
    sig = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 10.0}])),)
    fb_no_base = build_studio_inspection_feedback("author", sig, [], has_baseline=False)
    assert "NEVER use keep_baseline" in fb_no_base
    # Impossible keep_baseline votes must not beat a compiled author candidate when has_baseline=False
    w = select_mbr_exec_winner(
        [
            {"action": "keep_baseline", "dax": None, "compiled": True, "sig": None, "engine_ms": 0.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "keep_baseline", "dax": None, "compiled": True, "sig": None, "engine_ms": 0.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "author", "dax": "SUM(Sales[Quantity])", "compiled": True, "sig": sig, "engine_ms": 50.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
        has_baseline=False,
    )
    assert w["action"] == "author"


def test_detect_probe_anomalies_flags_antipatterns_even_on_non_perf_tasks() -> None:
    sig = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 10.0}])),)
    flags = detect_probe_anomalies(sig, antipatterns=1, is_perf_task=False)
    assert any("Performance anti-pattern detected" in f for f in flags)


def test_generic_probe_includes_baseline_and_candidate_udfs_on_single_measure() -> None:
    item = {
        "id": "V2-UDF-01",
        "measure_name": "Net Margin %",
        "baseline_functions": {"SafeDiv": "(a, b) => DIVIDE(a, b)"},
    }
    probes = build_generic_probe_queries(
        item, "author", "SafeDiv([Net], [Gross])", None, {"Clamp": "(x) => MAX(0, x)"}, [("Date", "FiscalYear")]
    )
    assert len(probes) == 1
    q = probes[0][1]
    assert "FUNCTION SafeDiv = (a, b) => DIVIDE(a, b)" in q
    assert "FUNCTION Clamp = (x) => MAX(0, x)" in q
    assert "MEASURE 'Sales'[Net Margin %] = SafeDiv([Net], [Gross])" in q


def test_spec_probe_planner_parser_enforces_readonly_safety_and_wraps_candidate() -> None:
    msgs = build_spec_probe_planner_messages(
        {"id": "T1", "measure_name": "Share %", "prompt": "Compute ALLSELECTED share across categories."},
        "# Schema\nSubcategory(Category)",
    )
    assert len(msgs) == 2 and "[Share %]" in msgs[1]["content"]

    raw = '''<think>Plan two probes.</think>
```json
{"probes": [
  {"name": "multi_cat", "evaluate": "EVALUATE CALCULATETABLE(SUMMARIZECOLUMNS('Subcategory'[Category], \\"V\\", [Share %]), TREATAS({\\"Bikes\\", \\"Clothes\\"}, 'Subcategory'[Category]))"},
  {"name": "bad_ddl", "evaluate": "DEFINE MEASURE 'Sales'[X] = 1 EVALUATE ROW(\\"v\\", [X])"},
  {"name": "bad_parens", "evaluate": "EVALUATE ROW(\\"v\\", [Share %]"},
  {"name": "empty_test", "evaluate": "EVALUATE ROW(\\"v\\", CALCULATE([Share %], FILTER(VALUES('Subcategory'[Category]), FALSE())))"}
]}
```'''
    parsed = parse_spec_probes(raw, max_probes=2)
    assert [p[0] for p in parsed] == ["spec_multi_cat", "spec_empty_test"]
    wrapped = compile_spec_probe_queries(
        {"id": "T1", "measure_name": "Share %"}, "author", "DIVIDE([Net], CALCULATE([Net], ALLSELECTED('Subcategory')))", None, None, parsed
    )
    assert len(wrapped) == 2
    assert wrapped[0][1].startswith("DEFINE\nMEASURE 'Sales'[Share %] = DIVIDE(")
    assert "TREATAS(" in wrapped[0][1]


def test_patch_measures_generic_probe_includes_define_and_functions() -> None:
    item = {
        "id": "V2-PATCH-01",
        "baseline_measures": {"Base": "SUM(Sales[Qty])"},
        "baseline_functions": {"SafeDiv": "(a, b) => DIVIDE(a, b)"},
    }
    probes = build_generic_probe_queries(
        item,
        "patch_measures",
        None,
        {"Rate": "SafeDiv([Base], 10)"},
        None,
        [("Date", "FiscalYear")],
    )
    assert probes and probes[0][1].startswith("DEFINE\nFUNCTION SafeDiv =")
    assert "MEASURE 'Sales'[Rate] =" in probes[0][1]


def test_mbr_exec_rejects_baseline_only_actions_when_no_baseline_given() -> None:
    sig_fix = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 1.0}])),)
    sig_auth = (("union5", canonicalize_table([{"[slice]": "grand", "[k]": "ALL", "[v]": 2.0}])),)
    w = select_mbr_exec_winner(
        [
            {"action": "fix", "dax": "WRONG_ACT_FAST", "compiled": True, "sig": sig_fix, "engine_ms": 10.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
            {"action": "author", "dax": "RIGHT_ACT_SLOW", "compiled": True, "sig": sig_auth, "engine_ms": 500.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False},
        ],
        has_baseline=False,
    )
    assert w["action"] == "author"
    assert w["dax"] == "RIGHT_ACT_SLOW"


def test_bracket_dot_trap_and_correlated_earlier_antipattern() -> None:
    from dax_eval.checker import check_dax_compile_traps, count_antipatterns

    traps = check_dax_compile_traps('SELECTCOLUMNS(T, "Region", [Store].[Region])')
    assert any("bracket_dot_column_ref" in t for t in traps)

    clean_traps = check_dax_compile_traps("SELECTCOLUMNS(T, \"Region\", 'Store'[Region])")
    assert not any("bracket_dot_column_ref" in t for t in clean_traps)

    ap = count_antipatterns(
        "ADDCOLUMNS(G, \"@Days\", COUNTROWS(FILTER(__custDay, 'Sales'[CustomerKey] = EARLIER('Sales'[CustomerKey]))))"
    )
    assert ap["correlated_earlier_filter"] == 1


def test_orderby_table_arg_and_udf_arity_preflight_zero_fp_on_hard_v2() -> None:
    import json
    from pathlib import Path
    from dax_eval.checker import check_dax_compile_traps, check_udf_arities

    # Catch VAR Sorted = ORDERBY(TableVar, [Col], ASC) while allowing window ORDERBY([Col], ASC)
    bad_q = "EVALUATE VAR Sorted = ORDERBY(WithSortKeys, [RegionSort], ASC) RETURN Sorted"
    assert any("orderby_table_arg" in t for t in check_dax_compile_traps(bad_q))
    good_q = "EVALUATE WINDOW(1, ABS, 3, ABS, SUMMARIZE('Sales', 'Store'[Region]), ORDERBY('Store'[Region], ASC))"
    assert not any("orderby_table_arg" in t for t in check_dax_compile_traps(good_q))

    # Catch UDF arity mismatch from baseline_functions and inline DEFINE FUNCTION
    base_fns = {"FxConvert": "(amount : DOUBLE VAL, ccy : STRING VAL) => amount * 1.5"}
    assert any("udf_arity_mismatch(FxConvert)" in t for t in check_udf_arities("FxConvert(100, \"USD\", DATE(2025,1,1))", baseline_functions=base_fns))
    assert not check_udf_arities("FxConvert(100, \"USD\")", baseline_functions=base_fns)
    inline_bad = "DEFINE FUNCTION AddTwo = (a : NUMERIC, b : NUMERIC) => a + b EVALUATE ROW(\"x\", AddTwo(1))"
    assert any("udf_arity_mismatch(AddTwo)" in t for t in check_udf_arities(inline_bad))

    # Verify zero false positives across all 18 Hard v2 gold benchmarks (including 6 UDFs + inline DEFINE FUNCTIONs)
    v2 = json.loads(Path("benchmarks/hard/dax_bench_hard_v2.json").read_text(encoding="utf-8"))
    for it in v2["items"]:
        bfns = it.get("baseline_functions") or {}
        gfns = it.get("gold_functions") or {}
        if it.get("gold_dax"):
            assert check_udf_arities(it["gold_dax"], baseline_functions=bfns, candidate_functions=gfns) == [], it["id"]
        for mn, mv in (it.get("gold_measures") or {}).items():
            assert check_udf_arities(mv, baseline_functions=bfns, candidate_functions=gfns) == [], f"{it['id']}:{mn}"
