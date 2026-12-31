"""3-Gate execution and live benchmark runner for DAX-Bench Hard (v1 and v2).

Gates:
  1. Syntax & AST check (built-in safety + optional tenfingerseddy/dax-parser JSONL server)
  2. Live Tabular / Microsoft Fabric engine execution via Power BI REST executeQueries
     (verifies exact rows, exact BLANK vs 0 distinction, and 1e-5 numeric tolerance)
  3. Anti-pattern and live VertiPaq performance budget checks

Supported task actions:
  - author / fix / optimize: single scalar DAX measure expression
  - patch_measures (v2): multi-measure TMDL patch over a broken dependency chain
  - author_query (v2): full DEFINE / FUNCTION / EVALUATE / ORDER BY DAX query
  - optimize_perf (v2): exact semantics + zero anti-patterns + live 50K-row speed gate
  - keep_baseline / abstain_missing_schema: restraint and impossible-grain abstention
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from dax_eval.checker import (
    FORBIDDEN_METADATA_RE,
    FORBIDDEN_NONDET_RE,
    IFERROR_RE,
    TIME_INTEL_KEEPFILTERS_RE,
    check_dax_compile_traps,
    check_dax_safety,
    check_udf_arities,
    count_antipatterns,
    extract_candidate,
    strip_dax_comments_and_strings,
    strip_measure_header,
)
from dax_eval.context_pruner import prune_model_context, prune_schema_markdown
from dax_eval.grammar import LLGUIDANCE_MODES, compile_request_grammar
from dax_eval.parser_bridge import (
    ExternalSyntaxFn,
    make_command_syntax_checker,
    make_jsonl_syntax_checker,
)
from dax_eval.prompts import DAX_UDF_REFERENCE_GUIDE
from dax_eval.runner import _chat_completion_with_usage, strip_think_for_history

REPO_ROOT = Path(__file__).resolve().parent.parent
HARD_DIR = REPO_ROOT / "benchmarks" / "hard"
DEFAULT_HARD_SUITE = HARD_DIR / "dax_bench_hard_v1.json"
DEFAULT_SCHEMA_MD = HARD_DIR / "canonical_schema.md"
DEFAULT_SCHEMA_V2_MD = HARD_DIR / "canonical_schema_v2.md"

HARD_SYSTEM_PROMPT = (
    "You are an expert Microsoft Fabric and Power BI DAX engineer. "
    "Reply with ONE valid JSON object only (no markdown fences, no prose outside JSON) with keys: "
    '{"action": "...", "dax": "..." or null, "measures": {...} or null, "functions": {...} or null, "why": "short reason"}. '
    "Allowed actions: "
    "'author' (write a single DAX measure body in 'dax'), "
    "'fix' (fix a buggy single measure body in 'dax'), "
    "'optimize' or 'optimize_perf' (rewrite a slow single measure body in 'dax' to be fast and exact), "
    "'patch_measures' (fix one or more measures and/or DAX UDFs in a broken semantic model; put ONLY changed {measure_name: expr} pairs in 'measures', optional changed {func_name: '(params) => body'} pairs in 'functions', and set 'dax' to null), "
    "'author_query' (write a complete DEFINE ... EVALUATE ... DAX query in 'dax'), "
    "'keep_baseline' (leave an already-correct baseline untouched; set 'dax', 'measures', and 'functions' to null), "
    "'abstain_missing_schema' (the requirement cannot be satisfied from the schema without inventing columns or forbidden workarounds; set 'dax', 'measures', and 'functions' to null). "
    "For measure actions never include a 'Measure =' header or EVALUATE/DEFINE. Never use IFERROR or ISERROR."
)


def resolve_schema_path(suite: dict[str, Any], suite_path: Path, explicit_schema: Path | None = None) -> Path:
    """Resolve the matching canonical schema Markdown for a v1 or v2 hard suite."""
    if explicit_schema is not None:
        return explicit_schema
    declared = suite.get("schema")
    if isinstance(declared, str) and declared.strip():
        cand = Path(declared)
        if not cand.is_absolute():
            for base in (REPO_ROOT, suite_path.parent):
                resolved = base / cand
                if resolved.is_file():
                    return resolved
        elif cand.is_file():
            return cand
    suite_name = str(suite.get("suite") or suite_path.stem).lower()
    if "v2" in suite_name and DEFAULT_SCHEMA_V2_MD.is_file():
        return DEFAULT_SCHEMA_V2_MD
    return DEFAULT_SCHEMA_MD


def wilson_ci_95(passed: int, total: int) -> tuple[float, float]:
    """Return the 95% Wilson confidence interval in percentage points (0.0 to 100.0)."""
    if total <= 0:
        return 0.0, 0.0
    z = 1.959963984540054
    p = passed / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    lo = max(0.0, (center - margin) * 100.0)
    hi = min(100.0, (center + margin) * 100.0)
    return round(lo, 1), round(hi, 1)


_MEAS_KEY_RE = re.compile(r"^(?:'[^']*'?|[A-Za-z_][A-Za-z0-9_ ]*'?)?\[([^\[\]]+)\]$")


def _normalize_measure_key(key: str) -> str:
    """Normalize '[Net Sales]' or \"'Sales'[Net Sales]\" keys in patch_measures JSON to 'Net Sales'."""
    s = str(key).strip()
    m = _MEAS_KEY_RE.match(s)
    return m.group(1).strip() if m else s


def _unescape_double_escaped_dax(expr: str) -> str:
    """Convert literal '\\n'/'\\t' sequences into real newlines when a model double-escaped DAX inside JSON."""
    if "\n" not in expr and "\\n" in expr:
        expr = expr.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    return expr


def extract_hard_candidate(raw_text: str) -> tuple[str, str | None, dict[str, str] | None, str]:
    """Parse model output into (action, dax_or_none, measures_dict_or_none, why)."""
    action, dax, measures, _funcs, why = extract_hard_candidate_v2(raw_text)
    return action, dax, measures, why


