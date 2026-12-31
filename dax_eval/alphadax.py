"""AlphaDAX: Execution-Clustered Test-Time Search (MBR-Exec) + Compiler-in-the-Loop Repair.

Zero gold leakage. Works on any live Microsoft Fabric / Tabular semantic model:
  1. Generates N diverse candidate responses (varied seeds/temperatures/framings).
  2. Runs <1ms offline safety + compile-trap preflight + optional dax-parser checks.
  3. Executes every compiled candidate on generic schema-derived probe slices on the
     live Tabular engine (never touching benchmark slices or expected answers), with
     up to R turns of non-leaking compiler/syntax/anti-pattern self-repair.
  4. Clusters compiled candidates by EXACT numeric result-table equivalence (preserving
     strict BLANK vs 0 distinction and 1e-5 float tolerance), applies deterministic DAX
     invariants (rejecting Infinity/NaN, verifying baseline parity for keep_baseline,
     rewarding zero VertiPaq anti-patterns), and selects the Minimum Bayes Risk winner
     (tie-breaking by fastest VertiPaq engine latency).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
import statistics
from typing import Any

from dax_eval.checker import (
    check_dax_compile_traps,
    check_dax_safety,
    count_antipatterns,
    strip_measure_header,
)
from dax_eval.grammar import LLGUIDANCE_MODES, compile_request_grammar, parse_llguidance_mode
from dax_eval.hard_runner import (
    DEFAULT_HARD_SUITE,
    PERF_ANTIPATTERN_KEYS as _HARD_PERF_ANTIPATTERN_KEYS,
    _extract_fabric_error_text,
    _normalize_measure_key,
    _render_define_measures,
    _syntax_only_repair_issues,
    build_hard_messages,
    execute_dax,
    extract_hard_candidate_v2,
    grade_hard_item,
    normalize_action_by_shape,
    resolve_schema_path,
    summarize_hard_results,
)
from dax_eval.parser_bridge import ExternalSyntaxFn, make_command_syntax_checker, make_jsonl_syntax_checker
from dax_eval.runner import _chat_completion_with_usage, strip_think_for_history

PERF_ANTIPATTERN_KEYS = set(_HARD_PERF_ANTIPATTERN_KEYS)
_STEPWISE_DEFINE_SPLIT_GRAMMAR = (
    "%llguidance {}\n"
    'start: "{" "\\"define\\":\\"" JSON_STR "\\",\\"why\\":\\"" JSON_STR "\\"" "}"\n'
    'JSON_STR: /(?:[^"\\\\\\n\\r]|\\\\["\\\\\\/bfnrt]|\\\\u[0-9a-fA-F]{4})*/\n'
)
_DIFF_JUDGE_SPLIT_GRAMMAR = (
    "%llguidance {}\n"
    'start: "{" "\\"choice\\":\\"" ("A" | "B") "\\",\\"why\\":\\"" JSON_STR "\\"" "}"\n'
    'JSON_STR: /(?:[^"\\\\\\n\\r]|\\\\["\\\\\\/bfnrt]|\\\\u[0-9a-fA-F]{4})*/\n'
)
_DEFINE_MEASURE_DECL_RE = re.compile(
    r"(?:^|\n)\s*MEASURE\s+(?:'[^'\n]+'|[A-Za-z_][A-Za-z0-9_]*)\s*\[([^\]\n]+)\]\s*=",
    re.IGNORECASE,
)
BASELINE_ONLY_ACTIONS = {"fix", "optimize", "optimize_perf", "keep_baseline"}
_PERF_PROMPT_RE = re.compile(
    r"\b(?:optimi[sz]\w*|speed\s+up|faster|slow\w*|performance|times?\s+out|timeout|vertipaq|formula\s+engine|storage\s+engine|callback)\b",
    re.IGNORECASE,
)
_QUERY_PROMPT_RE = re.compile(
    r"\b(?:author_query|dax\s+query|evaluate\b|define\s+function|result\s+table|return\s+a\s+table|output\s+columns?)\b",
    re.IGNORECASE,
)


def is_perf_prompt(prompt: str | None) -> bool:
    """Detect performance-rewrite prompts where matching unmodified baseline numbers is desired."""
    return bool(_PERF_PROMPT_RE.search(str(prompt or "")))


def is_query_prompt(item: dict[str, Any]) -> bool:
    """Strictly blind detector for multi-block DAX query tasks suited for 2-stage stepwise authoring."""
    if item.get("baseline_dax") or item.get("baseline_measures") or item.get("measure_name"):
        return False
    return bool(_QUERY_PROMPT_RE.search(str(item.get("prompt") or "")))


def build_stepwise_define_probe(define_block: str) -> str:
    """Build a Stage-1 Tabular Engine compile+eval probe that actually invokes every DEFINE MEASURE helper.

    In Analysis Services / Fabric, unreferenced DEFINE MEASURE expressions can skip runtime/context
    checks under bare `EVALUATE ROW("__ok", 1)`. Invoking each defined measure catches bare-column,
    scalar-context, and missing-symbol errors before Stage 2.
    """
    seen: list[str] = []
    seen_low: set[str] = set()
    for m in _DEFINE_MEASURE_DECL_RE.finditer(define_block or ""):
        name = m.group(1).strip()
        if name and name.lower() not in seen_low:
            seen_low.add(name.lower())
            seen.append(name)
    if not seen:
        return compose_stepwise_dax_query(define_block, 'EVALUATE ROW("__ok", 1)')
    cols = ['"__ok", 1'] + [f'"__m{i}", [{nm}]' for i, nm in enumerate(seen[:8])]
    return compose_stepwise_dax_query(define_block, f"EVALUATE ROW({', '.join(cols)})")


def compose_stepwise_dax_query(define_block: str | None, evaluate_block: str | None) -> str:
    """Stitch a compiled DEFINE helper block and an EVALUATE query body into one valid DAX query."""
    eval_s = (evaluate_block or "").strip()
    def_s = (define_block or "").strip()
    if not def_s:
        return eval_s
    if re.match(r"^\s*DEFINE\b", eval_s, re.IGNORECASE):
        return eval_s
    # Strip trailing EVALUATE probe if a model included one inside Stage 1
    m_ev = re.search(r"(?im)^\s*EVALUATE\b", def_s)
    if m_ev:
        def_s = def_s[: m_ev.start()].strip()
    if not def_s or re.fullmatch(r"DEFINE\s*", def_s, re.IGNORECASE):
        return eval_s
    if not re.match(r"^\s*DEFINE\b", def_s, re.IGNORECASE):
        def_s = "DEFINE\n" + def_s
    if not eval_s:
        return def_s
    if not re.match(r"^\s*EVALUATE\b", eval_s, re.IGNORECASE):
        eval_s = "EVALUATE\n" + eval_s
    return f"{def_s}\n{eval_s}"


def build_stepwise_query_stage1_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    prune_context: bool = True,
    udf_guide: bool = False,
) -> list[dict[str, str]]:
    """Stage 1 of stepwise author_query: author ONLY the DEFINE FUNCTION / DEFINE MEASURE helper block."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
    stage1_note = (
        "\n\n---\n"
        "## Stepwise Query Construction (Stage 1 of 2: DEFINE Helpers Only)\n"
        "Break this long query into two verified steps. In Stage 1, write ONLY the `DEFINE` block "
        "(any `FUNCTION ... = (...) => ...` and helper `MEASURE 'Table'[__Name] = ...` declarations needed). "
        "Do NOT write the final `EVALUATE` table yet (it will be verified in Stage 2). "
        'Reply with ONE JSON object only: {"define": "DEFINE\\n...", "why": "short plan"} '
        '(or {"define": "", "why": "no helpers needed"} if no DEFINE helpers are needed).'
    )
    return [dict(base[0]), {"role": "user", "content": base[1]["content"] + stage1_note}]


