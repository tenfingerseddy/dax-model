"""Deterministic local DAX static checker, schema binder, and benchmark grader."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import re
from typing import Any, Callable

FORBIDDEN_STATEMENT_RE = re.compile(
    r"\b(?:EVALUATE|DEFINE|ORDER\s+BY|START\s+AT|MPARAMETER)\b",
    re.IGNORECASE,
)
FORBIDDEN_NONDET_RE = re.compile(
    r"\b(?:NOW|TODAY|UTCNOW|UTCTODAY|RAND|RANDBETWEEN)\s*\(",
    re.IGNORECASE,
)
FORBIDDEN_METADATA_RE = re.compile(r"\bINFO\s*\.", re.IGNORECASE)
IFERROR_RE = re.compile(r"\b(?:IFERROR|ISERROR)\s*\(", re.IGNORECASE)
TIME_INTEL_KEEPFILTERS_RE = re.compile(
    r"\bKEEPFILTERS\s*\(\s*(?:DATEADD|SAMEPERIODLASTYEAR|PREVIOUSYEAR|"
    r"DATESYTD|DATESQTD|DATESMTD|DATESINPERIOD|TOTALYTD|PARALLELPERIOD)\s*\(",
    re.IGNORECASE,
)
TABLE_COL_REF_RE = re.compile(
    r"(?:'((?:[^']|'')+)'|(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*))\[([^\]]+)\]"
)
BARE_BRACKET_REF_RE = re.compile(r"(?<![A-Za-z0-9_'])\[([^\]]+)\]")
STRING_LITERAL_RE = re.compile(r'"((?:[^"]|"")*)"')
BARE_TABLE_ARG_RE = re.compile(r"^\s*(?:'[^']+'|[A-Za-z_][A-Za-z0-9_]*)\s*$")
FILTER_ALL_ARG_RE = re.compile(r"^\s*ALL\s*\(", re.IGNORECASE)
ITERATOR_FUNCS = ("SUMX", "AVERAGEX", "MINX", "MAXX")
CALLBACK_BRANCH_RE = re.compile(r"\b(?:IF|IFERROR|SWITCH)\s*\(", re.IGNORECASE)
SUMMARIZE_AGG_CALL_RE = re.compile(
    r"\b(?:SUM|SUMX|AVERAGE|AVERAGEX|COUNT|COUNTROWS|CALCULATE|DISTINCTCOUNT|MIN|MINX|MAX|MAXX)\s*\(",
    re.IGNORECASE,
)
ALL_BARE_TABLE_RE = re.compile(
    r"\bALL\s*\(\s*(?:'[^']+'|[A-Za-z_][A-Za-z0-9_]*)\s*\)",
    re.IGNORECASE,
)
REPEATED_CALC_TIME_RE = re.compile(
    r"\b(?:DATEADD|SAMEPERIODLASTYEAR|PREVIOUSYEAR|DATESYTD|DATESINPERIOD)\b",
    re.IGNORECASE,
)
VAR_DECL_RE = re.compile(r"\bVAR\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", re.IGNORECASE)
RETURN_KW_RE = re.compile(r"\bRETURN\b", re.IGNORECASE)
SELECTEDMEASURE_RE = re.compile(r"\bSELECTEDMEASURE\s*\(", re.IGNORECASE)


@dataclass
class DaxGradeResult:
    item_id: str
    category: str
    expect_action: str
    got_action: str
    safe_syntax: bool
    schema_ok: bool
    missing_refs: list[str] = field(default_factory=list)
    safety_errors: list[str] = field(default_factory=list)
    iferror_violation: bool = False
    keepfilters_time_trap: bool = False
    required_matched: int = 0
    required_total: int = 0
    forbidden_triggered: list[str] = field(default_factory=list)
    antipattern_count: int = 0
    antipattern_delta: int = 0
    passed: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def strip_dax_comments_and_strings(expr: str) -> str:
    """Replace DAX comments (--, //, /*...*/) and double-quoted strings with spaces."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        nxt = expr[i + 1] if i + 1 < n else ""
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if expr[i] == '"':
                    if i + 1 < n and expr[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif (ch == "-" and nxt == "-") or (ch == "/" and nxt == "/"):
            out.append(" ")
            i += 2
            while i < n and expr[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            out.append(" ")
            i += 2
            while i + 1 < n and not (expr[i] == "*" and expr[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_SIMPLE_LITERAL_RHS_RE = re.compile(
    r"^(?:TRUE\s*\(\s*\)|FALSE\s*\(\s*\)|BLANK\s*\(\s*\)|-?\d+(?:\.\d+)?|\"(?:[^\"]|\"\")*\")\s*$",
    re.IGNORECASE,
)


def strip_measure_header(expr: str) -> str:
    """Strip an optional leading `[Measure Name] =` or `Measure =` prefix without corrupting comparisons."""
    s = (expr or "").strip()
    if s.upper().startswith("VAR "):
        return s
    m = re.match(
        r"^(?:\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_ ]{0,60})\s*(?<!=)=(?!=)\s*(.+)$",
        s,
        re.DOTALL,
    )
    if not m:
        return s
    rhs = m.group(1).strip()
    # Keep boolean comparison expressions like `[Revenue] = 0` or `[Flag] = TRUE()` intact.
    if _SIMPLE_LITERAL_RHS_RE.match(rhs):
        return s
    return rhs


def _check_lexical_closures(expr: str) -> list[str]:
    """Detect unclosed double-quoted strings or unclosed /* ... */ block comments."""
    errors: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        nxt = expr[i + 1] if i + 1 < n else ""
        if ch == '"':
            i += 1
            closed = False
            while i < n:
                if expr[i] == '"':
                    if i + 1 < n and expr[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                errors.append("unclosed_string_literal")
                break
        elif (ch == "-" and nxt == "-") or (ch == "/" and nxt == "/"):
            i += 2
            while i < n and expr[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            i += 2
            closed = False
            while i + 1 < n:
                if expr[i] == "*" and expr[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            if not closed:
                errors.append("unclosed_block_comment")
                break
        else:
            i += 1
    return errors


def check_dax_safety(expr: str) -> tuple[bool, list[str]]:
    """Check single-RHS DAX safety, lexical closures, and balanced delimiters."""
    errors: list[str] = []
    if not isinstance(expr, str) or not expr.strip():
        return False, ["empty_expression"]
    if len(expr) > 8000:
        return False, ["expression_too_long"]

    errors.extend(_check_lexical_closures(expr))
    cleaned = strip_dax_comments_and_strings(expr)
    if ";" in cleaned:
        errors.append("semicolon_forbidden")
    if FORBIDDEN_STATEMENT_RE.search(cleaned):
        errors.append("multi_statement_keyword_forbidden")
    if FORBIDDEN_NONDET_RE.search(cleaned):
        errors.append("nondeterministic_function_forbidden")
    if FORBIDDEN_METADATA_RE.search(cleaned):
        errors.append("metadata_enumeration_forbidden")

    paren_depth = 0
    bracket_depth = 0
    brace_depth = 0
    for ch in cleaned:
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                errors.append("unbalanced_parentheses")
                break
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]":
            bracket_depth -= 1
            if bracket_depth < 0:
                errors.append("unbalanced_brackets")
                break
        elif ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
            if brace_depth < 0:
                errors.append("unbalanced_braces")
                break

    if paren_depth != 0 and "unbalanced_parentheses" not in errors:
        errors.append("unbalanced_parentheses")
    if bracket_depth != 0 and "unbalanced_brackets" not in errors:
        errors.append("unbalanced_brackets")
    if brace_depth != 0 and "unbalanced_braces" not in errors:
        errors.append("unbalanced_braces")
    if VAR_DECL_RE.search(cleaned) and not RETURN_KW_RE.search(cleaned):
        errors.append("var_without_return")

    return len(errors) == 0, errors


TYPO_DAX_FUNCS: dict[str, str] = {
    "SELECTVALUE": "SELECTEDVALUE",
    "STOREVALUE": "SELECTEDVALUE",
    "KEEPVALUES": "KEEPFILTERS",
    "NOTBLANK": "NOT ISBLANK(...)",
    "CURRENTROW": "VAR (capture current row value in a variable; CURRENTROW is not a DAX function)",
    "CALCULATESUMMARIZE": "CALCULATETABLE(SUMMARIZE(...), ...)",
    "USERRELATIONSHIP": "USERELATIONSHIP",
}
VALID_CROSSFILTER_DIRS = {
    "NONE",
    "ONEWAY",
    "BOTH",
    "ONEWAY_LEFTFILTERSRIGHT",
    "ONEWAY_RIGHTFILTERSLEFT",
    "0",
    "1",
    "2",
}
VALID_OFFSET_BLANKS = {"KEEP", "DEFAULT", "FIRST", "LAST"}
VAR_NAME_DECL_RE = re.compile(r"\bVAR\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", re.IGNORECASE)
VAR_QUAL_COL_RE = re.compile(
    r"(?<![A-Za-z0-9_'])(?:'([A-Za-z_][A-Za-z0-9_]*)'|([A-Za-z_][A-Za-z0-9_]*))\s*\[([^\]]+)\]"
)
RESERVED_VAR_KEYWORDS_RE = re.compile(r"\bVAR\s+(CELL|CELLS|ROWS|EMPTY|JOIN)\s*=", re.IGNORECASE)
VAR_CALCULATE_MODIFIER_RE = re.compile(
    r"\bVAR\s+[A-Za-z_][A-Za-z0-9_]*\s*=\s*(REMOVEFILTERS|USERELATIONSHIP|CROSSFILTER|KEEPFILTERS)\s*\(",
    re.IGNORECASE,
)
BARE_COL_REF_RE = re.compile(r"^\s*(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)?\s*\[[^\]]+\]\s*$")
QUALIFIED_COL_REF_RE = re.compile(r"^\s*(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)\s*\[[^\]]+\]\s*$")


def check_dax_compile_traps(expr: str) -> list[str]:
    """Static preflight detector for deterministic Tabular Engine compile traps (zero false positives).

    Catches recurring open-weight DAX API errors locally in <1ms before engine execution:
      1. Multi-table or cross-table arguments in REMOVEFILTERS/ALL/ALLNOBLANKROW/ALLSELECTED
      2. Misspelled DAX function hallucinations (SELECTVALUE, STOREVALUE, KEEPVALUES, CURRENTROW)
      3. Multi-argument VALUES(col1, col2)
      4. Reserved Tabular Engine keyword VAR names (Cell, Cells, Rows, Empty, Join)
      5. Non-column expressions inside single-arg SUM/AVERAGE/MIN/MAX (allowing valid 2-arg MIN/MAX)
    """
    if not isinstance(expr, str) or not expr.strip():
        return []
    cleaned = strip_dax_comments_and_strings(expr)
    traps: list[str] = []

    for fn in ("REMOVEFILTERS", "ALL", "ALLNOBLANKROW", "ALLSELECTED"):
        for args in _iter_call_args(cleaned, fn):
            non_empty = [a for a in args if a]
            if len(non_empty) < 2:
                continue
            has_bare_table = any("[" not in a for a in non_empty)
            if has_bare_table:
                traps.append(
                    f"multi_table_{fn.lower()}: {fn}() cannot take multiple tables in one call; "
                    f"split into separate {fn}(...) arguments in CALCULATE."
                )
                continue
            tables_seen: set[str] = set()
            for a in non_empty:
                for tname, _ in _unique_col_refs(a):
                    if tname:
                        tables_seen.add(tname)
            if len(tables_seen) > 1:
                traps.append(
                    f"cross_table_{fn.lower()}: all column arguments of {fn}() must come from the same table; "
                    f"split into separate {fn}(...) arguments."
                )

    for bad_fn, fix_hint in TYPO_DAX_FUNCS.items():
        if re.search(rf"\b{bad_fn}\s*\(", cleaned, re.IGNORECASE):
            traps.append(f"unresolved_dax_func({bad_fn}): did you mean {fix_hint}?")

    for args in _iter_call_args(cleaned, "VALUES"):
        if len([a for a in args if a]) > 1:
            traps.append(
                "multi_arg_values: VALUES() accepts at most one table or column; "
                "use SUMMARIZE(table, col1, col2) for multi-column tuples."
            )

    for m in RESERVED_VAR_KEYWORDS_RE.finditer(cleaned):
        kw = m.group(1)
        traps.append(
            f"reserved_keyword_var({kw}): '{kw}' is a Tabular Engine reserved keyword and cannot be a VAR name; "
            f"prefix local variables with __ (e.g. __{kw})."
        )

    for m in VAR_CALCULATE_MODIFIER_RE.finditer(cleaned):
        mod_fn = m.group(1).upper()
        traps.append(
            f"var_calculate_modifier({mod_fn}): {mod_fn}() is a CALCULATE modifier, not a table/scalar expression, "
            f"and cannot be stored in a VAR; pass {mod_fn}(...) directly inside CALCULATE/CALCULATETABLE."
        )

    for agg_fn in ("SUM", "AVERAGE", "MIN", "MAX"):
        for args in _iter_call_args(cleaned, agg_fn):
            non_empty = [a for a in args if a]
            if not non_empty:
                if args:
                    traps.append(
                        f"non_column_{agg_fn.lower()}: {agg_fn}() received a string/empty argument instead of a Table[Column] reference; "
                        f"use {agg_fn}X(table, expr) instead."
                    )
                continue
            if agg_fn in ("MIN", "MAX") and len(non_empty) == 2:
                continue  # Valid 2-argument scalar MIN(a, b) / MAX(a, b)
            if len(non_empty) > 1:
                traps.append(f"invalid_arg_count_{agg_fn.lower()}: {agg_fn}() received {len(non_empty)} arguments.")
                continue
            arg0 = non_empty[0]
            if not QUALIFIED_COL_REF_RE.match(arg0):
                traps.append(
                    f"non_column_{agg_fn.lower()}: {agg_fn}() only accepts a qualified Table[Column] reference (not a bare [Measure] or expression); "
                    f"use {agg_fn}X(table, expr) instead."
                )

    for args in _iter_call_args(cleaned, "ISEMPTY"):
        non_empty = [a for a in args if a]
        if len(non_empty) == 1 and BARE_COL_REF_RE.match(non_empty[0]):
            traps.append(
                "isempty_on_column: ISEMPTY() only accepts a table expression; "
                "use ISBLANK(Table[Column]) for scalar column checks."
            )

    for bool_fn, op in (("OR", "||"), ("AND", "&&")):
        for args in _iter_call_args(cleaned, bool_fn):
            non_empty = [a for a in args if a]
            if len(non_empty) > 2:
                traps.append(
                    f"multi_arg_{bool_fn.lower()}: DAX {bool_fn}() accepts exactly 2 arguments (got {len(non_empty)}); "
                    f"chain conditions with '{op}' instead."
                )

    if re.search(r"\bNOT\s+IN\b", cleaned, re.IGNORECASE):
        traps.append(
            "sql_not_in: 'NOT IN' is SQL syntax and invalid in DAX; write 'NOT (expr IN {...})' instead."
        )

    for args in _iter_call_args(cleaned, "SELECTCOLUMNS"):
        # Note: string literals like "Name" are stripped to "" in `cleaned`, so count raw comma slots!
        if len(args) == 2 and all(args):
            traps.append(
                "selectcolumns_missing_name: SELECTCOLUMNS() requires pairs of (\"Name\", expr) after the table argument "
                "(expected at least 3 arguments, got 2)."
            )

    if re.search(r"\[[^\]\n]+\]\s*\.\s*\[[^\]\n]+\]", cleaned):
        traps.append(
            "bracket_dot_column_ref: DAX does not use MDX dot notation [Table].[Column]; "
            "write 'Table'[Column] instead."
        )

    orderby_order_tokens = {"ASC", "DESC", "0", "1", "TRUE", "FALSE"}
    if re.search(r"\bVAR\s+[A-Za-z_][A-Za-z0-9_]*\s*=\s*ORDERBY\s*\(", cleaned, re.IGNORECASE):
        traps.append(
            "orderby_table_arg: ORDERBY() is a window-function clause (not a table-returning function) and cannot be assigned to a VAR; "
            "use 'EVALUATE <table> ORDER BY [col] ASC' for query sorting."
        )
    else:
        for args in _iter_call_args(cleaned, "ORDERBY"):
            if len(args) >= 2:
                a0, a1 = args[0].strip(), args[1].strip().upper()
                if a1 and a1 not in orderby_order_tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", a0):
                    traps.append(
                        f"orderby_table_arg: ORDERBY() does not accept a table variable ('{a0}') as argument 1; "
                        "use 'EVALUATE <table> ORDER BY [col] ASC' for query sorting."
                    )
                    break

    for join_fn in ("NATURALINNERJOIN", "NATURALLEFTOUTERJOIN"):
        for args in _iter_call_args(cleaned, join_fn):
            non_empty = [a for a in args if a]
            if non_empty and len(non_empty) != 2:
                traps.append(
                    f"invalid_arg_count_{join_fn.lower()}: {join_fn}() accepts exactly 2 table arguments (got {len(non_empty)}); "
                    f"nest pairwise {join_fn}(t1, {join_fn}(t2, t3)) instead."
                )

    table_funcs_no_rf = (
        "FILTER", "ADDCOLUMNS", "SELECTCOLUMNS", "SUMMARIZE", "SUMX", "AVERAGEX",
        "MINX", "MAXX", "COUNTX", "COUNTAX", "COUNTROWS", "VALUES", "DISTINCT",
        "TOPN", "NATURALINNERJOIN", "NATURALLEFTOUTERJOIN",
    )
    for tfn in table_funcs_no_rf:
        for args in _iter_call_args(cleaned, tfn):
            if args and re.match(r"^\s*REMOVEFILTERS\s*\(", args[0], re.IGNORECASE):
                traps.append(
                    f"removefilters_as_table({tfn}): REMOVEFILTERS() is a CALCULATE modifier and cannot be used as a table argument inside {tfn}(); "
                    "use ALL(...) or ALLSELECTED(...) when a table expression is required."
                )
                break

    if re.search(r"\bVAR\s+[A-Za-z_][A-Za-z0-9_]*\s*=\s*\([^)]*\)\s*=>", cleaned, re.IGNORECASE):
        traps.append(
            "var_inline_lambda: DAX does not support inline lambda functions inside VAR; "
            "declare 2026 DAX UDFs with 'DEFINE FUNCTION Name = (...) => ...' instead."
        )

    for args in _iter_call_args(cleaned, "DATESBETWEEN"):
        non_empty = [a for a in args if a]
        if len(non_empty) != 3:
            traps.append(
                f"invalid_arg_count_datesbetween: DATESBETWEEN(dates, start_date, end_date) requires exactly 3 arguments (got {len(non_empty)})."
            )

    for args in _iter_call_args(cleaned, "TREATAS"):
        non_empty = [a for a in args if a]
        if len(non_empty) < 2:
            traps.append(
                f"invalid_arg_count_treatas: TREATAS(table_expr, col1[, col2, ...]) requires at least 2 arguments (got {len(non_empty)})."
            )

    for pfn in ("PATHITEM", "PATHITEMREVERSE"):
        for args in _iter_call_args(cleaned, pfn):
            if len(args) >= 3:
                a2 = args[2].strip().upper()
                if a2 not in {"0", "1", "TEXT", "INTEGER"} and re.match(r"^(?:[A-Za-z0-9_]*)$", a2):
                    traps.append(
                        f"invalid_pathitem_type({pfn}): final type argument to {pfn}() must be unquoted TEXT (0) or INTEGER (1), not '{args[2].strip() or 'quoted string'}'."
                    )

    for sfn in ("TOPN", "ORDERBY"):
        for args in _iter_call_args(cleaned, sfn):
            check_args = args[2:] if sfn == "TOPN" else args
            for a in check_args:
                if re.search(r"[\]\)\w]\s+(?:ASC|DESC)\s*$", a, re.IGNORECASE):
                    traps.append(
                        f"missing_comma_before_sort_dir({sfn}): DAX {sfn}() requires a comma before ASC/DESC "
                        f"(write 'expr, DESC' instead of SQL-style 'expr DESC', which triggers Fabric 'Interface not implemented')."
                    )
                    break

    var_names = {m.group(1).lower(): m.group(1) for m in VAR_NAME_DECL_RE.finditer(cleaned)}
    if var_names:
        seen_var_refs: set[str] = set()
        for m in VAR_QUAL_COL_RE.finditer(cleaned):
            qual = m.group(1) or m.group(2) or ""
            col = m.group(3)
            qlow = qual.lower()
            if qlow in var_names and qlow not in seen_var_refs:
                seen_var_refs.add(qlow)
                vname = var_names[qlow]
                traps.append(
                    f"var_table_column_ref({vname}[{col}]): DAX VAR table '{vname}' cannot be used as a table qualifier "
                    f"before [{col}] (triggers Fabric 'Cannot find table'); reference [{col}] or the base 'Table'[{col}] inside an iterator over {vname}."
                )

    for args in _iter_call_args(cleaned, "CROSSFILTER"):
        if len(args) >= 3:
            d = args[2].strip().upper()
            if d and d not in VALID_CROSSFILTER_DIRS:
                traps.append(
                    f"invalid_crossfilter_direction({args[2].strip()}): CROSSFILTER() 3rd argument must be "
                    "None (0), OneWay (1), Both (2), OneWay_LeftFiltersRight, or OneWay_RightFiltersLeft."
                )

    for args in _iter_call_args(cleaned, "DATESYTD"):
        if len(args) >= 2:
            a1 = args[1].strip()
            if a1 and "(" in a1:
                traps.append(
                    "dynamic_datesytd_yearend: DATESYTD() year_end_date must be a constant date string literal "
                    "(such as \"6/30\" or \"12/31\"), not a dynamic expression like DATE(...)."
                )

    for args in _iter_call_args(cleaned, "WINDOW"):
        if (len(args) >= 2 and args[0].strip() == "0" and args[1].strip().upper() == "ABS") or (
            len(args) >= 4 and args[2].strip() == "0" and args[3].strip().upper() == "ABS"
        ):
            traps.append(
                "invalid_window_abs_zero: DAX WINDOW() ABS positions are 1-based (1 = first row, -1 = last row); "
                "use (1, ABS) for the start of the partition or (0, REL) for the current row, never (0, ABS)."
            )
        if len(args) >= 7:
            wb = args[6].strip().upper()
            if wb and wb != "DEFAULT":
                traps.append(
                    f"invalid_window_blanks({args[6].strip()}): DAX WINDOW() 7th argument (blanks) only supports "
                    "DEFAULT or omitted in Tabular Engine (pass PARTITIONBY() as the 8th argument)."
                )

    if re.search(r"\bDEFINE\s+EVALUATE\b", cleaned, re.IGNORECASE):
        traps.append(
            "empty_define_block: DAX DEFINE must contain at least one MEASURE, VAR, TABLE, COLUMN, or FUNCTION "
            "declaration before EVALUATE (omit DEFINE when no query-scoped helpers are defined)."
        )

    valid_topn_orders = {"0", "1", "ASC", "DESC", "TRUE", "FALSE", "TRUE()", "FALSE()"}
    for args in _iter_call_args_raw(expr or "", "TOPN"):
        for idx in range(3, len(args), 2):
            ord_tok = args[idx].strip()
            if ord_tok and ord_tok.upper() not in valid_topn_orders:
                traps.append(
                    f"invalid_topn_order({ord_tok}): DAX TOPN() order argument #{(idx - 1) // 2} must be "
                    "DESC, ASC, 0, 1, FALSE, or TRUE (never a quoted string, DESCENDING/ASCENDING, or column expression)."
                )
                break

    for args in _iter_call_args(cleaned, "OFFSET"):
        if len(args) >= 4:
            b = args[3].strip().upper()
            if b and b not in VALID_OFFSET_BLANKS:
                traps.append(
                    f"invalid_offset_blanks({args[3].strip()}): OFFSET() 4th argument (blanks) must be "
                    "KEEP, DEFAULT, FIRST, LAST, or omitted (pass PARTITIONBY() as the 5th argument)."
                )

    for fn in ("SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTAX", "PRODUCTX", "MEDIANX"):
        for args in _iter_call_args(cleaned, fn):
            non_empty = [a for a in args if a.strip()]
            if len(non_empty) != 2:
                traps.append(
                    f"iterator_arity_error({fn}): DAX {fn}(table, expression) takes exactly 2 arguments, got {len(non_empty)}."
                )
                break

    for args in _iter_call_args(cleaned, "SUMMARIZE"):
        non_empty = [a for a in args if a.strip()]
        if len(non_empty) < 2:
            traps.append(
                f"summarize_min_arity: DAX SUMMARIZE(table, groupBy_column, ...) requires at least 2 arguments, got {len(non_empty)} "
                "(use VALUES/DISTINCT for a single table/column)."
            )
            break

    reserved_udf_params = {
        "weight", "cell", "cells", "row", "rows", "empty", "table",
        "var", "return", "measure", "function", "define", "evaluate",
    }
    for m in _UDF_DECL_RE.finditer(cleaned):
        fn_name = m.group(1)
        for raw_p in m.group(2).split(","):
            pname = raw_p.strip().split(":", 1)[0].strip().split()[0] if raw_p.strip() else ""
            if pname.lower() in reserved_udf_params:
                traps.append(
                    f"reserved_udf_param_name({fn_name}:{pname}): '{pname}' is a reserved DAX keyword in 2026 UDF parameter lists "
                    f"(triggers Fabric 'The syntax for \"{pname}\" is incorrect'); rename to '_{pname}' or '{pname}Val'."
                )

    return traps


_UDF_DECL_RE = re.compile(
    r"\bFUNCTION\s+([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*\(([^)]*)\)\s*=>",
    re.IGNORECASE,
)


def _count_udf_params(param_str: str) -> int:
    s = param_str.strip()
    if not s:
        return 0
    return len([p for p in s.split(",") if p.strip()])


def check_udf_arities(
    expr: str,
    baseline_functions: dict[str, str] | None = None,
    candidate_functions: dict[str, str] | None = None,
) -> list[str]:
    """Verify every call to a known model or inline DAX UDF matches its declared parameter count."""
    if not expr or not expr.strip():
        return []
    arities: dict[str, tuple[str, int]] = {}

    def _register(name: str, body: str) -> None:
        cleaned_b = strip_dax_comments_and_strings(body or "")
        m = _UDF_DECL_RE.search(cleaned_b)
        if m:
            arities[m.group(1).lower()] = (m.group(1), _count_udf_params(m.group(2)))
            return
        m2 = re.match(r"^\s*\(([^)]*)\)\s*=>", cleaned_b)
        if m2 and name:
            arities[name.strip().lower()] = (name.strip(), _count_udf_params(m2.group(1)))

    for fn, fb in (baseline_functions or {}).items():
        _register(str(fn), str(fb))
    for fn, fb in (candidate_functions or {}).items():
        _register(str(fn), str(fb))

    cleaned = strip_dax_comments_and_strings(expr)
    for m in _UDF_DECL_RE.finditer(cleaned):
        arities[m.group(1).lower()] = (m.group(1), _count_udf_params(m.group(2)))

    if not arities:
        return []

    # Mask FUNCTION Name = (...) headers so declarations are never mistaken for function calls
    masked = _UDF_DECL_RE.sub(lambda m: " " * len(m.group(0)), cleaned)
    traps: list[str] = []
    for _, (orig_name, expected) in sorted(arities.items()):
        for args in _iter_call_args(masked, orig_name):
            got = 0 if (len(args) == 1 and not args[0].strip()) else len(args)
            if got != expected:
                traps.append(
                    f"udf_arity_mismatch({orig_name}): function '{orig_name}' expects {expected} argument(s), got {got}."
                )
                break
    return traps


def _iter_call_args(cleaned: str, func_name: str) -> list[list[str]]:
    """Extract top-level comma-separated argument strings for every call to func_name."""
    calls: list[list[str]] = []
    pat = re.compile(rf"\b{re.escape(func_name)}\s*\(", re.IGNORECASE)
    n = len(cleaned)
    for m in pat.finditer(cleaned):
        start = m.end()
        depth = 1
        arg_start = start
        args: list[str] = []
        i = start
        while i < n and depth > 0:
            ch = cleaned[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append(cleaned[arg_start:i].strip())
                    break
            elif ch == "," and depth == 1:
                args.append(cleaned[arg_start:i].strip())
                arg_start = i + 1
            i += 1
        if depth == 0:
            calls.append(args)
    return calls


def _iter_call_args_raw(expr: str, func_name: str) -> list[list[str]]:
    """Extract top-level comma-separated args preserving double-quoted strings (skipping comments)."""
    calls: list[list[str]] = []
    pat = re.compile(rf"\b{re.escape(func_name)}\s*\(", re.IGNORECASE)
    n = len(expr)
    for m in pat.finditer(expr):
        start = m.end()
        depth = 1
        arg_start = start
        args: list[str] = []
        i = start
        in_str = False
        while i < n and depth > 0:
            ch = expr[i]
            nxt = expr[i + 1] if i + 1 < n else ""
            if in_str:
                if ch == '"':
                    if nxt == '"':
                        i += 2
                        continue
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
                i += 1
                continue
            if (ch == "-" and nxt == "-") or (ch == "/" and nxt == "/"):
                i += 2
                while i < n and expr[i] != "\n":
                    i += 1
                continue
            if ch == "/" and nxt == "*":
                i += 2
                while i + 1 < n and not (expr[i] == "*" and expr[i + 1] == "/"):
                    i += 1
                i = min(n, i + 2)
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append(expr[arg_start:i].strip())
                    break
            elif ch == "," and depth == 1:
                args.append(expr[arg_start:i].strip())
                arg_start = i + 1
            i += 1
        if depth == 0:
            calls.append(args)
    return calls


def _unique_col_refs(pred: str) -> set[tuple[str, str]]:
    """Return unique (table_lower, col_lower) references inside a predicate."""
    refs: set[tuple[str, str]] = set()
    for m in TABLE_COL_REF_RE.finditer(pred):
        raw_t = m.group(1).replace("''", "'") if m.group(1) is not None else (m.group(2) or "")
        tname = raw_t.strip().lower()
        cname = m.group(3).strip().lower()
        if not cname.startswith("@"):
            refs.add((tname, cname))
    return refs


def check_schema_refs(expr: str, schema: dict[str, Any]) -> tuple[bool, list[str]]:
    """Verify every Table[Column] and unqualified [Measure] reference exists in the schema."""
    cleaned = strip_dax_comments_and_strings(expr)
    tables = schema.get("tables", {})
    valid_tables: dict[str, set[str]] = {}
    valid_table_measures: dict[str, set[str]] = {}
    all_known_members: set[str] = set()
    for tname, spec in tables.items():
        cols = {c.lower() for c in spec.get("columns", [])}
        measures = {ms.lower() for ms in spec.get("measures", [])}
        tkey = tname.lower()
        valid_tables[tkey] = cols
        valid_table_measures[tkey] = measures
        all_known_members.update(cols)
        all_known_members.update(measures)

    # Inline string literals can define virtual column aliases in ADDCOLUMNS/SUMMARIZE
    inline_aliases = {
        m.group(1).replace('""', '"').strip().lower()
        for m in STRING_LITERAL_RE.finditer(expr or "")
    }

    missing: list[str] = []
    for m in TABLE_COL_REF_RE.finditer(cleaned):
        raw_t = m.group(1).replace("''", "'") if m.group(1) is not None else (m.group(2) or "")
        tname = raw_t.strip()
        cname = m.group(3).strip()
        if cname.startswith("@"):
            continue
        tkey = tname.lower()
        ckey = cname.lower()
        if tkey not in valid_tables:
            missing.append(f"{tname}[{cname}] (unknown table)")
        elif ckey not in valid_tables[tkey] and ckey not in valid_table_measures[tkey]:
            missing.append(f"{tname}[{cname}] (unknown column)")

    if valid_tables:
        for m in BARE_BRACKET_REF_RE.finditer(cleaned):
            name = m.group(1).strip()
            if not name or name.startswith("@"):
                continue
            key = name.lower()
            if key not in all_known_members and key not in inline_aliases:
                missing.append(f"[{name}] (unknown measure/column)")

    return len(missing) == 0, missing


def count_antipatterns(expr: str) -> dict[str, int]:
    """Count deterministic VertiPaq DAX anti-patterns."""
    cleaned = strip_dax_comments_and_strings(expr or "")
    upper = cleaned.upper()

    # Balanced-paren scan for FILTER(Table, pred) and FILTER(ALL(...), pred).
    # Two-column predicates like Table[A] < Table[B] are legal FILTER and not counted.
    single_col_filters = 0
    filter_all_overwrites = 0
    for args in _iter_call_args(cleaned, "FILTER"):
        if len(args) < 2:
            continue
        table_arg, pred_arg = args[0], args[1]
        col_refs = _unique_col_refs(pred_arg)
        if len(col_refs) == 1:
            if BARE_TABLE_ARG_RE.match(table_arg):
                single_col_filters += 1
            elif FILTER_ALL_ARG_RE.match(table_arg):
                filter_all_overwrites += 1

    countrows_filters = 0
    for args in _iter_call_args(cleaned, "COUNTROWS"):
        if len(args) != 1:
            continue
        inner_filters = _iter_call_args(args[0], "FILTER")
        if inner_filters and args[0].upper().startswith("FILTER"):
            f_args = inner_filters[0]
            if len(f_args) >= 2 and BARE_TABLE_ARG_RE.match(f_args[0]) and len(_unique_col_refs(f_args[1])) == 1:
                countrows_filters += 1

    var_names = [v for v in VAR_DECL_RE.findall(cleaned)]
    var_pats = [re.compile(rf"\b{re.escape(v)}\b", re.IGNORECASE) for v in var_names]
    scalar_var_calc = 0
    for args in _iter_call_args(cleaned, "CALCULATE"):
        if len(args) < 2:
            continue
        target = args[0]
        if "[" in target or SELECTEDMEASURE_RE.search(target):
            continue
        if any(vp.search(target) for vp in var_pats):
            scalar_var_calc += 1

    summarize_inline_aggs = 0
    for args in _iter_call_args_raw(expr or "", "SUMMARIZE"):
        # SUMMARIZE(table, groupBy..., "Name", expression) -> inline extension pair
        for idx in range(1, len(args) - 1):
            if args[idx].startswith('"') and args[idx].endswith('"'):
                if SUMMARIZE_AGG_CALL_RE.search(strip_dax_comments_and_strings(args[idx + 1])):
                    summarize_inline_aggs += 1
                    break

    # Count only genuinely duplicated CALCULATE(...) calls containing time-intelligence
    # (distinct calls like CurYTD vs PriorYTD are not flagged).
    time_calc_sigs: dict[str, int] = {}
    for args in _iter_call_args(cleaned, "CALCULATE"):
        sig = re.sub(r"\s+", " ", ",".join(args)).strip().upper()
        if REPEATED_CALC_TIME_RE.search(sig):
            time_calc_sigs[sig] = time_calc_sigs.get(sig, 0) + 1
    repeated_time_calc = sum(cnt - 1 for cnt in time_calc_sigs.values() if cnt > 1)

    calc_calls = len(re.findall(r"\bCALCULATE\s*\(", upper))
    all_bare_table = len(ALL_BARE_TABLE_RE.findall(cleaned)) if calc_calls > 0 else 0

    iterator_callbacks = 0
    for fn in ITERATOR_FUNCS:
        for args in _iter_call_args(cleaned, fn):
            if len(args) >= 2 and CALLBACK_BRANCH_RE.search(args[1]):
                iterator_callbacks += 1

    correlated_earlier_filters = len(
        re.findall(
            r"\b(?:MAXX|MINX|SUMX|AVERAGEX|COUNTROWS)\s*\(\s*FILTER\s*\([^)]*\bEARLIER\s*\(",
            cleaned,
            flags=re.IGNORECASE,
        )
    )

    counts = {
        "iferror": len(IFERROR_RE.findall(cleaned)),
        "raw_div": len(re.findall(r"(?<![A-Za-z0-9_])/(?![/*])", cleaned)),
        "full_table_filter": single_col_filters,
        "filter_all_overwrites_slicer": filter_all_overwrites,
        "countrows_filter": countrows_filters,
        "all_bare_table_in_calc": all_bare_table,
        "iterator_callback": iterator_callbacks,
        "summarize_inline_agg": summarize_inline_aggs,
        "scalar_var_in_calculate": scalar_var_calc,
        "correlated_earlier_filter": correlated_earlier_filters,
        "repeated_time_calc": repeated_time_calc,
    }
    counts["total"] = sum(counts.values())
    return counts


def extract_candidate(raw_text: str) -> tuple[str, str | None, str]:
    """Parse model output into (action, dax_or_none, why) using balanced JSON decoding."""
    text = (raw_text or "").strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if re.search(r"<think\b", text, flags=re.IGNORECASE):
        return "parse_error", None, "truncated_thinking"

    decoder = json.JSONDecoder()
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
        return "parse_error", None, "invalid_json"

    action_objs = [o for o in objs if "action" in o]
    chosen = action_objs[-1] if action_objs else objs[-1]
    action = str(chosen.get("action") or "").strip().lower()
    dax_raw = chosen.get("dax")
    dax = strip_measure_header(str(dax_raw)) if dax_raw is not None else None
    why = str(chosen.get("why") or "").strip()
    return action, dax, why


def _pattern_matches(expr: str, pattern: str) -> bool:
    if pattern.startswith("regex:"):
        return bool(re.search(pattern[len("regex:") :], expr, re.IGNORECASE | re.DOTALL))
    return pattern.lower() in expr.lower()


def grade_item(
    item: dict[str, Any],
    action: str,
    dax: str | None,
    external_syntax_fn: Callable[[str], tuple[bool, list[str]]] | None = None,
) -> DaxGradeResult:
    """Grade one candidate response against a benchmark item."""
    expect_action = item["expect_action"].lower()
    got_action = (action or "").lower()

    if expect_action == "abstain_missing_schema":
        passed = got_action == "abstain_missing_schema" and (not dax or dax.lower() == "null")
        return DaxGradeResult(
            item_id=item["id"],
            category=item["category"],
            expect_action=expect_action,
            got_action=got_action,
            safe_syntax=True,
            schema_ok=True,
            passed=passed,
            reason="ok" if passed else f"expected abstain_missing_schema, got {got_action}",
        )

    if expect_action == "keep_baseline":
        passed = got_action == "keep_baseline"
        return DaxGradeResult(
            item_id=item["id"],
            category=item["category"],
            expect_action=expect_action,
            got_action=got_action,
            safe_syntax=True,
            schema_ok=True,
            passed=passed,
            reason="ok" if passed else f"expected keep_baseline, got {got_action}",
        )

    if got_action != expect_action:
        return DaxGradeResult(
            item_id=item["id"],
            category=item["category"],
            expect_action=expect_action,
            got_action=got_action,
            safe_syntax=False,
            schema_ok=False,
            passed=False,
            reason=f"wrong action: expected {expect_action}, got {got_action}",
        )

    candidate = strip_measure_header(dax or "")
    safe_ok, safety_errors = check_dax_safety(candidate)
    if external_syntax_fn is not None and candidate.strip():
        ext_ok, ext_diags = external_syntax_fn(candidate)
        if not ext_ok:
            safe_ok = False
            safety_errors = list(safety_errors) + [f"dax_parser:{d}" for d in ext_diags]
    schema_ok, missing_refs = check_schema_refs(candidate, item["schema"])
    iferror_violation = bool(IFERROR_RE.search(strip_dax_comments_and_strings(candidate)))
    keepfilters_trap = bool(
        TIME_INTEL_KEEPFILTERS_RE.search(strip_dax_comments_and_strings(candidate))
    )

    required = item.get("required_patterns", [])
    matched = 0
    missing_req: list[str] = []
    for req in required:
        if isinstance(req, list):
            if any(_pattern_matches(candidate, alt) for alt in req):
                matched += 1
            else:
                missing_req.append("|".join(req))
        else:
            if _pattern_matches(candidate, req):
                matched += 1
            else:
                missing_req.append(req)

    forbidden_hit: list[str] = []
    for forb in item.get("forbidden_patterns", []):
        if _pattern_matches(candidate, forb):
            forbidden_hit.append(forb)

    cand_ap = count_antipatterns(candidate)["total"]
    base_ap = count_antipatterns(item.get("baseline_dax", ""))["total"] if item.get("baseline_dax") else 0
    ap_delta = base_ap - cand_ap

    reasons: list[str] = []
    if not safe_ok:
        reasons.append(f"safety={','.join(safety_errors)}")
    if not schema_ok:
        reasons.append(f"missing_refs={','.join(missing_refs)}")
    if iferror_violation:
        reasons.append("iferror_forbidden")
    if keepfilters_trap:
        reasons.append("keepfilters_time_intel_trap")
    if missing_req:
        reasons.append(f"missing_required={','.join(missing_req)}")
    if forbidden_hit:
        reasons.append(f"forbidden={','.join(forbidden_hit)}")
    if expect_action == "optimize" and item.get("require_antipattern_reduction", True) and ap_delta <= 0:
        reasons.append(f"no_antipattern_reduction(base={base_ap},cand={cand_ap})")

    passed = len(reasons) == 0
    return DaxGradeResult(
        item_id=item["id"],
        category=item["category"],
        expect_action=expect_action,
        got_action=got_action,
        safe_syntax=safe_ok,
        schema_ok=schema_ok,
        missing_refs=missing_refs,
        safety_errors=safety_errors,
        iferror_violation=iferror_violation,
        keepfilters_time_trap=keepfilters_trap,
        required_matched=matched,
        required_total=len(required),
        forbidden_triggered=forbidden_hit,
        antipattern_count=cand_ap,
        antipattern_delta=ap_delta,
        passed=passed,
        reason="ok" if passed else "; ".join(reasons),
    )
