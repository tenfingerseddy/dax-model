"""Unit tests for schema-aware LLGuidance DAX grammar compilation and runner payload wiring."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from unittest import mock

from dax_eval.grammar import (
    DAX_HALLUCINATED_FUNCTIONS,
    DAX_RESERVED_VAR_NAMES,
    DAX_STANDARD_FUNCTIONS,
    build_dax_json_schema,
    build_dax_llguidance_grammar,
    build_var_exclusion_regex,
    extract_schema_symbols,
)
from dax_eval.runner import _chat_completion_with_usage

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_var_exclusion_regex_blocks_reserved_allows_valid() -> None:
    pat = re.compile(r"^(?:" + build_var_exclusion_regex(DAX_RESERVED_VAR_NAMES) + r")$")
    for bad in DAX_RESERVED_VAR_NAMES:
        assert not pat.match(bad), f"Reserved VAR name allowed: {bad}"
        assert not pat.match(bad.lower()), f"Lowercase reserved VAR name allowed: {bad.lower()}"
        assert not pat.match(bad.title()), f"Titlecase reserved VAR name allowed: {bad.title()}"
    for ok in ("_Total", "TotalSales", "VAR1", "CellsCount", "DateKey", "RowCount", "x", "a", "ValueX", "Table1"):
        assert pat.match(ok), f"Valid VAR name falsely blocked: {ok}"
    # Must be pure DFA (no negative lookahead)
    raw = build_var_exclusion_regex(DAX_RESERVED_VAR_NAMES)
    assert "(?!" not in raw and "(?<" not in raw


def test_extract_schema_symbols_v1_v2_and_dax_bench_100() -> None:
    v1_md = (REPO_ROOT / "benchmarks" / "hard" / "canonical_schema.md").read_text(encoding="utf-8")
    s1 = extract_schema_symbols(v1_md)
    assert "Sales" in s1["tables"]
    assert ("Sales", "Quantity") in s1["table_columns"]
    assert ("Date", "Date") in s1["table_columns"]

    v2_md = (REPO_ROOT / "benchmarks" / "hard" / "canonical_schema_v2.md").read_text(encoding="utf-8")
    s2 = extract_schema_symbols(v2_md)
    expected_udfs = {"AllocShare", "DiscountRate", "FxConvert", "MarginGap", "SafeRatio", "VarianceStrict"}
    assert expected_udfs.issubset(set(s2["udfs"]))
    # UDF names must not leak into tables list
    assert expected_udfs.isdisjoint(set(s2["tables"]))

    b100 = json.loads((REPO_ROOT / "benchmarks" / "dax_bench_100.json").read_text(encoding="utf-8"))["items"]
    s0 = extract_schema_symbols("", item=b100[0])
    assert len(s0["tables"]) >= 1
    assert len(s0["table_columns"]) >= 1


def test_json_schema_compact_anyof_and_action_enums() -> None:
    js_no_base = build_dax_json_schema(has_baseline=False, has_baseline_measures=False)
    serialized = json.dumps(js_no_base)
    assert '"oneOf"' not in serialized
    assert '"anyOf"' in serialized
    assert js_no_base["x-guidance"]["whitespace_flexible"] is False
    acts_no_base = set(js_no_base["properties"]["action"]["enum"])
    assert "author" in acts_no_base and "abstain_missing_schema" in acts_no_base
    assert {"fix", "optimize", "optimize_perf", "keep_baseline"}.isdisjoint(acts_no_base)

    js_with_base = build_dax_json_schema(has_baseline=True, has_baseline_measures=False)
    acts_base = set(js_with_base["properties"]["action"]["enum"])
    assert {"fix", "optimize", "optimize_perf", "keep_baseline", "abstain_missing_schema"}.issubset(acts_base)

    js_patch = build_dax_json_schema(has_baseline=False, has_baseline_measures=True)
    assert "patch_measures" in js_patch["properties"]["action"]["enum"]


def test_llguidance_grammar_structure_and_hallucination_blocklist() -> None:
    assert DAX_HALLUCINATED_FUNCTIONS.isdisjoint(DAX_STANDARD_FUNCTIONS)

    v2_md = (REPO_ROOT / "benchmarks" / "hard" / "canonical_schema_v2.md").read_text(encoding="utf-8")
    v2_items = json.loads((REPO_ROOT / "benchmarks" / "hard" / "dax_bench_hard_v2.json").read_text(encoding="utf-8"))["items"]
    patch_item = next(x for x in v2_items if x["expect_action"] == "patch_measures")
    query_item = next(x for x in v2_items if x["expect_action"] == "author_query")

    g_json = build_dax_llguidance_grammar(v2_md, item=patch_item, mode="json", allow_thinking=True)
    assert g_json.startswith("%llguidance {}\n")
    assert 'think_body[stop="</think>"]: /(.|\\n)*/' in g_json
    assert '"whitespace_flexible":false' in g_json
    assert '"oneOf"' not in g_json

    g_patch = build_dax_llguidance_grammar(v2_md, item=patch_item, mode="dax_schema", allow_thinking=True)
    assert g_patch.startswith("%llguidance {}\n")
    assert "DAX_EXPR: /" in g_patch
    assert "answer_patch:" in g_patch
    assert "[sS][aA][fF][eE][rR][aA][tT][iI][oO]" in g_patch
    assert "(?!" not in g_patch

    g_query = build_dax_llguidance_grammar(v2_md, item=query_item, mode="dax_schema", allow_thinking=False)
    assert "think_body" not in g_query
    assert "DAX_QUERY_EXPR: /" in g_query
    assert "[Ee][Vv][Aa][Ll][Uu][Aa][Tt][Ee]" in g_query


def test_all_142_gold_tasks_covered_by_standard_functions_and_var_dfa() -> None:
    var_re = re.compile(r"^(?:" + build_var_exclusion_regex(DAX_RESERVED_VAR_NAMES) + r")$")
    suites = [
        (REPO_ROOT / "benchmarks" / "dax_bench_100.json", None),
        (REPO_ROOT / "benchmarks" / "hard" / "dax_bench_hard_v1.json", REPO_ROOT / "benchmarks" / "hard" / "canonical_schema.md"),
        (REPO_ROOT / "benchmarks" / "hard" / "dax_bench_hard_v2.json", REPO_ROOT / "benchmarks" / "hard" / "canonical_schema_v2.md"),
    ]
    total = 0
    for spath, mdpath in suites:
        items = json.loads(spath.read_text(encoding="utf-8"))["items"]
        schema_md = mdpath.read_text(encoding="utf-8") if mdpath else ""
        for it in items:
            total += 1
            syms = extract_schema_symbols(schema_md, item=it)
            allowed_fn = set(DAX_STANDARD_FUNCTIONS) | {u.upper() for u in syms["udfs"]}
            if isinstance(it.get("gold_functions"), dict):
                allowed_fn |= {k.upper() for k in it["gold_functions"]}
            exprs = []
            if it.get("gold_dax"):
                exprs.append(it["gold_dax"])
            if isinstance(it.get("gold_measures"), dict):
                exprs.extend(it["gold_measures"].values())
            for expr in exprs:
                clean = re.sub(r'"(?:""|[^"])*"', '""', expr)
                clean = re.sub(r"--[^\n]*", "", clean)
                # Strip bracketed measure names like [Key Account AOV (K)] before scanning func( calls
                clean_no_br = re.sub(r"\[[^\]]+\]", "[_]", clean)
                for fm in re.finditer(r"\bFUNCTION\s+([A-Za-z_][A-Za-z0-9_.]*)\s*=", clean_no_br, re.I):
                    allowed_fn.add(fm.group(1).upper())
                for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_.]*)\s*\(", clean_no_br):
                    assert m.group(1).upper() in allowed_fn, f"{it['id']} uses unallowed func {m.group(1)}"
                for m in re.finditer(r"\bVAR\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", clean_no_br, re.I):
                    assert var_re.match(m.group(1)), f"{it['id']} uses banned VAR {m.group(1)}"
    assert total == 142


def test_chat_completion_wires_grammar_not_response_format() -> None:
    captured: dict[str, object] = {}

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_urlopen(req: object, timeout: float = 0.0) -> _FakeResp:
        captured["payload"] = json.loads(req.data.decode("utf-8"))  # type: ignore[attr-defined]
        body = {
            "choices": [{"message": {"content": '{"action":"author","dax":"SUM(\'Sales\'[Quantity])","why":"ok"}'}}],
            "usage": {"completion_tokens": 18},
        }
        return _FakeResp(json.dumps(body).encode("utf-8"))

    g = build_dax_llguidance_grammar("Table Sales: 'Sales'[Quantity]", mode="dax_schema", allow_thinking=True)
    with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        content, _, toks = _chat_completion_with_usage(
            base_url="http://127.0.0.1:8080",
            model="qwen4",
            messages=[{"role": "user", "content": "test"}],
            max_tokens=128,
            temperature=0.0,
            grammar=g,
        )
    assert toks == 18
    assert '"action":"author"' in content
    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert payload.get("grammar") == g
    assert "response_format" not in payload


def test_split_turn_llguidance_mode_and_kv_reuse_flow() -> None:
    """Verify split_dax_schema / split_json compiles answer-only grammar and runs 2-stage KV-cached completion."""
    from dax_eval.grammar import compile_request_grammar, parse_llguidance_mode

    assert parse_llguidance_mode("split_dax_schema") == ("dax_schema", True)
    assert parse_llguidance_mode("split_json") == ("json", True)
    assert parse_llguidance_mode("dax_schema") == ("dax_schema", False)

    single_g, split_g = compile_request_grammar(
        "Table Sales: 'Sales'[Quantity]",
        item={"id": "T1", "prompt": "Sum qty", "measure_name": "Qty"},
        mode="split_dax_schema",
    )
    assert single_g is None
    assert split_g is not None
    assert "think_body" not in split_g
    assert "%llguidance {}" in split_g

    calls: list[tuple[str, dict[str, object]]] = []

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_urlopen(req: object, timeout: float = 0.0) -> _FakeResp:
        url = str(getattr(req, "full_url", ""))
        payload = json.loads(req.data.decode("utf-8"))  # type: ignore[attr-defined]
        calls.append((url, payload))
        if url.endswith("/apply-template"):
            return _FakeResp(json.dumps({"prompt": "<|im_start|>assistant\n<think>\n"}).encode("utf-8"))
        if "grammar" not in payload:
            # Stage 1: unconstrained thinking (hits natural stop or budget without closing tag)
            return _FakeResp(json.dumps({"content": "Compute sum of Quantity.", "timings": {"predicted_n": 12}}).encode("utf-8"))
        # Stage 2: strict LLGuidance answer continuation
        return _FakeResp(
            json.dumps(
                {
                    "content": '{"action":"author","dax":"SUM(\'Sales\'[Quantity])","why":"ok"}',
                    "timings": {"predicted_n": 19},
                }
            ).encode("utf-8")
        )

    with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        content, _, toks = _chat_completion_with_usage(
            base_url="http://127.0.0.1:8080",
            model="qwen4",
            messages=[{"role": "user", "content": "Sum qty"}],
            max_tokens=2048,
            temperature=0.6,
            top_p=0.95,
            presence_penalty=0.2,
            split_turn_grammar=split_g,
        )

    assert len(calls) == 3
    assert calls[0][0].endswith("/apply-template")
    assert calls[1][0].endswith("/completion")
    assert "grammar" not in calls[1][1]
    assert calls[1][1]["cache_prompt"] is True
    assert "</think>" in calls[1][1]["stop"]  # type: ignore[operator]
    assert calls[2][0].endswith("/completion")
    assert calls[2][1]["grammar"] == split_g
    assert calls[2][1]["cache_prompt"] is True
    assert str(calls[2][1]["prompt"]).endswith("</think>\n")
    assert calls[2][1]["n_predict"] == 1024  # half of max_tokens=2048
    assert toks == 31
    assert "<think>" in content and "</think>" in content and '"action":"author"' in content


def test_compile_traps_var_calculate_modifier_and_unqualified_agg() -> None:
    """Catch VAR storing CALCULATE modifiers and MAX/SUM on bare measures or string literals."""
    from dax_eval.checker import check_dax_compile_traps

    traps_mod = check_dax_compile_traps(
        "VAR _Base = REMOVEFILTERS('Date'[Year])\nRETURN CALCULATE([Net Sales], _Base)"
    )
    assert any("var_calculate_modifier(REMOVEFILTERS)" in t for t in traps_mod), traps_mod

    traps_str = check_dax_compile_traps('CALCULATE(MAX("@R"), _t)')
    assert any("non_column_max" in t for t in traps_str), traps_str

    traps_meas = check_dax_compile_traps("CALCULATE(MAX([NS]), _t)")
    assert any("non_column_max" in t for t in traps_meas), traps_meas

    # Valid qualified column & 2-arg scalar MAX must stay zero-FP
    assert check_dax_compile_traps("MAX('Date'[Date])") == []
    assert check_dax_compile_traps("MAX([NS], 0)") == []


def test_compile_traps_natural_join_removefilters_table_and_query_action_hint() -> None:
    """Catch 3-arg NATURALINNERJOIN, REMOVEFILTERS as table arg, and DEFINE/EVALUATE under action='author'."""
    from dax_eval.checker import check_dax_compile_traps
    from dax_eval.hard_runner import _syntax_only_repair_issues

    traps_join = check_dax_compile_traps("NATURALINNERJOIN(_t1, _t2, _t3)")
    assert any("invalid_arg_count_naturalinnerjoin" in t for t in traps_join), traps_join
    assert check_dax_compile_traps("NATURALINNERJOIN(_t1, NATURALINNERJOIN(_t2, _t3))") == []

    traps_rf = check_dax_compile_traps("COUNTROWS(FILTER(REMOVEFILTERS('Sales'), 'Sales'[Quantity] > 0))")
    assert any("removefilters_as_table(FILTER)" in t for t in traps_rf), traps_rf
    assert check_dax_compile_traps("CALCULATE([Net Sales], REMOVEFILTERS('Sales'))") == []

    issues = _syntax_only_repair_issues("author", 'DEFINE VAR _x = 1 EVALUATE ROW("x", _x)', None, None)
    assert any("author_query" in msg for msg in issues), issues


def test_llguidance_detects_inline_baseline_dax_and_single_baseline_measure() -> None:
    """Prevent silently forbidding fix/optimize when baseline_dax is inline in prompt or single baseline_measures."""
    inline_item = {
        "id": "T-INLINE-1",
        "prompt": "Repair [Net Sales].\n\nbaseline_dax:\nSUM('Sales'[Amount])",
    }
    g_inline = build_dax_llguidance_grammar("", item=inline_item, mode="json", allow_thinking=False)
    for act in ('"fix"', '"optimize"', '"optimize_perf"', '"keep_baseline"'):
        assert act in g_inline, f"{act} missing from inline-baseline grammar"

    single_bm_item = {
        "id": "T-BM-1",
        "prompt": "Fix [Net Sales].",
        "baseline_measures": {"[Net Sales]": "SUM('Sales'[Amount])"},
    }
    g_bm = build_dax_llguidance_grammar("", item=single_bm_item, mode="json", allow_thinking=False)
    for act in ('"fix"', '"optimize"', '"patch_measures"', '"keep_baseline"'):
        assert act in g_bm, f"{act} missing from single-baseline-measure grammar"

    # Explicit has_baseline=False override must still be respected
    g_override = build_dax_llguidance_grammar("", item=inline_item, mode="json", allow_thinking=False, has_baseline=False)
    assert '"fix"' not in g_override


def test_detect_split_turn_think_stop_handles_b13501_stop_type_and_limits() -> None:
    """Accurately detect finished </think> vs thinking-limit truncation across llama-server versions."""
    from dax_eval.runner import detect_split_turn_think_stop

    # llama-server b13501: stop_type='word', stopped_word omitted/False, think_toks < limit
    assert detect_split_turn_think_stop({"stop_type": "word", "stopped_word": False, "timings": {"predicted_n": 950}}, 3072) == (True, False)
    # Token-count finished under limit even without explicit stop_type
    assert detect_split_turn_think_stop({"stopped_word": False, "stopped_limit": False, "timings": {"predicted_n": 1545}}, 3072) == (True, False)
    # Thinking hit budget limit
    assert detect_split_turn_think_stop({"stop_type": "limit", "stopped_limit": True, "timings": {"predicted_n": 3072}}, 3072) == (False, True)
    assert detect_split_turn_think_stop({"stopped_word": False, "timings": {"predicted_n": 3072}}, 3072) == (False, True)


def test_split_turn_strips_v1_and_uses_long_reasoning_timeout(monkeypatch) -> None:
    """Native llama-server endpoints must strip /v1 and default to 900s timeout + 4 retries."""
    import dax_eval.runner as runner

    seen_urls: list[str] = []
    seen_timeouts: list[float] = []
    seen_retries: list[int] = []

    def fake_post(url, payload, *, headers, timeout_s, retries, retry_base_s):
        seen_urls.append(url)
        seen_timeouts.append(timeout_s)
        seen_retries.append(retries)
        if url.endswith("/apply-template"):
            return {"prompt": "<|im_start|>user\nhi<|im_end|>\n<|im_start|>assistant\n<think>\n"}
        if "grammar" not in payload:
            return {"content": "reasoning</think>", "timings": {"predicted_n": 10}}
        return {"content": '{"action":"keep_baseline"}', "timings": {"predicted_n": 5}}

    monkeypatch.setattr(runner, "_post_json_with_retries", fake_post)
    out, _, toks = runner._split_turn_llguidance_completion(
        "http://127.0.0.1:8080/v1/",
        [{"role": "user", "content": "hi"}],
        answer_grammar="%llguidance {}",
        max_tokens=10752,
        temperature=0.6,
    )
    assert toks == 15
    assert '{"action":"keep_baseline"}' in out
    assert seen_urls == [
        "http://127.0.0.1:8080/apply-template",
        "http://127.0.0.1:8080/completion",
        "http://127.0.0.1:8080/completion",
    ]
    assert seen_timeouts[1] >= 900.0 and seen_timeouts[2] >= 900.0
    assert all(r >= 4 for r in seen_retries)