def build_stepwise_query_stage2_messages(
    item: dict[str, Any],
    schema_text: str,
    compiled_define: str,
    *,
    prune_context: bool = True,
    udf_guide: bool = False,
) -> list[dict[str, str]]:
    """Stage 2 of stepwise author_query: assemble the EVALUATE query using the live-verified DEFINE block."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
    stage2_note = (
        "\n\n---\n"
        "## Stepwise Query Construction (Stage 2 of 2: Final EVALUATE Query)\n"
        "Your Stage-1 `DEFINE` helper block ALREADY COMPILED CLEANLY on the live Tabular Engine:\n"
        f"```dax\n{compiled_define.strip()}\n```\n"
        "Now write ONLY the final complete `author_query` JSON object (`action: \"author_query\"`), "
        "reusing these exact compiled helpers in your `EVALUATE ... ORDER BY ...` query "
        "(you may put just `EVALUATE ...` or the full `DEFINE ... EVALUATE ...` inside `dax`). "
        "Reply with ONE valid JSON object only."
    )
    return [dict(base[0]), {"role": "user", "content": base[1]["content"] + stage2_note}]


def parse_stepwise_define(raw_text: str) -> str:
    """Extract the Stage-1 DEFINE helper block from model JSON output."""
    text = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    decoder = json.JSONDecoder(strict=False)
    idx = 0
    while idx < len(text):
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
            if isinstance(obj, dict) and ("define" in obj or "dax" in obj):
                val = str(obj.get("define") or obj.get("dax") or "").strip()
                if not re.search(r"\b(?:FUNCTION|MEASURE|VAR|TABLE)\b", val, re.IGNORECASE):
                    return ""
                return val
            idx = max(end, brace + 1)
        except json.JSONDecodeError:
            idx = brace + 1
    return ""

# Diverse reasoning framings to decorrelate errors across N candidates (zero benchmark hints)
DIVERSE_HINTS: tuple[str, ...] = (
    "",
    "\nDouble-check filter context propagation, expanded tables, BLANK vs 0, and whether the task actually requires keep_baseline or abstain_missing_schema.",
    "\nVerify every DAX function name (SELECTEDVALUE, KEEPFILTERS, SUMX/MINX/MAXX), split multi-table REMOVEFILTERS into separate arguments, and avoid reserved VAR names like Cell/Cells/Rows/Empty.",
    "\nTrace evaluation at BOTH leaf rows and the Grand Total row before writing your final DAX; prefer ADDCOLUMNS(SUMMARIZE(...)) over inline SUMMARIZE aggregations.",
)


def canonicalize_value(val: Any, decimals: int = 4) -> Any:
    """Canonicalize a Tabular cell value while strictly preserving BLANK vs 0."""
    if val is None:
        return ("BLANK",)
    if isinstance(val, bool):
        return ("BOOL", val)
    if isinstance(val, (int, float)):
        f = float(val)
        if math.isnan(f):
            return ("NAN",)
        if math.isinf(f):
            return ("INF", 1 if f > 0 else -1)
        if abs(f) < 1e-9:
            return ("NUM", 0.0)
        return ("NUM", round(f, decimals))
    s = str(val).strip()
    if s in ("Infinity", "-Infinity", "NaN", "inf", "-inf", "nan"):
        return ("INF_STR", s)
    try:
        f = float(s)
        if math.isnan(f):
            return ("NAN",)
        if math.isinf(f):
            return ("INF", 1 if f > 0 else -1)
        if abs(f) < 1e-9:
            return ("NUM", 0.0)
        return ("NUM", round(f, decimals))
    except ValueError:
        return ("STR", s)


def canonicalize_table(rows: list[dict[str, Any]]) -> tuple[tuple[tuple[str, Any], ...], ...]:
    """Produce a hashable, order-insensitive canonical table signature."""
    canon_rows = []
    for row in rows:
        items = tuple((str(k), canonicalize_value(v)) for k, v in sorted(row.items()))
        canon_rows.append(items)
    canon_rows.sort(key=lambda r: tuple((k, str(v)) for k, v in r))
    return tuple(canon_rows)


def has_invalid_numeric(rows: list[dict[str, Any]]) -> bool:
    """Return True if any executed cell is Infinity or NaN."""
    for row in rows:
        for v in row.values():
            cv = canonicalize_value(v)
            if cv[0] in ("NAN", "INF", "INF_STR"):
                return True
    return False


def is_all_blank(rows: list[dict[str, Any]]) -> bool:
    """Return True if every value cell across all executed probe rows is BLANK."""
    if not rows:
        return True
    saw_val = False
    for row in rows:
        for k, v in row.items():
            if k.lower() in ("[slice]", "slice"):
                continue
            saw_val = True
            if canonicalize_value(v)[0] != "BLANK":
                return False
    return saw_val


def infer_generic_probe_dims(schema_text: str) -> list[tuple[str, str]]:
    """Extract up to 3 generic categorical/date dimension columns from DISTINCT tables (zero leakage)."""
    dims: list[tuple[str, str]] = []
    seen_tables: set[str] = set()
    # Parse table -> column text blocks so we only pair a column with a table that actually owns it
    table_blocks: dict[str, str] = {}
    lines = schema_text.splitlines()
    cur_tbl: str | None = None
    for line in lines:
        # Numbered or bulleted table header: "1. **`Date`** (...):" or "### Date"
        m_num = re.match(r"^\s*(?:\d+\.\s+|#{2,4}\s+)(?:Table[:\s]+)?\*{0,2}`?([A-Za-z][A-Za-z0-9_]{1,30})`?\*{0,2}\b", line)
        if m_num:
            cand_t = m_num.group(1).strip()
            if cand_t not in ("Tables", "Relationships", "Measures", "Calculation", "User", "Model", "Notes"):
                cur_tbl = cand_t
                table_blocks.setdefault(cur_tbl, "")
                continue
            cur_tbl = None
            continue
        if cur_tbl is not None:
            if line.strip().startswith("#"):
                cur_tbl = None
            else:
                table_blocks[cur_tbl] += "\n" + line

    preferred = [
        ("Date", "FiscalYear"),
        ("Date", "Year"),
        ("Calendar", "FiscalYear"),
        ("Calendar", "Year"),
        ("Subcategory", "Category"),
        ("Store", "Region"),
        ("Customer", "Tier"),
        ("Customer", "Segment"),
        ("Product", "Color"),
        ("Product", "Category"),
        ("Account", "Segment"),
    ]
    for tbl, col in preferred:
        if tbl in seen_tables:
            continue
        owned = bool(
            re.search(rf"(?:'{re.escape(tbl)}'|\b{re.escape(tbl)})\s*\[{re.escape(col)}\]", schema_text)
            or (tbl in table_blocks and re.search(rf"`{re.escape(col)}`|\b{re.escape(col)}\s*\(", table_blocks[tbl]))
            or (tbl in table_blocks and re.search(rf"(?m)^-\s*{re.escape(col)}\b", table_blocks[tbl]))
        )
        if owned:
            dims.append((tbl, col))
            seen_tables.add(tbl)
            if len(dims) >= 3:
                break
    # Fallback if schema prose doesn't use headings/brackets
    if not dims:
        for tbl, col in preferred:
            if tbl in seen_tables:
                continue
            if re.search(rf"\b{re.escape(tbl)}\b", schema_text) and re.search(rf"\b{re.escape(col)}\b", schema_text):
                dims.append((tbl, col))
                seen_tables.add(tbl)
                if len(dims) >= 3:
                    break
    return dims


def _normalize_baseline_measures(raw: Any) -> dict[str, str]:
    """Normalize baseline_measures from either dict[name, dax] (v2) or list[{name, dax}] (v1)."""
    if isinstance(raw, dict):
        return {_normalize_measure_key(k): strip_measure_header(str(v)) for k, v in raw.items() if str(v).strip()}
    if isinstance(raw, list):
        out: dict[str, str] = {}
        for entry in raw:
            if isinstance(entry, dict) and entry.get("name") and entry.get("dax"):
                out[_normalize_measure_key(str(entry["name"]))] = strip_measure_header(str(entry["dax"]))
        return out
    return {}


def build_generic_probe_queries(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    measures: dict[str, str] | None,
    functions: dict[str, str] | None,
    schema_dims: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Build a fast 1-query UNION generic execution probe (Grand Total + 3 distinct dims + Empty filter)."""
    if action == "author_query":
        return [("query", (dax or "").strip())] if (dax and dax.strip()) else []

    if action == "patch_measures":
        baseline_norm = _normalize_baseline_measures(item.get("baseline_measures"))
        merged = dict(baseline_norm)
        for mn, mv in (measures or {}).items():
            merged[_normalize_measure_key(mn)] = strip_measure_header(mv)
        merged_fns = dict(item.get("baseline_functions") or {})
        for fn, fv in (functions or {}).items():
            merged_fns[str(fn)] = str(fv)
        # Align probe target measures across candidates and baseline so MBR compares identical columns
        prompt_txt = str(item.get("prompt") or "")
        if baseline_norm:
            mentioned = [k for k in sorted(baseline_norm.keys()) if k in prompt_txt]
            rest = [k for k in sorted(baseline_norm.keys()) if k not in mentioned]
            target_names = (mentioned + rest)[:4]
        else:
            target_names = sorted(_normalize_measure_key(k) for k in (measures or {}).keys())[:4]
        if not target_names:
            return []
        target_tbl = str(item.get("measure_table") or "Sales")
        dblock = "DEFINE\n" + _render_define_measures(
            merged, table_name=target_tbl, merged_functions=merged_fns or None
        )
        cols = ", ".join(f'"{n}", [{n}]' for n in target_names)
        probes = [("grand", f"{dblock}\nEVALUATE ROW({cols})")]
        if schema_dims:
            t0, c0 = schema_dims[0]
            probes.append(("dim0", f"{dblock}\nEVALUATE TOPN(15, SUMMARIZECOLUMNS('{t0}'[{c0}], {cols}), '{t0}'[{c0}], ASC)"))
        if len(schema_dims) > 1:
            t1, c1 = schema_dims[1]
            probes.append(("dim1", f"{dblock}\nEVALUATE TOPN(15, SUMMARIZECOLUMNS('{t1}'[{c1}], {cols}), '{t1}'[{c1}], ASC)"))
        return probes

    if not dax or not dax.strip():
        return []
    cand = strip_measure_header(dax)
    target_tbl = str(item.get("measure_table") or "Sales")
    target_name = _normalize_measure_key(str(item.get("measure_name") or "__AlphaCand"))
    merged_fns = dict(item.get("baseline_functions") or {})
    for fn, fv in (functions or {}).items():
        merged_fns[str(fn)] = str(fv)
    if merged_fns:
        fn_block = _render_define_measures({}, table_name=target_tbl, merged_functions=merged_fns)
        header = f"DEFINE\n{fn_block}\nMEASURE '{target_tbl}'[{target_name}] = {cand}\n"
    else:
        header = f"DEFINE\nMEASURE '{target_tbl}'[{target_name}] = {cand}\n"
    branches = [f'  ROW("slice", "grand", "k", "ALL", "v", [{target_name}])']
    for idx, (tbl, col) in enumerate(schema_dims[:3]):
        branches.append(
            f'  SELECTCOLUMNS(TOPN(15, SUMMARIZECOLUMNS(\'{tbl}\'[{col}], "__val", [{target_name}]), \'{tbl}\'[{col}], ASC), '
            f'"slice", "dim{idx}", "k", FORMAT(\'{tbl}\'[{col}], ""), "v", [__val])'
        )
    if schema_dims:
        t0, c0 = schema_dims[0]
        branches.append(
            f'  ROW("slice", "empty", "k", "NONE", "v", CALCULATE([{target_name}], FILTER(VALUES(\'{t0}\'[{c0}]), FALSE())))'
        )
    union_q = header + "EVALUATE\nUNION(\n" + ",\n".join(branches) + "\n)"
    return [("union5", union_q)]


_FORBIDDEN_SPEC_PROBE_RE = re.compile(
    r"\b(?:DEFINE|CREATE|ALTER|DROP|DELETE|INSERT|UPDATE|EXEC|TMSL|REFRESH)\b",
    re.IGNORECASE,
)


