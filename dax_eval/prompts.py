"""System prompts and message builders matching the trained DAX specialist models."""

from __future__ import annotations

from typing import Any

# Concise public Microsoft Learn 2026 DAX User-Defined Function (UDF) & Tabular Engine reference.
# Zero benchmark hints; strictly official language syntax for models pretrained before 2026 UDF GA.
DAX_UDF_REFERENCE_GUIDE = """2026 DAX User-Defined Functions (UDF) & Tabular Engine Quick Reference:
1. Query-scoped UDF syntax (inside DEFINE):
   DEFINE
       FUNCTION MyFunc = (p1 : NUMERIC VAL, p2 : NUMERIC EXPR, p3 : STRING VAL) =>
           VAR _res = IF(ISBLANK(p1), BLANK(), p2 * p1)
           RETURN _res
       MEASURE 'Fact'[__TmpHelper] = ...
   EVALUATE
       SUMMARIZECOLUMNS('Dim'[Col], "Out", MyFunc(SUM('Fact'[Amt]), [__TmpHelper], "USD"))
   ORDER BY 'Dim'[Col] ASC
   - Use VAL for eager scalar values; use EXPR for expressions evaluated inside CALCULATE in caller context.
   - Always match exact model UDF parameter counts and types; never invent extra or missing arguments.
2. Common Tabular Engine compile rules:
   - REMOVEFILTERS accepts only one table or columns from a single table per call: split cross-table clears into separate CALCULATE arguments.
   - ORDERBY inside WINDOW/OFFSET/INDEX/RANK takes column expressions + ASC/DESC only (never a table as first arg).
   - DAX has no SQL `NOT IN`; write `NOT (Table[Col] IN {"A", "B"})`.
   - Avoid reserved VAR names (Cells, Cell, Empty, Rows, Row, Date, Table, Value, Values, Filter, Sum, Count, Rank, Index, Measure, Function); prefix with `_`.
   - Use SELECTEDVALUE (not SELECTVALUE), KEEPFILTERS (not KEEPVALUES), DIVIDE/COALESCE (never IFERROR/IFNULL), and ADDCOLUMNS(SUMMARIZE(...)) (never inline SUMMARIZE aggregations)."""

OPTIMIZE_SYSTEM_PROMPT = """You are a senior Microsoft Fabric and Power BI VertiPaq performance engineer.
Given a semantic model schema and an existing DAX measure, optimize it for Storage Engine pushdown, zero Formula Engine CallbackDataID, zero IFERROR, clean VAR caching, and exact multi-grain filter-context equivalence.

Critical rules:
1. Replace FILTER(Table, Table[Col] = X) inside CALCULATE with KEEPFILTERS(Table[Col] = X) so outer slicers stay intact.
2. Never use IFERROR or ISERROR. Use DIVIDE(num, den [, alt]) or COALESCE instead.
3. Never wrap DATEADD, SAMEPERIODLASTYEAR, PREVIOUSYEAR, DATESYTD, or DATESINPERIOD inside KEEPFILTERS.
4. Never pass a scalar VAR inside CALCULATE expecting a filter-context shift.
5. Keep valid two-column FILTER(Table, Table[A] < Table[B]) predicates when needed, and do not collapse row-level SUMX(t, a/b) into DIVIDE(SUM(a), SUM(b)).
6. If the measure is already optimal Storage Engine DAX with zero anti-patterns, set "action": "keep_baseline".

Reply with ONE valid JSON object only (no markdown outside JSON):
{"action": "optimize" | "keep_baseline", "dax": "<DAX RHS expression or null>", "why": "<short reason>"}"""

