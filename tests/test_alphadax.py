"""Unit tests for AlphaDAX MBR-Exec execution clustering and deterministic invariants."""

from __future__ import annotations

from dax_eval.alphadax import (
    build_debate_messages,
    build_studio_inspection_feedback,
    canonicalize_table,
    canonicalize_value,
    detect_probe_anomalies,
    format_execution_diff,
    infer_generic_probe_dims,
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