def build_spec_probe_planner_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    prune_context: bool = True,
    max_probes: int = 2,
) -> list[dict[str, str]]:
    """Ask the model to author 1-2 targeted read-only EVALUATE probes from the blind spec (zero leakage)."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context)
    target_name = _normalize_measure_key(str(item.get("measure_name") or "__AlphaCand"))
    sys_msg = (
        "You are a senior DAX engineer designing targeted read-only DAX Studio verification queries. "
        "Given ONLY a semantic model schema and a measure/patch specification, output up to "
        f"{max_probes} compact read-only EVALUATE queries that test the specification's trickiest edge cases "
        "(multi-select TREATAS slicers for ALLSELECTED, inactive relationships, Calculation Group filters, "
        "orphan/unknown rows, BLANK vs 0, or boundary UDF inputs). "
        "Do NOT include DEFINE; we prepend the candidate DEFINE MEASURE/FUNCTION header automatically. "
        "Use TOPN(10, ...) to keep results small. "
        'Reply with ONE valid JSON object only: {"probes": [{"name": "short_id", "evaluate": "EVALUATE ..."}]}.'
    )
    user_msg = (
        base[1]["content"]
        + "\n\n---\n"
        f"Author up to {max_probes} read-only EVALUATE verification queries referencing [{target_name}] "
        "(or the target patched measure names) that will expose semantic bugs against this specification. "
        "Return JSON only."
    )
    return [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}]


def parse_spec_probes(raw: str, *, max_probes: int = 2) -> list[tuple[str, str]]:
    """Extract and safety-validate read-only EVALUATE spec probes from model output."""
    if not raw or not raw.strip():
        return []
    txt = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    cand_txt = fence.group(1) if fence else txt
    start = cand_txt.find("{")
    if start < 0:
        return []
    try:
        obj, _ = json.JSONDecoder(strict=False).raw_decode(cand_txt, start)
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict) or not isinstance(obj.get("probes"), list):
        return []
    out: list[tuple[str, str]] = []
    seen_q: set[str] = set()
    for idx, entry in enumerate(obj["probes"]):
        if not isinstance(entry, dict):
            continue
        ev = str(entry.get("evaluate") or "").strip().rstrip(";")
        if not ev or len(ev) > 1200:
            continue
        if not re.match(r"^EVALUATE\b", ev, flags=re.IGNORECASE):
            continue
        if _FORBIDDEN_SPEC_PROBE_RE.search(ev):
            continue
        if ev.count("(") != ev.count(")"):
            continue
        norm = re.sub(r"\s+", " ", ev)
        if norm in seen_q:
            continue
        seen_q.add(norm)
        raw_name = re.sub(r"[^a-zA-Z0-9_]+", "_", str(entry.get("name") or f"spec{idx}")).strip("_")[:24] or f"spec{idx}"
        out.append((f"spec_{raw_name}", ev))
        if len(out) >= max_probes:
            break
    return out


def compile_spec_probe_queries(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    measures: dict[str, str] | None,
    functions: dict[str, str] | None,
    spec_probes: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Wrap read-only EVALUATE spec probes with the candidate's DEFINE MEASURE / FUNCTION block."""
    if not spec_probes or action in ("author_query", "keep_baseline", "abstain_missing_schema", "parse_error"):
        return []
    if action == "patch_measures":
        merged = _normalize_baseline_measures(item.get("baseline_measures"))
        for mn, mv in (measures or {}).items():
            merged[_normalize_measure_key(mn)] = strip_measure_header(mv)
        merged_fns = dict(item.get("baseline_functions") or {})
        for fn, fv in (functions or {}).items():
            merged_fns[str(fn)] = str(fv)
        if not merged:
            return []
        target_tbl = str(item.get("measure_table") or "Sales")
        header = "DEFINE\n" + _render_define_measures(
            merged, table_name=target_tbl, merged_functions=merged_fns or None
        ) + "\n"
    else:
        if not dax or not dax.strip():
            return []
        cand = strip_measure_header(dax)
        target_tbl = str(item.get("measure_table") or "Sales")
        target_name = _normalize_measure_key(str(item.get("measure_name") or "__AlphaCand"))
        merged_fns = dict(item.get("baseline_functions") or {})
        for fn, fv in (functions or {}).items():
            merged_fns[str(fn)] = str(fv)
        if merged_fns:
            fn_block = _render_define_measures({}, table_name=target_tbl, merged_functions=merged_fns)
            header = f"DEFINE\n{fn_block}\nMEASURE '{target_tbl}'[{target_name}] = {cand}\n"
        else:
            header = f"DEFINE\nMEASURE '{target_tbl}'[{target_name}] = {cand}\n"
    return [(pname, f"{header}{ev}") for pname, ev in spec_probes]


def format_probe_preview(sig: tuple[Any, ...] | None, max_lines: int = 24) -> str:
    """Render a compact plain-text preview ensuring grand, empty, and all spec_* probes stay visible."""
    if not sig:
        return "(no probe output)"
    priority_lines: list[str] = []
    dim_buckets: dict[str, list[str]] = defaultdict(list)
    spec_lines: list[str] = []
    for pname, rows in sig:
        is_spec = str(pname).startswith("spec_")
        for row in rows:
            kv = {k.strip("[]"): (v[1] if len(v) > 1 else v[0]) for k, v in row}
            if "slice" in kv and "k" in kv and "v" in kv:
                sl = str(kv["slice"])
                line = f"  {sl:5s} | {str(kv['k']) or '(blank)':14s} = {kv['v']}"
                if sl in ("grand", "empty"):
                    priority_lines.append(line)
                else:
                    dim_buckets[sl].append(line)
            else:
                parts = ", ".join(f"{k}={v}" for k, v in kv.items())
                line = f"  {pname}: {parts}"
                if is_spec:
                    spec_lines.append(line)
                else:
                    priority_lines.append(line)
    # Assemble: grand/empty first, then up to 3 rows per dim, then ALL spec_* probe rows
    lines: list[str] = list(priority_lines)
    dim_budget = max(3, max_lines - len(lines) - min(len(spec_lines), 10))
    dim_rows: list[str] = []
    for sl in sorted(dim_buckets.keys()):
        dim_rows.extend(dim_buckets[sl][:3])
    lines.extend(dim_rows[:dim_budget])
    if spec_lines:
        lines.extend(spec_lines[: max(4, max_lines - len(lines))])
    if len(lines) > max_lines:
        lines = lines[:max_lines] + ["  ..."]
    return "\n".join(lines) if lines else "(empty result)"


def detect_probe_anomalies(
    sig: tuple[Any, ...] | None,
    *,
    has_inf_nan: bool = False,
    all_blank: bool = False,
    antipatterns: int = 0,
    is_perf_task: bool = False,
    has_baseline: bool = False,
    baseline_sig: tuple[Any, ...] | None = None,
) -> list[str]:
    """Detect zero-leakage generic execution red flags from a live Tabular probe signature."""
    flags: list[str] = []
    if has_inf_nan:
        flags.append("Result contains Infinity or NaN. Use DIVIDE(num, denom) instead of raw '/'.")
    if all_blank:
        flags.append("Measure returned BLANK on EVERY generic slice (Grand Total, FiscalYear, Category, Region, Empty). Check filter context, table/column names, or relationship direction.")
    if antipatterns > 0:
        flags.append("Performance anti-pattern detected (inline SUMMARIZE aggregation, IFERROR, or FILTER over full fact table). Use ADDCOLUMNS(SUMMARIZE(...)), DIVIDE(), and column filters.")
    if has_baseline and not is_perf_task and baseline_sig is not None and sig is not None and sig == baseline_sig:
        flags.append("Your rewritten measure produced the EXACT SAME numbers as the unmodified baseline across all 5 generic slices. Verify whether the baseline is already correct (action: 'keep_baseline') or whether your fix missed the buggy filter context.")
    if has_baseline and is_perf_task and baseline_sig is not None and sig is not None:
        shared_k = _shared_probe_keys([{"sig": sig}, {"sig": baseline_sig}])
        cand_proj = _project_sig_to_keys(sig, shared_k)
        base_proj = _project_sig_to_keys(baseline_sig, shared_k)
        if cand_proj != base_proj:
            dis = extract_smallest_disagreement(cand_proj, base_proj)
            detail = f" (first diff at {dis[0]}: candidate={dis[1]} vs baseline={dis[2]})" if dis else ""
            flags.append(
                f"optimize_perf_baseline_mismatch: Your optimized rewrite changed live values relative to the unmodified baseline{detail}. "
                "A performance optimization MUST preserve exact values and BLANK vs 0 semantics across every slice (Grand Total, slicers, leaf rows, empty filter)."
            )
    if sig and not all_blank:
        # Check empty slice non-blank & constant-across-dims
        dim_vals: dict[str, set[Any]] = defaultdict(set)
        empty_vals: list[Any] = []
        for _, rows in sig:
            for row in rows:
                kv = {k.strip("[]"): v for k, v in row}
                sl = kv.get("slice")
                sl_name = sl[1] if (isinstance(sl, tuple) and len(sl) > 1) else None
                val = kv.get("v")
                if sl_name == "empty" and val is not None:
                    empty_vals.append(val)
                elif isinstance(sl_name, str) and sl_name.startswith("dim") and val is not None:
                    dim_vals[sl_name].add(val)
        if empty_vals and all(v[0] == "NUM" and v[1] == 0.0 for v in empty_vals):
            flags.append("Empty filter slice returned 0 instead of BLANK. Check whether the requirement expects BLANK (not 0) when there is no data.")
        # Check if multiple non-empty dims all collapsed to a single identical non-blank number
        non_blank_dims = [vs for vs in dim_vals.values() if len(vs) > 0 and not all(v[0] == "BLANK" for v in vs)]
        if len(non_blank_dims) >= 2 and all(len(vs) == 1 for vs in non_blank_dims):
            flags.append("Measure returned the EXACT SAME constant value across every row of multiple dimensions. Verify that ALL()/REMOVEFILTERS() did not unintentionally strip outer filter context.")
    return flags


def build_studio_inspection_feedback(
    action: str,
    sig: tuple[Any, ...] | None,
    anomalies: list[str],
    *,
    baseline_preview: str | None = None,
    has_baseline: bool = False,
) -> str:
    """Build a non-leaking Live Tabular Studio execution-inspection turn for semantic self-verification."""
    preview = format_probe_preview(sig)
    parts = [
        f"Your DAX compiled cleanly. Live Tabular Engine output on generic slices (Grand Total, FiscalYear, Category, Region, Empty):\n{preview}"
    ]
    if baseline_preview:
        parts.append(f"For comparison, the unmodified baseline measure outputs:\n{baseline_preview}")
    if anomalies:
        parts.append("Automated execution checks flagged:\n" + "\n".join(f"- {a}" for a in anomalies))
    keep_clause = ", or whether action should be 'keep_baseline'" if has_baseline else ""
    override_clause = (
        "unless keep_baseline/abstain_missing_schema is genuinely warranted"
        if has_baseline
        else "unless abstain_missing_schema is genuinely warranted; NEVER use keep_baseline when no baseline measure was given"
    )
    parts.append(
        f"Carefully verify these live numbers against every requirement in the prompt (Grand Total behavior, BLANK vs 0, orphan/unknown rows, inactive relationships, calculation group precedence{keep_clause}). "
        f"If the numbers look wrong, fix the DAX now; if already exact, return the verified JSON object (keep action='{action}' {override_clause}). Reply with ONE valid JSON object only."
    )
    return "\n\n".join(parts)


def _sig_to_flat_map(sig: tuple[Any, ...] | None) -> dict[str, str]:
    """Flatten a canonical probe signature into {slice_key: value_str}."""
    out: dict[str, str] = {}
    if not sig:
        return out
    for pname, rows in sig:
        for row in rows:
            kv = {k.strip("[]"): (v[1] if len(v) > 1 else v[0]) for k, v in row}
            if "slice" in kv and "k" in kv and "v" in kv:
                out[f"{kv['slice']}|{kv['k'] or '(blank)'}"] = str(kv["v"])
            else:
                lbl = f"{pname}|" + ",".join(f"{k}={v}" for k, v in list(kv.items())[:2])
                out[lbl] = ", ".join(f"{k}={v}" for k, v in kv.items())
    return out