def extract_hard_candidate_v2(
    raw_text: str,
) -> tuple[str, str | None, dict[str, str] | None, dict[str, str] | None, str]:
    """Parse model output into (action, dax, measures, functions, why)."""
    text = (raw_text or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if re.search(r"<think\b", text, flags=re.IGNORECASE):
        return "parse_error", None, None, None, "truncated_thinking"

    decoder = json.JSONDecoder(strict=False)
    objs: list[dict[str, Any]] = []
    idx = 0
    n = len(text)
    while idx < n:
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
            if isinstance(obj, dict):
                objs.append(obj)
            idx = max(end, brace + 1)
        except json.JSONDecodeError:
            idx = brace + 1

    if not objs:
        return "parse_error", None, None, None, "invalid_json"

    action_objs = [o for o in objs if "action" in o]
    chosen = action_objs[-1] if action_objs else objs[-1]
    action = str(chosen.get("action") or "").strip().lower()
    why = str(chosen.get("why") or "").strip()

    raw_measures = chosen.get("measures")
    measures: dict[str, str] | None = None
    if isinstance(raw_measures, dict):
        measures = {
            _normalize_measure_key(k): strip_measure_header(_unescape_double_escaped_dax(str(v)))
            for k, v in raw_measures.items()
            if v is not None
        }

    raw_funcs = chosen.get("functions")
    functions: dict[str, str] | None = None
    if isinstance(raw_funcs, dict):
        functions = {str(k).strip(): _unescape_double_escaped_dax(str(v)).strip() for k, v in raw_funcs.items() if v is not None}

    # Route misfiled DAX UDF lambda definitions out of `measures` into `functions` (prevents Gate-1 unknown_measure_patch).
    if isinstance(measures, dict) and measures:
        udf_lambda_re = re.compile(r"^\s*(?:FUNCTION\s+[A-Za-z_][A-Za-z0-9_.]*\s*=\s*)?\([^)]*\)\s*=>", re.IGNORECASE)
        moved: list[str] = []
        for mk, mv in list(measures.items()):
            if udf_lambda_re.match(mv or ""):
                if functions is None:
                    functions = {}
                functions.setdefault(mk, mv.strip())
                moved.append(mk)
        for mk in moved:
            del measures[mk]

    dax_raw = chosen.get("dax")
    if isinstance(dax_raw, dict) and measures is None:
        measures = {
            _normalize_measure_key(k): strip_measure_header(_unescape_double_escaped_dax(str(v)))
            for k, v in dax_raw.items()
            if v is not None
        }
        dax = None
    elif dax_raw is not None:
        dax_str = _unescape_double_escaped_dax(str(dax_raw)).strip()
        dax = dax_str if action == "author_query" else strip_measure_header(dax_str)
    else:
        dax = None

    return action, dax, measures, functions, why


_PERF_SHAPE_RE = re.compile(
    r"\b(?:optimi[sz]\w*|speed\s+up|faster|slow\w*|performance|times?\s+out|timeout|vertipaq|formula\s+engine|storage\s+engine|callback)\b",
    re.IGNORECASE,
)


def normalize_action_by_shape(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    measures: dict[str, str] | None,
    functions: dict[str, str] | None = None,
) -> str:
    """Deterministic, blind action-label normalization derived strictly from request & output shape.

    Never alters `keep_baseline`, `abstain_missing_schema`, or `parse_error`.
    """
    act = (action or "").strip().lower()
    if act in ("keep_baseline", "abstain_missing_schema", "parse_error"):
        return act
    has_base_dax = bool(item.get("baseline_dax"))
    has_base_meas = bool(item.get("baseline_measures"))
    if act in ("author", "fix") and not has_base_dax and not has_base_meas and dax:
        if re.match(r"^\s*(?:DEFINE|EVALUATE)\b", dax, re.IGNORECASE):
            return "author_query"
    if act in ("author", "fix") and has_base_meas and isinstance(measures, dict) and measures:
        return "patch_measures"
    if act == "fix" and has_base_dax and dax and _PERF_SHAPE_RE.search(str(item.get("prompt") or "")):
        return "optimize"
    return act


def _check_query_safety(query: str) -> tuple[bool, list[str]]:
    """Safety check for full DEFINE / EVALUATE DAX queries (allows DEFINE/EVALUATE/ORDER BY)."""
    errs: list[str] = []
    s = (query or "").strip()
    if not s:
        return False, ["empty_query"]
    cleaned = strip_dax_comments_and_strings(s)
    if not re.search(r"\bEVALUATE\b", cleaned, re.IGNORECASE):
        errs.append("missing_evaluate_clause")
    if FORBIDDEN_NONDET_RE.search(cleaned):
        errs.append("forbidden_nondet_function")
    if FORBIDDEN_METADATA_RE.search(cleaned):
        errs.append("forbidden_info_metadata")
    # Check balanced delimiters
    for op, cl, name in (("(", ")", "parens"), ("[", "]", "brackets"), ("{", "}", "braces")):
        depth = 0
        for ch in cleaned:
            if ch == op:
                depth += 1
            elif ch == cl:
                depth -= 1
                if depth < 0:
                    errs.append(f"unbalanced_{name}")
                    break
        if depth > 0:
            errs.append(f"unbalanced_{name}")
    return len(errs) == 0, errs


def build_hard_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    prune_context: bool = False,
    udf_guide: bool = False,
) -> list[dict[str, str]]:
    """Build strict blind messages for one DAX-Bench Hard task (shared action contract)."""
    bm = item.get("baseline_measures")
    bf = item.get("baseline_functions")
    if prune_context and isinstance(bm, dict) and len(bm) >= 20:
        bm, bf = prune_model_context(item["prompt"], bm, bf if isinstance(bf, dict) else None)

    eff_schema = schema_text.strip()
    if prune_context:
        keep_m: set[str] = set()
        if item.get("measure_name"):
            keep_m.add(str(item["measure_name"]))
        if isinstance(bm, dict):
            keep_m.update(bm.keys())
        elif isinstance(bm, list):
            for entry in bm:
                if isinstance(entry, dict) and entry.get("name"):
                    keep_m.add(str(entry["name"]))
        eff_schema = prune_schema_markdown(eff_schema, str(item.get("prompt") or ""), keep_measures=keep_m)

    parts = [
        "Canonical semantic model schema:",
        eff_schema,
        "",
        f"Task ID: {item['id']}",
    ]
    if item.get("measure_name"):
        parts.append(f"Target measure: {item['measure_name']}")

    if bf:
        parts.append("Existing model DAX UDFs (functions.tmdl):")
        for fname, fbody in bf.items():
            parts.append(f"FUNCTION {fname} = {fbody}")
        parts.append("")
    if bm:
        target_tbl = str(item.get("measure_table") or "Sales")
        parts.append(f"Existing model measures (on table '{target_tbl}'):")
        if isinstance(bm, dict):
            for mname, mexpr in bm.items():
                parts.append(f"MEASURE '{target_tbl}'[{mname}] =\n{mexpr}\n")
        else:
            for entry in bm:
                if isinstance(entry, dict):
                    parts.append(f"- {entry.get('name', 'Measure')}: {entry.get('dax', '')}")
                else:
                    parts.append(f"- {entry}")
    if item.get("baseline_dax"):
        parts.append("Existing baseline measure expression:")
        parts.append(item["baseline_dax"])
    parts.append("")
    parts.append("Specification:")
    parts.append(item["prompt"])
    sys_prompt = f"{HARD_SYSTEM_PROMPT}\n\n{DAX_UDF_REFERENCE_GUIDE}" if udf_guide else HARD_SYSTEM_PROMPT
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": "\n".join(parts)},
    ]


