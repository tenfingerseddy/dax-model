"""Offline unit tests for DAX-Bench Hard TMDL generator and 3-gate execution harness."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks" / "hard"))
from build_model import build_tmdl_model  # noqa: E402
from build_model_v2 import build_tmdl_model_v2  # noqa: E402
from enterprise_catalog import ENTERPRISE_FUNCTIONS, ENTERPRISE_MEASURES  # noqa: E402
from dax_eval.compare import compare_runs, format_markdown  # noqa: E402
from dax_eval.context_pruner import build_dependency_graph, prune_model_context  # noqa: E402
from dax_eval.hard_runner import (  # noqa: E402
    DEFAULT_HARD_SUITE,
    DEFAULT_SCHEMA_MD,
    DEFAULT_SCHEMA_V2_MD,
    FORBIDDEN_BLIND_EXPORT_KEYS,
    build_hard_messages,
    compare_tables,
    export_blind_prompts,
    extract_hard_candidate_v2,
    grade_hard_item,
    resolve_schema_path,
    run_hard_live,
    wilson_ci_95,
)
from dax_eval.leaderboard import build_entry_from_run, main as leaderboard_main, merge_entry_scores, validate_entry  # noqa: E402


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


def test_wilson_ci_95_and_hard_leaderboard_submit() -> None:
    lo_24, hi_24 = wilson_ci_95(24, 24)
    assert 85.0 <= lo_24 <= 87.0 and hi_24 == 100.0
    lo_16, hi_16 = wilson_ci_95(16, 18)
    assert 66.0 <= lo_16 <= 68.0 and 96.0 <= hi_16 <= 98.0
    assert wilson_ci_95(0, 0) == (0.0, 0.0)

    hard_run = {
        "mode": "hard_live",
        "suite": "dax_bench_hard_v1",
        "model": "community-dax-14b",
        "self_repair": 0,
        "engine_verified": True,
        "syntax_checker_cmd": "dax-parse-jsonl",
        "items_total": 24,
        "passed": 19,
        "gate1_rate": 1.0,
        "gate2_rate": 0.7917,
        "gate3_rate": 1.0,
        "false_fix_rate": 0.0,
        "false_answer_rate": 0.5,
        "median_model_ms": 1450.2,
        "live_tok_per_sec": 18.4,
        "by_family": {"expanded_table_allexcept": {"total": 1, "passed": 1}},
    }
    entry = build_entry_from_run(
        hard_run,
        entry_id="community-dax-14b-q4km",
        model_name="Community DAX 14B",
        model_url="https://huggingface.co/example/community-dax-14b",
        base_model="Qwen/Qwen3-14B",
        artifact_type="standalone",
        params_total_b=14,
        params_active_b=14,
        quant="Q4_K_M",
        license_name="Apache-2.0",
        hardware="RTX 4090 24 GB",
        runtime="llama.cpp",
        contributor="@example",
        reproduce_cmd="python3 -m dax_eval.hard_runner --mode live --base-url http://127.0.0.1:8080 --model community-dax-14b",
    )
    assert entry["size_class"] == "workstation"
    assert entry["scores"]["dax_bench_hard_v1_passed"] == 19
    assert entry["scores"]["dax_bench_hard_v1_total"] == 24
    assert entry["scores"]["engine_verified"] is True
    assert entry["scores"]["false_answer_rate"] == 50.0
    assert entry["scores"]["tok_per_sec"] == 18.4
    assert validate_entry(entry, expected_slug="community-dax-14b-q4km") == []


def test_run_hard_live_syntax_repair_behaviour_rates_and_resume(tmp_path: Path) -> None:
    suite = json.loads(DEFAULT_HARD_SUITE.read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in suite["items"]}
    sample = [by_id["ASTRA-01"], by_id["FABLE-06"], by_id["FABLE-07"]]
    schema_text = DEFAULT_SCHEMA_MD.read_text(encoding="utf-8")

    # ASTRA-01 fails turn 1 with unbalanced paren, then repairs cleanly on turn 2.
    # FABLE-06 correctly keeps baseline; FABLE-07 falsely writes DAX (false_answer_rate = 1.0).
    state = {"lock": threading.Lock(), "calls": 0, "astra_attempts": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            first_user = req_body["messages"][1]["content"]
            with state["lock"]:
                state["calls"] += 1
                if "Task ID: ASTRA-01" in first_user:
                    state["astra_attempts"] += 1
                    if state["astra_attempts"] == 1:
                        content = json.dumps({"action": "author", "dax": "SUM('Sales'[Quantity]", "why": "unbalanced"})
                    else:
                        # Confirm repair feedback only shows syntax issues, never engine results
                        assert "syntax diagnostics" in req_body["messages"][-1]["content"]
                        content = json.dumps({"action": "author", "dax": sample[0]["gold_dax"], "why": "fixed"})
                elif "Task ID: FABLE-06" in first_user:
                    content = json.dumps({"action": "keep_baseline", "dax": None, "why": "already valid"})
                else:
                    content = json.dumps({"action": "author", "dax": "SUM('Budget'[BudgetAmount])", "why": "wrong"})

            body = json.dumps(
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {"completion_tokens": 48},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    ckpt = tmp_path / "hard_ckpt.json"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res1 = run_hard_live(
            sample,
            schema_text=schema_text,
            base_url=f"http://127.0.0.1:{port}",
            model="test-hard-live",
            self_repair=1,
            concurrency=1,
            run_engine=False,
            checkpoint_path=ckpt,
            resume=False,
        )
        calls_first = state["calls"]
        res2 = run_hard_live(
            sample,
            schema_text=schema_text,
            base_url=f"http://127.0.0.1:{port}",
            model="test-hard-live",
            self_repair=1,
            concurrency=1,
            run_engine=False,
            checkpoint_path=ckpt,
            resume=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res1["passed"] == 2 and res1["items_total"] == 3
    assert res1["records"][0]["rounds"] == 2 and res1["records"][0]["passed"]
    assert res1["false_fix_rate"] == 0.0
    assert res1["false_answer_rate"] == 1.0
    assert res1["live_tok_per_sec"] is not None and res1["live_tok_per_sec"] > 0
    assert calls_first == 4  # 2 for ASTRA-01 + 1 for FABLE-06 + 1 for FABLE-07
    assert state["calls"] == calls_first  # resume made zero extra HTTP requests
    assert res2["passed"] == 2


def test_build_tmdl_model_v2_has_100_measures_6_udfs_and_3_calc_groups(tmp_path: Path) -> None:
    assert len(ENTERPRISE_MEASURES) == 100
    assert len(ENTERPRISE_FUNCTIONS) == 6
    m_v2 = build_tmdl_model_v2(tmp_path / "model_v2", seed=0)

    db_tmdl = (m_v2 / "definition" / "database.tmdl").read_text(encoding="utf-8")
    assert "compatibilityLevel: 1702" in db_tmdl

    fns_tmdl = (m_v2 / "definition" / "functions.tmdl").read_text(encoding="utf-8")
    for fn_name in ENTERPRISE_FUNCTIONS:
        assert f"function {fn_name} =" in fns_tmdl

    sales_tmdl = (m_v2 / "definition" / "tables" / "Sales.tmdl").read_text(encoding="utf-8")
    assert sales_tmdl.count("\n\tmeasure '") == 100

    for cg in ("Time Calc.tmdl", "Channel View.tmdl", "Display Scale.tmdl"):
        assert (m_v2 / "definition" / "tables" / cg).is_file()


def test_grade_hard_v2_patch_measures_with_udfs_author_query_and_perf_gate() -> None:
    # 1. patch_measures supporting both measures and UDF function overrides
    patch_item = {
        "id": "V2-PATCH-TEST",
        "family": "enterprise_100m_repo_debug",
        "expect_action": "patch_measures",
        "baseline_measures": {"A": "SUM('Sales'[Quantity])", "B": "[A] * 2"},
        "baseline_functions": {"FxConvert": "(amount : NUMERIC VAL) => amount"},
        "query_slices": [],
    }
    res_patch = grade_hard_item(
        patch_item,
        "patch_measures",
        None,
        measures={"A": "SUM('Sales'[Quantity])"},
        functions={"FxConvert": "(amount : NUMERIC VAL) => amount * 1.0"},
        run_engine=False,
    )
    assert res_patch["passed"]

    # Reject unknown measure name in patch
    res_bad_patch = grade_hard_item(
        patch_item,
        "patch_measures",
        None,
        measures={"NonExistentMeasure": "1"},
        run_engine=False,
    )
    assert not res_bad_patch["passed"] and "unknown_measure_patch" in res_bad_patch["reason"]

    # 2. optimize_perf rejects forbidden anti-patterns offline
    perf_item = {
        "id": "V2-PERF-TEST",
        "family": "perf_50k_vertipaq",
        "expect_action": "optimize_perf",
        "forbidden_perf_patterns": [r"FILTER\s*\(\s*'Sales'"],
        "query_slices": [],
    }
    res_slow = grade_hard_item(
        perf_item,
        "optimize_perf",
        "CALCULATE([Net Sales], FILTER('Sales', 'Sales'[Channel] = \"Direct\"))",
        run_engine=False,
    )
    assert not res_slow["passed"] and ("perf_antipattern" in res_slow["reason"] or "forbidden_perf" in res_slow["reason"])
    res_fast = grade_hard_item(
        perf_item,
        "optimize_perf",
        "CALCULATE([Net Sales], KEEPFILTERS('Sales'[Channel] = \"Direct\"))",
        run_engine=False,
    )
    assert res_fast["passed"]

    # 3. author_query requires EVALUATE
    q_item = {
        "id": "V2-QUERY-TEST",
        "family": "full_dax_query",
        "expect_action": "author_query",
        "query_slices": [],
    }
    res_q_bad = grade_hard_item(q_item, "author_query", "SUM('Sales'[Quantity])", run_engine=False)
    assert not res_q_bad["passed"] and "missing_evaluate_clause" in res_q_bad["reason"]
    res_q_ok = grade_hard_item(
        q_item,
        "author_query",
        "EVALUATE SUMMARIZECOLUMNS('Store'[Region], \"Net\", [Net Sales])",
        run_engine=False,
    )
    assert res_q_ok["passed"]

    # 4. v2 leaderboard entry auto-detection
    v2_run = {
        "mode": "hard_grade",
        "suite": "dax_bench_hard_v2",
        "model": "v2-test-model",
        "engine_verified": True,
        "items_total": 18,
        "passed": 12,
        "gate1_rate": 1.0,
        "gate3_rate": 1.0,
    }
    v2_entry = build_entry_from_run(
        v2_run,
        entry_id="v2-test-model",
        model_name="V2 Test Model",
        model_url="https://example.com/v2",
        base_model="TestBase",
        artifact_type="api",
        params_total_b=None,
        params_active_b=None,
        quant="API",
        license_name="Proprietary",
        hardware="Cloud API",
        runtime="API",
        contributor="@test",
        reproduce_cmd="python3 -m dax_eval.hard_runner --suite benchmarks/hard/dax_bench_hard_v2.json --mode live",
    )
    assert v2_entry["scores"]["dax_bench_hard_v2_passed"] == 12
    assert v2_entry["scores"]["dax_bench_hard_v2_total"] == 18
    assert v2_entry["scores"]["dax_bench_hard_v1_passed"] is None
    assert validate_entry(v2_entry, expected_slug="v2-test-model") == []


def test_resolve_schema_path_auto_detects_v2_and_v1(tmp_path: Path) -> None:
    v2_path = DEFAULT_HARD_SUITE.parent / "dax_bench_hard_v2.json"
    v2_suite = json.loads(v2_path.read_text(encoding="utf-8"))
    v1_suite = json.loads(DEFAULT_HARD_SUITE.read_text(encoding="utf-8"))

    assert resolve_schema_path(v2_suite, v2_path) == DEFAULT_SCHEMA_V2_MD
    assert resolve_schema_path(v1_suite, DEFAULT_HARD_SUITE) == DEFAULT_SCHEMA_MD

    custom = tmp_path / "custom_schema.md"
    custom.write_text("# custom", encoding="utf-8")
    assert resolve_schema_path(v2_suite, v2_path, explicit_schema=custom) == custom


def test_run_hard_live_udf_only_patch_and_syntax_repair(tmp_path: Path) -> None:
    udf_item = {
        "id": "V2-UDF-REPAIR",
        "family": "enterprise_100m_repo_debug",
        "tier": "frontier@2026-12",
        "expect_action": "patch_measures",
        "prompt": "Fix the FxConvert UDF.",
        "baseline_functions": {"FxConvert": "(amount : NUMERIC VAL) => amount"},
        "baseline_measures": {"Net Sales AUD": "FxConvert([Net Sales])"},
        "query_slices": [],
    }
    state = {"calls": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            state["calls"] += 1
            if state["calls"] == 1:
                content = json.dumps(
                    {
                        "action": "patch_measures",
                        "dax": None,
                        "measures": None,
                        "functions": {"FxConvert": "(amount : NUMERIC VAL => amount * 1.0"},
                        "why": "broken paren in UDF",
                    }
                )
            else:
                assert "unbalanced_parens" in req_body["messages"][-1]["content"]
                content = json.dumps(
                    {
                        "action": "patch_measures",
                        "dax": None,
                        "measures": None,
                        "functions": {"FxConvert": "(amount : NUMERIC VAL) => amount * 1.0"},
                        "why": "fixed UDF",
                    }
                )
            body = json.dumps(
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {"completion_tokens": 32},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    ckpt = tmp_path / "udf_ckpt.json"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res = run_hard_live(
            [udf_item],
            schema_text=DEFAULT_SCHEMA_V2_MD.read_text(encoding="utf-8"),
            base_url=f"http://127.0.0.1:{port}",
            model="test-udf-live",
            suite_name="dax_bench_hard_v2",
            self_repair=1,
            run_engine=False,
            checkpoint_path=ckpt,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert state["calls"] == 2
    assert res["passed"] == 1
    assert res["records"][0]["rounds"] == 2
    assert res["records"][0]["functions"]["FxConvert"] == "(amount : NUMERIC VAL) => amount * 1.0"
    saved = json.loads(ckpt.read_text(encoding="utf-8"))
    assert saved["records"][0]["functions"]["FxConvert"] == "(amount : NUMERIC VAL) => amount * 1.0"


def test_compare_hard_runs_with_gates_tiers_and_ci() -> None:
    base = {
        "mode": "hard_grade",
        "suite": "dax_bench_hard_v2",
        "model": "model-a",
        "items_total": 3,
        "passed": 1,
        "pass_rate": 0.3333,
        "gate1_rate": 1.0,
        "gate2_rate": 0.6667,
        "gate3_rate": 0.3333,
        "median_engine_ms": 2100.0,
        "records": [
            {"id": "T1", "family": "repo_debug", "tier": "open_weight_hard@2026-12", "passed": True},
            {"id": "T2", "family": "perf_50k", "tier": "hard@2026-12", "passed": False},
            {"id": "T3", "family": "perf_50k", "tier": "frontier@2026-12", "passed": False},
        ],
    }
    cand = {
        "mode": "hard_grade",
        "suite": "dax_bench_hard_v2",
        "model": "model-b",
        "items_total": 3,
        "passed": 2,
        "pass_rate": 0.6667,
        "gate1_rate": 1.0,
        "gate2_rate": 1.0,
        "gate3_rate": 0.6667,
        "median_engine_ms": 1950.0,
        "records": [
            {"id": "T1", "family": "repo_debug", "tier": "open_weight_hard@2026-12", "passed": False},
            {"id": "T2", "family": "perf_50k", "tier": "hard@2026-12", "passed": True},
            {"id": "T3", "family": "perf_50k", "tier": "frontier@2026-12", "passed": True},
        ],
    }
    diff = compare_runs(base, cand)
    assert diff["kind"] == "hard"
    assert diff["fixed"] == ["T2", "T3"]
    assert diff["regressed"] == ["T1"]
    assert diff["pass_rate_delta_pp"] == 33.34
    assert diff["by_tier"]["frontier@2026-12"]["cand_passed"] == 1
    md = format_markdown(diff)
    assert "dax_bench_hard_v2" in md
    assert "95% CI" in md
    assert "Fixed IDs: T2, T3" in md
    assert "Regressed IDs: T1" in md


def test_build_tmdl_model_v2_parametric_seed_mutates_data_and_preserves_structure(tmp_path: Path) -> None:
    m0 = build_tmdl_model_v2(tmp_path / "v2_seed0", seed=0)
    m7 = build_tmdl_model_v2(tmp_path / "v2_seed7", seed=7)

    for tbl in ("Sales.tmdl", "FxRate.tmdl", "BridgeCustomerSegment.tmdl", "Product.tmdl", "Budget.tmdl", "InventorySnapshot.tmdl"):
        t0 = (m0 / "definition" / "tables" / tbl).read_text(encoding="utf-8")
        t7 = (m7 / "definition" / "tables" / tbl).read_text(encoding="utf-8")
        assert t0 != t7, f"{tbl} did not mutate between seed 0 and seed 7"

    # Both seeds keep exact 100 measures, 6 UDFs, 3 Calc Groups, and compat 1702
    assert (m7 / "definition" / "tables" / "Sales.tmdl").read_text(encoding="utf-8").count("\n\tmeasure '") == 100
    assert "compatibilityLevel: 1702" in (m7 / "definition" / "database.tmdl").read_text(encoding="utf-8")
    assert (m0 / "definition" / "functions.tmdl").read_text(encoding="utf-8") == (m7 / "definition" / "functions.tmdl").read_text(encoding="utf-8")


def test_export_blind_prompts_has_zero_leaks_for_v1_and_v2() -> None:
    v1_suite = json.loads(DEFAULT_HARD_SUITE.read_text(encoding="utf-8"))
    v2_path = DEFAULT_HARD_SUITE.parent / "dax_bench_hard_v2.json"
    v2_suite = json.loads(v2_path.read_text(encoding="utf-8"))

    for suite, schema_path, expected_count in (
        (v1_suite, DEFAULT_SCHEMA_MD, 24),
        (v2_suite, DEFAULT_SCHEMA_V2_MD, 18),
    ):
        pack = export_blind_prompts(suite, schema_path.read_text(encoding="utf-8"))
        assert pack["count"] == expected_count
        assert len(pack["items"]) == expected_count
        raw = json.dumps(pack)
        for bad_key in FORBIDDEN_BLIND_EXPORT_KEYS:
            assert f'"{bad_key}"' not in raw


def test_leaderboard_submit_merge_preserves_multi_suite_scores(tmp_path: Path) -> None:
    entries_dir = tmp_path / "entries"
    run_100 = tmp_path / "run_100.json"
    run_100.write_text(
        json.dumps(
            {
                "mode": "live",
                "items_total": 100,
                "self_repair": 0,
                "live_pass_rate": 0.84,
                "live_syntax_rate": 0.99,
                "live_schema_ok_rate": 0.97,
                "live_zero_iferror_rate": 1.0,
                "live_median_latency_ms": 620.5,
                "live_tok_per_sec": 19.2,
                "syntax_checker_cmd": "dax-parse-jsonl",
                "by_category": {"time_intel_au_fy": {"total": 6, "passed": 5}},
            }
        ),
        encoding="utf-8",
    )
    run_v2 = tmp_path / "run_v2.json"
    run_v2.write_text(
        json.dumps(
            {
                "mode": "hard_live",
                "suite": "dax_bench_hard_v2",
                "items_total": 18,
                "passed": 15,
                "gate1_rate": 1.0,
                "gate2_rate": 0.8889,
                "gate3_rate": 0.8333,
                "false_fix_rate": 0.0,
                "false_answer_rate": 0.0,
                "median_model_ms": 1850.0,
                "engine_verified": True,
                "syntax_checker_cmd": "dax-parse-jsonl",
                "by_family": {"enterprise_100m_repo_debug": {"total": 3, "passed": 3}},
            }
        ),
        encoding="utf-8",
    )

    common = [
        "--id", "multi-suite-7b",
        "--model-name", "Multi Suite 7B",
        "--model-url", "https://huggingface.co/example/multi-suite-7b",
        "--base-model", "Qwen/Qwen3-8B",
        "--artifact-type", "standalone",
        "--params-total-b", "7",
        "--quant", "Q4_K_M",
        "--license", "Apache-2.0",
        "--hardware", "RTX 4090",
        "--runtime", "llama.cpp",
        "--contributor", "@example",
        "--reproduce-cmd", "dax-eval --mode live",
        "--entries-dir", str(entries_dir),
    ]
    assert leaderboard_main(["submit", str(run_100), *common]) == 0
    assert leaderboard_main(["submit", str(run_v2), *common, "--merge"]) == 0

    merged = json.loads((entries_dir / "multi-suite-7b.json").read_text(encoding="utf-8"))
    assert merged["scores"]["dax_bench_100_pass_at_1"] == 84.0
    assert merged["scores"]["dax_bench_hard_v2_passed"] == 15
    assert merged["scores"]["dax_bench_hard_v2_total"] == 18
    assert merged["scores"]["engine_verified"] is True
    assert merged["scores"]["parser_verified"] is True
    assert validate_entry(merged, expected_slug="multi-suite-7b") == []

    # Direct helper check: merging a non-engine run keeps engine_verified=True
    e2 = merge_entry_scores(merged, {"scores": {"engine_verified": False, "dax_bench_hard_v1_passed": 20, "dax_bench_hard_v1_total": 24}})
    assert e2["scores"]["engine_verified"] is True
    assert e2["scores"]["dax_bench_100_pass_at_1"] == 84.0
    assert e2["scores"]["dax_bench_hard_v2_passed"] == 15
    assert e2["scores"]["dax_bench_hard_v1_passed"] == 20


def test_extract_hard_candidate_normalizes_bracketed_measure_keys() -> None:
    raw = json.dumps(
        {
            "action": "patch_measures",
            "dax": None,
            "measures": {
                "[Net Sales]": "SUM('Sales'[Quantity])",
                "'Sales'[Gross Margin]": "SUM('Sales'[UnitPrice])",
                "Order Count": "DISTINCTCOUNT('Sales'[SalesOrderKey])",
            },
            "why": "normalized keys",
        }
    )
    act, dax, measures, funcs, why = extract_hard_candidate_v2(raw)
    assert act == "patch_measures" and dax is None and funcs is None and why == "normalized keys"
    assert measures == {
        "Net Sales": "SUM('Sales'[Quantity])",
        "Gross Margin": "SUM('Sales'[UnitPrice])",
        "Order Count": "DISTINCTCOUNT('Sales'[SalesOrderKey])",
    }


def test_run_hard_live_forwards_thinking_sampling_and_detects_reasoning_cutoff(tmp_path: Path) -> None:
    seen_payloads: list[dict[str, object]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_payloads.append(req_body)
            # Simulate a thinking cutoff: empty content + non-empty reasoning_content
            body = json.dumps(
                {
                    "choices": [{"message": {"content": "", "reasoning_content": "Still tracing filter context..."}}],
                    "usage": {"completion_tokens": 4096},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    item = {
        "id": "V2-CUTOFF-TEST",
        "family": "expanded_tables",
        "tier": "hard@2026-12",
        "expect_action": "author",
        "prompt": "Compute net sales.",
        "query_slices": [],
    }
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        res = run_hard_live(
            [item],
            schema_text=DEFAULT_SCHEMA_MD.read_text(encoding="utf-8"),
            base_url=f"http://127.0.0.1:{port}",
            model="qwen4-thinking",
            temperature=0.6,
            top_p=0.95,
            presence_penalty=0.2,
            seed=99,
            run_engine=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert len(seen_payloads) == 1
    assert seen_payloads[0]["temperature"] == 0.6
    assert seen_payloads[0]["top_p"] == 0.95
    assert seen_payloads[0]["presence_penalty"] == 0.2
    assert seen_payloads[0]["seed"] == 99
    assert res["passed"] == 0
    assert res["records"][0]["got_action"] == "parse_error"
    assert res["records"][0]["why"] == "truncated_thinking"


def test_context_pruner_preserves_100pct_gold_recall_and_cuts_100m_prompt_size() -> None:
    v2_path = DEFAULT_HARD_SUITE.parent / "dax_bench_hard_v2.json"
    v2_suite = json.loads(v2_path.read_text(encoding="utf-8"))
    schema_v2 = DEFAULT_SCHEMA_V2_MD.read_text(encoding="utf-8")

    repo_items = [it for it in v2_suite["items"] if len(it.get("baseline_measures") or {}) >= 50]
    assert len(repo_items) == 4
    for it in repo_items:
        bm = it["baseline_measures"]
        bf = it.get("baseline_functions") or {}
        pm, pf = prune_model_context(it["prompt"], bm, bf)
        assert len(pm) < len(bm)
        # 100% gold recall: every measure/UDF modified by gold MUST survive pruning
        for gm in (it.get("gold_measures") or {}):
            assert gm in pm, f"{it['id']} pruned away gold measure {gm}"
        for gf in (it.get("gold_functions") or {}):
            assert gf in pf, f"{it['id']} pruned away gold function {gf}"

        # Confirm build_hard_messages(..., prune_context=True) shrinks prompt size substantially
        full_len = len(build_hard_messages(it, schema_v2, prune_context=False)[1]["content"])
        pruned_len = len(build_hard_messages(it, schema_v2, prune_context=True)[1]["content"])
        cap = 0.70 if it["expect_action"] == "patch_measures" else 0.85
        assert pruned_len < full_len * cap


def test_build_dependency_graph_tracks_measure_and_udf_edges() -> None:
    measures = {
        "Net Sales": "SUM('Sales'[UnitPrice])",
        "Net Sales AUD": "FxConvert([Net Sales], \"AUD\", MAX('Date'[Date]))",
        "Budget Var %": "VarianceStrict([Net Sales AUD], [Budget Total])",
        "Budget Total": "SUM('Budget'[BudgetAmount])",
    }
    fns = {
        "FxConvert": "(a : NUMERIC VAL, c : STRING VAL, d : DATETIME VAL) => a",
        "VarianceStrict": "(a : NUMERIC VAL, b : NUMERIC VAL) => DIVIDE(a - b, b)",
    }
    up, down, used_fns = build_dependency_graph(measures, fns)
    assert up["Budget Var %"] == {"Net Sales AUD", "Budget Total"}
    assert down["Net Sales"] == {"Net Sales AUD"}
    assert used_fns["Net Sales AUD"] == {"FxConvert"}
    assert used_fns["Budget Var %"] == {"VarianceStrict"}


def test_extract_fabric_error_text_and_compile_repair(monkeypatch) -> None:
    from dax_eval import hard_runner as hr

    raw = (
        'DAX engine error: {"code": "DatasetExecuteQueriesError", '
        '"pbi.error": {"details": [{"detail": {"value": "Query (7, 36) Multiple table arguments are not allowed in REMOVEFILTERS."}}, '
        '{"detail": {"value": "3241803810"}}]}}'
    )
    clean = hr._extract_fabric_error_text(raw)
    assert "Multiple table arguments are not allowed" in clean
    assert "3241803810" not in clean

    calls = {"n": 0}

    def fake_execute(ws, ds, query, access_token=None):
        calls["n"] += 1
        if "REMOVEFILTERS('Product', 'Store')" in query:
            raise RuntimeError(raw)
        return ([{"[v]": 123.0}], 42.0)

    monkeypatch.setattr(hr, "execute_dax", fake_execute)
    item = {"id": "T1", "measure_name": "M1", "measure_table": "Sales"}
    errs = hr._engine_compile_repair_issues(
        item,
        "author",
        "CALCULATE([Net Sales], REMOVEFILTERS('Product', 'Store'))",
        None,
        None,
        workspace_id="w",
        dataset_id="d",
    )
    assert len(errs) == 1
    assert "Tabular Engine compile error:" in errs[0]
    assert "Multiple table arguments" in errs[0]

    ok_errs = hr._engine_compile_repair_issues(
        item,
        "author",
        "CALCULATE([Net Sales], REMOVEFILTERS('Product'), REMOVEFILTERS('Store'))",
        None,
        None,
        workspace_id="w",
        dataset_id="d",
    )
    assert ok_errs == []
    assert calls["n"] == 2


def test_diagnose_classifies_tabular_engine_and_restraint_buckets() -> None:
    from dax_eval.diagnose import classify_hard_failure, diagnose_run

    run = {
        "model": "test-model",
        "suite": "dax_bench_hard_v1",
        "records": [
            {"id": "T1", "passed": True, "gate1_syntax": True, "expect_action": "author", "got_action": "author", "reason": "ok"},
            {
                "id": "T2", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author",
                "reason": 'T2:engine_error({"details":[{"detail":{"value":"Multiple table arguments are not allowed in REMOVEFILTERS."}}]})',
            },
            {
                "id": "T3", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author",
                "reason": 'T3:engine_error({"details":[{"detail":{"value":"Failed to resolve name \'SELECTVALUE\'."}}]})',
            },
            {
                "id": "T4", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author",
                "reason": 'T4:engine_error({"details":[{"detail":{"value":"The syntax for \'Cells\' is incorrect."}}]})',
            },
            {
                "id": "T5", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author",
                "reason": 'T5:engine_error({"details":[{"detail":{"value":"The MIN function only accepts a column reference."}}]})',
            },
            {
                "id": "T6", "passed": False, "gate1_syntax": True, "expect_action": "abstain_missing_schema", "got_action": "author",
                "reason": "expected abstain_missing_schema, got author",
            },
            {
                "id": "T7", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author",
                "reason": "T7:cell_mismatch(expected=10,actual=5)",
            },
        ],
    }
    assert classify_hard_failure(run["records"][1])[0] == "multi_table_removefilters"
    assert classify_hard_failure(run["records"][2])[0] == "unresolved_name"
    assert classify_hard_failure(run["records"][3])[0] == "reserved_keyword_var"
    assert classify_hard_failure(run["records"][4])[0] == "non_column_agg"
    assert classify_hard_failure(run["records"][5])[0] == "false_answer"
    diag = diagnose_run(run)
    assert diag["passed"] == 1
    assert diag["repairable_failures"] == 4
    assert diag["semantic_mismatches"] == 1
    assert diag["repairable_ceiling_pct"] == 71.4


def test_diagnose_compare_tracks_wins_regressions_and_deltas() -> None:
    from dax_eval.diagnose import compare_diagnostics

    base = {
        "model": "base", "suite": "dax_bench_hard_v1",
        "records": [
            {"id": "A1", "passed": True, "gate1_syntax": True, "expect_action": "author", "got_action": "author", "reason": "ok"},
            {"id": "A2", "passed": False, "gate1_syntax": False, "expect_action": "author", "got_action": "author", "reason": "dax_parser: err"},
        ],
    }
    cand = {
        "model": "cand", "suite": "dax_bench_hard_v1",
        "records": [
            {"id": "A1", "passed": False, "gate1_syntax": True, "expect_action": "author", "got_action": "author", "reason": "cell_mismatch"},
            {"id": "A2", "passed": True, "gate1_syntax": True, "expect_action": "author", "got_action": "author", "reason": "ok"},
        ],
    }
    cmp = compare_diagnostics(base, cand)
    assert cmp["new_wins"] == ["A2"]
    assert cmp["regressions"] == ["A1"]
    assert cmp["taxonomy_delta"] == {"cell_mismatch": 1, "dax_parser_syntax": -1}


def test_diagnose_cli_runs_markdown_and_json(tmp_path: Path, capsys) -> None:
    from dax_eval.diagnose import main as diag_main

    run_p = tmp_path / "run.json"
    run_p.write_text(json.dumps({
        "model": "m1", "suite": "dax_bench_hard_v1",
        "records": [{"id": "X1", "passed": False, "gate1_syntax": True, "expect_action": "keep_baseline", "got_action": "fix", "reason": "expected keep_baseline"}],
    }), encoding="utf-8")
    assert diag_main([str(run_p), "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["taxonomy"] == {"false_fix": 1}
    assert diag_main([str(run_p)]) == 0
    md = capsys.readouterr().out
    assert "Failure Diagnostics: m1" in md and "false_fix" in md


def test_compile_traps_preflight_catches_all_five_tabular_engine_errors() -> None:
    from dax_eval.checker import check_dax_compile_traps

    assert any("multi_table_removefilters" in t for t in check_dax_compile_traps("CALCULATE([Net Sales], REMOVEFILTERS('Product', 'Store'))"))
    assert any("cross_table_removefilters" in t for t in check_dax_compile_traps("CALCULATE([Net Sales], REMOVEFILTERS('Product'[Color], 'Store'[Region]))"))
    assert any("unresolved_dax_func(SELECTVALUE)" in t for t in check_dax_compile_traps("SELECTVALUE('Product'[Color])"))
    assert any("unresolved_dax_func(KEEPVALUES)" in t for t in check_dax_compile_traps("CALCULATE([Net Sales], KEEPVALUES('Date'[Year] = 2025))"))
    assert any("multi_arg_values" in t for t in check_dax_compile_traps("VALUES('Product'[Category], 'Store'[Region])"))
    assert any("reserved_keyword_var(Cells)" in t for t in check_dax_compile_traps("VAR Cells = VALUES('Date'[YearMonth]) RETURN COUNTROWS(Cells)"))
    assert any("non_column_sum" in t for t in check_dax_compile_traps("SUM('Sales'[Quantity] * 'Sales'[UnitPrice])"))
    assert any("non_column_min" in t for t in check_dax_compile_traps("MIN([Net Sales] + 1)"))
    assert any("unresolved_dax_func(NOTBLANK)" in t for t in check_dax_compile_traps("IF(NOTBLANK([Net Sales]), 1, 0)"))
    assert any("isempty_on_column" in t for t in check_dax_compile_traps("FILTER('Sales', NOT ISEMPTY('Sales'[ShipDate]))"))
    assert any("multi_arg_or" in t for t in check_dax_compile_traps("OR(A = 1, B = 2, C = 3)"))
    assert any("sql_not_in" in t for t in check_dax_compile_traps("FILTER('Product', 'Product'[ProductKey] NOT IN ExcludedKeys)"))
    assert any("selectcolumns_missing_name" in t for t in check_dax_compile_traps("SELECTCOLUMNS(StartingSet, 'Product'[Color])"))
    assert check_dax_compile_traps("ISEMPTY('Sales')") == []
    assert check_dax_compile_traps("OR(A = 1, B = 2)") == []
    assert check_dax_compile_traps('SELECTCOLUMNS(StartingSet, "Color", \'Product\'[Color])') == []

    # Zero false positives on valid DAX patterns (2-arg MAX/MIN, same-table multi-column REMOVEFILTERS, bare column SUM)
    assert check_dax_compile_traps("MAX(0, [Net Sales])") == []
    assert check_dax_compile_traps("MIN(1, [Margin %])") == []
    assert check_dax_compile_traps("CALCULATE([Net Sales], REMOVEFILTERS('Product'[Color], 'Product'[Brand]))") == []
    assert check_dax_compile_traps("SUM('Sales'[Quantity])") == []


def test_extract_hard_candidate_handles_literal_newlines_and_double_escaped_dax() -> None:
    from dax_eval.hard_runner import extract_hard_candidate_v2

    raw_literal = '```json\n{"action": "author", "dax": "VAR x = 1\nRETURN x", "why": "ok"}\n```'
    act, dax, _, _, _ = extract_hard_candidate_v2(raw_literal)
    assert act == "author"
    assert dax == "VAR x = 1\nRETURN x"

    raw_dbl = '{"action": "author", "dax": "VAR x = 1\\\\nRETURN x", "why": "ok"}'
    act2, dax2, _, _, _ = extract_hard_candidate_v2(raw_dbl)
    assert act2 == "author"
    assert dax2 == "VAR x = 1\nRETURN x"

    raw_meas = '{"action": "patch_measures", "dax": null, "measures": {"Sales\'[Matched Budget]": "SUM(Budget[BudgetAmount])"}, "why": "fix"}'
    act3, _, meas3, _, _ = extract_hard_candidate_v2(raw_meas)
    assert act3 == "patch_measures"
    assert meas3 == {"Matched Budget": "SUM(Budget[BudgetAmount])"}


def test_compile_traps_zero_false_positives_across_all_142_gold_benchmarks() -> None:
    from dax_eval.checker import check_dax_compile_traps

    repo_root = DEFAULT_HARD_SUITE.parent.parent.parent
    b100 = json.loads((repo_root / "benchmarks" / "dax_bench_100.json").read_text(encoding="utf-8"))
    for it in b100.get("items", b100):
        gold = it.get("gold_dax") or it.get("reference_dax") or ""
        if gold:
            assert check_dax_compile_traps(gold) == [], f"False positive on {it.get('id')}: {check_dax_compile_traps(gold)}"

    for sp in (DEFAULT_HARD_SUITE, DEFAULT_HARD_SUITE.parent / "dax_bench_hard_v2.json"):
        suite = json.loads(sp.read_text(encoding="utf-8"))
        for it in suite["items"]:
            if it.get("gold_dax"):
                assert check_dax_compile_traps(it["gold_dax"]) == [], f"False positive on {it['id']}: {check_dax_compile_traps(it['gold_dax'])}"
            for mn, mv in (it.get("gold_measures") or {}).items():
                assert check_dax_compile_traps(mv) == [], f"False positive on {it['id']} {mn}: {check_dax_compile_traps(mv)}"


def test_prune_schema_markdown_preserves_100pct_hard_v2_gold_recall() -> None:
    from dax_eval.context_pruner import MEASURE_REF_RE
    from dax_eval.hard_runner import build_hard_messages

    hard_dir = DEFAULT_HARD_SUITE.parent
    schema_v2 = (hard_dir / "canonical_schema_v2.md").read_text(encoding="utf-8")
    suite_v2 = json.loads((hard_dir / "dax_bench_hard_v2.json").read_text(encoding="utf-8"))["items"]
    catalog_all = set(MEASURE_REF_RE.findall(schema_v2[schema_v2.find("## Enterprise 100-Measure Catalog") :]))

    for it in suite_v2:
        full_u = build_hard_messages(it, schema_v2, prune_context=False)[1]["content"]
        pruned_u = build_hard_messages(it, schema_v2, prune_context=True)[1]["content"]
        assert len(pruned_u) < len(full_u), f"Expected schema catalog pruning on {it['id']}"
        for sec in ("## Tables and Columns", "## Relationships", "## Calculation Groups", "## Model-Level DAX User-Defined Functions"):
            assert sec in pruned_u
        gold_txt = str(it.get("gold_dax") or "") + "\n" + "\n".join(str(v) for v in (it.get("gold_measures") or {}).values())
        for ref in sorted(set(MEASURE_REF_RE.findall(gold_txt)) & catalog_all):
            assert f"[{ref}]" in pruned_u, f"Pruned away gold measure [{ref}] on {it['id']}"


def test_diagnose_classifies_live_fabric_udf_join_rowctx_and_parse_buckets() -> None:
    from dax_eval.diagnose import classify_hard_failure, diagnose_run

    cases = [
        ({"id": "T1", "passed": False, "expect_action": "author", "got_action": "author", "gate1_syntax": True, "reason": "S1:engine_error(A single value for column 'Quantity' in table 'Sales' cannot be determined.)"}, "bare_column_no_row_context"),
        ({"id": "T2", "passed": False, "expect_action": "optimize_perf", "got_action": "optimize", "gate1_syntax": True, "reason": "S1:engine_error(Too many arguments were passed to the NATURALINNERJOIN function.)"}, "natural_join_error"),
        ({"id": "T3", "passed": False, "expect_action": "author_query", "got_action": "author_query", "gate1_syntax": True, "reason": "Q1:engine_error(Interface not implemented.)"}, "udf_interface_not_implemented"),
        ({"id": "T4", "passed": False, "expect_action": "author", "got_action": "author", "gate1_syntax": True, "reason": "S1:engine_error(REMOVEFILTERS function cannot be used as a table expression.)"}, "removefilters_or_keepfilters_misuse"),
        ({"id": "T5", "passed": False, "expect_action": "author", "got_action": "author", "gate1_syntax": True, "reason": "S1:engine_error(Function 'ADDCOLUMNS' cannot add column [_Net] since it already exists.)"}, "table_or_addcolumns_api"),
        ({"id": "T6", "passed": False, "expect_action": "author_query", "got_action": "parse_error", "gate1_syntax": False, "reason": "wrong_action(expected=author_query,got=parse_error)"}, "parse_error"),
    ]
    for rec, expected_bucket in cases:
        b, _ = classify_hard_failure(rec)
        assert b == expected_bucket, f"{rec['id']}: expected {expected_bucket}, got {b}"

    diag = diagnose_run({"model": "test", "suite": "v2", "records": [c[0] for c in cases]})
    assert diag["repairable_failures"] == len(cases)
    assert diag["repairable_ceiling_pct"] == 100.0


def test_live_v7_compile_traps_and_udf_in_measures_routing() -> None:
    from dax_eval.checker import check_dax_compile_traps
    from dax_eval.hard_runner import extract_hard_candidate_v2

    assert any("var_inline_lambda" in t for t in check_dax_compile_traps("VAR _f = (x) => x + 1 RETURN _f(2)"))
    assert any("invalid_arg_count_datesbetween" in t for t in check_dax_compile_traps("DATESBETWEEN('Date'[Date], MIN('Date'[Date]))"))
    assert any("invalid_arg_count_treatas" in t for t in check_dax_compile_traps("TREATAS(VALUES('Product'[Category]))"))
    assert any("invalid_pathitem_type" in t for t in check_dax_compile_traps('PATHITEM("A|B", 1, "TEXT")'))
    assert any("invalid_pathitem_type" in t for t in check_dax_compile_traps("PATHITEMREVERSE(p, 1, STRING)"))
    # Valid DAX forms must remain zero-FP
    assert check_dax_compile_traps("DATESBETWEEN('Date'[Date], DATE(2025,1,1), DATE(2025,12,31))") == []
    assert check_dax_compile_traps("TREATAS(VALUES('Product'[Category]), 'Budget'[Category])") == []
    assert check_dax_compile_traps('PATHITEM("A|B", 1, TEXT)') == []
    assert check_dax_compile_traps('PATHITEMREVERSE("A|B", 1, 1)') == []
    assert check_dax_compile_traps("DEFINE FUNCTION F = (x : NUMERIC VAL) => x + 1 EVALUATE ROW(\"V\", F(2))") == []

    raw = json.dumps({
        "action": "patch_measures",
        "measures": {
            "FxConvert": "(amount : NUMERIC VAL, rate : NUMERIC VAL) => amount * rate",
            "Net Sales AUD": "SUMX('Sales', FxConvert('Sales'[Amount], 1.0))",
        },
        "why": "fixed fx direction",
    })
    act, _, meas, fns, _ = extract_hard_candidate_v2(raw)
    assert act == "patch_measures"
    assert meas == {"Net Sales AUD": "SUMX('Sales', FxConvert('Sales'[Amount], 1.0))"}
    assert fns == {"FxConvert": "(amount : NUMERIC VAL, rate : NUMERIC VAL) => amount * rate"}


def test_hard_runner_fixes_429_retry_patch_define_and_dynamic_measure_table(monkeypatch) -> None:
    import subprocess
    from dax_eval import hard_runner as hr

    # 1. Dynamic measure_table in build_hard_messages (never hardcode 'Sales')
    msgs = hr.build_hard_messages(
        {
            "id": "GA-01",
            "prompt": "Fix [Net Claims]",
            "measure_table": "Claims",
            "baseline_measures": {"Net Claims": "SUM('Claims'[Amount])"},
        },
        "# Schema\n- Claims(Amount)",
    )
    assert "on table 'Claims'" in msgs[1]["content"]
    assert "MEASURE 'Claims'[Net Claims]" in msgs[1]["content"]
    assert "on table 'Sales'" not in msgs[1]["content"]

    # 2. _engine_compile_repair_issues for patch_measures includes DEFINE + table_name + functions
    captured = {}

    def fake_exec(ws, ds, q, access_token=None):
        captured["q"] = q
        return ([{"[Net Claims]": 10.0}], 12.0)

    monkeypatch.setattr(hr, "execute_dax", fake_exec)
    errs = hr._engine_compile_repair_issues(
        {
            "id": "GA-01",
            "measure_table": "Claims",
            "baseline_measures": {"Net Claims": "SUM('Claims'[Amount])"},
            "baseline_functions": {"ToUSD": "(x : NUMERIC VAL) => x"},
        },
        "patch_measures",
        None,
        {"Net Claims": "ToUSD(SUM('Claims'[Amount]))"},
        None,
        workspace_id="w",
        dataset_id="d",
    )
    assert errs == []
    assert captured["q"].startswith("DEFINE\n")
    assert "MEASURE 'Claims'[Net Claims]" in captured["q"]
    assert "FUNCTION ToUSD" in captured["q"]

    # 3. _fab_execute_dax retries HTTP 429 instead of returning empty rows!
    calls = {"n": 0}
    monkeypatch.setattr(hr.time, "sleep", lambda _: None)

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status_code": 429, "text": ""}), stderr="")
        return subprocess.CompletedProcess(
            cmd, 0,
            stdout=json.dumps({"status_code": 200, "text": {"results": [{"tables": [{"rows": [{"[v]": 99}]}]}]}}),
            stderr="",
        )

    monkeypatch.setattr(hr.subprocess, "run", fake_run)
    rows, _ = hr._fab_execute_dax("w", "d", "EVALUATE ROW(\"v\", 99)")
    assert calls["n"] == 2
    assert rows == [{"[v]": 99}]


def test_v328_empty_define_window_blanks_and_topn_order_traps() -> None:
    from dax_eval.checker import check_dax_compile_traps

    # 1. Empty DEFINE immediately followed by EVALUATE
    assert any("empty_define_block" in t for t in check_dax_compile_traps("DEFINE\n    EVALUATE ROW(\"x\", 1)"))
    assert any("empty_define_block" in t for t in check_dax_compile_traps("DEFINE /* comment */ EVALUATE VALUES('Dim'[A])"))
    assert check_dax_compile_traps("DEFINE VAR _x = 1 EVALUATE ROW(\"x\", _x)") == []
    assert check_dax_compile_traps("DEFINE MEASURE 'Sales'[M] = 1 EVALUATE ROW(\"x\", [M])") == []

    # 2. WINDOW 7th arg (blanks) only accepts DEFAULT or omitted in Tabular Engine
    assert any(
        "invalid_window_blanks" in t
        for t in check_dax_compile_traps("WINDOW(1, ABS, 0, REL, ALL('Cal'[YM]), ORDERBY('Cal'[YM], ASC), KEEP)")
    )
    assert any(
        "invalid_window_blanks" in t
        for t in check_dax_compile_traps(
            "WINDOW(1, ABS, 0, REL, ALL('Cal'[YM]), ORDERBY('Cal'[YM], ASC), PARTITIONBY('Cal'[FY]))"
        )
    )
    assert check_dax_compile_traps("WINDOW(1, ABS, 0, REL, ALL('Cal'[YM]), ORDERBY('Cal'[YM], ASC), DEFAULT, PARTITIONBY('Cal'[FY]))") == []
    assert check_dax_compile_traps("WINDOW(1, ABS, 0, REL, ALL('Cal'[YM]), ORDERBY('Cal'[YM], ASC), , PARTITIONBY('Cal'[FY]))") == []

    # 3. TOPN order arguments (indices 3, 5, ...) must be DESC/ASC/0/1/FALSE/TRUE
    assert any("invalid_topn_order" in t for t in check_dax_compile_traps('TOPN(5, VALUES(\'P\'[Name]), [Rev], "DESC")'))
    assert any("invalid_topn_order" in t for t in check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], DESCENDING)"))
    assert any("invalid_topn_order" in t for t in check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], 'P'[Name])"))
    assert any("invalid_topn_order" in t for t in check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], DESC, 'P'[Name], -1)"))
    assert check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], DESC, 'P'[Name], ASC)") == []
    assert check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], 0, 'P'[Name], 1)") == []
    assert check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev], FALSE(), 'P'[Name], TRUE())") == []
    assert check_dax_compile_traps("TOPN(5, VALUES('P'[Name]), [Rev])") == []

