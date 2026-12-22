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