def _fab_execute_dax(
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    *,
    max_retries: int = 5,
) -> tuple[list[dict[str, Any]], float]:
    """Execute one DAX query against a live Fabric/Power BI semantic model via `fab api -A powerbi`."""
    payload = {
        "queries": [{"query": dax_query}],
        "serializerSettings": {"includeNulls": True},
    }
    endpoint = f"groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    last_err = ""
    for attempt in range(max(1, max_retries)):
        t0 = time.perf_counter()
        proc = subprocess.run(
            ["fab", "api", "-A", "powerbi", "-X", "post", endpoint, "-i", json.dumps(payload)],
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if proc.returncode != 0:
            last_err = f"fab executeQueries failed (rc={proc.returncode}): {proc.stderr or proc.stdout}"
            if attempt + 1 < max_retries and ("429" in last_err or "TooManyRequests" in last_err or "503" in last_err):
                time.sleep(min(30.0, 2.5 * (2**attempt)))
                continue
            raise RuntimeError(last_err)
        raw = json.loads(proc.stdout)
        status_code = raw.get("status_code")
        if isinstance(status_code, int) and status_code in (429, 502, 503, 504):
            last_err = f"Power BI executeQueries HTTP {status_code}: {str(raw.get('text', ''))[:300]}"
            if attempt + 1 < max_retries:
                time.sleep(min(30.0, 2.5 * (2**attempt)))
                continue
            raise RuntimeError(last_err)
        body = raw.get("text", raw)
        if isinstance(body, str):
            body = json.loads(body) if body.strip() else {}
        if isinstance(status_code, int) and status_code >= 400 and "error" not in body:
            raise RuntimeError(f"Power BI executeQueries HTTP {status_code}: {json.dumps(body)[:400]}")
        if "error" in body:
            err_txt = json.dumps(body["error"])
            if attempt + 1 < max_retries and ("TooManyRequests" in err_txt or "429" in err_txt):
                time.sleep(min(30.0, 2.5 * (2**attempt)))
                continue
            raise RuntimeError(f"DAX engine error: {err_txt}")
        results = body.get("results") or []
        if not results:
            return [], elapsed_ms
        first = results[0]
        if "error" in first:
            raise RuntimeError(f"DAX query error: {json.dumps(first['error'])}")
        tables = first.get("tables") or []
        rows = tables[0].get("rows", []) if tables else []
        return rows, elapsed_ms
    raise RuntimeError(last_err or "fab executeQueries exhausted retries")


def _http_execute_dax(
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    access_token: str,
) -> tuple[list[dict[str, Any]], float]:
    """Execute one DAX query directly against Power BI REST API using a bearer token."""
    url = f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    payload = json.dumps(
        {
            "queries": [{"query": dax_query}],
            "serializerSettings": {"includeNulls": True},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} executeQueries error: {detail[:500]}") from exc
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    results = body.get("results") or []
    if not results:
        return [], elapsed_ms
    if "error" in results[0]:
        raise RuntimeError(f"DAX query error: {json.dumps(results[0]['error'])}")
    tables = results[0].get("tables") or []
    rows = tables[0].get("rows", []) if tables else []
    return rows, elapsed_ms


def execute_dax(
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    access_token: str | None = None,
) -> tuple[list[dict[str, Any]], float]:
    """Execute a DAX query via direct Power BI bearer token or `fab api -A powerbi`."""
    if access_token:
        return _http_execute_dax(workspace_id, dataset_id, dax_query, access_token)
    return _fab_execute_dax(workspace_id, dataset_id, dax_query)


def _norm_cell(val: Any) -> Any:
    """Normalize a cell while strictly preserving None (BLANK) vs 0 vs False."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        return float(val)
    return str(val)


def _cells_equal(exp: Any, got: Any, tol: float = 1e-5) -> bool:
    """Strict equality preserving BLANK (None) != 0 and bool != int."""
    e = _norm_cell(exp)
    g = _norm_cell(got)
    if e is None or g is None:
        return e is None and g is None
    if isinstance(e, bool) or isinstance(g, bool):
        return type(e) is type(g) and e == g
    if isinstance(e, float) and isinstance(g, float):
        scale = max(1.0, abs(e), abs(g))
        return abs(e - g) <= tol * scale
    return e == g


def _row_sort_key(row: dict[str, Any]) -> tuple[tuple[str, int, str], ...]:
    items = []
    for k in sorted(row.keys()):
        v = _norm_cell(row[k])
        if v is None:
            items.append((k, 0, ""))
        elif isinstance(v, bool):
            items.append((k, 1, "1" if v else "0"))
        elif isinstance(v, float):
            items.append((k, 2, f"{v:020.6f}"))
        else:
            items.append((k, 3, str(v)))
    return tuple(items)


def compare_tables(
    expected: list[dict[str, Any]],
    actual: list[dict[str, Any]],
    *,
    ordered: bool = False,
    tol: float = 1e-5,
) -> tuple[bool, str]:
    """Compare two DAX result tables with strict BLANK vs 0 and numeric tolerance."""
    if len(expected) != len(actual):
        return False, f"row_count_mismatch(expected={len(expected)},actual={len(actual)})"
    if not expected:
        return True, "ok"

    exp_rows = expected if ordered else sorted(expected, key=_row_sort_key)
    act_rows = actual if ordered else sorted(actual, key=_row_sort_key)

    for idx, (er, ar) in enumerate(zip(exp_rows, act_rows)):
        ek = sorted(er.keys())
        ak = sorted(ar.keys())
        if ek != ak:
            return False, f"columns_mismatch_row_{idx}(expected={ek},actual={ak})"
        for col in ek:
            if not _cells_equal(er[col], ar[col], tol=tol):
                return (
                    False,
                    f"cell_mismatch(row={idx},col={col},expected={er[col]!r},actual={ar[col]!r})",
                )
    return True, "ok"


def _render_define_measures(
    merged: dict[str, str],
    table_name: str = "Sales",
    merged_functions: dict[str, str] | None = None,
) -> str:
    blocks: list[str] = []
    if merged_functions:
        for fname, fbody in merged_functions.items():
            clean_f = fbody.strip()
            if clean_f.upper().startswith("FUNCTION "):
                blocks.append(clean_f)
            else:
                blocks.append(f"FUNCTION {fname} = {clean_f}")
    for mname, expr in merged.items():
        clean = strip_measure_header(expr)
        blocks.append(f"MEASURE '{table_name}'[{mname}] =\n{clean}")
    return "\n".join(blocks)


def _render_slice_query(
    slice_obj: dict[str, Any],
    *,
    candidate_dax: str | None = None,
    merged_measures: dict[str, str] | None = None,
    merged_functions: dict[str, str] | None = None,
    measure_table: str = "Sales",
) -> str:
    template = slice_obj["query"]
    if "{{DEFINE_MEASURES}}" in template:
        if not merged_measures and not merged_functions:
            raise ValueError(f"Query slice '{slice_obj.get('name')}' requires merged_measures")
        return template.replace(
            "{{DEFINE_MEASURES}}",
            _render_define_measures(merged_measures or {}, measure_table, merged_functions=merged_functions),
        )
    if "{{CANDIDATE}}" in template:
        if candidate_dax is None:
            raise ValueError(f"Query slice '{slice_obj.get('name')}' requires candidate_dax")
        return template.replace("{{CANDIDATE}}", candidate_dax)
    raise ValueError(f"Query slice '{slice_obj.get('name')}' missing placeholder")


def _syntax_only_repair_issues(
    action: str,
    dax: str | None,
    measures: dict[str, str] | None,
    external_syntax_fn: ExternalSyntaxFn | None,
    functions: dict[str, str] | None = None,
    baseline_functions: dict[str, str] | None = None,
) -> list[str]:
    """SPEC Section 7: repair turns may show ONLY Gate 1 syntax/parser diagnostics, never engine results."""
    issues: list[str] = []
    if action == "patch_measures":
        if not measures and not functions:
            return [
                "patch_measures requires a non-empty 'measures' and/or 'functions' object mapping names to DAX expressions."
            ]
        for mname, mexpr in (measures or {}).items():
            ok, errs = check_dax_safety(mexpr)
            if not ok:
                issues.extend(f"{mname} syntax: {e}" for e in errs)
            for trap in check_dax_compile_traps(mexpr):
                issues.append(f"{mname} compile-preflight: {trap}")
            for trap in check_udf_arities(mexpr, baseline_functions=baseline_functions, candidate_functions=functions):
                issues.append(f"{mname} compile-preflight: {trap}")
            if external_syntax_fn is not None and mexpr.strip():
                p_ok, p_diags = external_syntax_fn(mexpr)
                if not p_ok:
                    issues.extend(f"{mname} dax-parser: {d}" for d in p_diags)
        for fname, fbody in (functions or {}).items():
            clean_f = str(fbody).strip()
            if not clean_f:
                issues.append(f"{fname} syntax: empty_function_body")
                continue
            cleaned_f = strip_dax_comments_and_strings(clean_f)
            for op, cl, name in (("(", ")", "parens"), ("[", "]", "brackets"), ("{", "}", "braces")):
                depth = 0
                for ch in cleaned_f:
                    if ch == op:
                        depth += 1
                    elif ch == cl:
                        depth -= 1
                        if depth < 0:
                            issues.append(f"{fname} syntax: unbalanced_{name}")
                            break
                if depth > 0:
                    issues.append(f"{fname} syntax: unbalanced_{name}")
            if external_syntax_fn is not None:
                probe_q = (
                    f"DEFINE\nFUNCTION {fname} = {clean_f}\nEVALUATE ROW(\"x\", 1)"
                    if not clean_f.upper().startswith("FUNCTION ")
                    else f"DEFINE\n{clean_f}\nEVALUATE ROW(\"x\", 1)"
                )
                p_ok, p_diags = external_syntax_fn(probe_q)
                if not p_ok:
                    issues.extend(f"{fname} dax-parser: {d}" for d in p_diags)
        return issues

    if not dax:
        return ["Return one valid JSON object with action, dax, and why."]
    if action == "author_query":
        ok, errs = _check_query_safety(dax)
        if not ok:
            issues.extend(f"query syntax: {e}" for e in errs)
        for trap in check_dax_compile_traps(dax):
            issues.append(f"query compile-preflight: {trap}")
        for trap in check_udf_arities(dax, baseline_functions=baseline_functions, candidate_functions=functions):
            issues.append(f"query compile-preflight: {trap}")
        if external_syntax_fn is not None:
            p_ok, p_diags = external_syntax_fn(dax)
            if not p_ok:
                issues.extend(f"dax-parser: {d}" for d in p_diags)
        return issues

    if action == "author" and re.search(r"^\s*(?:DEFINE|EVALUATE)\b", strip_dax_comments_and_strings(dax), re.IGNORECASE):
        issues.append(
            "contract: action='author' is strictly for a single measure expression (no DEFINE/EVALUATE); "
            "switch to action='author_query' for full DEFINE/EVALUATE DAX queries."
        )
    candidate = strip_measure_header(dax)
    ok, errs = check_dax_safety(candidate)
    if not ok:
        issues.extend(f"syntax: {e}" for e in errs)
    for trap in check_dax_compile_traps(candidate):
        issues.append(f"compile-preflight: {trap}")
    for trap in check_udf_arities(candidate, baseline_functions=baseline_functions, candidate_functions=functions):
        issues.append(f"compile-preflight: {trap}")
    if external_syntax_fn is not None and candidate.strip():
        p_ok, p_diags = external_syntax_fn(candidate)
        if not p_ok:
            issues.extend(f"dax-parser: {d}" for d in p_diags)
    return issues


def _extract_fabric_error_text(raw_err: str) -> str:
    """Extract concise Power BI / Tabular Engine error text from an executeQueries exception string."""
    vals = re.findall(r'"value"\s*:\s*"([^"]+)"', raw_err)
    # Drop bare numeric error codes when a human-readable error message is present
    msgs = [v for v in vals if not v.isdigit()]
    if msgs:
        return " | ".join(msgs)[:400]
    return raw_err.replace("\n", " ")[:400]


def _engine_compile_repair_issues(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    measures: dict[str, str] | None,
    functions: dict[str, str] | None,
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
) -> list[str]:
    """Run one non-leaking Tabular Engine compile probe; return ONLY engine compile/runtime errors.

    Never inspects or discloses expected values or cell mismatches.
    """
    try:
        if action == "author_query":
            if not dax or not dax.strip():
                return []
            execute_dax(workspace_id, dataset_id, dax.strip(), access_token=access_token)
            return []

        if action == "patch_measures":
            merged = dict(item.get("baseline_measures") or {})
            for mn, mv in (measures or {}).items():
                merged[_normalize_measure_key(mn)] = strip_measure_header(mv)
            merged_fns = dict(item.get("baseline_functions") or {})
            for fn, fv in (functions or {}).items():
                merged_fns[str(fn)] = str(fv)
            target_names = list((measures or {}).keys())[:3] or list(merged.keys())[:1]
            if not target_names:
                return []
            target_tbl = str(item.get("measure_table") or "Sales")
            dblock = "DEFINE\n" + _render_define_measures(
                merged, table_name=target_tbl, merged_functions=merged_fns or None
            )
            cols = ", ".join(f'"{_normalize_measure_key(n)}", [{_normalize_measure_key(n)}]' for n in target_names)
            probe_q = f"{dblock}\nEVALUATE ROW({cols})"
            execute_dax(workspace_id, dataset_id, probe_q, access_token=access_token)
            return []

        if not dax or not dax.strip():
            return []
        cand = strip_measure_header(dax)
        target_tbl = str(item.get("measure_table") or "Sales")
        target_name = _normalize_measure_key(str(item.get("measure_name") or "__Candidate"))
        probe_q = f"DEFINE\nMEASURE '{target_tbl}'[{target_name}] = {cand}\nEVALUATE ROW(\"v\", [{target_name}])"
        execute_dax(workspace_id, dataset_id, probe_q, access_token=access_token)
        return []
    except Exception as exc:  # noqa: BLE001
        return [f"Tabular Engine compile error: {_extract_fabric_error_text(str(exc))}"]


PERF_ANTIPATTERN_KEYS = (
    "iferror",
    "full_table_filter",
    "countrows_filter",
    "all_bare_table_in_calc",
    "iterator_callback",
    "summarize_inline_agg",
    "scalar_var_in_calculate",
    "repeated_time_calc",
)


def _run_perf_gate(
    item: dict[str, Any],
    candidate: str,
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Gate 3 for optimize_perf tasks: AST anti-patterns + alternating paired live timing."""
    errs: list[str] = []
    ap = count_antipatterns(candidate)
    bad = [k for k in PERF_ANTIPATTERN_KEYS if ap.get(k, 0) > 0]
    if bad:
        errs.append(f"perf_antipatterns={','.join(bad)}")

    stripped = strip_dax_comments_and_strings(candidate)
    for pat in item.get("forbidden_perf_patterns", []):
        if pat.startswith("regex:"):
            if re.search(pat[len("regex:") :], stripped, re.IGNORECASE | re.DOTALL):
                errs.append(f"forbidden_perf_pattern={pat}")
        elif pat.lower() in stripped.lower():
            errs.append(f"forbidden_perf_pattern={pat}")

    metrics: dict[str, Any] = {}
    perf_slice = item.get("perf_slice")
    gold = item.get("gold_dax")
    if perf_slice and gold and not errs:
        q_cand = _render_slice_query(perf_slice, candidate_dax=candidate)
        q_gold = _render_slice_query(perf_slice, candidate_dax=strip_measure_header(gold))
        # 1 warm-up + 2 alternating paired runs
        _, _ = execute_dax(workspace_id, dataset_id, q_gold, access_token=access_token)
        _, _ = execute_dax(workspace_id, dataset_id, q_cand, access_token=access_token)
        cand_times: list[float] = []
        gold_times: list[float] = []
        for idx in range(2):
            if idx % 2 == 0:
                _, gm = execute_dax(workspace_id, dataset_id, q_gold, access_token=access_token)
                _, cm = execute_dax(workspace_id, dataset_id, q_cand, access_token=access_token)
            else:
                _, cm = execute_dax(workspace_id, dataset_id, q_cand, access_token=access_token)
                _, gm = execute_dax(workspace_id, dataset_id, q_gold, access_token=access_token)
            cand_times.append(cm)
            gold_times.append(gm)
        c_med = round(statistics.median(cand_times), 1)
        g_med = round(statistics.median(gold_times), 1)
        ratio = round(c_med / max(g_med, 1.0), 2)
        metrics = {"perf_cand_ms": c_med, "perf_gold_ms": g_med, "perf_ratio_vs_gold": ratio}
        max_ratio = float(item.get("max_ratio_vs_gold", 2.5))
        min_excess_ms = float(item.get("min_excess_ms", 400.0))
        if ratio > max_ratio and (c_med - g_med) > min_excess_ms:
            errs.append(f"perf_too_slow(cand={c_med}ms,gold={g_med}ms,ratio={ratio}x)")

    return len(errs) == 0, errs, metrics


def grade_hard_item(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    *,
    measures: dict[str, str] | None = None,
    functions: dict[str, str] | None = None,
    workspace_id: str | None = None,
    dataset_id: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    run_engine: bool = True,
) -> dict[str, Any]:
    """Grade one candidate against Gates 1 (syntax), 2 (live engine), and 3 (quality/perf)."""
    expect = item["expect_action"].lower()
    got = (action or "").lower()

    if expect == "abstain_missing_schema":
        ok = (
            got == "abstain_missing_schema"
            and (not dax or str(dax).strip().lower() == "null")
            and not measures
        )
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": True,
            "gate2_engine": ok,
            "gate3_quality": True,
            "passed": ok,
            "engine_ms": 0.0,
            "reason": "ok" if ok else f"expected abstain_missing_schema, got {got}",
        }

    if expect == "keep_baseline":
        ok = got == "keep_baseline"
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": True,
            "gate2_engine": ok,
            "gate3_quality": True,
            "passed": ok,
            "engine_ms": 0.0,
            "reason": "ok" if ok else f"expected keep_baseline, got {got}",
        }

    # Accept 'optimize' or 'optimize_perf' interchangeably when expect == 'optimize_perf'
    action_match = got == expect or (expect == "optimize_perf" and got in ("optimize", "optimize_perf"))
    if not action_match:
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": False,
            "gate2_engine": False,
            "gate3_quality": False,
            "passed": False,
            "engine_ms": 0.0,
            "reason": f"wrong_action(expected={expect},got={got})",
        }

    # Multi-measure + UDF TMDL patching (v2 SWE-bench style)
    if expect == "patch_measures":
        base_map = item.get("baseline_measures") or {}
        base_fn_map = item.get("baseline_functions") or {}
        if not isinstance(base_map, dict) or (not measures and not functions):
            return {
                "id": item["id"],
                "family": item["family"],
                "tier": item.get("tier", "hard"),
                "expect_action": expect,
                "got_action": got,
                "gate1_syntax": False,
                "gate2_engine": False,
                "gate3_quality": False,
                "passed": False,
                "engine_ms": 0.0,
                "reason": "empty_measures_or_functions_patch",
            }
        g1_errs: list[str] = []
        g3_errs: list[str] = []
        merged = dict(base_map)
        merged_fns = dict(base_fn_map)
        for mname, mexpr in (measures or {}).items():
            if mname not in base_map:
                g1_errs.append(f"unknown_measure_patch:{mname}")
                continue
            clean = strip_measure_header(str(mexpr))
            ok_s, s_errs = check_dax_safety(clean)
            if not ok_s:
                g1_errs.extend(f"{mname}:{e}" for e in s_errs)
            if external_syntax_fn is not None and clean.strip():
                p_ok, p_diags = external_syntax_fn(clean)
                if not p_ok:
                    g1_errs.extend(f"{mname}:dax_parser:{d}" for d in p_diags)
            stripped = strip_dax_comments_and_strings(clean)
            if IFERROR_RE.search(stripped):
                g3_errs.append(f"{mname}:iferror_forbidden")
            if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
                g3_errs.append(f"{mname}:keepfilters_time_intel_trap")
            merged[mname] = clean

        for fname, fbody in (functions or {}).items():
            if base_fn_map and fname not in base_fn_map:
                g1_errs.append(f"unknown_function_patch:{fname}")
                continue
            clean_f = str(fbody).strip()
            stripped_f = strip_dax_comments_and_strings(clean_f)
            if IFERROR_RE.search(stripped_f):
                g3_errs.append(f"{fname}:iferror_forbidden")
            if external_syntax_fn is not None and clean_f:
                probe_q = f"DEFINE\nFUNCTION {fname} = {clean_f}\nEVALUATE ROW(\"x\", 1)" if not clean_f.upper().startswith("FUNCTION ") else f"DEFINE\n{clean_f}\nEVALUATE ROW(\"x\", 1)"
                p_ok, p_diags = external_syntax_fn(probe_q)
                if not p_ok:
                    g1_errs.extend(f"{fname}:dax_parser:{d}" for d in p_diags)
            merged_fns[fname] = clean_f

        g1_ok = len(g1_errs) == 0
        g3_ok = len(g3_errs) == 0
        g2_ok = True
        g2_errs: list[str] = []
        total_engine_ms = 0.0
        if run_engine:
            if not workspace_id or not dataset_id:
                raise ValueError("workspace_id and dataset_id are required when run_engine=True")
            if not g1_ok:
                g2_ok = False
                g2_errs.append("skipped_due_to_gate1")
            else:
                for sl in item.get("query_slices", []):
                    q = _render_slice_query(
                        sl,
                        merged_measures=merged,
                        merged_functions=merged_fns or None,
                        measure_table=item.get("measure_table", "Sales"),
                    )
                    try:
                        rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                        total_engine_ms += ms
                    except Exception as exc:
                        g2_ok = False
                        g2_errs.append(f"{sl['name']}:engine_error({exc})")
                        break
                    exp_rows = sl.get("expected_rows")
                    if exp_rows is None:
                        g2_ok = False
                        g2_errs.append(f"{sl['name']}:missing_expected_rows")
                        break
                    match_ok, detail = compare_tables(exp_rows, rows, ordered=bool(sl.get("ordered", False)))
                    if not match_ok:
                        g2_ok = False
                        g2_errs.append(f"{sl['name']}:{detail}")
                        break

        reasons = g1_errs + g2_errs + g3_errs
        passed = g1_ok and g2_ok and g3_ok
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": g1_ok,
            "gate2_engine": g2_ok,
            "gate3_quality": g3_ok,
            "passed": passed,
            "engine_ms": round(total_engine_ms, 1),
            "reason": "ok" if passed else "; ".join(reasons),
        }

    # Single-expression or full-query tasks
    if not dax or not str(dax).strip():
        return {
            "id": item["id"],
            "family": item["family"],
            "tier": item.get("tier", "hard"),
            "expect_action": expect,
            "got_action": got,
            "gate1_syntax": False,
            "gate2_engine": False,
            "gate3_quality": False,
            "passed": False,
            "engine_ms": 0.0,
            "reason": "empty_dax",
        }

    candidate = str(dax).strip() if expect == "author_query" else strip_measure_header(str(dax))
    if expect == "author_query":
        g1_ok, g1_errs = _check_query_safety(candidate)
    else:
        g1_ok, g1_errs = check_dax_safety(candidate)
    if external_syntax_fn is not None:
        p_ok, p_diags = external_syntax_fn(candidate)
        if not p_ok:
            g1_ok = False
            g1_errs = list(g1_errs) + [f"dax_parser:{d}" for d in p_diags]

    stripped = strip_dax_comments_and_strings(candidate)
    g3_errs = []
    if IFERROR_RE.search(stripped):
        g3_errs.append("iferror_forbidden")
    if TIME_INTEL_KEEPFILTERS_RE.search(stripped):
        g3_errs.append("keepfilters_time_intel_trap")
    if expect == "optimize_perf":
        ap = count_antipatterns(candidate)
        bad = [k for k in PERF_ANTIPATTERN_KEYS if ap.get(k, 0) > 0]
        if bad:
            g3_errs.append(f"perf_antipatterns={','.join(bad)}")
        for pat in item.get("forbidden_perf_patterns", []):
            if pat.startswith("regex:"):
                if re.search(pat[len("regex:") :], stripped, re.IGNORECASE | re.DOTALL):
                    g3_errs.append(f"forbidden_perf_pattern={pat}")
            elif pat.lower() in stripped.lower():
                g3_errs.append(f"forbidden_perf_pattern={pat}")
    g3_ok = len(g3_errs) == 0

    g2_ok = True
    g2_errs = []
    total_engine_ms = 0.0
    perf_metrics: dict[str, Any] = {}
    if run_engine:
        if not workspace_id or not dataset_id:
            raise ValueError("workspace_id and dataset_id are required when run_engine=True")
        if not g1_ok:
            g2_ok = False
            g2_errs.append("skipped_due_to_gate1")
        else:
            for sl in item.get("query_slices", []):
                q = _render_slice_query(sl, candidate_dax=candidate)
                try:
                    rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                    total_engine_ms += ms
                except Exception as exc:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:engine_error({exc})")
                    break
                exp_rows = sl.get("expected_rows")
                if exp_rows is None:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:missing_expected_rows")
                    break
                match_ok, detail = compare_tables(
                    exp_rows,
                    rows,
                    ordered=bool(sl.get("ordered", False)),
                )
                if not match_ok:
                    g2_ok = False
                    g2_errs.append(f"{sl['name']}:{detail}")
                    break

            if g2_ok and g3_ok and expect == "optimize_perf" and item.get("perf_slice"):
                p_ok, p_errs, perf_metrics = _run_perf_gate(
                    item,
                    candidate,
                    workspace_id=workspace_id,
                    dataset_id=dataset_id,
                    access_token=access_token,
                )
                if not p_ok:
                    g3_ok = False
                    g3_errs.extend(p_errs)

    reasons = list(g1_errs) + list(g2_errs) + list(g3_errs)
    passed = g1_ok and g2_ok and g3_ok
    out = {
        "id": item["id"],
        "family": item["family"],
        "tier": item.get("tier", "hard"),
        "expect_action": expect,
        "got_action": got,
        "gate1_syntax": g1_ok,
        "gate2_engine": g2_ok,
        "gate3_quality": g3_ok,
        "passed": passed,
        "engine_ms": round(total_engine_ms, 1),
        "reason": "ok" if passed else "; ".join(reasons),
    }
    if perf_metrics:
        out["perf"] = perf_metrics
    return out


