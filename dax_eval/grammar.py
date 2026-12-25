"""Schema-aware LLGuidance Lark grammar compiler for Power BI and Microsoft Fabric DAX.

Designed for llama.cpp servers built with `-DLLAMA_LLGUIDANCE=ON` (including the
`llg_matcher_compute_ff_tokens` fast-forward token patch):

  1. Unconstrained `<think>...</think>` prefix via LLGuidance's native lazy stop lexeme
     (`think_body[stop="</think>"]: /(.|\\n)*/`): leaves chain-of-thought reasoning 100%
     free-form (preventing reasoning collapse) and activates strict grammar constraints
     strictly after `</think>` — while also working transparently when thinking is OFF.
  2. Compact JSON envelope (zero extra whitespace around keys/colons/commas) so
     LLGuidance forced-token jumping (`ff_tokens`) skips deterministic JSON boilerplate
     forward passes automatically.
  3. Action-typed JSON contracts:
     - Blocks impossible `fix` / `optimize` / `optimize_perf` / `keep_baseline` actions
       when no baseline measure or model was provided.
     - Enforces non-null `"dax"` on measure/query actions and `"dax":null` on
       `patch_measures`, `keep_baseline`, and `abstain_missing_schema`.
  4. Single-terminal DFA lexical DAX grammar (`DAX_EXPR` & `DAX_QUERY_EXPR`, O(1) Earley items):
     - Official Microsoft DAX function allowlist (+ model UDFs): a bare identifier can
       NEVER be followed by `(`, making hallucinated functions (`SELECTVALUE`,
       `KEEPVALUES`, `STOREVALUE`, `CURRENTROW`, `NOTBLANK`, `ISEMPY`, `ISEQUAL`,
       `IFNULL`) mathematically impossible at the logit layer.
     - Dynamic per-model `Table[Column]` enums parsed from the semantic model schema:
       a bare identifier or quoted table can NEVER be followed by `[`, making
       hallucinated `Table[FakeColumn]` references impossible.
     - Reserved Tabular Engine `VAR` keyword ban (`VAR Cells`, `VAR Empty`, `VAR Rows`,
       `VAR Date`, `VAR Table`, etc.) enforced via a pure-DFA exclusion regex.
     - Blocks standalone `.` outside numeric literals and dotted function names, making
       MDX `[Table].[Column]` dot notation mathematically impossible.
     - Forbids lone `\\"` inside DAX strings (only `\\"\\"` escaped DAX quotes or JSON
       escapes), preventing cross-string token smuggling.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Official Microsoft DAX function allowlist (uppercase) + keywords that may precede `(`.
# Intentionally excludes hallucinated typos: SELECTVALUE, KEEPVALUES, STOREVALUE,
# CURRENTROW, NOTBLANK, ISEMPY, ISEQUAL, IFNULL, NVL, SUBSTR, COUNTIF, SUMIF.
DAX_STANDARD_FUNCTIONS: frozenset[str] = frozenset({
    # Keywords legally followed by "("
    "RETURN", "NOT", "AND", "OR", "IN",
    # Aggregation & Iterators
    "APPROXIMATEDISTINCTCOUNT", "AVERAGE", "AVERAGEA", "AVERAGEX",
    "COUNT", "COUNTA", "COUNTAX", "COUNTBLANK", "COUNTROWS", "COUNTX",
    "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK",
    "MAX", "MAXA", "MAXX", "MIN", "MINA", "MINX",
    "PRODUCT", "PRODUCTX", "SUM", "SUMX",
    # Filter, Context & Table Manipulation
    "ADDCOLUMNS", "ADDMISSINGITEMS", "ALL", "ALLCROSSFILTERED", "ALLEXCEPT",
    "ALLNOBLANKROW", "ALLSELECTED", "CALCULATE", "CALCULATETABLE",
    "CROSSFILTER", "CROSSJOIN", "CURRENTGROUP", "DATATABLE", "DETAILROWS",
    "DISTINCT", "EARLIER", "EARLIEST", "EXCEPT", "FILTER", "FILTERS",
    "GENERATE", "GENERATEALL", "GENERATESERIES", "GROUPBY", "IGNORE",
    "INTERSECT", "ISCROSSFILTERED", "ISFILTERED", "ISINSCOPE", "KEEPFILTERS",
    "LOOKUPVALUE", "NATURALINNERJOIN", "NATURALLEFTOUTERJOIN", "NONVISUAL",
    "RELATED", "RELATEDTABLE", "REMOVEFILTERS", "ROLLUP", "ROLLUPADDISSUBTOTAL",
    "ROLLUPGROUP", "ROLLUPISSUBTOTAL", "ROW", "SAMPLE", "SELECTCOLUMNS",
    "SUBSTITUTEWITHINDEX", "SUMMARIZE", "SUMMARIZECOLUMNS", "TOPN", "TREATAS",
    "UNION", "USERELATIONSHIP", "VALUES",
    # Window & Modern DAX (2023-2026)
    "INDEX", "MATCHBY", "MOVINGAVERAGE", "OFFSET", "ORDERBY", "PARTITIONBY",
    "RANGE", "RANK", "RANKX", "ROWNUMBER", "RUNNINGSUM", "WINDOW",
    # Calculation Groups
    "ISSELECTEDMEASURE", "SELECTEDMEASURE", "SELECTEDMEASUREFORMATSTRING",
    "SELECTEDMEASURENAME",
    # Date & Time Intelligence
    "CALENDAR", "CALENDARAUTO", "CLOSINGBALANCEMONTH", "CLOSINGBALANCEQUARTER",
    "CLOSINGBALANCEWEEK", "CLOSINGBALANCEYEAR", "DATE", "DATEADD", "DATEDIFF",
    "DATESBETWEEN", "DATESINPERIOD", "DATESMTD", "DATESQTD", "DATESWTD", "DATESYTD",
    "DATEVALUE", "DAY", "EDATE", "ENDOFMONTH", "ENDOFQUARTER", "ENDOFYEAR",
    "EOMONTH", "FIRSTDATE", "FIRSTNONBLANK", "FIRSTNONBLANKVALUE", "HOUR",
    "LASTDATE", "LASTNONBLANK", "LASTNONBLANKVALUE", "MINUTE", "MONTH",
    "NETWORKDAYS", "NEXTDAY", "NEXTMONTH", "NEXTQUARTER", "NEXTWEEK", "NEXTYEAR",
    "NOW", "OPENINGBALANCEMONTH", "OPENINGBALANCEQUARTER", "OPENINGBALANCEWEEK",
    "OPENINGBALANCEYEAR", "PARALLELPERIOD", "PREVIOUSDAY", "PREVIOUSMONTH",
    "PREVIOUSQUARTER", "PREVIOUSWEEK", "PREVIOUSYEAR", "QUARTER",
    "SAMEPERIODLASTYEAR", "SECOND", "STARTOFMONTH", "STARTOFQUARTER", "STARTOFYEAR",
    "TIME", "TIMEVALUE", "TODAY", "TOTALMTD", "TOTALQTD", "TOTALWTD", "TOTALYTD",
    "UTCNOW", "UTCTODAY", "WEEKDAY", "WEEKNUM", "YEAR", "YEARFRAC",
    # Logical & Information
    "BITAND", "BITLSHIFT", "BITOR", "BITRSHIFT", "BITXOR",
    "BLANK", "COALESCE", "CONTAINS", "CONTAINSROW", "CONTAINSSTRING",
    "CONTAINSSTRINGEXACT", "FALSE", "HASONEFILTER", "HASONEVALUE", "IF",
    "IF.EAGER", "IFERROR", "ISAFTER", "ISBLANK", "ISEMPTY", "ISERROR", "ISEVEN",
    "ISLOGICAL", "ISNONTEXT", "ISNUMBER", "ISODD", "ISONORAFTER", "ISSUBTOTAL",
    "ISTEXT", "NAMEOF", "SELECTEDVALUE", "SWITCH", "TRUE",
    # Math & Statistical
    "ABS", "ACOS", "ACOSH", "ACOT", "ACOTH", "ASIN", "ASINH", "ATAN", "ATANH",
    "CEILING", "COMBIN", "COMBINA", "CONVERT", "COS", "COSH", "COT", "COTH",
    "CURRENCY", "DEGREES", "DIVIDE", "EVEN", "EXP", "FACT", "FLOOR", "GCD",
    "GEOMEAN", "GEOMEANX", "INT", "ISO.CEILING", "LCM", "LN", "LOG", "LOG10",
    "MEDIAN", "MEDIANX", "MOD", "MROUND", "ODD", "PERCENTILE.EXC", "PERCENTILE.INC",
    "PERCENTILEX.EXC", "PERCENTILEX.INC", "PI", "POWER", "QUOTIENT", "RADIANS",
    "RAND", "RANDBETWEEN", "ROUND", "ROUNDDOWN", "ROUNDUP", "SIGN", "SQRT",
    "SQRTPI", "STDEV.P", "STDEV.S", "STDEVX.P", "STDEVX.S", "TRUNC",
    "VAR.P", "VAR.S", "VARX.P", "VARX.S", "XIRR", "XNPV",
    # Text
    "COMBINEVALUES", "CONCATENATE", "CONCATENATEX", "EXACT", "FIND", "FIXED",
    "FORMAT", "LEFT", "LEN", "LOWER", "MID", "REPLACE", "REPT", "RIGHT",
    "SEARCH", "SUBSTITUTE", "TRIM", "UNICHAR", "UNICODE", "UPPER", "VALUE",
    # Parent-Child Hierarchy
    "PATH", "PATHCONTAINS", "PATHITEM", "PATHITEMREVERSE", "PATHLENGTH",
    # Misc / Type Conversion
    "ERROR", "TOCSV", "TOJSON",
})

# Tabular Engine reserved keywords / built-in names banned after `VAR`.
DAX_RESERVED_VAR_NAMES: frozenset[str] = frozenset({
    "AND", "ASC", "BLANK", "BY", "CELL", "CELLS", "COLUMN", "COUNT", "CREATE",
    "DATE", "DEFINE", "DESC", "EMPTY", "EVALUATE", "FALSE", "FILTER", "FUNCTION",
    "IN", "INDEX", "MEASURE", "NOT", "OR", "ORDER", "RANK", "RETURN", "ROW",
    "ROWS", "SUM", "TABLE", "TRUE", "VALUE", "VALUES", "VAR",
})

# Frequently hallucinated non-DAX function names banned even inside author_query.
DAX_HALLUCINATED_FUNCTIONS: frozenset[str] = frozenset({
    "SELECTVALUE", "KEEPVALUES", "STOREVALUE", "CURRENTROW", "NOTBLANK",
    "ISEMPY", "ISEQUAL", "IFNULL", "NVL", "SUBSTR", "COUNTIF", "SUMIF",
})


def _lark_escape_regex(literal: str) -> str:
    return re.escape(literal).replace("/", r"\/")


def _json_str_escape(literal: str) -> str:
    return literal.replace("\\", "\\\\").replace('"', '\\"')


def _case_insensitive_regex(word: str) -> str:
    parts = []
    for ch in word:
        if ch.isalpha():
            parts.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            parts.append(_lark_escape_regex(ch))
    return "".join(parts)


def build_var_exclusion_regex(banned_upper: frozenset[str] = DAX_RESERVED_VAR_NAMES) -> str:
    """Build a compact pure-DFA regex matching valid DAX identifiers while excluding banned words (case-insensitive)."""
    trie: dict[str, Any] = {}
    for w in sorted(banned_upper):
        node = trie
        for ch in w.upper():
            node = node.setdefault(ch, {})
        node["$"] = True

    def _emit(node: dict[str, Any], is_root: bool = False) -> str:
        alts: list[str] = []
        child_chars = sorted(k for k in node if k != "$")
        is_end = "$" in node
        if is_root:
            allowed_first = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ_" if c not in child_chars]
            cls = "".join(f"{c.lower()}{c}" if c.isalpha() else c for c in allowed_first)
            if cls:
                alts.append(f"[{cls}][A-Za-z0-9_]*")
        else:
            allowed_next = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" if c not in child_chars]
            cls = "".join(f"{c.lower()}{c}" if c.isalpha() else c for c in allowed_next)
            if cls:
                alts.append(f"[{cls}][A-Za-z0-9_]*")
            if not is_end:
                alts.append("")

        for ch in child_chars:
            sub = _emit(node[ch], is_root=False)
            ch_cls = f"[{ch.lower()}{ch}]"
            if sub:
                alts.append(f"{ch_cls}(?:{sub})")
            else:
                alts.append(ch_cls)
        non_empty = [a for a in alts if a]
        has_empty = "" in alts
        joined = "|".join(non_empty)
        if has_empty:
            return f"(?:{joined})?" if joined else ""
        return joined

    return f"(?:{_emit(trie, is_root=True)})"


def extract_schema_symbols(
    schema_text: str,
    item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract tables, Table[Column] pairs, measure names, and UDF names from schema markdown + item."""
    tables: set[str] = set()
    table_cols: set[tuple[str, str]] = set()
    measures: set[str] = set()
    udfs: set[str] = set()

    # 1. Explicit Table[Column] or 'Table Name'[Column] tokens anywhere in schema_text
    for m in re.finditer(r"(?:'([^'\n]+)'|\b([A-Za-z_][A-Za-z0-9_]*))\[([^\]\n]+)\]", schema_text or ""):
        tbl = (m.group(1) or m.group(2) or "").strip()
        col = m.group(3).strip()
        if tbl and col and not col.startswith("@"):
            tables.add(tbl)
            table_cols.add((tbl, col))

    # 2. Section-aware Markdown parser (Tables, Calculation Groups, UDFs)
    section = "tables"
    cur_tbl: str | None = None
    skip_headers = {
        "Tables", "Relationships", "Measures", "Calculation", "User", "Model",
        "Notes", "Schema", "Enterprise", "Base", "Layer",
    }
    for line in (schema_text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            cur_tbl = None
            low = stripped.lower()
            if "user-defined function" in low or "functions.tmdl" in low or "udf" in low:
                section = "udfs"
            elif "calculation group" in low:
                section = "calc_groups"
            elif "relationship" in low:
                section = "relationships"
            elif "measure" in low or "catalog" in low:
                section = "measures"
            elif "table" in low:
                section = "tables"
            else:
                section = "other"
            continue

        if section == "udfs":
            m_udf = re.match(r"^\s*(?:\d+\.\s+|-\s+)`?([A-Za-z_][A-Za-z0-9_.]*)\s*\(", line)
            if m_udf:
                udfs.add(m_udf.group(1).strip())
            continue

        if section == "tables":
            m_hdr = re.match(
                r"^\s*(?:\d+\.\s+|#{2,4}\s+)(?:Table[:\s]+)?\*{0,2}`?'?([A-Za-z][A-Za-z0-9_ ]{0,32}?)'?`?\*{0,2}\s*(?:\(|:|$)",
                line,
            )
            if m_hdr:
                cand = m_hdr.group(1).strip()
                if cand and cand.split()[0] not in skip_headers and len(cand) <= 32:
                    cur_tbl = cand
                    tables.add(cur_tbl)
                    continue
                cur_tbl = None
                continue
            if cur_tbl:
                for cm in re.finditer(r"`([A-Za-z_][A-Za-z0-9_ ]{0,40}?)`", line):
                    col = cm.group(1).strip()
                    if col and col != cur_tbl and not col.startswith("["):
                        table_cols.add((cur_tbl, col))
                mb = re.match(r"^\s*-\s+([A-Za-z_][A-Za-z0-9_ ]{0,40}?)(?:\s*[\(:—-]|$)", line)
                if mb:
                    col = mb.group(1).strip()
                    if col:
                        table_cols.add((cur_tbl, col))

    # 3. Bracketed [Measure] references & inline FUNCTION declarations
    for m in re.finditer(r"(?:MEASURE\s+(?:'[^']+'|[A-Za-z_]\w*)\s*)?\[([^\]\n]+)\]", schema_text or ""):
        name = m.group(1).strip()
        if name and not name.startswith("@"):
            measures.add(name)

    for m in re.finditer(r"\bFUNCTION\s+([A-Za-z_][A-Za-z0-9_.]*)\s*=", schema_text or "", re.IGNORECASE):
        udfs.add(m.group(1).strip())

    # 4. Structured item fields (dax_bench_100 schema dicts + Hard v1/v2 baseline_measures / baseline_functions)
    measure_tables: set[str] = set()
    if "Sales" in tables:
        measure_tables.add("Sales")
    if isinstance(item, dict):
        if item.get("measure_table"):
            mt = str(item["measure_table"]).strip()
            if mt:
                measure_tables.add(mt)
                tables.add(mt)
        if item.get("measure_name"):
            mname = str(item["measure_name"]).strip().strip("[]")
            if mname:
                measures.add(mname)
                for mt in measure_tables:
                    table_cols.add((mt, mname))
        bm = item.get("baseline_measures")
        if isinstance(bm, dict):
            for k in bm:
                mname = str(k).strip().strip("[]")
                if mname:
                    measures.add(mname)
                    for mt in measure_tables:
                        table_cols.add((mt, mname))
        elif isinstance(bm, list):
            for entry in bm:
                if isinstance(entry, dict) and entry.get("name"):
                    mname = str(entry["name"]).strip().strip("[]")
                    measures.add(mname)
                    for mt in measure_tables:
                        table_cols.add((mt, mname))
        bf = item.get("baseline_functions")
        if isinstance(bf, dict):
            for fn in bf:
                udfs.add(str(fn).strip())
        sc = item.get("schema")
        if isinstance(sc, dict) and isinstance(sc.get("tables"), dict):
            for tname, tspec in sc["tables"].items():
                tables.add(str(tname))
                if isinstance(tspec, dict):
                    for c in tspec.get("columns") or []:
                        table_cols.add((str(tname), str(c)))
                    for ms in tspec.get("measures") or []:
                        measures.add(str(ms))
                        table_cols.add((str(tname), str(ms)))

    return {
        "tables": sorted(tables),
        "table_columns": sorted(table_cols),
        "measures": sorted(measures),
        "udfs": sorted(udfs),
    }


def _resolve_allowed_actions(
    *,
    has_baseline_dax: bool,
    has_baseline_measures: bool,
    allow_patch_measures: bool = True,
    allow_author_query: bool = True,
) -> list[str]:
    """Return the exact action enum permitted for a blind task given its baseline inputs."""
    if has_baseline_dax:
        actions = ["fix", "optimize", "optimize_perf", "keep_baseline", "abstain_missing_schema"]
        if has_baseline_measures and allow_patch_measures:
            actions.append("patch_measures")
        return actions
    if has_baseline_measures:
        actions = ["patch_measures", "author", "keep_baseline", "abstain_missing_schema"]
        if allow_author_query:
            actions.append("author_query")
        if not allow_patch_measures:
            actions.remove("patch_measures")
        return actions
    actions = ["author", "abstain_missing_schema"]
    if allow_author_query:
        actions.append("author_query")
    return actions


def build_dax_json_schema(
    *,
    has_baseline: bool = False,
    has_baseline_measures: bool = False,
    allow_patch_measures: bool = True,
    allow_author_query: bool = True,
) -> dict[str, Any]:
    """Build a compact LLGuidance-compatible JSON schema (uses anyOf, never oneOf; whitespace_flexible=false)."""
    actions = _resolve_allowed_actions(
        has_baseline_dax=has_baseline,
        has_baseline_measures=has_baseline_measures,
        allow_patch_measures=allow_patch_measures,
        allow_author_query=allow_author_query,
    )
    nullable_str = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    nullable_obj = {
        "anyOf": [
            {"type": "object", "additionalProperties": {"type": "string"}},
            {"type": "null"},
        ]
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["action", "dax", "why"],
        "properties": {
            "action": {"type": "string", "enum": actions},
            "dax": nullable_str,
            "measures": nullable_obj,
            "functions": nullable_obj,
            "why": {"type": "string"},
        },
        "x-guidance": {"whitespace_flexible": False},
    }


def _compile_dax_regexes(
    syms: dict[str, Any],
    extra_functions: list[str] | None = None,
) -> tuple[str, str]:
    """Compile single-terminal pure-DFA regexes for (DAX_EXPR, DAX_QUERY_EXPR)."""
    allowed_funcs = sorted(
        set(DAX_STANDARD_FUNCTIONS)
        | {u.upper() for u in syms["udfs"]}
        | {f.upper() for f in (extra_functions or [])}
    )
    fn_alts = "|".join(_case_insensitive_regex(f) for f in allowed_funcs)
    safe_var = build_var_exclusion_regex(DAX_RESERVED_VAR_NAMES)
    non_var_ident = build_var_exclusion_regex(frozenset({"VAR"}))
    query_safe_ident = build_var_exclusion_regex(frozenset({"VAR"}) | DAX_HALLUCINATED_FUNCTIONS)

    tc_lits: list[str] = []
    for tbl, col in syms["table_columns"]:
        tc_lits.append(_lark_escape_regex(_json_str_escape(f"'{tbl}'[{col}]")))
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", tbl):
            tc_lits.append(_lark_escape_regex(_json_str_escape(f"{tbl}[{col}]")))
    tbl_lits = [_lark_escape_regex(_json_str_escape(f"'{t}'")) for t in syms["tables"]]

    ws_tok = r"(?:[ \t]+|\\n|\\r\\n|\\t)"
    func_call = rf"(?:{fn_alts})(?:[ \t]|\\n)*\("
    var_decl = rf"[Vv][Aa][Rr](?:[ \t]+|\\n)+{safe_var}(?:[ \t]+|\\n)*="
    col_ref = (
        "(?:" + "|".join(tc_lits) + ")"
        if tc_lits
        else r"(?:'[^'\\\"\n]+'|[A-Za-z_][A-Za-z0-9_]*)\[[^\]\\\"\n]+\]"
    )
    meas_ref = r"\[[^\]\\\"\n]+\]"
    qtable = (
        "(?:" + "|".join(tbl_lits) + ")"
        if tbl_lits
        else r"'[^'\\\"\n]+'"
    )
    date_lit = r'[Dd][Tt]\\"[0-9T:.-]+\\"'
    dax_str = r'\\"(?:[^"\\]|\\\\|\\[nrtbf\/]|\\"\\")*\\"'
    num_lit = r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
    # Standalone '.' is intentionally excluded (decimals live in num_lit; dotted funcs in func_call),
    # which makes MDX `[Table].[Column]` dot notation mathematically impossible!
    op_tok = r"(?:<>|<=|>=|&&|\|\||=>|[),+\-*\/=<>&{}:;])"
    open_paren = r"\("

    bracket = rf"(?:{col_ref}|{meas_ref})"
    free_no_paren = rf"(?:{func_call}|{var_decl}|{date_lit}|{dax_str}|{num_lit}|{op_tok})"
    free = rf"(?:{free_no_paren}|{open_paren}|{bracket})"
    ident_atom = rf"(?:{non_var_ident}|{qtable})"
    ident_chain = rf"{ident_atom}(?:{ws_tok}+{ident_atom})*"

    dax_expr_re = (
        rf"{ws_tok}*"
        rf"(?:{free}{ws_tok}*|{ident_chain}(?:{op_tok}{ws_tok}*|{ws_tok}+(?:{free_no_paren}|{bracket}){ws_tok}*))*"
        rf"(?:{ident_chain}{ws_tok}*)?"
    )

    # Query mode (`author_query`): MUST contain EVALUATE (either `EVALUATE ...` or
    # `DEFINE ... EVALUATE ...`), permits inline custom `MEASURE 'Sales'[__Tmp] =` and
    # `DEFINE FUNCTION` declarations, while STILL enforcing exact schema `Table[Column]`
    # references everywhere else and blocking reserved VAR keywords, hallucinated non-DAX
    # functions, and MDX `[Table].[Column]`.
    q_meas_decl = rf"[Mm][Ee][Aa][Ss][Uu][Rr][Ee]{ws_tok}+(?:'[^'\\\"\n]+'|[A-Za-z_][A-Za-z0-9_]*)\[[^\]\\\"\n]+\]{ws_tok}*="
    q_free = rf"(?:{q_meas_decl}|{func_call}|{var_decl}|{date_lit}|{dax_str}|{num_lit}|{op_tok}|{open_paren}|{col_ref}|{meas_ref})"
    q_ident = rf"(?:{query_safe_ident}|{qtable})"
    q_body = rf"(?:{q_free}{ws_tok}*|{q_ident}(?:{op_tok}{ws_tok}*|{open_paren}{ws_tok}*|{ws_tok}+))+"
    dax_query_re = (
        rf"{ws_tok}*(?:[Dd][Ee][Ff][Ii][Nn][Ee]{ws_tok}+{q_body})?"
        rf"[Ee][Vv][Aa][Ll][Uu][Aa][Tt][Ee]{ws_tok}+{q_body}(?:{q_ident}{ws_tok}*)?"
    )

    return dax_expr_re, dax_query_re


_INLINE_BASELINE_RE = re.compile(r"(?:^|\n)\s*baseline_dax\s*:\s*\S", re.IGNORECASE)


def _item_has_baseline_dax(item: dict[str, Any]) -> bool:
    """Detect single-measure baselines from explicit `baseline_dax`, inline prompt blocks, or single-entry `baseline_measures`."""
    if str(item.get("baseline_dax") or "").strip():
        return True
    for key in ("prompt", "task", "question"):
        txt = item.get(key)
        if isinstance(txt, str) and _INLINE_BASELINE_RE.search(txt):
            return True
    bm = item.get("baseline_measures")
    if isinstance(bm, dict) and len(bm) == 1:
        return True
    return False


def build_dax_llguidance_grammar(
    schema_text: str = "",
    *,
    item: dict[str, Any] | None = None,
    mode: str = "dax_schema",
    allow_thinking: bool = True,
    has_baseline: bool | None = None,
    has_baseline_measures: bool | None = None,
    allow_author_query: bool | None = None,
    extra_functions: list[str] | None = None,
) -> str:
    """Compile a `%llguidance {}` Lark grammar leaving `<think>...</think>` unconstrained.

    Modes:
      - `json`: Free-form `<think>...</think>` followed by strict compact JSON envelope
        (maximizes `ff_tokens` jumping with zero DAX lexical restrictions).
      - `dax_schema`: Free-form `<think>...</think>` followed by action-typed compact JSON
        where `"dax"` (for measure actions) and `"measures"` values use the single-terminal
        DFA `DAX_EXPR` (official DAX functions + model UDFs, exact `Table[Column]` refs,
        reserved `VAR` exclusion, zero MDX dot notation, zero cross-string smuggling) and
        `"author_query"` uses `DAX_QUERY_EXPR` (requires `DEFINE`/`EVALUATE` prefix while
        blocking reserved `VAR` names, hallucinated functions, and MDX dot notation).
    """
    if has_baseline is None and isinstance(item, dict):
        has_baseline = _item_has_baseline_dax(item)
    if has_baseline_measures is None and isinstance(item, dict):
        has_baseline_measures = bool(item.get("baseline_measures"))
    if allow_author_query is None:
        # Single-measure authoring tasks with an explicit measure_name never need author_query
        allow_author_query = not bool(isinstance(item, dict) and item.get("measure_name"))
    has_base_dax = bool(has_baseline)
    has_base_meas = bool(has_baseline_measures)

    start_prefix = "(think_body ws)? " if allow_thinking else ""
    think_lines = ['think_body[stop="</think>"]: /(.|\\n)*/', r"ws: /[ \t\r\n]*/"] if allow_thinking else []

    if mode == "json":
        js = build_dax_json_schema(
            has_baseline=has_base_dax,
            has_baseline_measures=has_base_meas,
            allow_author_query=bool(allow_author_query),
        )
        lines = [
            "%llguidance {}",
            f"start: {start_prefix}answer",
            f"answer: %json {json.dumps(js, separators=(',', ':'))}",
            *think_lines,
        ]
        return "\n".join(lines) + "\n"

    syms = extract_schema_symbols(schema_text, item=item)
    dax_expr_re, dax_query_re = _compile_dax_regexes(syms, extra_functions=extra_functions)

    actions = _resolve_allowed_actions(
        has_baseline_dax=has_base_dax,
        has_baseline_measures=has_base_meas,
        allow_author_query=bool(allow_author_query),
    )
    measure_actions = [a for a in actions if a in ("author", "fix", "optimize", "optimize_perf")]
    null_actions = [a for a in actions if a in ("keep_baseline", "abstain_missing_schema")]
    has_patch = "patch_measures" in actions
    has_query = "author_query" in actions

    answer_alts: list[str] = []
    extra_rules: list[str] = []
    if measure_actions:
        answer_alts.append("answer_measure")
        m_alts = " | ".join(f'"{a}"' for a in measure_actions)
        extra_rules.append(f"measure_action: {m_alts}")
        extra_rules.append(
            'answer_measure: "{" "\\"action\\":\\"" measure_action "\\",\\"dax\\":\\"" DAX_EXPR "\\",\\"why\\":\\"" JSON_STR "\\"" "}"'
        )
    if has_patch:
        answer_alts.append("answer_patch")
        extra_rules.append(
            'answer_patch: "{" "\\"action\\":\\"patch_measures\\",\\"dax\\":null,\\"measures\\":" measure_map functions_opt ",\\"why\\":\\"" JSON_STR "\\"" "}"'
        )
        extra_rules.append(
            'measure_map: "{" "\\"" JSON_STR "\\":\\"" DAX_EXPR "\\"" ( "," "\\"" JSON_STR "\\":\\"" DAX_EXPR "\\"" )* "}"'
        )
        extra_rules.append('functions_opt: ( ",\\"functions\\":" ( "null" | fn_map ) )?')
        extra_rules.append(
            'fn_map: "{" ( "\\"" JSON_STR "\\":\\"" JSON_STR "\\"" ( "," "\\"" JSON_STR "\\":\\"" JSON_STR "\\"" )* )? "}"'
        )
    if has_query:
        answer_alts.append("answer_query")
        extra_rules.append(
            'answer_query: "{" "\\"action\\":\\"author_query\\",\\"dax\\":\\"" DAX_QUERY_EXPR "\\",\\"why\\":\\"" JSON_STR "\\"" "}"'
        )
    if null_actions:
        answer_alts.append("answer_null")
        n_alts = " | ".join(f'"{a}"' for a in null_actions)
        extra_rules.append(f"null_action: {n_alts}")
        extra_rules.append(
            'answer_null: "{" "\\"action\\":\\"" null_action "\\",\\"dax\\":null,\\"why\\":\\"" JSON_STR "\\"" "}"'
        )

    grammar_lines = [
        "%llguidance {}",
        f"start: {start_prefix}answer_obj",
        f"answer_obj: {' | '.join(answer_alts)}",
        *extra_rules,
        f"DAX_EXPR: /{dax_expr_re}/",
    ]
    if has_query:
        grammar_lines.append(f"DAX_QUERY_EXPR: /{dax_query_re}/")
    grammar_lines.append(r'JSON_STR: /(?:[^"\\\n\r]|\\["\\\/bfnrt]|\\u[0-9a-fA-F]{4})*/')
    grammar_lines.extend(think_lines)
    return "\n".join(grammar_lines) + "\n"


LLGUIDANCE_MODES: tuple[str, ...] = ("off", "json", "dax_schema", "split_json", "split_dax_schema")


def parse_llguidance_mode(mode: str | None) -> tuple[str, bool]:
    """Split a CLI `--llguidance` mode into `(base_mode, is_split_turn)`.

    `split_json` and `split_dax_schema` run unconstrained native thinking first and apply
    LLGuidance strictly after `</think>` with KV-cache reuse — required for models such as
    Qwen4-35B-A3B where `</think>` is a special control token masked out by regex lexemes.
    """
    m = (mode or "off").strip().lower()
    if m.startswith("split_"):
        return m[len("split_") :], True
    return m, False


def compile_request_grammar(
    schema_text: str,
    *,
    item: dict[str, Any] | None = None,
    mode: str | None = "off",
) -> tuple[str | None, str | None]:
    """Return `(single_turn_grammar, split_turn_grammar)` for a CLI `--llguidance` mode."""
    base_mode, is_split = parse_llguidance_mode(mode)
    if not base_mode or base_mode == "off":
        return None, None
    if is_split:
        return None, build_dax_llguidance_grammar(schema_text, item=item, mode=base_mode, allow_thinking=False)
    return build_dax_llguidance_grammar(schema_text, item=item, mode=base_mode, allow_thinking=True), None