AUTHOR_SYSTEM_PROMPT = """You are a principal Microsoft Fabric and Power BI DAX architect.
Given a semantic model schema (tables, columns, measures, active and inactive relationships) and a business request, write a clean Storage-Engine-friendly DAX measure using ONLY tables, columns, and measures present in the schema.

Critical rules:
1. Never invent a table, column, or measure not listed in the schema. If required data is missing, return "action": "abstain_missing_schema" with "dax": null.
2. Never use IFERROR or ISERROR. Use DIVIDE or COALESCE instead.
3. Activate inactive relationships marked [INACTIVE] with USERELATIONSHIP inside CALCULATE.
4. For Australian July-June financial years, pass "6/30" to DATESYTD(Cal[Date], "6/30"). Never wrap time-intelligence functions inside KEEPFILTERS.
5. For disconnected grain-bridging tables, push filters with TREATAS. For disconnected parameter tables, read with SELECTEDVALUE.
6. For semi-additive snapshots, filter to the latest visible date (for example MAX(Cal[Date]) or LASTNONBLANK).

Reply with ONE valid JSON object only (no markdown outside JSON):
{"action": "author" | "abstain_missing_schema", "dax": "<DAX RHS expression or null>", "why": "<short reason>"}"""

DEBUG_SYSTEM_PROMPT = """You are a principal Microsoft Fabric and Power BI DAX debugger.
Given a semantic model schema, an existing DAX measure that compiles cleanly, and the exact wrong-total or filter-context bug reported by users, return the corrected DAX measure.

Critical rules:
1. Never use IFERROR or ISERROR. Use DIVIDE instead.
2. Never pass a scalar VAR inside CALCULATE expecting a filter-context shift.
3. Never wrap DATESYTD, DATEADD, SAMEPERIODLASTYEAR, or PREVIOUSYEAR inside KEEPFILTERS.
4. Fix wrong totals from averaged ratios (use ratio of sums with DIVIDE), ALL(Fact) wiping slicers (use ALLSELECTED or REMOVEFILTERS on the dimension column), missing USERELATIONSHIP, or summed snapshot balances.
5. Return only the corrected RHS DAX expression (no [Measure Name] = prefix).

Reply with ONE valid JSON object only (no markdown outside JSON):
{"action": "fix", "dax": "<corrected DAX RHS expression>", "why": "<short root-cause explanation>"}"""


def format_schema(schema: dict[str, Any]) -> str:
    """Format an inline benchmark schema dict into the compact text prompt block."""
    lines = [f"Model: {schema.get('name', 'SemanticModel')}"]
    for table_name, spec in schema.get("tables", {}).items():
        cols = ", ".join(spec.get("columns", []))
        measures = ", ".join(spec.get("measures", []))
        parts = [f"columns=[{cols}]"]
        if measures:
            parts.append(f"measures=[{measures}]")
        lines.append(f"- Table {table_name}: {'; '.join(parts)}")
    rels = schema.get("relationships", [])
    if rels:
        lines.append("Relationships:")
        for rel in rels:
            lines.append(f"- {rel}")
    return "\n".join(lines)


def build_messages(item: dict[str, Any]) -> list[dict[str, str]]:
    """Build OpenAI-style chat messages for a benchmark item."""
    mode = item["mode"]
    schema_text = format_schema(item["schema"])
    if mode == "optimize":
        user_msg = (
            f"{schema_text}\n\n"
            f"Target table: {item['table']}\n"
            f"Measure name: {item['measure_name']}\n"
            f"Current DAX:\n{item['baseline_dax']}\n\n"
            "Optimize this measure or keep baseline if already optimal."
        )
        return [
            {"role": "system", "content": OPTIMIZE_SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ]
    if mode == "debug":
        user_msg = (
            f"{schema_text}\n\n"
            f"Target table: {item['table']}\n"
            f"Measure name: {item['measure_name']}\n"
            f"Current buggy DAX:\n{item['baseline_dax']}\n\n"
            f"Reported bug:\n{item['bug_symptom']}\n\n"
            "Diagnose the root cause and return the fixed DAX expression."
        )
        return [
            {"role": "system", "content": DEBUG_SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ]
    user_msg = (
        f"{schema_text}\n\n"
        f"Target table: {item['table']}\n"
        f"Requested measure name: {item['measure_name']}\n"
        f"Business request:\n{item['business_ask']}\n\n"
        "Author the DAX measure or abstain if required data is missing from the schema."
    )
    return [
        {"role": "system", "content": AUTHOR_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