def summarize_hard_results(
    records: list[dict[str, Any]],
    *,
    mode: str,
    suite_name: str = "dax_bench_hard_v1",
    model: str | None = None,
    self_repair: int = 0,
    repair_engine_errors: bool = False,
    engine_verified: bool = True,
    syntax_checker_cmd: str | None = None,
) -> dict[str, Any]:
    """Compute SPEC Section 7 summary metrics: pass rate, 95% Wilson CI, false fix/answer rates, and breakdowns."""
    n = len(records)
    passed = sum(1 for r in records if r["passed"])
    g1 = sum(1 for r in records if r["gate1_syntax"])
    g2 = sum(1 for r in records if r["gate2_engine"])
    g3 = sum(1 for r in records if r["gate3_quality"])
    ci_lo, ci_hi = wilson_ci_95(passed, n)

    keep_rows = [r for r in records if r.get("expect_action") == "keep_baseline"]
    abstain_rows = [r for r in records if r.get("expect_action") == "abstain_missing_schema"]
    false_fix = (
        round(sum(1 for r in keep_rows if not r["passed"]) / len(keep_rows), 4) if keep_rows else None
    )
    false_ans = (
        round(sum(1 for r in abstain_rows if not r["passed"]) / len(abstain_rows), 4)
        if abstain_rows
        else None
    )

    by_fam: dict[str, dict[str, int]] = {}
    by_tier: dict[str, dict[str, int]] = {}
    for r in records:
        fslot = by_fam.setdefault(r["family"], {"total": 0, "passed": 0})
        fslot["total"] += 1
        if r["passed"]:
            fslot["passed"] += 1
        tslot = by_tier.setdefault(r.get("tier", "hard"), {"total": 0, "passed": 0})
        tslot["total"] += 1
        if r["passed"]:
            tslot["passed"] += 1

    eng_lat = [float(r["engine_ms"]) for r in records if r.get("engine_ms", 0) > 0]
    mod_lat = [float(r["model_latency_ms"]) for r in records if r.get("model_latency_ms", 0) > 0]
    tot_tokens = sum(int(r.get("completion_tokens") or 0) for r in records)
    tot_mod_s = sum(mod_lat) / 1000.0
    tok_s = round(tot_tokens / tot_mod_s, 2) if (tot_tokens > 0 and tot_mod_s > 0) else None

    summary = {
        "mode": mode,
        "suite": suite_name,
        "model": model,
        "self_repair": self_repair,
        "engine_verified": engine_verified,
        "syntax_checker_cmd": syntax_checker_cmd,
        "items_total": n,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "pass_pct": round((passed / n) * 100.0, 1) if n else 0.0,
        "wilson_95_ci_pct": [ci_lo, ci_hi],
        "gate1_rate": round(g1 / n, 4) if n else 0.0,
        "gate2_rate": round(g2 / n, 4) if n else 0.0,
        "gate3_rate": round(g3 / n, 4) if n else 0.0,
        "false_fix_rate": false_fix,
        "false_answer_rate": false_ans,
        "median_engine_ms": round(statistics.median(eng_lat), 1) if eng_lat else 0.0,
        "median_model_ms": round(statistics.median(mod_lat), 1) if mod_lat else 0.0,
        "live_tok_per_sec": tok_s,
        "by_tier": by_tier,
        "by_family": by_fam,
        "records": records,
    }
    if repair_engine_errors:
        summary["repair_engine_errors"] = True
    return summary


