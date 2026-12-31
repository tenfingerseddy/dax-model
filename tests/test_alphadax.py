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
    format_probe_preview,
    infer_generic_probe_dims,
    is_perf_prompt,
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


def test_five_opus_audit_harness_fixes(monkeypatch) -> None:
    import json
    import dax_eval.alphadax as A

    # 1. is_perf_prompt catches all 3 Hard v2 speed tasks and 0 keep_baseline tasks
    assert is_perf_prompt("Speed up the order consistency score.")
    assert is_perf_prompt("Performance incident: measure times out on Region x Category matrices.")
    assert not is_perf_prompt("Code review audit: An automated DAX linter flagged 3 warnings on existing measure.")

    # 2. format_probe_preview keeps grand, empty, AND spec_* probes visible even when dims have 18+ rows
    rows_many = [{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}]
    rows_many += [{"[slice]": f"dim{d}", "[k]": f"m{d}{j}", "[v]": 100.0 + j + d} for d in range(3) for j in range(6)]
    rows_many.append({"[slice]": "empty", "[k]": "NONE", "[v]": None})
    sig_with_spec = (
        ("union5", canonicalize_table(rows_many)),
        ("spec_edge", canonicalize_table([{"[x]": 12345.0}])),
    )
    pv = format_probe_preview(sig_with_spec)
    assert "12345" in pv and "NONE" in pv and "ALL" in pv

    # 3. One transiently dropped spec probe must not split identical candidates into separate clusters
    s1 = (("union5", (("grand", 1),)), ("spec_a", (("x", 2),)))
    s2 = (("union5", (("grand", 1),)),)
    c1 = {"action": "author", "dax": "A", "measures": None, "compiled": True, "sig": s1, "engine_ms": 10.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False}
    c2 = {"action": "author", "dax": "B", "measures": None, "compiled": True, "sig": s2, "engine_ms": 20.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False}
    w_drop = select_mbr_exec_winner([c1, c2])
    assert "exec_cluster(2/2,clusters=1)" in w_drop["mbr_reason"]

    # 4 & 5. Live loop runs studio inspection AFTER compile repair (attempt > 0) AND never lets a broken rewrite overwrite a compiled draft
    seen: list[str] = []
    graded: list[tuple[str, str | None]] = []
    good = "CALCULATE(SUM('Sales'[Quantity]))"
    bad = "CALCULATE(SUM('Sales'[Nope]))"
    item = {"id": "T-FIX", "prompt": "Compute quantity", "measure_name": "Qty", "expect_action": "author"}

    def fake_exec(w, d, q, access_token=None):
        if "Nope" in q:
            raise RuntimeError("Column Nope not found")
        return [{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0

    def fake_grade(it, act, dax, **kw):
        graded.append((act, dax))
        return {"id": it["id"], "passed": True, "family": "x", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"}

    monkeypatch.setattr(A, "execute_dax", fake_exec)
    monkeypatch.setattr(A, "grade_hard_item", fake_grade)
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})

    # Case A: compile error on attempt 0 -> compiles on attempt 1 -> MUST receive Studio inspection on attempt 2!
    script_a = iter([
        json.dumps({"action": "author", "dax": bad, "why": "draft1"}),
        json.dumps({"action": "author", "dax": good, "why": "fixed"}),
        json.dumps({"action": "author", "dax": good, "why": "inspected"}),
    ])
    monkeypatch.setattr(A, "_chat_completion_with_usage", lambda **kw: (seen.append(kw["messages"][-1]["content"]) or next(script_a), 1.0, 1))
    A.run_alphadax_live([item], schema_text="### Date\n- FiscalYear\n", base_url="x", model="m", workspace_id="w", dataset_id="d", n_samples=1, repair_turns=2, studio_inspect=True, prune_context=False)
    assert any("compiled cleanly" in s for s in seen)
    assert graded[-1] == ("author", good)

    # Case B: compiles on attempt 0 -> breaks after inspection on attempt 1 & 2 -> MUST retain compiled attempt 0!
    seen.clear()
    graded.clear()
    script_b = iter([
        json.dumps({"action": "author", "dax": good, "why": "draft1"}),
        json.dumps({"action": "author", "dax": bad, "why": "broke1"}),
        json.dumps({"action": "author", "dax": bad, "why": "broke2"}),
    ])
    monkeypatch.setattr(A, "_chat_completion_with_usage", lambda **kw: (seen.append(kw["messages"][-1]["content"]) or next(script_b), 1.0, 1))
    out_b = A.run_alphadax_live([item], schema_text="### Date\n- FiscalYear\n", base_url="x", model="m", workspace_id="w", dataset_id="d", n_samples=1, repair_turns=2, studio_inspect=True, prune_context=False)
    assert out_b["records"][0]["candidates_compiled"] == 1
    assert graded[-1] == ("author", good)


def test_udf_guide_and_blind_diff_judge() -> None:
    from dax_eval.alphadax import (
        build_diff_judge_messages,
        extract_smallest_disagreement,
        parse_diff_judge_choice,
    )
    from dax_eval.hard_runner import build_hard_messages

    item = {"id": "T-UDF", "prompt": "Compute ratio", "measure_name": "Ratio"}
    msgs_off = build_hard_messages(item, "Table Sales: 'Sales'[Qty]", udf_guide=False)
    msgs_on = build_hard_messages(item, "Table Sales: 'Sales'[Qty]", udf_guide=True)
    assert "DEFINE" not in msgs_off[0]["content"] or "2026 DAX User-Defined Functions" not in msgs_off[0]["content"]
    assert "2026 DAX User-Defined Functions" in msgs_on[0]["content"]
    assert "NUMERIC VAL" in msgs_on[0]["content"]

    sig_a = (
        ("union5", canonicalize_table([
            {"[slice]": "dim0", "[k]": "North", "[v]": 10.0},
            {"[slice]": "grand", "[k]": "ALL", "[v]": 100.0},
        ])),
    )
    sig_b = (
        ("union5", canonicalize_table([
            {"[slice]": "dim0", "[k]": "North", "[v]": 12.0},
            {"[slice]": "grand", "[k]": "ALL", "[v]": 120.0},
        ])),
    )
    assert extract_smallest_disagreement(sig_a, sig_a) is None
    dis = extract_smallest_disagreement(sig_a, sig_b)
    assert dis is not None
    assert "grand" in dis[0].lower() and dis[1] != dis[2]

    ca = {"action": "author", "dax": "SUM('Sales'[Qty])"}
    cb = {"action": "author", "dax": "AVERAGEX('Sales', 'Sales'[Qty])"}
    jmsgs = build_diff_judge_messages(item, "Table Sales: 'Sales'[Qty]", ca, cb, dis, prune_context=False)
    assert "Candidate A" in jmsgs[1]["content"] and "Candidate B" in jmsgs[1]["content"]
    assert dis[0] in jmsgs[1]["content"]
    assert parse_diff_judge_choice('<think>B is wrong</think>{"choice": "A", "why": "sum matches"}') == "A"
    assert parse_diff_judge_choice('{"choice":"b","why":"ok"}') == "B"
    assert parse_diff_judge_choice("no decision") is None


def test_stepwise_author_query_composition_and_live_flow(monkeypatch) -> None:
    import json
    import dax_eval.alphadax as A

    q_item = {"id": "V2-Q-TEST", "prompt": "Write a DAX query with DEFINE FUNCTION and return a result table by Region."}
    m_item = {"id": "V1-M-TEST", "prompt": "Write a DAX measure for total sales.", "measure_name": "Total Sales"}
    assert A.is_query_prompt(q_item)
    assert not A.is_query_prompt(m_item)

    def_blk = "DEFINE\n  FUNCTION DoubleIt = (x : NUMERIC VAL) => x * 2"
    ev_blk = 'EVALUATE ROW("v", DoubleIt(5))'
    stitched = A.compose_stepwise_dax_query(def_blk, ev_blk)
    assert stitched.startswith("DEFINE\n") and "EVALUATE ROW" in stitched
    # Already-complete DEFINE...EVALUATE passes through without duplicate DEFINE
    assert A.compose_stepwise_dax_query(def_blk, stitched).count("DEFINE") == 1
    assert A.compose_stepwise_dax_query("DEFINE", ev_blk) == ev_blk
    assert A.parse_stepwise_define('{"define": "DEFINE", "why": "none"}') == ""
    assert A.parse_stepwise_define('<think>ok</think>{"define": "DEFINE\\n  FUNCTION F = (x) => x", "why": "plan"}').startswith("DEFINE")

    # Mocked 2-stage live flow: Stage 1 compiles DEFINE helpers -> Stage 2 emits EVALUATE -> stitched & graded!
    exec_queries: list[str] = []
    graded: list[tuple[str, str | None]] = []

    def fake_exec(w, d, q, access_token=None):
        exec_queries.append(q)
        return [{"[v]": 10.0}], 1.0

    def fake_grade(it, act, dax, **kw):
        graded.append((act, dax))
        return {"id": it["id"], "passed": True, "family": "q", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"}

    script = iter([
        json.dumps({"define": def_blk, "why": "stage1 helper"}),
        json.dumps({"action": "author_query", "dax": ev_blk, "why": "stage2 evaluate"}),
    ])
    monkeypatch.setattr(A, "execute_dax", fake_exec)
    monkeypatch.setattr(A, "grade_hard_item", fake_grade)
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})
    monkeypatch.setattr(A, "_chat_completion_with_usage", lambda **kw: (next(script), 1.0, 10))

    A.run_alphadax_live(
        [q_item],
        schema_text="### Date\n- FiscalYear\n",
        base_url="x",
        model="m",
        workspace_id="w",
        dataset_id="d",
        n_samples=1,
        repair_turns=0,
        prune_context=False,
        stepwise_query=True,
    )
    assert any('EVALUATE ROW("__ok", 1)' in q for q in exec_queries)
    assert graded[-1][0] == "author_query"
    assert "FUNCTION DoubleIt" in (graded[-1][1] or "") and "EVALUATE ROW" in (graded[-1][1] or "")