def format_execution_diff(
    sig_a: tuple[Any, ...] | None,
    sig_b: tuple[Any, ...] | None,
    *,
    max_diffs: int = 12,
) -> str:
    """Summarize the exact generic live-Fabric slices where Option A and Option B disagree."""
    ma, mb = _sig_to_flat_map(sig_a), _sig_to_flat_map(sig_b)
    diffs: list[str] = []
    for k in sorted(set(ma.keys()) | set(mb.keys())):
        va, vb = ma.get(k, "(missing)"), mb.get(k, "(missing)")
        if va != vb:
            diffs.append(f"  {k:22s} | Option A = {va}  vs  Option B = {vb}")
            if len(diffs) >= max_diffs:
                diffs.append("  ...")
                break
    return "\n".join(diffs) if diffs else "  (actions or compile states differ)"


def extract_smallest_disagreement(
    sig_a: tuple[Any, ...] | None,
    sig_b: tuple[Any, ...] | None,
) -> tuple[str, str, str] | None:
    """Return the single most informative disagreeing probe cell (slice_key, val_a, val_b), or None if identical.

    Prioritizes high-signal scalar/boundary slices first (`grand`, `empty`, `spec_*`), then leaf dimension rows.
    """
    ma = _sig_to_flat_map(sig_a)
    mb = _sig_to_flat_map(sig_b)
    all_keys = sorted(set(ma) | set(mb))
    disagreements: list[tuple[int, str, str, str]] = []
    for k in all_keys:
        va, vb = ma.get(k, "(missing)"), mb.get(k, "(missing)")
        if va != vb:
            low = k.lower()
            if "grand" in low:
                prio = 0
            elif "empty" in low:
                prio = 1
            elif low.startswith("spec_"):
                prio = 2
            else:
                prio = 3
            disagreements.append((prio, k, va, vb))
    if not disagreements:
        return None
    disagreements.sort(key=lambda x: (x[0], x[1]))
    _, k, va, vb = disagreements[0]
    return (k, va, vb)


def build_diff_judge_messages(
    item: dict[str, Any],
    schema_text: str,
    cand_a: dict[str, Any],
    cand_b: dict[str, Any],
    disagreement: tuple[str, str, str],
    *,
    prune_context: bool = True,
    udf_guide: bool = False,
) -> list[dict[str, str]]:
    """Build a strictly blind single-slice differential verification prompt between two compiled candidates."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
    slice_key, val_a, val_b = disagreement

    def _body(c: dict[str, Any]) -> str:
        if c.get("action") == "patch_measures":
            return json.dumps({"measures": c.get("measures"), "functions": c.get("functions")}, indent=2)
        return str(c.get("dax") or "(null)")

    user_msg = (
        f"{base[1]['content']}\n\n"
        "---\n"
        "## Blind Differential Verification (Exact Single-Slice Disagreement)\n"
        "Two compiled DAX candidates produced DIFFERENT live Tabular Engine results on the slice below.\n"
        f"- Disagreeing slice: `{slice_key}`\n"
        f"- Candidate A live value: `{val_a}`\n"
        f"- Candidate B live value: `{val_b}`\n\n"
        f"### Candidate A (action='{cand_a.get('action')}')\n```dax\n{_body(cand_a)}\n```\n\n"
        f"### Candidate B (action='{cand_b.get('action')}')\n```dax\n{_body(cand_b)}\n```\n\n"
        "Decide strictly from the specification and DAX semantics which candidate computes the right value on "
        f"`{slice_key}`. Reply with ONE valid JSON object only: "
        '{"choice": "A" | "B", "why": "one sentence explaining why that DAX matches the spec"}.'
    )
    return [
        {
            "role": "system",
            "content": (
                "You are a principal Microsoft Fabric DAX semantics auditor. "
                'Reply with ONE JSON object only: {"choice": "A" | "B", "why": "short reason"}.'
            ),
        },
        {"role": "user", "content": user_msg},
    ]


def parse_diff_judge_choice(raw_text: str) -> str | None:
    """Parse 'A' or 'B' from a blind differential judge response."""
    text = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    m_json = re.search(r'"choice"\s*:\s*"([ABab])"', text)
    if m_json:
        return m_json.group(1).upper()
    m_word = re.search(r"\b(?:candidate|option)\s+([AB])\b", text, re.IGNORECASE)
    if m_word:
        return m_word.group(1).upper()
    return None


def build_debate_messages(
    item: dict[str, Any],
    schema_text: str,
    cand_a: dict[str, Any],
    cand_b: dict[str, Any],
    *,
    baseline_preview: str | None = None,
    prune_context: bool = True,
) -> list[dict[str, str]]:
    """Build an anonymized, execution-grounded pairwise verification & synthesis prompt (zero leakage)."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context)

    def _fmt_cand(label: str, c: dict[str, Any]) -> str:
        act = c.get("action")
        body = (
            json.dumps({"action": act, "measures": c.get("measures"), "functions": c.get("functions")}, indent=2)
            if act == "patch_measures"
            else (c.get("dax") or "(null)")
        )
        sig = deserialize_sig(c.get("sig"))
        status = (
            "COMPILED LIVE; generic 5-slice output:\n" + format_probe_preview(sig)
            if c.get("compiled") and sig is not None
            else (f"RESTRAINT ACTION ({act})" if act in ("keep_baseline", "abstain_missing_schema") else "FAILED TO COMPILE / INVALID")
        )
        return f"### {label} (action='{act}')\n```dax\n{body}\n```\nLive Tabular Engine status: {status}"

    sig_a = deserialize_sig(cand_a.get("sig"))
    sig_b = deserialize_sig(cand_b.get("sig"))
    diff_txt = format_execution_diff(sig_a, sig_b)

    sections = [
        base[1]["content"],
        "---\n## Cross-Verification Task (Two Independent Candidates Executed Live on Tabular Engine)",
        _fmt_cand("Option A", cand_a),
        _fmt_cand("Option B", cand_b),
        f"### Exact Live Output Differences (Option A vs Option B)\n{diff_txt}",
    ]
    if baseline_preview:
        sections.append(f"### Unmodified Baseline Live Output (for reference)\n{baseline_preview}")
    sections.append(
        "### Your Job\n"
        "Audit BOTH Option A and Option B carefully against every detail in the prompt and schema "
        "(filter context propagation, expanded tables, BLANK vs 0, orphan/unknown rows, inactive relationships, "
        "calculation group precedence, performance anti-patterns, or whether 'keep_baseline' or 'abstain_missing_schema' "
        "is genuinely required). Notice where Option A and Option B disagree on the live engine outputs above! "
        "Select the exact correct solution, OR synthesize a clean corrected solution if BOTH have flaws. "
        "Reply with ONE valid JSON object only."
    )
    return [dict(base[0]), {"role": "user", "content": "\n\n".join(sections)}]


def execute_candidate_probes(
    probes: list[tuple[str, str]],
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
) -> tuple[bool, tuple[Any, ...] | None, float, bool, bool, str]:
    """Execute generic probes on live Fabric.

    Returns: (compiled_ok, canonical_sig, total_ms, has_inf_nan, all_blank, error_msg)
    """
    sig_parts: list[tuple[str, Any]] = []
    total_ms = 0.0
    any_inf = False
    all_blk = True
    for pname, q in probes:
        try:
            rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
        except Exception as exc:  # noqa: BLE001
            return (False, None, total_ms, False, True, _extract_fabric_error_text(str(exc)))
        total_ms += ms
        if has_invalid_numeric(rows):
            any_inf = True
        if not is_all_blank(rows):
            all_blk = False
        sig_parts.append((pname, canonicalize_table(rows)))
    return (True, tuple(sig_parts), round(total_ms, 1), any_inf, all_blk, "")


def execute_spec_probes_best_effort(
    spec_queries: list[tuple[str, str]],
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
) -> tuple[tuple[Any, ...], float, bool]:
    """Execute model-authored spec probes; gracefully skip any probe that fails to compile."""
    sig_parts: list[tuple[str, Any]] = []
    total_ms = 0.0
    any_inf = False
    for pname, q in spec_queries:
        try:
            rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
        except Exception:  # noqa: BLE001
            continue
        total_ms += ms
        if has_invalid_numeric(rows):
            any_inf = True
        sig_parts.append((pname, canonicalize_table(rows)))
    return (tuple(sig_parts), round(total_ms, 1), any_inf)


def _project_sig_to_keys(sig: tuple[Any, ...] | None, common_keys: set[str]) -> tuple[Any, ...] | None:
    """Project a probe signature onto shared probe names so one transient spec-probe drop never splits identical clusters."""
    if sig is None or not common_keys:
        return sig
    projected = tuple(part for part in sig if isinstance(part, tuple) and len(part) == 2 and str(part[0]) in common_keys)
    return projected if projected else sig


def _shared_probe_keys(cands: list[dict[str, Any]]) -> set[str]:
    key_sets: list[set[str]] = []
    for c in cands:
        s = c.get("sig")
        if isinstance(s, tuple) and s:
            ks = {str(part[0]) for part in s if isinstance(part, tuple) and len(part) == 2}
            if ks:
                key_sets.append(ks)
    if not key_sets:
        return set()
    return set.intersection(*key_sets)