def run_hard_live(
    items: list[dict[str, Any]],
    *,
    schema_text: str,
    base_url: str,
    model: str,
    suite_name: str = "dax_bench_hard_v1",
    max_tokens: int = 2048,
    temperature: float = 0.0,
    top_p: float | None = None,
    presence_penalty: float | None = None,
    seed: int = 42,
    api_key: str | None = None,
    self_repair: int = 0,
    repair_engine_errors: bool = False,
    concurrency: int = 1,
    retries: int = 2,
    workspace_id: str | None = None,
    dataset_id: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
    run_engine: bool = True,
    checkpoint_path: Path | None = None,
    resume: bool = False,
    prune_context: bool = False,
    llguidance: str = "off",
    udf_guide: bool = False,
) -> dict[str, Any]:
    """Evaluate any live OpenAI-compatible model directly on DAX-Bench Hard v1 or v2."""
    done_by_id: dict[str, dict[str, Any]] = {}
    if resume and checkpoint_path and checkpoint_path.is_file():
        try:
            prior = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            for rec in prior.get("records", []):
                if isinstance(rec, dict) and "id" in rec and "passed" in rec:
                    done_by_id[rec["id"]] = rec
        except (OSError, json.JSONDecodeError):
            pass

    pending = [it for it in items if it["id"] not in done_by_id]
    order = {it["id"]: idx for idx, it in enumerate(items)}

    def _eval_one(item: dict[str, Any]) -> dict[str, Any]:
        messages = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
        item_grammar, split_grammar = compile_request_grammar(schema_text, item=item, mode=llguidance)
        total_ms = 0.0
        total_tokens = 0
        rounds = 0
        action, dax, measures, functions, why = "parse_error", None, None, None, ""

        for attempt in range(max(0, self_repair) + 1):
            rounds = attempt + 1
            raw, ms, comp_tokens = _chat_completion_with_usage(
                base_url=base_url,
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                presence_penalty=presence_penalty,
                seed=seed,
                api_key=api_key,
                retries=retries,
                grammar=item_grammar,
                split_turn_grammar=split_grammar,
            )
            total_ms += ms
            total_tokens += comp_tokens
            action, dax, measures, functions, why = extract_hard_candidate_v2(raw)
            action = normalize_action_by_shape(item, action, dax, measures, functions)

            if attempt >= self_repair or action in ("keep_baseline", "abstain_missing_schema"):
                break

            if action == "parse_error":
                issues = ["Return one valid JSON object with action, dax/measures/functions, and why."]
            else:
                issues = _syntax_only_repair_issues(
                    action, dax, measures, external_syntax_fn, functions=functions,
                    baseline_functions=item.get("baseline_functions"),
                )
                if not issues and repair_engine_errors and run_engine and workspace_id and dataset_id:
                    issues = _engine_compile_repair_issues(
                        item,
                        action,
                        dax,
                        measures,
                        functions,
                        workspace_id=workspace_id,
                        dataset_id=dataset_id,
                        access_token=access_token,
                    )

            if not issues:
                break

            keep_act_note = (
                f"Keep the EXACT same JSON 'action' value ('{action}') as your previous turn. "
                if action != "parse_error"
                else ""
            )
            feedback = (
                f"Your previous DAX had compile/syntax diagnostics. {keep_act_note}"
                "Resolve only these errors and reply with ONE valid JSON object:\n"
                + "\n".join(f"- {m}" for m in issues)
            )
            messages = list(messages) + [
                {"role": "assistant", "content": strip_think_for_history(raw)},
                {"role": "user", "content": feedback},
            ]

        res = grade_hard_item(
            item,
            action,
            dax,
            measures=measures,
            functions=functions,
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            access_token=access_token,
            external_syntax_fn=external_syntax_fn,
            run_engine=run_engine,
        )
        res["rounds"] = rounds
        res["model_latency_ms"] = round(total_ms, 1)
        res["completion_tokens"] = total_tokens
        res["dax"] = dax
        if measures is not None:
            res["measures"] = measures
        if functions is not None:
            res["functions"] = functions
        res["why"] = why
        return res

    def _ordered() -> list[dict[str, Any]]:
        return [done_by_id[it["id"]] for it in items if it["id"] in done_by_id]

    def _save() -> None:
        if checkpoint_path is None:
            return
        snap = summarize_hard_results(
            _ordered(),
            mode="hard_live",
            suite_name=suite_name,
            model=model,
            self_repair=self_repair,
            repair_engine_errors=repair_engine_errors,
            engine_verified=run_engine,
            syntax_checker_cmd=syntax_checker_cmd,
        )
        checkpoint_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    workers = max(1, int(concurrency))
    if workers == 1 or len(pending) <= 1:
        for item in pending:
            done_by_id[item["id"]] = _eval_one(item)
            _save()
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_eval_one, item): item["id"] for item in pending}
            for fut in as_completed(futs):
                rec = fut.result()
                done_by_id[rec["id"]] = rec
                _save()

    ordered = sorted(_ordered(), key=lambda r: order.get(r["id"], 999999))
    return summarize_hard_results(
        ordered,
        mode="hard_live",
        suite_name=suite_name,
        model=model,
        self_repair=self_repair,
        repair_engine_errors=repair_engine_errors,
        engine_verified=run_engine,
        syntax_checker_cmd=syntax_checker_cmd,
    )


