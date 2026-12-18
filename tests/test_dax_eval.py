"""Unit and real-HTTP integration tests for the local DAX evaluation harness."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import threading

from dax_eval.ask import ask_model, audit_and_suggest_fixes, format_suggestion_diff
from dax_eval.checker import (
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
    strip_measure_header,
)
from dax_eval.compare import compare_runs, format_markdown
from dax_eval.lint import audit_report_to_sarif, audit_tmdl_model, lint_dax
from dax_eval.prompts import build_messages
from dax_eval.runner import DEFAULT_BENCHMARK, run_live, run_oracle
from dax_eval.tmdl import load_tmdl_measures, load_tmdl_schema

REPO_ROOT = Path(__file__).resolve().parent.parent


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


def test_antipattern_detector_covers_filters_countrows_all_and_summarize() -> None:
    single = count_antipatterns("CALCULATE(SUM(Sales[Net]), FILTER(Sales, Sales[Net] > 100))")
    assert single["full_table_filter"] == 1

    two_col = count_antipatterns("SUMX(FILTER(Sales, Sales[Net] < Sales[Gross]), Sales[Gross] - Sales[Net])")
    assert two_col["full_table_filter"] == 0
    assert two_col["total"] == 0

    cr = count_antipatterns("COUNTROWS(FILTER(Sales, Sales[Net Amount] >= 1000))")
    assert cr["countrows_filter"] == 1

    all_wipe = count_antipatterns("DIVIDE([Revenue], CALCULATE([Revenue], ALL(Sales)))")
    assert all_wipe["all_bare_table_in_calc"] == 1

    multiline_sum = count_antipatterns(
        'SUMX(\n  SUMMARIZE(Sales, Product[Brand],\n    "GP", SUM(Sales[Net Amount])),\n  [GP]\n)'
    )
    assert multiline_sum["summarize_inline_agg"] == 1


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


def test_keep_baseline_controls_have_zero_antipatterns() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    controls = [it for it in suite["items"] if it["expect_action"] == "keep_baseline"]
    assert len(controls) == 8
    for it in controls:
        ap = count_antipatterns(it["baseline_dax"])
        assert ap["total"] == 0, f"{it['id']} triggered anti-patterns: {ap}"


def test_oracle_passes_all_100_gold_and_rejects_all_buggy_baselines() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    items = suite["items"]
    assert len(items) == 100
    assert len({it["category"] for it in items}) == 14
    for item in items:
        msgs = build_messages(item)
        assert len(msgs) == 2 and msgs[0]["role"] == "system" and msgs[1]["role"] == "user"

    summary = run_oracle(items)
    assert summary["oracle_gold_pass_rate"] == 1.0, summary["gold_failures"]
    assert summary["buggy_baseline_reject_rate"] == 1.0, summary["buggy_survivors"]
    assert summary["buggy_baselines_checked"] == 28


def test_bundled_tmdl_examples_audit_clean() -> None:
    for example in ("retail_star", "au_ledger", "calc_group_star"):
        model_dir = REPO_ROOT / "examples" / example
        measures = load_tmdl_measures(model_dir)
        assert len(measures) >= 3
        report = audit_tmdl_model(model_dir)
        assert report["ok"], report["results"]
        assert report["measures_failed"] == 0


def test_tmdl_audit_catches_multiline_bugs_and_missing_cols(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tcolumn 'Order Date'\n"
        "\tmeasure 'Clean Rev' = SUM(Sales[Net Amount])\n"
        "\tmeasure 'Broken Margin' = ```\n"
        "\t\tIFERROR(SUM(Sales[Net Amount]) / SUM(Sales[Missing Col]), 0)\n"
        "\t\t```\n",
        encoding="utf-8",
    )
    (tables / "Calendar.tmdl").write_text("table Calendar\n\tcolumn Date\n", encoding="utf-8")

    schema = load_tmdl_schema(tmp_path)
    assert "Net Amount" in schema["tables"]["Sales"]["columns"]
    report = audit_tmdl_model(tmp_path)
    assert not report["ok"]
    assert report["measures_passed"] == 1
    assert report["measures_failed"] == 1
    bad_codes = {i["code"] for i in report["results"][1]["issues"]}
    assert "iferror" in bad_codes
    assert "missing_schema_ref" in bad_codes


def _start_mock_server(replies: list[str]) -> tuple[http.server.ThreadingHTTPServer, int]:
    idx = {"n": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            content = replies[min(idx["n"], len(replies) - 1)]
            idx["n"] += 1
            body = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def test_live_runner_and_ask_self_repair_over_local_http() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in suite["items"]}
    sample = [by_id["kf_01"], by_id["ti_01"], by_id["dbg_01"], by_id["abs_01"]]

    # First item fails turn 1 with IFERROR, then repairs cleanly on turn 2.
    replies = [
        json.dumps({"action": "optimize", "dax": "IFERROR(SUM(Sales[Net Amount]) / 1, 0)", "why": "draft"}),
        json.dumps({"action": "optimize", "dax": sample[0]["gold_dax"], "why": "repaired"}),
        json.dumps({"action": "author", "dax": sample[1]["gold_dax"], "why": "ok"}),
        json.dumps({"action": "fix", "dax": sample[2]["gold_dax"], "why": "ok"}),
        json.dumps({"action": "abstain_missing_schema", "dax": None, "why": "missing col"}),
    ]
    server, port = _start_mock_server(replies)
    try:
        res = run_live(
            items=sample,
            base_url=f"http://127.0.0.1:{port}",
            model="test-dax",
            max_tokens=256,
            temperature=0.0,
            api_key=None,
            self_repair=1,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res["live_pass_rate"] == 1.0, res["records"]
    assert res["repaired_count"] == 1
    assert res["records"][0]["rounds"] == 2
    assert res["live_zero_iferror_rate"] == 1.0

    # Also test dax_eval.ask directly against examples/retail_star with self-repair.
    schema = load_tmdl_schema(REPO_ROOT / "examples" / "retail_star")
    ask_replies = [
        json.dumps({"action": "author", "dax": "CALCULATE([Revenue], KEEPFILTERS(DATESYTD('Calendar'[Date], \"6/30\")))", "why": "bad"}),
        json.dumps({"action": "author", "dax": "CALCULATE([Revenue], DATESYTD('Calendar'[Date], \"6/30\"))", "why": "fixed"}),
    ]
    s2, p2 = _start_mock_server(ask_replies)
    try:
        ask_res = ask_model(
            item={
                "id": "ask_1",
                "category": "cli",
                "mode": "author",
                "expect_action": "author",
                "table": "Sales",
                "measure_name": "AU FY YTD",
                "schema": schema,
                "business_ask": "Australian July-June YTD Revenue",
            },
            base_url=f"http://127.0.0.1:{p2}",
            model="test-dax",
            self_repair=1,
        )
    finally:
        s2.shutdown()
        s2.server_close()

    assert ask_res["rounds"] == 2
    assert ask_res["lint"]["ok"], ask_res["lint"]


def test_schema_binder_catches_hallucinated_bare_measures_and_allows_aliases() -> None:
    schema = {
        "name": "Demo",
        "tables": {
            "Sales": {"columns": ["Net Amount"], "measures": ["Revenue"]},
            "Product": {"columns": ["Category"], "measures": []},
        },
    }
    ok, missing = check_schema_refs(
        'SUMX(ADDCOLUMNS(VALUES(Product[Category]), "CatRev", [Revenue]), [CatRev])',
        schema,
    )
    assert ok and missing == []

    bad, missing = check_schema_refs("DIVIDE([Revenue], [Hallucinated Profit])", schema)
    assert not bad
    assert any("[Hallucinated Profit]" in m for m in missing)


def test_balanced_filter_scanner_catches_nested_parens_and_filter_all() -> None:
    nested = count_antipatterns('CALCULATE(SUM(Sales[Net]), FILTER(Sales, UPPER(Sales[Status]) = "OPEN"))')
    assert nested["full_table_filter"] == 1

    filter_all = count_antipatterns(
        'CALCULATE([Revenue], FILTER(ALL(Product[Category]), Product[Category] = "Electronics"))'
    )
    assert filter_all["filter_all_overwrites_slicer"] == 1

    nested_countrows = count_antipatterns(
        'COUNTROWS(FILTER(Sales, NOT ISBLANK(Sales[Discount])))'
    )
    assert nested_countrows["countrows_filter"] == 1


def test_tmdl_audit_tracks_line_numbers_and_emits_valid_sarif(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tmeasure Revenue = SUM(Sales[Net Amount])\n"
        "\tmeasure 'Bad Measure' = IFERROR([Revenue] / [Ghost Metric], 0)\n",
        encoding="utf-8",
    )
    report = audit_tmdl_model(tmp_path)
    assert not report["ok"]
    bad_row = report["results"][1]
    assert bad_row["file"] == "tables/Sales.tmdl"
    assert bad_row["line"] == 4

    sarif = audit_report_to_sarif(report)
    assert sarif["version"] == "2.1.0"
    results = sarif["runs"][0]["results"]
    assert any(r["ruleId"] == "missing_schema_ref" for r in results)
    assert any(r["ruleId"] == "iferror" for r in results)
    loc = results[0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "tables/Sales.tmdl"
    assert loc["region"]["startLine"] == 4


def test_compare_runs_reports_gains_regressions_and_markdown() -> None:
    base = {
        "model": "qwen4-base",
        "live_pass_rate": 0.5,
        "live_median_latency_ms": 1200.0,
        "records": [
            {"id": "a1", "category": "cat_a", "grade": {"passed": False}},
            {"id": "a2", "category": "cat_a", "grade": {"passed": True}},
            {"id": "b1", "category": "cat_b", "grade": {"passed": False}},
            {"id": "b2", "category": "cat_b", "grade": {"passed": True}},
        ],
    }
    cand = {
        "model": "qwen4-dax-lora",
        "live_pass_rate": 0.75,
        "live_median_latency_ms": 950.0,
        "records": [
            {"id": "a1", "category": "cat_a", "grade": {"passed": True}},
            {"id": "a2", "category": "cat_a", "grade": {"passed": True}},
            {"id": "b1", "category": "cat_b", "grade": {"passed": True}},
            {"id": "b2", "category": "cat_b", "grade": {"passed": False}},
        ],
    }
    diff = compare_runs(base, cand)
    assert diff["pass_rate_delta_pp"] == 25.0
    assert diff["fixed"] == ["a1", "b1"]
    assert diff["regressed"] == ["b2"]
    md = format_markdown(diff)
    assert "qwen4-base vs qwen4-dax-lora" in md
    assert "+25.0 pp" in md
    assert "Fixed IDs: a1, b1" in md


def test_iterator_callback_has_no_false_positive_after_sumx_closing_paren() -> None:
    clean_var = (
        "VAR LineSales = SUMX(Sales, Sales[Qty] * Sales[Net Amount])\n"
        "RETURN IF(ISINSCOPE(Product[Category]), LineSales)"
    )
    ap_clean = count_antipatterns(clean_var)
    assert ap_clean["iterator_callback"] == 0
    assert ap_clean["total"] == 0

    bad_cb = 'SUMX(Sales, IF(Sales[Order Type] = "Promo", Sales[Net Amount], 0))'
    ap_bad = count_antipatterns(bad_cb)
    assert ap_bad["iterator_callback"] == 1


def test_safety_catches_var_without_return() -> None:
    ok, errs = check_dax_safety("VAR x = SUM(Sales[Net Amount])\nRETURN x * 2")
    assert ok and errs == []

    bad, errs = check_dax_safety("VAR x = SUM(Sales[Net Amount])")
    assert not bad
    assert "var_without_return" in errs


def test_tmdl_auto_resolves_pbip_definition_subfolder_and_doc_comments(tmp_path: Path) -> None:
    pbip_root = tmp_path / "Contoso.SemanticModel"
    tables = pbip_root / "definition" / "tables"
    tables.mkdir(parents=True)
    (tables / "Sales.tmdl").write_text(
        "/// Main fact table\n"
        "table Sales\n"
        "\t/// Net revenue column\n"
        "\tcolumn 'Net Amount'\n"
        "\t/// Total revenue measure\n"
        "\tmeasure Revenue = SUM(Sales[Net Amount])\n",
        encoding="utf-8",
    )
    schema = load_tmdl_schema(pbip_root)
    assert schema["name"] == "Contoso.SemanticModel"
    assert "Net Amount" in schema["tables"]["Sales"]["columns"]
    assert "Revenue" in schema["tables"]["Sales"]["measures"]

    report = audit_tmdl_model(pbip_root)
    assert report["ok"]
    assert report["measures_total"] == 1
    assert report["results"][0]["line"] == 6


def test_ask_audit_tmdl_batch_fixes_only_flagged_measures_over_http(tmp_path: Path) -> None:
    pbip_root = tmp_path / "Demo.SemanticModel"
    tables = pbip_root / "definition" / "tables"
    tables.mkdir(parents=True)
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tcolumn 'Cost Amount'\n"
        "\tmeasure Revenue = SUM(Sales[Net Amount])\n"
        "\tmeasure 'Slow Margin' = IFERROR((SUM(Sales[Net Amount]) - SUM(Sales[Cost Amount])) / SUM(Sales[Net Amount]), 0)\n",
        encoding="utf-8",
    )
    replies = [
        json.dumps({
            "action": "fix",
            "dax": "VAR Rev = SUM(Sales[Net Amount])\nVAR Cost = SUM(Sales[Cost Amount])\nRETURN DIVIDE(Rev - Cost, Rev, 0)",
            "why": "Removed IFERROR and raw division",
        })
    ]
    server, port = _start_mock_server(replies)
    try:
        report = audit_and_suggest_fixes(
            model_dir=pbip_root,
            base_url=f"http://127.0.0.1:{port}",
            model="test-dax",
            self_repair=1,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert report["ok"], report
    assert report["measures_total"] == 2
    assert report["measures_already_clean"] == 1
    assert report["measures_flagged"] == 1
    assert report["suggestions_lint_clean"] == 1
    assert report["suggestions"][0]["measure"] == "Slow Margin"
    assert report["suggestions"][0]["after_lint_ok"] is True


def test_summarize_addcolumns_pattern_has_zero_false_positives() -> None:
    recommended = (
        'ADDCOLUMNS(\n'
        '  SUMMARIZE(Sales, Product[Category]),\n'
        '  "@Rev", CALCULATE(SUM(Sales[Net Amount]))\n'
        ')'
    )
    ap_clean = count_antipatterns(recommended)
    assert ap_clean["summarize_inline_agg"] == 0
    assert ap_clean["total"] == 0

    inline_bad = 'SUMMARIZE(Sales, Product[Category], "CatRev", SUM(Sales[Net Amount]))'
    ap_bad = count_antipatterns(inline_bad)
    assert ap_bad["summarize_inline_agg"] == 1


def test_scalar_var_in_calculate_catches_scaled_var_but_allows_parameter_var() -> None:
    scaled_bad = (
        "VAR BaseRev = SUM(Sales[Net Amount])\n"
        "RETURN CALCULATE(BaseRev * 2, SAMEPERIODLASTYEAR('Calendar'[Date]))"
    )
    assert count_antipatterns(scaled_bad)["scalar_var_in_calculate"] == 1

    param_ok = (
        "VAR Uplift = SELECTEDVALUE(UpliftParam[Uplift Pct], 0)\n"
        "RETURN CALCULATE([Revenue] * (1 + Uplift), SAMEPERIODLASTYEAR('Calendar'[Date]))"
    )
    assert count_antipatterns(param_ok)["scalar_var_in_calculate"] == 0


def test_calculation_group_items_are_audited_and_bad_item_is_caught(tmp_path: Path) -> None:
    cg_items = load_tmdl_measures(REPO_ROOT / "examples" / "calc_group_star")
    assert sum(1 for m in cg_items if m.get("kind") == "calculation_item") == 3

    pbip = tmp_path / "BrokenCG.SemanticModel"
    tables = pbip / "definition" / "tables"
    tables.mkdir(parents=True)
    (tables / "Calendar.tmdl").write_text("table Calendar\n\tcolumn Date\n", encoding="utf-8")
    (tables / "Time Calc.tmdl").write_text(
        "table 'Time Calc'\n"
        "\tcalculationGroup\n"
        "\t\tcalculationItem 'Bad YTD' = CALCULATE(SELECTEDMEASURE(), KEEPFILTERS(DATESYTD('Calendar'[Date], \"6/30\")))\n",
        encoding="utf-8",
    )
    report = audit_tmdl_model(pbip)
    assert not report["ok"]
    assert report["measures_failed"] == 1
    assert any(i["code"] == "keepfilters_time_intel_trap" for i in report["results"][0]["issues"])


def test_format_suggestion_diff_renders_clean_unified_diff() -> None:
    diff = format_suggestion_diff({
        "table": "Sales",
        "measure": "Margin",
        "before_dax": "IFERROR([Revenue] / [Total Cost], 0)",
        "after_dax": "DIVIDE([Revenue], [Total Cost], 0)",
    })
    assert "--- before/Sales[Margin]" in diff
    assert "+++ after/Sales[Margin]" in diff
    assert "-IFERROR([Revenue] / [Total Cost], 0)" in diff
    assert "+DIVIDE([Revenue], [Total Cost], 0)" in diff


def test_strip_measure_header_preserves_boolean_comparisons() -> None:
    assert strip_measure_header("[Revenue] == 0") == "[Revenue] == 0"
    assert strip_measure_header("[Revenue] = 0") == "[Revenue] = 0"
    assert strip_measure_header("[Is Active] = TRUE()") == "[Is Active] = TRUE()"
    assert strip_measure_header("[Rev] = SUM(Sales[Net Amount])") == "SUM(Sales[Net Amount])"


def test_safety_catches_unclosed_string_block_comment_and_braces() -> None:
    ok_str, errs_str = check_dax_safety('CALCULATE([Revenue], Product[Category] = "Electronics)')
    assert not ok_str and "unclosed_string_literal" in errs_str

    ok_cmt, errs_cmt = check_dax_safety("/* unfinished comment SUM(Sales[Net Amount])")
    assert not ok_cmt and "unclosed_block_comment" in errs_cmt

    ok_br, errs_br = check_dax_safety('CALCULATE([Revenue], Sales[Order Type] IN {"Promo", "VIP")')
    assert not ok_br and "unbalanced_braces" in errs_br

    ok_valid, errs_valid = check_dax_safety('CALCULATE([Revenue], KEEPFILTERS(Sales[Order Type] IN {"Promo", "VIP"}))')
    assert ok_valid and errs_valid == []


def test_tmdl_unescapes_apostrophes_and_captures_both_crossfilter(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    (tables / "OBrien.tmdl").write_text(
        "table 'O''Brien Sales'\n"
        "\tcolumn 'Customer''s Key'\n"
        "\tcolumn Amount\n"
        "\tmeasure 'O''Brien Revenue' = SUM('O''Brien Sales'[Amount])\n",
        encoding="utf-8",
    )
    (tables / "Customer.tmdl").write_text("table Customer\n\tcolumn Key\n", encoding="utf-8")
    (tmp_path / "relationships.tmdl").write_text(
        "relationship r1\n"
        "\tcrossFilteringBehavior: bothDirections\n"
        "\tfromColumn: 'O''Brien Sales'.'Customer''s Key'\n"
        "\ttoColumn: Customer.Key\n",
        encoding="utf-8",
    )
    schema = load_tmdl_schema(tmp_path)
    assert "O'Brien Sales" in schema["tables"]
    assert "Customer's Key" in schema["tables"]["O'Brien Sales"]["columns"]
    assert "O'Brien Revenue" in schema["tables"]["O'Brien Sales"]["measures"]
    assert any("BOTH" in r for r in schema["relationships"])
    audit = audit_tmdl_model(tmp_path)
    assert audit["ok"], audit["results"]


def test_lint_fail_on_error_and_ignore_rules() -> None:
    warn_only = "SUM(Sales[Net Amount]) / SUM(Sales[Qty])"
    res_strict = lint_dax(warn_only, fail_on="warning")
    assert not res_strict["ok"]
    assert any(i["code"] == "raw_div" for i in res_strict["issues"])

    res_err_only = lint_dax(warn_only, fail_on="error")
    assert res_err_only["ok"]
    assert any(i["code"] == "raw_div" for i in res_err_only["issues"])

    res_ignored = lint_dax(warn_only, ignore_rules={"raw_div"})
    assert res_ignored["ok"]
    assert res_ignored["issues"] == []


def test_tmdl_audit_preserves_boolean_measure_rhs(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tmeasure Revenue = SUM(Sales[Net Amount])\n"
        "\tmeasure 'Is Zero Revenue' = [Revenue] == 0\n",
        encoding="utf-8",
    )
    report = audit_tmdl_model(tmp_path)
    assert report["ok"], report["results"]
    assert report["measures_total"] == 2


def test_repeated_time_calc_flags_duplicates_not_distinct_periods() -> None:
    distinct_ok = (
        'VAR CurYTD = CALCULATE([Revenue], DATESYTD(\'Calendar\'[Date], "6/30"))\n'
        'VAR PriorYTD = CALCULATE([Revenue], DATESYTD(SAMEPERIODLASTYEAR(\'Calendar\'[Date]), "6/30"))\n'
        "RETURN DIVIDE(CurYTD - PriorYTD, PriorYTD)"
    )
    assert count_antipatterns(distinct_ok)["repeated_time_calc"] == 0

    dup_bad = (
        "DIVIDE([Revenue] - CALCULATE([Revenue], SAMEPERIODLASTYEAR('Calendar'[Date])), "
        "CALCULATE([Revenue], SAMEPERIODLASTYEAR('Calendar'[Date])))"
    )
    assert count_antipatterns(dup_bad)["repeated_time_calc"] == 1


def test_extract_candidate_handles_braces_in_dax_and_prose_preamble() -> None:
    raw = (
        'Note: use set syntax {"Promo", "VIP"} for SE pushdown.\n'
        "```json\n"
        '{"action": "optimize", "dax": "CALCULATE(SUM(Sales[Net Amount]), KEEPFILTERS(Sales[Order Type] IN {\\"Promo\\", \\"VIP\\"}))", "why": "SE pushdown"}\n'
        "```"
    )
    action, dax, why = extract_candidate(raw)
    assert action == "optimize"
    assert dax is not None and '{"Promo", "VIP"}' in dax
    assert why == "SE pushdown"


def test_extract_candidate_prefers_last_action_object_on_self_correction() -> None:
    raw = (
        'Draft: {"action": "optimize", "dax": "IFERROR(1/0, 0)", "why": "draft"}\n'
        'Final: {"action": "optimize", "dax": "DIVIDE(1, 2)", "why": "clean"}'
    )
    action, dax, why = extract_candidate(raw)
    assert action == "optimize"
    assert dax == "DIVIDE(1, 2)"
    assert why == "clean"


def test_schema_binder_allows_qualified_table_measure_refs() -> None:
    schema = {
        "name": "Demo",
        "tables": {
            "Sales": {"columns": ["Net Amount"], "measures": ["Revenue"]},
        },
    }
    ok, missing = check_schema_refs("DIVIDE(Sales[Revenue], 100)", schema)
    assert ok and missing == []

    bad, missing = check_schema_refs("DIVIDE(Sales[Fake Metric], 100)", schema)
    assert not bad
    assert any("Fake Metric" in m for m in missing)


def test_daxlint_json_config_is_autoloaded_and_cli_overrides(tmp_path: Path) -> None:
    pbip = tmp_path / "Configured.SemanticModel"
    tables = pbip / "definition" / "tables"
    tables.mkdir(parents=True)
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tcolumn Qty\n"
        "\tmeasure 'Avg Price' = SUM(Sales[Net Amount]) / SUM(Sales[Qty])\n",
        encoding="utf-8",
    )
    (pbip / ".daxlint.json").write_text(
        json.dumps({"fail_on": "error", "ignore": ["raw_div"]}),
        encoding="utf-8",
    )
    report_cfg = audit_tmdl_model(pbip)
    assert report_cfg["ok"], report_cfg["results"]
    assert report_cfg["results"][0]["issues"] == []

    # Removing ignore leaves raw_div as a warning: fail_on="error" passes, fail_on="warning" fails.
    (pbip / ".daxlint.json").write_text(json.dumps({"fail_on": "error", "ignore": []}), encoding="utf-8")
    assert audit_tmdl_model(pbip)["ok"]
    assert not audit_tmdl_model(pbip, fail_on="warning")["ok"]