def select_mbr_exec_winner(
    candidates: list[dict[str, Any]],
    *,
    baseline_sig: tuple[Any, ...] | None = None,
    has_baseline: bool = False,
    is_perf_task: bool = False,
) -> dict[str, Any]:
    """Select the Minimum Bayes Risk winner across N evaluated candidates.

    Each candidate dict has:
      action, dax, measures, functions, why, compiled, sig, engine_ms,
      antipatterns, has_inf_nan, all_blank, raw
    """
    if not candidates:
        return {"action": "parse_error", "dax": None, "measures": None, "functions": None, "why": "no_candidates"}

    # Separate valid restraint votes vs compiled DAX candidates (ignore baseline-only actions when no baseline exists)
    abstain_votes = [c for c in candidates if c["action"] == "abstain_missing_schema"]
    keep_votes = [c for c in candidates if c["action"] == "keep_baseline" and has_baseline]
    compiled_dax = [
        c for c in candidates
        if c["action"] not in ("abstain_missing_schema", "keep_baseline", "parse_error", "missing")
        and (has_baseline or c["action"] not in BASELINE_ONLY_ACTIONS)
        and c.get("compiled")
        and c.get("sig") is not None
    ]
    if not compiled_dax and not has_baseline:
        # Fallback if every compiled candidate used a baseline-only action label
        compiled_dax = [
            c for c in candidates
            if c["action"] not in ("abstain_missing_schema", "keep_baseline", "parse_error", "missing")
            and c.get("compiled")
            and c.get("sig") is not None
        ]

    # Cluster compiled DAX candidates by exact executed result-table signature over shared probe keys
    common_keys = _shared_probe_keys(compiled_dax)
    eff_baseline_sig = _project_sig_to_keys(baseline_sig, common_keys) if (baseline_sig and common_keys) else baseline_sig
    clusters: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for c in compiled_dax:
        clusters[_project_sig_to_keys(c["sig"], common_keys)].append(c)

    # Check if compiled DAX candidates are non-degenerate
    any_non_blank_cluster = any(
        any(not c.get("all_blank") for c in grp) for grp in clusters.values()
    )

    def _cluster_score(sig: tuple[Any, ...], grp: list[dict[str, Any]]) -> tuple[float, int, float, str]:
        score = float(len(grp))
        clean_cnt = sum(1 for c in grp if c.get("antipatterns", 0) == 0)
        score += 0.35 * (clean_cnt / len(grp))
        if is_perf_task and has_baseline and eff_baseline_sig is not None:
            if sig == eff_baseline_sig:
                # Exact functional parity with unmodified baseline on an optimize_perf task!
                score += 1.5 if clean_cnt > 0 else 0.25
            else:
                # Faster-but-wrong rewrite must lose to exact-parity rewrites
                score -= 1.0
        if all(c.get("has_inf_nan") for c in grp):
            score -= 1.25
        if any_non_blank_cluster and all(c.get("all_blank") for c in grp):
            score -= 0.75
        med_ms = statistics.median(float(c.get("engine_ms") or 9999.0) for c in grp)
        # Deterministic canonical tie-breaker so reversing candidate order never flips a tie
        sig_key = json.dumps(sig, default=str, sort_keys=True)
        return (round(score, 6), len(grp), -round(med_ms, 1), sig_key)

    best_cluster: list[dict[str, Any]] | None = None
    best_cluster_rank: tuple[float, int, float, str] | None = None
    best_cluster_score = -1e9
    best_cluster_sig: tuple[Any, ...] | None = None
    for sig, grp in clusters.items():
        rk = _cluster_score(sig, grp)
        if best_cluster_rank is None or rk > best_cluster_rank:
            best_cluster_rank = rk
            best_cluster_score = rk[0]
            best_cluster = grp
            best_cluster_sig = sig

    # Deterministic baseline-parity boost for keep_baseline (only when NOT a perf optimization rewrite)
    keep_score = float(len(keep_votes))
    if has_baseline and not is_perf_task and eff_baseline_sig is not None and best_cluster_sig == eff_baseline_sig:
        # Candidates compiled to the EXACT SAME numbers as the unmodified baseline across all probe slices!
        keep_score += 1.5

    abstain_score = float(len(abstain_votes))
    # Abstain wins if it outscores every DAX cluster (or matches a singleton fragmented cluster)
    if abstain_votes and abstain_score >= max(best_cluster_score, keep_score):
        return {**abstain_votes[0], "mbr_reason": f"abstain_consensus({len(abstain_votes)}/{len(candidates)})"}

    # Keep baseline wins if it outscores every DAX cluster (or deterministic baseline parity confirmed!)
    if keep_votes and keep_score >= best_cluster_score:
        return {**keep_votes[0], "mbr_reason": f"keep_baseline_consensus({len(keep_votes)}/{len(candidates)},parity={best_cluster_sig == eff_baseline_sig})"}

    if has_baseline and not is_perf_task and eff_baseline_sig is not None and best_cluster_sig == eff_baseline_sig and keep_votes:
        return {**keep_votes[0], "mbr_reason": "deterministic_baseline_parity"}

    if best_cluster:
        # Tie-break inside winning execution cluster: prefer action matching baseline presence,
        # fewest inf/nan, fewest anti-patterns, fastest engine_ms, shortest DAX
        def _member_rank(c: dict[str, Any]) -> tuple[int, int, int, float, int, str]:
            act = str(c.get("action") or "")
            if has_baseline:
                act_pen = 0 if act in ("fix", "optimize", "optimize_perf", "patch_measures") else 1
            else:
                act_pen = 0 if act in ("author", "author_query") else 1
            dlen = len(str(c.get("dax") or "")) + sum(len(str(v)) for v in (c.get("measures") or {}).values())
            canon = json.dumps(
                {"a": act, "d": c.get("dax"), "m": c.get("measures"), "f": c.get("functions")},
                sort_keys=True,
                default=str,
            )
            return (
                act_pen,
                int(c.get("has_inf_nan", False)),
                int(c.get("antipatterns", 0)),
                round(float(c.get("engine_ms") or 9999.0), 1),
                dlen,
                canon,
            )

        winner = min(best_cluster, key=_member_rank)
        return {
            **winner,
            "mbr_reason": f"exec_cluster({len(best_cluster)}/{len(candidates)},clusters={len(clusters)})",
        }

    # Fallback if nothing compiled cleanly: prefer any restraint vote, else first parseable candidate
    if abstain_votes:
        return {**abstain_votes[0], "mbr_reason": "fallback_abstain"}
    if keep_votes:
        return {**keep_votes[0], "mbr_reason": "fallback_keep"}
    valid_parsed = [c for c in candidates if c["action"] != "parse_error"]
    return {**(valid_parsed[0] if valid_parsed else candidates[0]), "mbr_reason": "fallback_uncompiled"}


def deserialize_sig(raw_sig: Any) -> tuple[Any, ...] | None:
    """Convert JSON-deserialized nested lists back into a hashable canonical signature tuple."""
    if raw_sig is None:
        return None
    if isinstance(raw_sig, list):
        return tuple(deserialize_sig(x) for x in raw_sig)
    if isinstance(raw_sig, tuple):
        return tuple(deserialize_sig(x) for x in raw_sig)
    return raw_sig


def select_cross_family_mbr_winner(
    candidates_by_family: dict[str, list[dict[str, Any]]],
    *,
    baseline_sig: tuple[Any, ...] | None = None,
    has_baseline: bool = False,
    is_perf_task: bool = False,
) -> dict[str, Any]:
    """Cross-family Minimum Bayes Risk winner: rewards agreement across INDEPENDENT model families.

    When multiple independent open-weight families (e.g., gpt-oss-120b + Qwen4-35B + Qwen3.5-122B)
    produce the exact same live 5-slice numeric execution signature, uncorrelated errors cancel out.
    """
    flat: list[dict[str, Any]] = []
    for fam, cands in candidates_by_family.items():
        for c in cands:
            cc = dict(c)
            cc["family_source"] = fam
            cc["sig"] = deserialize_sig(cc.get("sig"))
            flat.append(cc)
    if not flat:
        return {"action": "parse_error", "dax": None, "measures": None, "functions": None, "why": "no_candidates"}

    abstain_votes = [c for c in flat if c["action"] == "abstain_missing_schema"]
    keep_votes = [c for c in flat if c["action"] == "keep_baseline" and has_baseline]
    compiled_dax = [
        c for c in flat
        if c["action"] not in ("abstain_missing_schema", "keep_baseline", "parse_error", "missing")
        and (has_baseline or c["action"] not in BASELINE_ONLY_ACTIONS)
        and c.get("compiled")
        and c.get("sig") is not None
    ]
    if not compiled_dax and not has_baseline:
        compiled_dax = [
            c for c in flat
            if c["action"] not in ("abstain_missing_schema", "keep_baseline", "parse_error", "missing")
            and c.get("compiled")
            and c.get("sig") is not None
        ]
    common_keys = _shared_probe_keys(compiled_dax)
    eff_baseline_sig = _project_sig_to_keys(baseline_sig, common_keys) if (baseline_sig and common_keys) else baseline_sig
    clusters: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for c in compiled_dax:
        clusters[_project_sig_to_keys(c["sig"], common_keys)].append(c)

    any_non_blank = any(any(not c.get("all_blank") for c in grp) for grp in clusters.values())

    def _x_score(sig: tuple[Any, ...], grp: list[dict[str, Any]]) -> tuple[float, int, int, float]:
        distinct_fams = len({c.get("family_source", "") for c in grp})
        # Strong bonus (+1.5 per additional independent model family) for cross-family agreement!
        score = float(len(grp)) + 1.5 * max(0, distinct_fams - 1)
        clean_cnt = sum(1 for c in grp if c.get("antipatterns", 0) == 0)
        score += 0.35 * (clean_cnt / len(grp))
        if all(c.get("has_inf_nan") for c in grp):
            score -= 1.5
        if any_non_blank and all(c.get("all_blank") for c in grp):
            score -= 0.75
        med_ms = statistics.median(float(c.get("engine_ms") or 9999.0) for c in grp)
        return (score, distinct_fams, len(grp), -med_ms)

    best_cluster: list[dict[str, Any]] | None = None
    best_sc = -1e9
    best_sig: tuple[Any, ...] | None = None
    best_fams = 0
    for sig, grp in clusters.items():
        sc = _x_score(sig, grp)
        if sc[0] > best_sc:
            best_sc = sc[0]
            best_cluster = grp
            best_sig = sig
            best_fams = sc[1]

    abstain_fams = len({c.get("family_source", "") for c in abstain_votes})
    abstain_sc = float(len(abstain_votes)) + 1.5 * max(0, abstain_fams - 1)
    keep_fams = len({c.get("family_source", "") for c in keep_votes})
    keep_sc = float(len(keep_votes)) + 1.5 * max(0, keep_fams - 1)
    if has_baseline and not is_perf_task and eff_baseline_sig is not None and best_sig == eff_baseline_sig:
        keep_sc += 2.0

    if abstain_votes and abstain_sc >= max(best_sc, keep_sc):
        return {**abstain_votes[0], "mbr_reason": f"xfam_abstain({len(abstain_votes)}/{len(flat)},fams={abstain_fams})"}
    if keep_votes and keep_sc >= best_sc:
        return {**keep_votes[0], "mbr_reason": f"xfam_keep({len(keep_votes)}/{len(flat)},fams={keep_fams},parity={best_sig == eff_baseline_sig})"}
    if best_cluster:
        def _rank(c: dict[str, Any]) -> tuple[int, int, int, float, int]:
            act = str(c.get("action") or "")
            act_pen = (0 if act in ("fix", "optimize", "optimize_perf", "patch_measures") else 1) if has_baseline else (0 if act in ("author", "author_query") else 1)
            dlen = len(str(c.get("dax") or "")) + sum(len(str(v)) for v in (c.get("measures") or {}).values())
            return (act_pen, int(c.get("has_inf_nan", False)), int(c.get("antipatterns", 0)), float(c.get("engine_ms") or 9999.0), dlen)
        winner = min(best_cluster, key=_rank)
        return {**winner, "mbr_reason": f"xfam_cluster({len(best_cluster)}/{len(flat)},fams={best_fams},clusters={len(clusters)})"}
    return select_mbr_exec_winner(flat, baseline_sig=baseline_sig, has_baseline=has_baseline, is_perf_task=is_perf_task)