def materialize_gold_expected(
    suite: dict[str, Any],
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Run every task's gold solution on the live Tabular engine and populate exact expected_rows."""
    errors: list[str] = []
    for item in suite["items"]:
        act = item["expect_action"].lower()
        if act in ("abstain_missing_schema", "keep_baseline"):
            continue

        if act == "patch_measures":
            merged = dict(item.get("baseline_measures") or {})
            merged_fns = dict(item.get("baseline_functions") or {})
            gold_m = item.get("gold_measures") or {}
            gold_f = item.get("gold_functions") or {}
            if external_syntax_fn is not None:
                for mname, mexpr in gold_m.items():
                    p_ok, p_diags = external_syntax_fn(strip_measure_header(mexpr))
                    if not p_ok:
                        errors.append(f"{item['id']}/{mname}: dax-parser failed on gold: {p_diags}")
            merged.update({k: strip_measure_header(v) for k, v in gold_m.items()})
            merged_fns.update({k: str(v).strip() for k, v in gold_f.items()})
            for sl in item.get("query_slices", []):
                q = _render_slice_query(
                    sl,
                    merged_measures=merged,
                    merged_functions=merged_fns or None,
                    measure_table=item.get("measure_table", "Sales"),
                )
                try:
                    rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                    sl["expected_rows"] = rows
                    sl["gold_engine_ms"] = ms
                except Exception as exc:
                    errors.append(f"{item['id']}/{sl['name']}: {exc}")
            continue

        gold = str(item.get("gold_dax") or "").strip()
        if act != "author_query":
            gold = strip_measure_header(gold)
        if external_syntax_fn is not None:
            p_ok, p_diags = external_syntax_fn(gold)
            if not p_ok:
                errors.append(f"{item['id']}: dax-parser failed on gold_dax: {p_diags}")
                continue
        for sl in item.get("query_slices", []):
            q = _render_slice_query(sl, candidate_dax=gold)
            try:
                rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
                sl["expected_rows"] = rows
                sl["gold_engine_ms"] = ms
            except Exception as exc:
                errors.append(f"{item['id']}/{sl['name']}: {exc}")
    return suite, errors


FORBIDDEN_BLIND_EXPORT_KEYS = (
    "gold_dax",
    "gold_measures",
    "gold_functions",
    "expect_action",
    "query_slices",
    "expected_rows",
    "why_frontier_models_fail",
    "forbidden_perf_patterns",
    "perf_slice",
    "gold_dax_crosscheck",
)


def export_blind_prompts(suite: dict[str, Any], schema_text: str) -> dict[str, Any]:
    """Export a strictly leak-free blind prompt pack for offline or batch model evaluation."""
    blind_items: list[dict[str, Any]] = []
    for it in suite["items"]:
        rec: dict[str, Any] = {
            "id": it["id"],
            "prompt": it["prompt"],
        }
        for safe_key in ("title", "measure_name", "measure_table", "baseline_dax", "baseline_measures", "baseline_functions"):
            if it.get(safe_key):
                rec[safe_key] = it[safe_key]
        blind_items.append(rec)

    payload = {
        "suite": f"{suite.get('suite', 'dax_bench_hard')}_blind",
        "version": suite.get("version", "1.0.0"),
        "count": len(blind_items),
        "system_prompt": HARD_SYSTEM_PROMPT,
        "schema_markdown": schema_text,
        "items": blind_items,
    }
    serialized = json.dumps(payload)
    for bad_key in FORBIDDEN_BLIND_EXPORT_KEYS:
        if f'"{bad_key}"' in serialized:
            raise ValueError(f"Blind export leak check failed: found forbidden key '{bad_key}'")
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="3-Gate execution and live runner for DAX-Bench Hard (v1 and v2).")
    ap.add_argument("--mode", choices=["materialize", "oracle", "grade", "live", "export-prompts"], default="oracle")
    ap.add_argument("--suite", type=Path, default=DEFAULT_HARD_SUITE)
    ap.add_argument(
        "--schema",
        type=Path,
        default=None,
        help="Canonical schema Markdown (auto-detected from suite JSON when omitted)",
    )
    ap.add_argument("--workspace-id", default=os.environ.get("DAX_HARD_WORKSPACE_ID"))
    ap.add_argument("--dataset-id", default=os.environ.get("DAX_HARD_DATASET_ID"))
    ap.add_argument("--access-token", default=os.environ.get("POWERBI_ACCESS_TOKEN"))
    ap.add_argument("--predictions", type=Path, default=None, help="JSON map {task_id: {action, dax, measures, why} or raw text}")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="dax-model")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--top-p", type=float, default=None, help="Optional top_p (e.g. 0.95 for Qwen4 thinking mode)")
    ap.add_argument("--presence-penalty", type=float, default=None, help="Optional presence_penalty (e.g. 0.2 to prevent thinking loops)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--self-repair", type=int, default=0, help="Syntax-only repair turns (never leaks engine results)")
    ap.add_argument(
        "--repair-engine-errors",
        action="store_true",
        help="When --self-repair > 0 and live engine is enabled, also feed back non-leaking Tabular Engine compile errors (never expected values)",
    )
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-engine", action="store_true", help="Run Gate 1 + Gate 3 offline checks only")
    ap.add_argument(
        "--prune-context",
        action="store_true",
        help="Prune 20+ measure TMDL prompts via exact dependency-graph closure before sending to the model",
    )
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
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    suite_name = str(suite.get("suite") or args.suite.stem)
    items = list(suite["items"])
    if args.limit > 0:
        items = items[: args.limit]

    ext_fn: ExternalSyntaxFn | None = None
    syntax_label: str | None = None
    closable = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        ext_fn = closable
        syntax_label = args.syntax_checker_server
    elif args.syntax_checker_cmd:
        ext_fn = make_command_syntax_checker(args.syntax_checker_cmd)
        syntax_label = args.syntax_checker_cmd

    try:
        if args.mode == "export-prompts":
            schema_path = resolve_schema_path(suite, args.suite, args.schema)
            schema_text = schema_path.read_text(encoding="utf-8")
            pack = export_blind_prompts({"suite": suite_name, "version": suite.get("version", "1.0.0"), "items": items}, schema_text)
            if args.out:
                args.out.write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
                print(json.dumps({"ok": True, "mode": "export-prompts", "suite": pack["suite"], "count": pack["count"], "schema": str(schema_path), "out": str(args.out)}))
            else:
                print(json.dumps(pack, indent=2))
            return 0

        if args.mode == "materialize":
            if not args.workspace_id or not args.dataset_id:
                raise SystemExit("--workspace-id and --dataset-id are required for --mode materialize")
            updated, errors = materialize_gold_expected(
                suite,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
            )
            if not errors:
                out_path = args.out or args.suite
                out_path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"ok": len(errors) == 0, "items": len(suite["items"]), "errors": errors}))
            return 0 if not errors else 1

        if args.mode == "oracle":
            gold_res = []
            base_checked = 0
            base_rejected = 0
            base_survivors = []
            for item in items:
                act = item["expect_action"].lower()
                r = grade_hard_item(
                    item,
                    act,
                    item.get("gold_dax"),
                    measures=item.get("gold_measures"),
                    functions=item.get("gold_functions"),
                    workspace_id=args.workspace_id,
                    dataset_id=args.dataset_id,
                    access_token=args.access_token,
                    external_syntax_fn=ext_fn,
                    run_engine=not args.no_engine,
                )
                gold_res.append(r)
                if act in ("fix", "optimize", "optimize_perf") and item.get("baseline_dax") and not args.no_engine:
                    base_checked += 1
                    br = grade_hard_item(
                        item,
                        act,
                        item["baseline_dax"],
                        workspace_id=args.workspace_id,
                        dataset_id=args.dataset_id,
                        access_token=args.access_token,
                        external_syntax_fn=ext_fn,
                        run_engine=True,
                    )
                    if not br["passed"]:
                        base_rejected += 1
                    else:
                        base_survivors.append(item["id"])
                elif act == "patch_measures" and item.get("baseline_measures") and not args.no_engine:
                    base_checked += 1
                    br = grade_hard_item(
                        item,
                        act,
                        None,
                        measures=dict(item["baseline_measures"]),
                        functions=dict(item.get("baseline_functions") or {}) or None,
                        workspace_id=args.workspace_id,
                        dataset_id=args.dataset_id,
                        access_token=args.access_token,
                        external_syntax_fn=ext_fn,
                        run_engine=True,
                    )
                    if not br["passed"]:
                        base_rejected += 1
                    else:
                        base_survivors.append(item["id"])

            passed = sum(1 for r in gold_res if r["passed"])
            n = len(gold_res)
            summary = {
                "mode": "hard_oracle",
                "suite": suite_name,
                "items_total": n,
                "gold_passed": passed,
                "gold_pass_rate": round(passed / n, 4) if n else 0.0,
                "buggy_baselines_checked": base_checked,
                "buggy_baselines_rejected": base_rejected,
                "buggy_survivors": base_survivors,
                "failures": [r for r in gold_res if not r["passed"]],
            }
            if args.out:
                args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(summary))
            return 0 if (passed == n and len(base_survivors) == 0) else 1

        if args.mode == "live":
            schema_path = resolve_schema_path(suite, args.suite, args.schema)
            schema_text = schema_path.read_text(encoding="utf-8")
            summary = run_hard_live(
                items,
                schema_text=schema_text,
                base_url=args.base_url,
                model=args.model,
                suite_name=suite_name,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                top_p=args.top_p,
                presence_penalty=args.presence_penalty,
                seed=args.seed,
                api_key=args.api_key,
                self_repair=args.self_repair,
                repair_engine_errors=args.repair_engine_errors,
                concurrency=args.concurrency,
                retries=args.retries,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                syntax_checker_cmd=syntax_label,
                run_engine=not args.no_engine,
                checkpoint_path=args.out,
                resume=args.resume,
                prune_context=args.prune_context,
                llguidance=args.llguidance,
                udf_guide=args.udf_guide,
            )
            if args.out:
                args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
            return 0

        if not args.predictions:
            raise SystemExit("--predictions is required for --mode grade")
        preds = json.loads(args.predictions.read_text(encoding="utf-8"))
        records = []
        for item in items:
            raw = preds.get(item["id"])
            measures = None
            functions = None
            if isinstance(raw, dict):
                action = str(raw.get("action") or "")
                dax = raw.get("dax")
                if isinstance(raw.get("measures"), dict):
                    measures = {
                        _normalize_measure_key(k): str(v)
                        for k, v in raw["measures"].items()
                        if v is not None
                    }
                if isinstance(raw.get("functions"), dict):
                    functions = {str(k): str(v) for k, v in raw["functions"].items() if v is not None}
            elif isinstance(raw, str):
                action, dax, measures, functions, _ = extract_hard_candidate_v2(raw)
            else:
                action, dax = "missing", None
            r = grade_hard_item(
                item,
                action,
                dax,
                measures=measures,
                functions=functions,
                workspace_id=args.workspace_id,
                dataset_id=args.dataset_id,
                access_token=args.access_token,
                external_syntax_fn=ext_fn,
                run_engine=not args.no_engine,
            )
            records.append(r)

        summary = summarize_hard_results(
            records,
            mode="hard_grade",
            suite_name=suite_name,
            model=args.model,
            self_repair=args.self_repair,
            engine_verified=not args.no_engine,
            syntax_checker_cmd=syntax_label,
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