def test_build_generic_probe_queries_accepts_v1_list_baseline_measures() -> None:
    """Hard v1 items like FABLE-03 store baseline_measures as list[{name, dax}]; probing must handle both formats."""
    from dax_eval.alphadax import build_generic_probe_queries

    item_v1 = {
        "id": "FABLE-03",
        "measure_table": "Sales",
        "baseline_measures": [
            {"name": "Avg List Price", "dax": "AVERAGE('Product'[ListPrice])"},
            {"name": "Avg Selling Price", "dax": "DIVIDE([Net Sales], [Total Units])"},
        ],
    }
    probes = build_generic_probe_queries(
        item_v1,
        action="patch_measures",
        dax=None,
        measures={"Avg Selling Price": "DIVIDE([Net Sales], SUM('Sales'[Quantity]))"},
        functions=None,
        schema_dims=[("Store", "Region")],
    )
    assert probes
    assert "MEASURE 'Sales'[Avg List Price]" in probes[0][1]
    assert "MEASURE 'Sales'[Avg Selling Price]" in probes[0][1]


def test_selective_studio_skips_clean_non_baseline_measure(monkeypatch) -> None:
    """--selective-studio must skip Studio rewrite on anomaly-free non-baseline measures but inspect baseline tasks."""
    import json
    import dax_eval.alphadax as A

    clean_item = {"id": "T-CLEAN", "prompt": "Write total sales", "measure_name": "M1", "measure_table": "Sales"}
    base_item = {"id": "T-BASE", "prompt": "Fix measure", "measure_name": "M2", "measure_table": "Sales", "baseline_dax": "SUM('Sales'[Qty])"}
    good = "SUM('Sales'[Amount])"
    seen: list[str] = []

    monkeypatch.setattr(A, "execute_dax", lambda w, d, q, access_token=None: ([{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0))
    monkeypatch.setattr(A, "grade_hard_item", lambda it, act, dax, **kw: {"id": it["id"], "passed": True, "family": "x", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"})
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})
    monkeypatch.setattr(A, "_chat_completion_with_usage", lambda **kw: (seen.append(kw["messages"][-1]["content"]) or json.dumps({"action": "author", "dax": good, "why": "ok"}), 1.0, 1))

    A.run_alphadax_live([clean_item], schema_text="### Date\n- FiscalYear\n", base_url="x", model="m", workspace_id="w", dataset_id="d", n_samples=1, repair_turns=2, selective_studio=True, prune_context=False)
    assert not any("compiled cleanly" in s for s in seen)

    seen.clear()
    A.run_alphadax_live([base_item], schema_text="### Date\n- FiscalYear\n", base_url="x", model="m", workspace_id="w", dataset_id="d", n_samples=1, repair_turns=2, selective_studio=True, prune_context=False)
    assert any("compiled cleanly" in s for s in seen)


def test_alphadax_shares_all_hard_runner_perf_antipattern_keys() -> None:
    """AlphaDAX must share the exact 8-key hard_runner.PERF_ANTIPATTERN_KEYS set (no stale/missing keys)."""
    from dax_eval.alphadax import PERF_ANTIPATTERN_KEYS as ALPHADAX_PERF_KEYS
    from dax_eval.hard_runner import PERF_ANTIPATTERN_KEYS as HARD_PERF_KEYS

    assert ALPHADAX_PERF_KEYS == set(HARD_PERF_KEYS)
    for k in (
        "full_table_filter",
        "countrows_filter",
        "all_bare_table_in_calc",
        "iterator_callback",
        "scalar_var_in_calculate",
        "repeated_time_calc",
    ):
        assert k in ALPHADAX_PERF_KEYS


def test_optimize_perf_baseline_parity_anomaly_and_mbr_selection() -> None:
    """optimize_perf must flag baseline value divergence and rank exact-parity clean rewrites above wrong-value rewrites."""
    from dax_eval.alphadax import detect_probe_anomalies, select_mbr_exec_winner

    base_sig = (("generic", ((("[slice]", ("STR", "grand")), ("[k]", ("STR", "ALL")), ("[v]", ("NUM", 100.0))),)),)
    wrong_sig = (("generic", ((("[slice]", ("STR", "grand")), ("[k]", ("STR", "ALL")), ("[v]", ("NUM", 95.0))),)),)

    anoms = detect_probe_anomalies(
        wrong_sig,
        is_perf_task=True,
        has_baseline=True,
        baseline_sig=base_sig,
    )
    assert any("optimize_perf_baseline_mismatch" in a for a in anoms), anoms
    assert detect_probe_anomalies(base_sig, is_perf_task=True, has_baseline=True, baseline_sig=base_sig) == []

    # Even with 2 faster wrong-value drafts vs 1 clean exact-parity draft, MBR must pick the exact-parity draft!
    c_wrong_1 = {"action": "optimize", "dax": "SUM('Sales'[A])", "measures": None, "functions": None, "why": "w1", "compiled": True, "sig": wrong_sig, "engine_ms": 10.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False, "raw": ""}
    c_wrong_2 = {"action": "optimize", "dax": "SUM('Sales'[B])", "measures": None, "functions": None, "why": "w2", "compiled": True, "sig": wrong_sig, "engine_ms": 12.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False, "raw": ""}
    c_exact = {"action": "optimize", "dax": "CALCULATE([Sales], KEEPFILTERS('P'[C]=\"X\"))", "measures": None, "functions": None, "why": "ok", "compiled": True, "sig": base_sig, "engine_ms": 20.0, "antipatterns": 0, "has_inf_nan": False, "all_blank": False, "raw": ""}
    win = select_mbr_exec_winner([c_wrong_1, c_wrong_2, c_exact], baseline_sig=base_sig, has_baseline=True, is_perf_task=True)
    assert win["why"] == "ok"


def test_build_stepwise_define_probe_invokes_defined_measures() -> None:
    """Stage-1 DEFINE probe must evaluate every defined MEASURE helper instead of bare EVALUATE ROW("__ok", 1)."""
    from dax_eval.alphadax import build_stepwise_define_probe

    def_with_measures = (
        "DEFINE\n"
        "FUNCTION SafeRatio = (a: DOUBLE, b: DOUBLE) => DIVIDE(a, b)\n"
        "MEASURE 'Sales'[Helper A] = SUM('Sales'[Amount])\n"
        "MEASURE 'Sales'[Helper B] = SafeRatio([Helper A], 10)"
    )
    q = build_stepwise_define_probe(def_with_measures)
    assert '"__ok", 1' in q
    assert '"__m0", [Helper A]' in q
    assert '"__m1", [Helper B]' in q

    # Function-only DEFINE block still falls back cleanly to EVALUATE ROW("__ok", 1)
    q_fn = build_stepwise_define_probe("DEFINE\nFUNCTION DoubleIt = (x: DOUBLE) => x * 2")
    assert 'EVALUATE ROW("__ok", 1)' in q_fn


def test_split_turn_llguidance_wired_into_stepwise_and_diff_judge(monkeypatch) -> None:
    """When --llguidance split_json is enabled, stepwise Stage-1 and diff_judge must pass split_turn_grammar."""
    import json
    import dax_eval.alphadax as A

    q_item = {"id": "V2-Q-SPLIT", "prompt": "Write a DAX query with DEFINE FUNCTION and return a result table."}
    seen_grammars: list[str | None] = []
    calls = iter([
        json.dumps({"define": "DEFINE\nFUNCTION F = (x: DOUBLE) => x * 2", "why": "helper"}),
        json.dumps({"action": "author_query", "dax": 'EVALUATE ROW("v", F(1))', "why": "cand1"}),
        json.dumps({"action": "author_query", "dax": 'EVALUATE ROW("v", F(2))', "why": "cand2"}),
        json.dumps({"choice": "A", "why": "exact"}),
    ])

    def fake_chat(**kw):
        seen_grammars.append(kw.get("split_turn_grammar"))
        return next(calls), 1.0, 10

    def fake_exec(w, d, q, access_token=None):
        if "F(2)" in q:
            return [{"[v]": 4.0}], 1.0
        return [{"[v]": 2.0}], 1.0

    monkeypatch.setattr(A, "_chat_completion_with_usage", fake_chat)
    monkeypatch.setattr(A, "execute_dax", fake_exec)
    monkeypatch.setattr(A, "grade_hard_item", lambda it, act, dax, **kw: {"id": it["id"], "passed": True, "family": "x", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"})
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})

    A.run_alphadax_live(
        [q_item],
        schema_text="### Sales\n- Amount\n",
        base_url="x",
        model="m",
        workspace_id="w",
        dataset_id="d",
        n_samples=2,
        repair_turns=0,
        stepwise_query=True,
        diff_judge=True,
        llguidance="split_json",
        prune_context=False,
    )
    assert len(seen_grammars) == 4
    assert seen_grammars[0] and seen_grammars[0].startswith("%llguidance {}") and "define" in seen_grammars[0]
    assert seen_grammars[3] and seen_grammars[3].startswith("%llguidance {}") and "choice" in seen_grammars[3]


def test_strip_think_for_history_prevents_multi_turn_context_overflow() -> None:
    """Multi-turn repair/inspect history must strip <think>...</think> blocks while preserving JSON."""
    from dax_eval.runner import strip_think_for_history

    raw = '<think>\n5000 tokens of long reasoning\n</think>\n{"action": "author", "dax": "SUM(Sales[Amt])", "why": "ok"}'
    stripped = strip_think_for_history(raw)
    assert "<think>" not in stripped and "</think>" not in stripped
    assert stripped == '{"action": "author", "dax": "SUM(Sales[Amt])", "why": "ok"}'
    # Fallback when output has only a think block
    only_think = "<think>unfinished</think>"
    assert strip_think_for_history(only_think) == only_think


def test_alphadax_normalizes_fix_to_optimize_on_perf_tasks(monkeypatch) -> None:
    """AlphaDAX must normalize drifted action='fix' -> 'optimize' on performance optimization prompts."""
    import json
    import dax_eval.alphadax as A

    perf_item = {
        "id": "T-PERF-NORM",
        "prompt": "Optimize this slow VertiPaq measure for performance without changing values.",
        "measure_name": "FastSales",
        "measure_table": "Sales",
        "baseline_dax": "SUMX(FILTER(Sales, Sales[Qty] > 0), Sales[Amount])",
    }
    graded_actions: list[str] = []

    monkeypatch.setattr(A, "execute_dax", lambda w, d, q, access_token=None: ([{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0))
    monkeypatch.setattr(
        A,
        "grade_hard_item",
        lambda it, act, dax, **kw: graded_actions.append(act) or {"id": it["id"], "passed": True, "family": "x", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"},
    )
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})
    monkeypatch.setattr(
        A,
        "_chat_completion_with_usage",
        lambda **kw: (json.dumps({"action": "fix", "dax": "CALCULATE(SUM('Sales'[Amount]), 'Sales'[Qty] > 0)", "why": "faster"}), 1.0, 10),
    )

    A.run_alphadax_live(
        [perf_item],
        schema_text="### Sales\n- Amount\n- Qty\n",
        base_url="x",
        model="m",
        workspace_id="w",
        dataset_id="d",
        n_samples=1,
        repair_turns=0,
        prune_context=False,
    )
    assert graded_actions == ["optimize"]


def test_diff_judge_skipped_on_optimize_perf_with_baseline_oracle(monkeypatch) -> None:
    """Blind diff_judge must not override MBR's baseline-parity + zero-antipattern oracle on optimize_perf."""
    import json
    import dax_eval.alphadax as A

    perf_item = {
        "id": "T-PERF-NOJUDGE",
        "prompt": "Optimize this slow VertiPaq measure for performance without changing values.",
        "measure_name": "FastSales",
        "measure_table": "Sales",
        "baseline_dax": "SUMX(FILTER(Sales, Sales[Qty] > 0), Sales[Amount])",
    }
    calls = iter([
        json.dumps({"action": "optimize", "dax": "SUMX(FILTER(Sales, Sales[Qty] > 0), Sales[Amount])", "why": "slow_copy"}),
        json.dumps({"action": "optimize", "dax": "CALCULATE(SUM('Sales'[Amount]), 'Sales'[Qty] > 0)", "why": "fast_clean"}),
        # If diff_judge erroneously ran, it would consume this 3rd call and pick the bad candidate:
        json.dumps({"choice": "A", "why": "wrong_override"}),
    ])
    llm_calls = 0
    graded_dax: list[str | None] = []

    def fake_chat(**kw):
        nonlocal llm_calls
        llm_calls += 1
        return next(calls), 1.0, 10

    def fake_exec(w, d, q, access_token=None):
        if "KEEPFILTERS" in q or "CALCULATE(SUM('Sales'[Amount])" in q:
            return [{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0
        if "SUMX(FILTER" in q:
            # Baseline returns 100.0; pretend slow copy drifted to 99.0 only on non-baseline if needed,
            # or both match baseline 100.0 and differ in antipatterns (0 vs >0):
            return [{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0
        return [{"[slice]": "grand", "[k]": "ALL", "[v]": 100.0}], 1.0

    monkeypatch.setattr(A, "_chat_completion_with_usage", fake_chat)
    monkeypatch.setattr(A, "execute_dax", fake_exec)
    monkeypatch.setattr(
        A,
        "grade_hard_item",
        lambda it, act, dax, **kw: graded_dax.append(dax) or {"id": it["id"], "passed": True, "family": "x", "tier": "hard", "gate1_syntax": True, "gate2_engine": True, "gate3_quality": True, "engine_ms": 1.0, "reason": "ok"},
    )
    monkeypatch.setattr(A, "summarize_hard_results", lambda recs, **kw: {"records": recs})

    A.run_alphadax_live(
        [perf_item],
        schema_text="### Sales\n- Amount\n- Qty\n",
        base_url="x",
        model="m",
        workspace_id="w",
        dataset_id="d",
        n_samples=2,
        repair_turns=0,
        diff_judge=True,
        prune_context=False,
    )
    assert llm_calls == 2
    assert graded_dax == ["CALCULATE(SUM('Sales'[Amount]), 'Sales'[Qty] > 0)"]
