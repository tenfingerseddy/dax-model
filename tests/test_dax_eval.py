"""Unit and real-HTTP integration tests for the DAX benchmark harness."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import threading

from dax_eval.checker import (
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
    strip_measure_header,
)
from dax_eval.compare import compare_runs, format_markdown
from dax_eval.leaderboard import (
    DEFAULT_ENTRIES_DIR,
    build_entry_from_run,
    load_entries,
    render_leaderboard_markdown,
    validate_entry,
)
from dax_eval.parser_bridge import make_command_syntax_checker, make_jsonl_syntax_checker
from dax_eval.prompts import build_messages
from dax_eval.runner import DEFAULT_BENCHMARK, run_live, run_oracle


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


def test_safety_catches_var_without_return_and_lexical_closures() -> None:
    ok, errs = check_dax_safety("VAR x = SUM(Sales[Net Amount])\nRETURN x * 2")
    assert ok and errs == []

    bad_var, errs_var = check_dax_safety("VAR x = SUM(Sales[Net Amount])")
    assert not bad_var and "var_without_return" in errs_var

    bad_str, errs_str = check_dax_safety('CALCULATE([Revenue], Product[Category] = "Electronics)')
    assert not bad_str and "unclosed_string_literal" in errs_str

    bad_cmt, errs_cmt = check_dax_safety("/* unfinished comment SUM(Sales[Net Amount])")
    assert not bad_cmt and "unclosed_block_comment" in errs_cmt

    bad_br, errs_br = check_dax_safety('CALCULATE([Revenue], Sales[Order Type] IN {"Promo", "VIP")')
    assert not bad_br and "unbalanced_braces" in errs_br


def test_strip_measure_header_preserves_boolean_comparisons() -> None:
    assert strip_measure_header("[Revenue] == 0") == "[Revenue] == 0"
    assert strip_measure_header("[Revenue] = 0") == "[Revenue] = 0"
    assert strip_measure_header("[Is Active] = TRUE()") == "[Is Active] = TRUE()"
    assert strip_measure_header("[Rev] = SUM(Sales[Net Amount])") == "SUM(Sales[Net Amount])"


def test_schema_binder_catches_fake_columns_and_bare_measures() -> None:
    schema = {
        "name": "Demo",
        "tables": {
            "Sales": {"columns": ["Net Amount", "Qty"], "measures": ["Revenue"]},
            "Product": {"columns": ["Category"], "measures": []},
            "Calendar": {"columns": ["Date", "Year"], "measures": []},
        },
    }
    ok, missing = check_schema_refs("CALCULATE(SUM(Sales[Net Amount]), DATESYTD('Calendar'[Date]))", schema)
    assert ok and missing == []

    ok_alias, missing_alias = check_schema_refs(
        'SUMX(ADDCOLUMNS(VALUES(Product[Category]), "CatRev", [Revenue]), [CatRev])',
        schema,
    )
    assert ok_alias and missing_alias == []

    ok_qual, missing_qual = check_schema_refs("DIVIDE(Sales[Revenue], 100)", schema)
    assert ok_qual and missing_qual == []

    bad, missing = check_schema_refs("SUM(Sales[Fake Margin]) + [Ghost Profit]", schema)
    assert not bad
    assert any("Fake Margin" in m for m in missing)
    assert any("[Ghost Profit]" in m for m in missing)


def test_antipattern_detector_covers_filters_iterators_summarize_and_time_calc() -> None:
    single = count_antipatterns('CALCULATE(SUM(Sales[Net]), FILTER(Sales, UPPER(Sales[Status]) = "OPEN"))')
    assert single["full_table_filter"] == 1

    two_col = count_antipatterns("SUMX(FILTER(Sales, Sales[Net] < Sales[Gross]), Sales[Gross] - Sales[Net])")
    assert two_col["full_table_filter"] == 0
    assert two_col["total"] == 0

    filter_all = count_antipatterns(
        'CALCULATE([Revenue], FILTER(ALL(Product[Category]), Product[Category] = "Electronics"))'
    )
    assert filter_all["filter_all_overwrites_slicer"] == 1

    cr = count_antipatterns("COUNTROWS(FILTER(Sales, NOT ISBLANK(Sales[Discount])))")
    assert cr["countrows_filter"] == 1

    all_wipe = count_antipatterns("DIVIDE([Revenue], CALCULATE([Revenue], ALL(Sales)))")
    assert all_wipe["all_bare_table_in_calc"] == 1

    clean_var_iter = (
        "VAR LineSales = SUMX(Sales, Sales[Qty] * Sales[Net Amount])\n"
        "RETURN IF(ISINSCOPE(Product[Category]), LineSales)"
    )
    assert count_antipatterns(clean_var_iter)["iterator_callback"] == 0
    assert count_antipatterns('SUMX(Sales, IF(Sales[Order Type] = "Promo", Sales[Net Amount], 0))')["iterator_callback"] == 1

    recommended_sum = (
        'ADDCOLUMNS(SUMMARIZE(Sales, Product[Category]), "@Rev", CALCULATE(SUM(Sales[Net Amount])))'
    )
    assert count_antipatterns(recommended_sum)["summarize_inline_agg"] == 0
    assert count_antipatterns('SUMMARIZE(Sales, Product[Category], "CatRev", SUM(Sales[Net Amount]))')["summarize_inline_agg"] == 1

    scaled_var_bad = (
        "VAR BaseRev = SUM(Sales[Net Amount])\n"
        "RETURN CALCULATE(BaseRev * 2, SAMEPERIODLASTYEAR('Calendar'[Date]))"
    )
    assert count_antipatterns(scaled_var_bad)["scalar_var_in_calculate"] == 1

    param_var_ok = (
        "VAR Uplift = SELECTEDVALUE(UpliftParam[Uplift Pct], 0)\n"
        "RETURN CALCULATE([Revenue] * (1 + Uplift), SAMEPERIODLASTYEAR('Calendar'[Date]))"
    )
    assert count_antipatterns(param_var_ok)["scalar_var_in_calculate"] == 0

    distinct_periods = (
        'VAR CurYTD = CALCULATE([Revenue], DATESYTD(\'Calendar\'[Date], "6/30"))\n'
        'VAR PriorYTD = CALCULATE([Revenue], DATESYTD(SAMEPERIODLASTYEAR(\'Calendar\'[Date]), "6/30"))\n'
        "RETURN DIVIDE(CurYTD - PriorYTD, PriorYTD)"
    )
    assert count_antipatterns(distinct_periods)["repeated_time_calc"] == 0
    dup_time = (
        "DIVIDE([Revenue] - CALCULATE([Revenue], SAMEPERIODLASTYEAR('Calendar'[Date])), "
        "CALCULATE([Revenue], SAMEPERIODLASTYEAR('Calendar'[Date])))"
    )
    assert count_antipatterns(dup_time)["repeated_time_calc"] == 1


def test_extract_candidate_handles_think_tags_braces_and_self_correction() -> None:
    raw = '<think>Check schema first.</think>\n```json\n{"action": "author", "dax": "[Rev] = SUM(Sales[Net])", "why": "clean"}\n```'
    action, dax, why = extract_candidate(raw)
    assert action == "author"
    assert dax == "SUM(Sales[Net])"
    assert why == "clean"

    raw_braces = (
        'Note: use set syntax {"Promo", "VIP"} for SE pushdown.\n'
        "```json\n"
        '{"action": "optimize", "dax": "CALCULATE(SUM(Sales[Net Amount]), KEEPFILTERS(Sales[Order Type] IN {\\"Promo\\", \\"VIP\\"}))", "why": "SE pushdown"}\n'
        "```"
    )
    a2, d2, w2 = extract_candidate(raw_braces)
    assert a2 == "optimize" and d2 is not None and '{"Promo", "VIP"}' in d2 and w2 == "SE pushdown"

    raw_multi = (
        'Draft: {"action": "optimize", "dax": "IFERROR(1/0, 0)", "why": "draft"}\n'
        'Final: {"action": "optimize", "dax": "DIVIDE(1, 2)", "why": "clean"}'
    )
    a3, d3, w3 = extract_candidate(raw_multi)
    assert a3 == "optimize" and d3 == "DIVIDE(1, 2)" and w3 == "clean"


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


def test_live_runner_with_self_repair_over_local_http() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in suite["items"]}
    sample = [by_id["kf_01"], by_id["ti_01"], by_id["dbg_01"], by_id["abs_01"]]
    replies = [
        json.dumps({"action": "optimize", "dax": "IFERROR(SUM(Sales[Net Amount]) / 1, 0)", "why": "draft"}),
        json.dumps({"action": "optimize", "dax": sample[0]["gold_dax"], "why": "repaired"}),
        json.dumps({"action": "author", "dax": sample[1]["gold_dax"], "why": "ok"}),
        json.dumps({"action": "fix", "dax": sample[2]["gold_dax"], "why": "ok"}),
        json.dumps({"action": "abstain_missing_schema", "dax": None, "why": "missing col"}),
    ]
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


def test_leaderboard_entries_validate_and_render() -> None:
    entries, errors = load_entries(DEFAULT_ENTRIES_DIR)
    assert errors == []
    assert len(entries) >= 4
    md = render_leaderboard_markdown(entries)
    assert "# Open DAX Model Leaderboard" in md
    assert "dax-model Qwen4-35B-A3B LoRA v3" in md
    assert "dax-model Qwen3-4B Starter" in md


def test_leaderboard_submit_and_schema_rejections() -> None:
    live_run = {
        "mode": "live",
        "model": "community-dax-7b",
        "self_repair": 0,
        "syntax_checker_cmd": "dax-parse-json",
        "items_total": 100,
        "live_pass_rate": 0.84,
        "live_syntax_rate": 0.99,
        "live_schema_ok_rate": 0.97,
        "live_zero_iferror_rate": 1.0,
        "live_median_latency_ms": 620.4,
        "by_category": {"filter_to_keepfilters": {"total": 8, "passed": 7}},
    }
    entry = build_entry_from_run(
        live_run,
        entry_id="community-dax-7b-q4km",
        model_name="Community DAX 7B",
        model_url="https://huggingface.co/example/community-dax-7b",
        base_model="Qwen/Qwen2.5-7B-Instruct",
        artifact_type="standalone",
        params_total_b=7,
        params_active_b=7,
        quant="Q4_K_M",
        license_name="Apache-2.0",
        hardware="Apple M3 16 GB",
        runtime="llama.cpp",
        contributor="@example",
        reproduce_cmd="llama-server -m community-dax-7b.gguf --port 8080",
    )
    assert entry["size_class"] == "workstation"
    assert entry["scores"]["dax_bench_100_pass_at_1"] == 84.0
    assert entry["scores"]["parser_verified"] is True
    assert validate_entry(entry, expected_slug="community-dax-7b-q4km") == []

    bad = dict(entry)
    bad["size_class"] = "edge"  # mismatch for 7B standalone
    bad["model_url"] = "not-a-url"
    errs = validate_entry(bad, expected_slug="wrong-slug")
    assert any("filename stem" in e for e in errs)
    assert any("size_class" in e for e in errs)
    assert any("model_url" in e for e in errs)


def test_external_parser_bridge_grades_and_guides_self_repair(tmp_path: Path) -> None:
    parser_script = tmp_path / "mock_dax_parser.py"
    parser_script.write_text(
        "import json, sys\n"
        "src = sys.stdin.read()\n"
        "if 'BADTOKEN' in src:\n"
        "    print(json.dumps({'ok': False, 'diagnostics': [{'code': 'DAX1001', 'span': '0..8', 'message': 'Unexpected token BADTOKEN'}]}))\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'ok': True, 'diagnostics': []}))\n",
        encoding="utf-8",
    )
    checker = make_command_syntax_checker(f"python3 {parser_script}")
    ok, diags = checker("SUM(Sales[Net Amount])")
    assert ok and diags == []
    ok2, diags2 = checker("BADTOKEN + 1")
    assert not ok2 and "DAX1001@0..8: Unexpected token BADTOKEN" in diags2

    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    item = next(it for it in suite["items"] if it["id"] == "kf_01")
    fail_res = grade_item(item, "optimize", "BADTOKEN + " + item["gold_dax"], external_syntax_fn=checker)
    assert not fail_res.passed
    assert not fail_res.safe_syntax
    assert any("dax_parser:DAX1001@0..8" in e for e in fail_res.safety_errors)
    pass_res = grade_item(item, "optimize", item["gold_dax"], external_syntax_fn=checker)
    assert pass_res.passed


def test_extract_candidate_rejects_unclosed_think_block() -> None:
    truncated = '<think>Let me draft {"action": "optimize", "dax": "SUM(Sales[Net Amount])", "why": "draft"}'
    action, dax, why = extract_candidate(truncated)
    assert action == "parse_error"
    assert dax is None
    assert why == "truncated_thinking"

    closed = '<think>Draft {"action": "author", "dax": "BAD", "why": "draft"}</think>{"action": "optimize", "dax": "SUM(Sales[Net Amount])", "why": "final"}'
    action2, dax2, why2 = extract_candidate(closed)
    assert action2 == "optimize"
    assert dax2 == "SUM(Sales[Net Amount])"
    assert why2 == "final"


def test_jsonl_syntax_checker_persistent_worker(tmp_path: Path) -> None:
    server_script = tmp_path / "mock_jsonl_parser.py"
    server_script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    if not line.strip(): continue\n"
        "    expr = json.loads(line)['expr']\n"
        "    if 'BROKEN' in expr:\n"
        "        print(json.dumps({'ok': False, 'diagnostics': ['DAX2001: unexpected BROKEN']}), flush=True)\n"
        "    else:\n"
        "        print(json.dumps({'ok': True, 'diagnostics': []}), flush=True)\n",
        encoding="utf-8",
    )
    with make_jsonl_syntax_checker(f"python3 {server_script}") as checker:
        assert checker("SUM(Sales[Net Amount])") == (True, [])
        ok, diags = checker("BROKEN(1)")
        assert not ok and diags == ["DAX2001: unexpected BROKEN"]
        assert checker("DIVIDE(1, 2)") == (True, [])


def test_live_runner_concurrency_retry_resume_and_tok_per_sec(tmp_path: Path) -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in suite["items"]}
    sample = [by_id["kf_01"], by_id["ti_01"], by_id["dbg_01"], by_id["abs_01"]]
    gold_by_id = {
        "kf_01": json.dumps({"action": "optimize", "dax": sample[0]["gold_dax"], "why": "ok"}),
        "ti_01": json.dumps({"action": "author", "dax": sample[1]["gold_dax"], "why": "ok"}),
        "dbg_01": json.dumps({"action": "fix", "dax": sample[2]["gold_dax"], "why": "ok"}),
        "abs_01": json.dumps({"action": "abstain_missing_schema", "dax": None, "why": "missing"}),
    }
    state = {"lock": threading.Lock(), "calls": 0, "failed_once": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            user_prompt = req_body["messages"][-1]["content"]
            with state["lock"]:
                state["calls"] += 1
                if not state["failed_once"]:
                    state["failed_once"] = True
                    self.send_response(503)
                    self.end_headers()
                    return

            chosen = gold_by_id["abs_01"]
            for item in sample:
                if item["measure_name"] in user_prompt:
                    chosen = gold_by_id[item["id"]]
                    break
            body = json.dumps(
                {
                    "choices": [{"message": {"content": chosen}}],
                    "usage": {"completion_tokens": 64},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    ckpt = tmp_path / "run_ckpt.json"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res1 = run_live(
            items=sample,
            base_url=f"http://127.0.0.1:{port}",
            model="test-concurrent",
            max_tokens=256,
            temperature=0.0,
            api_key=None,
            concurrency=4,
            retries=2,
            checkpoint_path=ckpt,
            resume=False,
        )
        calls_after_first = state["calls"]
        # Resuming from the completed checkpoint should make zero new HTTP requests
        res2 = run_live(
            items=sample,
            base_url=f"http://127.0.0.1:{port}",
            model="test-concurrent",
            max_tokens=256,
            temperature=0.0,
            api_key=None,
            concurrency=4,
            retries=2,
            checkpoint_path=ckpt,
            resume=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res1["live_pass_rate"] == 1.0, res1["records"]
    assert [r["id"] for r in res1["records"]] == [it["id"] for it in sample]
    assert res1["live_tok_per_sec"] is not None and res1["live_tok_per_sec"] > 0
    assert calls_after_first == 5  # 4 items + 1 recovered 503 retry
    assert state["calls"] == calls_after_first  # resume skipped all 4 completed items
    assert res2["live_pass_rate"] == 1.0