def run_alphadax_live(
    items: list[dict[str, Any]],
    *,
    schema_text: str,
    base_url: str,
    model: str,
    workspace_id: str,
    dataset_id: str,
    suite_name: str = "dax_bench_hard_v1",
    n_samples: int = 4,
    repair_turns: int = 2,
    max_tokens: int = 6144,
    temperature: float = 0.65,
    top_p: float = 0.95,
    presence_penalty: float = 0.2,
    seed: int = 42,
    api_key: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
    prune_context: bool = True,
    studio_inspect: bool = False,
    selective_studio: bool = False,
    spec_probes: bool = False,
    candidates_out: Path | None = None,
    checkpoint_path: Path | None = None,
    resume: bool = False,
    llguidance: str = "off",
    udf_guide: bool = False,
    diff_judge: bool = False,
    stepwise_query: bool = False,
) -> dict[str, Any]:
    """Run AlphaDAX (N diverse candidates + live compile repair + optional live Studio self-inspect + MBR-Exec)."""
    schema_dims = infer_generic_probe_dims(schema_text)
    done_by_id: dict[str, dict[str, Any]] = {}
    if resume and checkpoint_path and checkpoint_path.is_file():
        try:
            prior = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            for rec in prior.get("records", []):
                if isinstance(rec, dict) and "id" in rec and "passed" in rec:
                    done_by_id[rec["id"]] = rec
        except (OSError, json.JSONDecodeError):
            pass

    order = {it["id"]: idx for idx, it in enumerate(items)}
    saved_cands: dict[str, Any] = {}

    def _json_safe(obj: Any) -> Any:
        if isinstance(obj, tuple):
            return [_json_safe(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _json_safe(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_json_safe(x) for x in obj]
        return obj

    def _save() -> None:
        if checkpoint_path is None:
            return
        ordered = sorted(done_by_id.values(), key=lambda r: order.get(r["id"], 999999))
        snap = summarize_hard_results(
            ordered,
            mode="alphadax_live",
            suite_name=suite_name,
            model=f"{model} [AlphaDAX N={n_samples} R={repair_turns}]",
            self_repair=repair_turns,
            repair_engine_errors=True,
            engine_verified=True,
            syntax_checker_cmd=syntax_checker_cmd,
        )
        checkpoint_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    for item in items:
        if item["id"] in done_by_id:
            continue

        # Optional zero-leak spec-driven probe planner (1 fast call per task; strictly blind!)
        planned_spec_probes: list[tuple[str, str]] = []
        if spec_probes:
            p_msgs = build_spec_probe_planner_messages(item, schema_text, prune_context=prune_context)
            try:
                p_raw, _, _ = _chat_completion_with_usage(
                    base_url=base_url,
                    model=model,
                    messages=p_msgs,
                    max_tokens=max(4608, max_tokens),
                    temperature=0.2,
                    top_p=0.95,
                    presence_penalty=0.0,
                    seed=seed + 991,
                    api_key=api_key,
                )
                planned_spec_probes = parse_spec_probes(p_raw, max_probes=2)
            except Exception:  # noqa: BLE001
                planned_spec_probes = []

        # Precompute generic (+ spec) baseline signature whenever a baseline exists
        # (drives keep_baseline parity on fix/patch AND exact functional parity on optimize_perf!)
        has_base = bool(item.get("baseline_dax") or item.get("baseline_measures"))
        is_perf = is_perf_prompt(item.get("prompt"))
        baseline_sig: tuple[Any, ...] | None = None
        if has_base:
            if item.get("baseline_dax"):
                bprobes = build_generic_probe_queries(item, "fix", item["baseline_dax"], None, None, schema_dims)
                bspec = compile_spec_probe_queries(item, "fix", item["baseline_dax"], None, None, planned_spec_probes)
            else:
                bprobes = build_generic_probe_queries(
                    item, "patch_measures", None, dict(item.get("baseline_measures") or {}),
                    dict(item.get("baseline_functions") or {}) or None, schema_dims
                )
                bspec = compile_spec_probe_queries(
                    item, "patch_measures", None, dict(item.get("baseline_measures") or {}),
                    dict(item.get("baseline_functions") or {}) or None, planned_spec_probes
                )
            if bprobes:
                bok, bsig, _, _, _, _ = execute_candidate_probes(
                    bprobes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                )
                if bok and bsig is not None:
                    if bspec:
                        extra_sig, _, _ = execute_spec_probes_best_effort(
                            bspec, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                        )
                        bsig = bsig + extra_sig
                    baseline_sig = bsig

        base_msgs = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
        candidates: list[dict[str, Any]] = []
        tot_ms = 0.0
        tot_toks = 0

        # Optional Stage-1 DEFINE helper pre-compilation for long author_query tasks (zero leakage)
        _, is_split_llg = parse_llguidance_mode(llguidance)
        verified_define_block: str = ""
        if stepwise_query and is_query_prompt(item):
            s1_msgs = build_stepwise_query_stage1_messages(
                item, schema_text, prune_context=prune_context, udf_guide=udf_guide
            )
            try:
                for s1_try in range(2):
                    s1_raw, s1_ms, s1_toks = _chat_completion_with_usage(
                        base_url=base_url,
                        model=model,
                        messages=s1_msgs,
                        max_tokens=max(2048, max_tokens // 2),
                        temperature=0.2,
                        seed=seed + 551 + s1_try,
                        api_key=api_key,
                        split_turn_grammar=_STEPWISE_DEFINE_SPLIT_GRAMMAR if is_split_llg else None,
                    )
                    tot_ms += s1_ms
                    tot_toks += s1_toks
                    cand_def = parse_stepwise_define(s1_raw)
                    if not cand_def:
                        break
                    probe_def = build_stepwise_define_probe(cand_def)
                    try:
                        execute_dax(workspace_id, dataset_id, probe_def, access_token=access_token)
                        verified_define_block = cand_def
                        break
                    except Exception as exc:  # noqa: BLE001
                        if s1_try == 0:
                            err_txt = _extract_fabric_error_text(str(exc))
                            s1_msgs = list(s1_msgs) + [
                                {"role": "assistant", "content": strip_think_for_history(s1_raw)},
                                {
                                    "role": "user",
                                    "content": f"Your Stage-1 DEFINE block failed to compile: {err_txt}\nFix ONLY the DEFINE helpers and return JSON {{\"define\": \"DEFINE\\n...\", \"why\": \"...\"}}.",
                                },
                            ]
            except Exception:  # noqa: BLE001
                verified_define_block = ""
        if verified_define_block:
            base_msgs = build_stepwise_query_stage2_messages(
                item, schema_text, verified_define_block, prune_context=prune_context, udf_guide=udf_guide
            )
        item_grammar, split_grammar = compile_request_grammar(schema_text, item=item, mode=llguidance)

        for k in range(max(1, n_samples)):
            hint = DIVERSE_HINTS[k % len(DIVERSE_HINTS)]
            msgs = [dict(base_msgs[0]), {"role": "user", "content": base_msgs[1]["content"] + hint}]
            temp_k = min(0.85, max(0.35, temperature + (0.05 * ((k % 3) - 1))))
            action, dax, measures, functions, why = "parse_error", None, None, None, ""
            compiled = False
            sig = None
            eng_ms = 0.0
            has_inf = False
            all_blk = True
            ap_cnt = 0
            raw = ""
            inspected = False
            best_cand: dict[str, Any] | None = None

            for attempt in range(max(0, repair_turns) + 1):
                raw, ms, toks = _chat_completion_with_usage(
                    base_url=base_url,
                    model=model,
                    messages=msgs,
                    max_tokens=max_tokens,
                    temperature=temp_k,
                    top_p=top_p,
                    presence_penalty=presence_penalty,
                    seed=seed + k * 17 + attempt,
                    api_key=api_key,
                    grammar=item_grammar,
                    split_turn_grammar=split_grammar,
                )
                tot_ms += ms
                tot_toks += toks
                action, dax, measures, functions, why = extract_hard_candidate_v2(raw)
                action = normalize_action_by_shape(item, action, dax, measures, functions)
                if verified_define_block and action == "author_query" and dax:
                    dax = compose_stepwise_dax_query(verified_define_block, dax)
                compiled = False
                sig = None
                eng_ms = 0.0
                has_inf = False
                all_blk = True
                ap_cnt = 0

                issues: list[str] = []
                if action in ("keep_baseline", "abstain_missing_schema"):
                    if action == "keep_baseline" and not has_base:
                        issues = [
                            "No baseline measure was provided in the prompt; NEVER use 'keep_baseline'. "
                            "Use 'author', 'author_query', or 'abstain_missing_schema'."
                        ]
                    else:
                        compiled = True
                        best_cand = {
                            "action": action, "dax": dax, "measures": measures, "functions": functions, "why": why,
                            "compiled": True, "sig": None, "engine_ms": 0.0, "antipatterns": 0,
                            "has_inf_nan": False, "all_blank": False, "raw": raw,
                        }
                        break

                if not issues:
                    if action == "parse_error":
                        issues = ["Return ONE valid JSON object with action, dax/measures/functions, and why."]
                    elif not has_base and action in BASELINE_ONLY_ACTIONS:
                        issues = [
                            f"Invalid action '{action}': no baseline measure was provided in the prompt. "
                            "Use 'author' (or 'author_query' / 'abstain_missing_schema') instead."
                        ]
                    else:
                        issues = _syntax_only_repair_issues(
                            action, dax, measures, external_syntax_fn, functions=functions,
                            baseline_functions=item.get("baseline_functions"),
                        )
                    if not issues:
                        # Count anti-patterns against full hard_runner.PERF_ANTIPATTERN_KEYS
                        ap_hits: dict[str, int] = {}
                        if dax:
                            ap = count_antipatterns(strip_measure_header(dax))
                            for ak, v in ap.items():
                                if ak in PERF_ANTIPATTERN_KEYS and v > 0:
                                    ap_hits[ak] = ap_hits.get(ak, 0) + v
                        elif measures:
                            for mv in measures.values():
                                ap = count_antipatterns(strip_measure_header(mv))
                                for ak, v in ap.items():
                                    if ak in PERF_ANTIPATTERN_KEYS and v > 0:
                                        ap_hits[ak] = ap_hits.get(ak, 0) + v
                        ap_cnt = sum(ap_hits.values())

                        probes = build_generic_probe_queries(item, action, dax, measures, functions, schema_dims)
                        if probes:
                            compiled, sig, eng_ms, has_inf, all_blk, err_msg = execute_candidate_probes(
                                probes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                            )
                            if compiled and sig is not None and planned_spec_probes:
                                sqs = compile_spec_probe_queries(item, action, dax, measures, functions, planned_spec_probes)
                                if sqs:
                                    sp_sig, sp_ms, sp_inf = execute_spec_probes_best_effort(
                                        sqs, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                                    )
                                    if sp_sig:
                                        sig = sig + sp_sig
                                        eng_ms = round(eng_ms + sp_ms, 1)
                                        has_inf = has_inf or sp_inf
                            if not compiled and err_msg:
                                issues = [f"Tabular Engine compile error: {err_msg}"]
                            elif compiled and ap_cnt > 0:
                                hit_list = ", ".join(sorted(ap_hits))
                                issues = [
                                    f"Performance anti-pattern(s) detected ({hit_list}). "
                                    "Eliminate FILTER over full tables, COUNTROWS(FILTER(...)), bare ALL(FactTable) inside CALCULATE, "
                                    "inline SUMMARIZE aggregations, IFERROR, scalar VARs inside CALCULATE, and iterator callbacks; "
                                    "use KEEPFILTERS/column predicates, ADDCOLUMNS(SUMMARIZE(...)), single-pass GROUPBY, and DIVIDE()."
                                ]
                            elif compiled and is_perf and baseline_sig is not None and sig is not None:
                                shared_k = _shared_probe_keys([{"sig": sig}, {"sig": baseline_sig}])
                                c_proj = _project_sig_to_keys(sig, shared_k)
                                b_proj = _project_sig_to_keys(baseline_sig, shared_k)
                                if c_proj != b_proj:
                                    diff_txt = format_execution_diff(c_proj, b_proj, max_diffs=6)
                                    issues = [
                                        "optimize_perf baseline parity mismatch: your rewrite changed live values vs the unmodified baseline "
                                        "(Option A = your rewrite, Option B = baseline):\n"
                                        f"{diff_txt}\n"
                                        "Preserve exact numeric values AND BLANK vs 0 semantics across every slice while keeping zero anti-patterns."
                                    ]
                        else:
                            compiled = True

                cur_cand = {
                    "action": action, "dax": dax, "measures": measures, "functions": functions, "why": why,
                    "compiled": compiled, "sig": sig, "engine_ms": eng_ms, "antipatterns": ap_cnt,
                    "has_inf_nan": has_inf, "all_blank": all_blk, "raw": raw,
                }
                if best_cand is None or (compiled and not issues) or (compiled and not best_cand.get("compiled")):
                    best_cand = cur_cand

                if compiled and not issues and (studio_inspect or selective_studio) and not inspected and attempt < repair_turns:
                    inspected = True
                    anoms = detect_probe_anomalies(
                        sig,
                        has_inf_nan=has_inf,
                        all_blank=all_blk,
                        antipatterns=ap_cnt,
                        is_perf_task=is_perf,
                        has_baseline=has_base,
                        baseline_sig=baseline_sig,
                    )
                    if selective_studio and not (has_base or is_perf or anoms):
                        break
                    bprev = format_probe_preview(baseline_sig) if baseline_sig else None
                    fb_inspect = build_studio_inspection_feedback(
                        action, sig, anoms, baseline_preview=bprev, has_baseline=has_base
                    )
                    msgs = [
                        dict(base_msgs[0]),
                        {"role": "user", "content": base_msgs[1]["content"] + hint},
                        {"role": "assistant", "content": strip_think_for_history(raw)},
                        {"role": "user", "content": fb_inspect},
                    ]
                    continue

                if not issues or attempt >= repair_turns:
                    break

                keep_note = (
                    f"Keep the EXACT same JSON 'action' value ('{action}') as your previous turn. "
                    if action != "parse_error" and (has_base or action not in BASELINE_ONLY_ACTIONS)
                    else ""
                )
                feedback = (
                    f"Your previous DAX had compile/syntax diagnostics. {keep_note}"
                    "Resolve only these errors and reply with ONE valid JSON object:\n"
                    + "\n".join(f"- {m}" for m in issues)
                )
                # Sliding 1-turn repair history prevents multi-turn context overflow!
                msgs = [
                    dict(base_msgs[0]),
                    {"role": "user", "content": base_msgs[1]["content"] + hint},
                    {"role": "assistant", "content": strip_think_for_history(raw)},
                    {"role": "user", "content": feedback},
                ]

            final_cand = best_cand or {
                "action": action, "dax": dax, "measures": measures, "functions": functions, "why": why,
                "compiled": compiled, "sig": sig, "engine_ms": eng_ms, "antipatterns": ap_cnt,
                "has_inf_nan": has_inf, "all_blank": all_blk, "raw": raw,
            }
            candidates.append(final_cand)
            saved_cands[f"{item['id']}__k{k}"] = _json_safe(final_cand)

        winner = select_mbr_exec_winner(
            candidates, baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf
        )
        # Optional blind single-slice differential judge when top-2 compiled clusters disagree.
        # Skip on optimize_perf when baseline_sig is available: MBR already has the exact baseline
        # parity + zero-antipattern oracle and blind LLM tie-breaking must not override it.
        if diff_judge and not (is_perf and baseline_sig is not None):
            comp = [
                c for c in candidates
                if c.get("compiled") and c.get("sig") is not None
                and c.get("action") not in ("abstain_missing_schema", "keep_baseline", "parse_error", "missing")
            ]
            ckeys = _shared_probe_keys(comp)
            by_sig: dict[Any, list[dict[str, Any]]] = defaultdict(list)
            for c in comp:
                by_sig[_project_sig_to_keys(c["sig"], ckeys)].append(c)
            if len(by_sig) >= 2:
                ranked = sorted(by_sig.values(), key=lambda g: (-len(g), min(c.get("antipatterns", 0) for c in g)))
                rep_a = ranked[0][0]
                rep_b = ranked[1][0]
                dis = extract_smallest_disagreement(rep_a.get("sig"), rep_b.get("sig"))
                if dis is not None:
                    # Position-randomize A/B by task index to avoid order bias
                    flip = (order.get(item["id"], 0) % 2) == 1
                    first, second = (rep_b, rep_a) if flip else (rep_a, rep_b)
                    dis_use = (dis[0], dis[2], dis[1]) if flip else dis
                    j_msgs = build_diff_judge_messages(
                        item, schema_text, first, second, dis_use, prune_context=prune_context, udf_guide=udf_guide
                    )
                    try:
                        j_raw, j_ms, j_toks = _chat_completion_with_usage(
                            base_url=base_url,
                            model=model,
                            messages=j_msgs,
                            max_tokens=max(2048, max_tokens // 2),
                            temperature=0.0,
                            seed=seed + 777 + order.get(item["id"], 0),
                            api_key=api_key,
                            split_turn_grammar=_DIFF_JUDGE_SPLIT_GRAMMAR if is_split_llg else None,
                        )
                        tot_ms += j_ms
                        tot_toks += j_toks
                        pick = parse_diff_judge_choice(j_raw)
                        if pick == "A":
                            winner = {**first, "mbr_reason": f"diff_judge_picked_A:{dis_use[0]}"}
                        elif pick == "B":
                            winner = {**second, "mbr_reason": f"diff_judge_picked_B:{dis_use[0]}"}
                    except Exception:  # noqa: BLE001
                        pass
        res = grade_hard_item(
            item,
            winner["action"],
            winner.get("dax"),
            measures=winner.get("measures"),
            functions=winner.get("functions"),
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            access_token=access_token,
            external_syntax_fn=external_syntax_fn,
            run_engine=True,
        )
        res["mbr_reason"] = winner.get("mbr_reason", "")
        res["candidates_compiled"] = sum(1 for c in candidates if c.get("compiled"))
        res["candidates_total"] = len(candidates)
        res["model_latency_ms"] = round(tot_ms, 1)
        res["completion_tokens"] = tot_toks
        done_by_id[item["id"]] = res
        _save()
        if candidates_out is not None:
            candidates_out.write_text(json.dumps(saved_cands, indent=2) + "\n", encoding="utf-8")

    ordered = sorted(done_by_id.values(), key=lambda r: order.get(r["id"], 999999))
    return summarize_hard_results(
        ordered,
        mode="alphadax_studio_live" if studio_inspect else "alphadax_live",
        suite_name=suite_name,
        model=f"{model} [AlphaDAX{'-Studio' if studio_inspect else ''} N={n_samples} R={repair_turns}]",
        self_repair=repair_turns,
        repair_engine_errors=True,
        engine_verified=True,
        syntax_checker_cmd=syntax_checker_cmd,
    )


def run_alphadax_debate_live(
    items: list[dict[str, Any]],
    *,
    schema_text: str,
    cands_a: dict[str, dict[str, Any]],
    cands_b: dict[str, dict[str, Any]],
    base_url: str,
    model: str,
    workspace_id: str,
    dataset_id: str,
    suite_name: str = "dax_bench_hard_v1",
    max_tokens: int = 5120,
    temperature: float = 0.35,
    seed: int = 77,
    api_key: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
    prune_context: bool = True,
    llguidance: str = "off",
) -> dict[str, Any]:
    """Run Cross-Family Execution-Diff Debate: consensus fast-path + live pairwise arbitration."""
    schema_dims = infer_generic_probe_dims(schema_text)
    records: list[dict[str, Any]] = []

    for idx, item in enumerate(items):
        iid = item["id"]
        has_base = bool(item.get("baseline_dax") or item.get("baseline_measures"))
        is_perf = is_perf_prompt(item.get("prompt"))
        baseline_sig = None
        baseline_preview = None
        if has_base:
            bprobes = (
                build_generic_probe_queries(item, "fix", item["baseline_dax"], None, None, schema_dims)
                if item.get("baseline_dax")
                else build_generic_probe_queries(
                    item, "patch_measures", None, dict(item.get("baseline_measures") or {}),
                    dict(item.get("baseline_functions") or {}) or None, schema_dims,
                )
            )
            if bprobes:
                bok, bsig, _, _, _, _ = execute_candidate_probes(
                    bprobes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                )
                if bok:
                    baseline_sig = bsig
                    baseline_preview = format_probe_preview(bsig)

        def _pick_family_champion(pool: dict[str, dict[str, Any]]) -> dict[str, Any]:
            if iid in pool:
                c = dict(pool[iid])
                c["sig"] = deserialize_sig(c.get("sig"))
                return c
            ks: list[dict[str, Any]] = []
            k_i = 0
            while f"{iid}__k{k_i}" in pool:
                c = dict(pool[f"{iid}__k{k_i}"])
                c["sig"] = deserialize_sig(c.get("sig"))
                ks.append(c)
                k_i += 1
            if ks:
                return select_mbr_exec_winner(ks, baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf)
            return {"action": "parse_error", "compiled": False, "sig": None}

        ca = _pick_family_champion(cands_a)
        cb = _pick_family_champion(cands_b)

        same_restraint = ca.get("action") in ("keep_baseline", "abstain_missing_schema") and ca.get("action") == cb.get("action")
        ckeys = _shared_probe_keys([ca, cb])
        same_exec = bool(
            ca.get("compiled") and cb.get("compiled")
            and ca.get("sig") is not None and cb.get("sig") is not None
            and _project_sig_to_keys(ca.get("sig"), ckeys) == _project_sig_to_keys(cb.get("sig"), ckeys)
            and not ca.get("has_inf_nan")
        )

        if same_restraint or same_exec:
            winner = select_mbr_exec_winner([ca, cb], baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf)
            winner["debate_mode"] = "consensus_fastpath"
        else:
            first, second = (ca, cb) if (idx % 2 == 0) else (cb, ca)
            msgs = build_debate_messages(
                item, schema_text, first, second, baseline_preview=baseline_preview, prune_context=prune_context
            )
            item_grammar, split_grammar = compile_request_grammar(schema_text, item=item, mode=llguidance)
            chosen: dict[str, Any] | None = None
            for attempt in range(2):
                raw, _, _ = _chat_completion_with_usage(
                    base_url=base_url, model=model, messages=msgs, max_tokens=max_tokens,
                    temperature=max(0.2, temperature - 0.1 * attempt), seed=seed + idx + attempt, api_key=api_key,
                    grammar=item_grammar,
                    split_turn_grammar=split_grammar,
                )
                act, dax, meas, fns, why = extract_hard_candidate_v2(raw)
                act = normalize_action_by_shape(item, act, dax, meas, fns)
                comp_ok, sig, eng_ms, has_inf, all_blk, ap_cnt = False, None, 0.0, False, True, 0
                issues: list[str] = []
                if act in ("keep_baseline", "abstain_missing_schema"):
                    comp_ok = True
                elif act == "parse_error":
                    issues = ["Return ONE valid JSON object with action, dax/measures/functions, and why."]
                else:
                    issues = _syntax_only_repair_issues(
                        act, dax, meas, external_syntax_fn, functions=fns,
                        baseline_functions=item.get("baseline_functions"),
                    )
                    if not issues:
                        ap_cnt = 0
                        if dax:
                            ap = count_antipatterns(strip_measure_header(dax))
                            ap_cnt = sum(v for ak, v in ap.items() if ak in PERF_ANTIPATTERN_KEYS)
                        elif meas:
                            for mv in meas.values():
                                ap = count_antipatterns(strip_measure_header(mv))
                                ap_cnt += sum(v for ak, v in ap.items() if ak in PERF_ANTIPATTERN_KEYS)
                        probes = build_generic_probe_queries(item, act, dax, meas, fns, schema_dims)
                        if probes:
                            comp_ok, sig, eng_ms, has_inf, all_blk, err_msg = execute_candidate_probes(
                                probes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                            )
                            if not comp_ok and err_msg:
                                issues = [f"Tabular Engine compile error: {err_msg}"]
                            elif comp_ok and ap_cnt > 0:
                                comp_ok = False
                                issues = [
                                    "Performance anti-pattern detected (inline SUMMARIZE aggregation, IFERROR, or FILTER over full fact table). "
                                    "Use ADDCOLUMNS(SUMMARIZE(...)), DIVIDE(), and column filters."
                                ]
                        else:
                            comp_ok = True
                if comp_ok:
                    chosen = {
                        "action": act, "dax": dax, "measures": meas, "functions": fns, "why": why,
                        "compiled": True, "sig": sig, "engine_ms": eng_ms, "antipatterns": ap_cnt,
                        "has_inf_nan": has_inf, "all_blank": all_blk, "debate_mode": "arbitrator_compiled",
                    }
                    break
                if attempt == 0:
                    keep_note = f"Keep the EXACT same JSON 'action' value ('{act}') as your previous turn. " if act != "parse_error" else ""
                    msgs = list(msgs) + [
                        {"role": "assistant", "content": strip_think_for_history(raw)},
                        {"role": "user", "content": f"Fix these compile errors. {keep_note}\n" + "\n".join(f"- {m}" for m in issues)},
                    ]
            winner = chosen or {
                **select_mbr_exec_winner([ca, cb], baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf),
                "debate_mode": "fallback_compiled_ab",
            }

        res = grade_hard_item(
            item, winner["action"], winner.get("dax"),
            measures=winner.get("measures"), functions=winner.get("functions"),
            workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token,
            external_syntax_fn=external_syntax_fn, run_engine=True,
        )
        res["debate_mode"] = winner.get("debate_mode", "")
        records.append(res)

    return summarize_hard_results(
        records,
        mode="alphadax_debate_live",
        suite_name=suite_name,
        model=f"AlphaDAX-Debate ({model})",
        self_repair=2,
        repair_engine_errors=True,
        engine_verified=True,
        syntax_checker_cmd=syntax_checker_cmd,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AlphaDAX: Execution-clustered MBR-Exec + Studio self-inspect + Cross-Family Debate solver.")
    ap.add_argument("--mode", choices=("search", "debate"), default="search")
    ap.add_argument("--suite", type=Path, default=DEFAULT_HARD_SUITE)
    ap.add_argument("--schema", type=Path, default=None)
    ap.add_argument("--workspace-id", default=os.environ.get("DAX_HARD_WORKSPACE_ID"), required=False)
    ap.add_argument("--dataset-id", default=os.environ.get("DAX_HARD_DATASET_ID"), required=False)
    ap.add_argument("--access-token", default=os.environ.get("POWERBI_ACCESS_TOKEN"))
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="dax-model")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--n-samples", type=int, default=4)
    ap.add_argument("--repair-turns", type=int, default=2)
    ap.add_argument("--studio-inspect", action="store_true", help="Show compiled candidates their live 5-slice output for self-verification")
    ap.add_argument("--selective-studio", action="store_true", help="Run Studio inspection only when a baseline exists, task is perf optimization, or probe anomalies fire (prevents second-guessing clean measures)")
    ap.add_argument("--spec-probes", action="store_true", help="Author 1-2 blind spec-derived read-only EVALUATE probes per task to expose semantic edge-case bugs live")
    ap.add_argument("--save-candidates", type=Path, default=None, help="Save evaluated candidates JSON for downstream AlphaDAX-Debate")
    ap.add_argument("--cand-a", type=Path, default=None, help="Family A saved candidates JSON (for --mode debate)")
    ap.add_argument("--cand-b", type=Path, default=None, help="Family B saved candidates JSON (for --mode debate)")
    ap.add_argument("--max-tokens", type=int, default=6144)
    ap.add_argument("--temperature", type=float, default=0.65)
    ap.add_argument("--top-p", type=float, default=0.95)
    ap.add_argument("--presence-penalty", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-prune-context", action="store_true")
    ap.add_argument(
        "--llguidance",
        choices=list(LLGUIDANCE_MODES),
        default="off",
        help="Optional LLGuidance grammar decoding for llama.cpp (-DLLAMA_LLGUIDANCE=ON); use split_dax_schema/split_json for Qwen4 special </think> tokens",
    )
    ap.add_argument(
        "--udf-guide",
        action="store_true",
        help="Append a concise public Microsoft Learn 2026 DAX UDF & Tabular Engine syntax reference to the system prompt (zero benchmark hints)",
    )
    ap.add_argument(
        "--diff-judge",
        action="store_true",
        help="Run a blind single-slice differential verifier whenever top-2 compiled execution clusters disagree",
    )
    ap.add_argument(
        "--stepwise-query",
        action="store_true",
        help="Use 2-stage stepwise construction (compile-verified DEFINE helpers -> EVALUATE body) on long author_query tasks",
    )
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    if not args.workspace_id or not args.dataset_id:
        raise SystemExit("--workspace-id and --dataset-id are required for AlphaDAX live execution.")

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    items = list(suite["items"])
    if args.limit > 0:
        items = items[: args.limit]
    schema_path = resolve_schema_path(suite, args.suite, args.schema)
    schema_text = schema_path.read_text(encoding="utf-8")

    ext_fn: ExternalSyntaxFn | None = None
    closable = None
    syntax_label = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        ext_fn = closable
        syntax_label = args.syntax_checker_server
    elif args.syntax_checker_cmd:
        ext_fn = make_command_syntax_checker(args.syntax_checker_cmd)
        syntax_label = args.syntax_checker_cmd

    try:
        if args.mode == "debate":
            if not args.cand_a or not args.cand_b:
                raise SystemExit("--cand-a and --cand-b are required for --mode debate.")
            summary = run_alphadax_debate_live(
                items,
                schema_text=schema_text,
                cands_a=json.loads(args.cand_a.read_text(encoding="utf-8")),
                cands_b=json.loads(args.cand_b.read_text(encoding="utf-8")),
                base_url=args.base_url,
                model=args.model,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                suite_name=str(suite.get("suite") or args.suite.stem),
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                seed=args.seed,
                api_key=args.api_key,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                syntax_checker_cmd=syntax_label,
                prune_context=not args.no_prune_context,
                llguidance=args.llguidance,
            )
        else:
            summary = run_alphadax_live(
                items,
                schema_text=schema_text,
                base_url=args.base_url,
                model=args.model,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                suite_name=str(suite.get("suite") or args.suite.stem),
                n_samples=args.n_samples,
                repair_turns=args.repair_turns,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                top_p=args.top_p,
                presence_penalty=args.presence_penalty,
                seed=args.seed,
                api_key=args.api_key,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                syntax_checker_cmd=syntax_label,
                prune_context=not args.no_prune_context,
                studio_inspect=args.studio_inspect,
                selective_studio=args.selective_studio,
                spec_probes=args.spec_probes,
                candidates_out=args.save_candidates,
                checkpoint_path=args.out,
                resume=args.resume,
                llguidance=args.llguidance,
                udf_guide=args.udf_guide,
                diff_judge=args.diff_judge,
                stepwise_query=args.stepwise_query,
            )
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
        return 0
    finally:
        if closable is not None:
            closable.close()


if __name__ == "__main__":
    raise SystemExit(main())
