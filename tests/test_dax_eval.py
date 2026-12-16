"""Unit tests for the local DAX evaluation harness."""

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
)
from dax_eval.lint import lint_dax
from dax_eval.prompts import build_messages
from dax_eval.runner import DEFAULT_BENCHMARK, run_live, run_oracle
from dax_eval.tmdl import load_tmdl_schema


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
    assert len(controls) == 6
    for it in controls:
        ap = count_antipatterns(it["baseline_dax"])
        assert ap["total"] == 0, f"{it['id']} triggered anti-patterns: {ap}"


def test_oracle_passes_all_60_gold_and_rejects_all_buggy_baselines() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    items = suite["items"]
    assert len(items) == 60
    for item in items:
        msgs = build_messages(item)
        assert len(msgs) == 2 and msgs[0]["role"] == "system" and msgs[1]["role"] == "user"

    summary = run_oracle(items)
    assert summary["oracle_gold_pass_rate"] == 1.0, summary["gold_failures"]
    assert summary["buggy_baseline_reject_rate"] == 1.0, summary["buggy_survivors"]
    assert summary["buggy_baselines_checked"] == 24


def test_tmdl_loader_and_lint_cli(tmp_path: Path) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    (tables / "Sales.tmdl").write_text(
        "table Sales\n"
        "\tcolumn 'Net Amount'\n"
        "\tcolumn 'Order Date'\n"
        "\tcolumn 'Ship Date'\n"
        "\tmeasure Revenue = SUM(Sales[Net Amount])\n",
        encoding="utf-8",
    )
    (tables / "Calendar.tmdl").write_text(
        "table Calendar\n"
        "\tcolumn Date\n",
        encoding="utf-8",
    )
    (tmp_path / "relationships.tmdl").write_text(
        "relationship r1\n"
        "\tfromColumn: Sales.'Order Date'\n"
        "\ttoColumn: Calendar.Date\n\n"
        "relationship r2\n"
        "\tisActive: false\n"
        "\tfromColumn: Sales.'Ship Date'\n"
        "\ttoColumn: Calendar.Date\n",
        encoding="utf-8",
    )

    schema = load_tmdl_schema(tmp_path)
    assert "Net Amount" in schema["tables"]["Sales"]["columns"]
    assert "Revenue" in schema["tables"]["Sales"]["measures"]
    assert any("[INACTIVE]" in r for r in schema["relationships"])

    clean = lint_dax('CALCULATE([Revenue], DATESYTD(\'Calendar\'[Date], "6/30"))', schema=schema)
    assert clean["ok"], clean

    bad = lint_dax(
        "CALCULATE(IFERROR(SUM(Sales[Fake Col]) / 1, 0), KEEPFILTERS(DATESYTD('Calendar'[Date])))",
        schema=schema,
    )
    assert not bad["ok"]
    codes = {i["code"] for i in bad["issues"]}
    assert "iferror" in codes
    assert "keepfilters_time_intel_trap" in codes
    assert "missing_schema_ref" in codes


def test_live_runner_end_to_end_over_local_http() -> None:
    suite = json.loads(Path(DEFAULT_BENCHMARK).read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in suite["items"]}
    sample = [by_id["kf_01"], by_id["ti_01"], by_id["dbg_01"], by_id["abs_01"]]
    replies = [
        json.dumps({"action": it["expect_action"], "dax": it["gold_dax"], "why": "test"})
        for it in sample
    ]
    idx = {"n": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            content = replies[idx["n"]]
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
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        res = run_live(
            items=sample,
            base_url=f"http://127.0.0.1:{port}",
            model="test-dax",
            max_tokens=256,
            temperature=0.0,
            api_key=None,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res["live_pass_rate"] == 1.0, res["records"]
    assert res["live_syntax_rate"] == 1.0
    assert res["live_schema_ok_rate"] == 1.0
    assert res["live_zero_iferror_rate"] == 1.0
    assert res["live_median_latency_ms"] >= 0.0
