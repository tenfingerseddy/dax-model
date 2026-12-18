"""Generate the self-contained open synthetic TMDL Semantic Model for DAX-Bench Hard.

Every table uses inline DAX calculated partitions (DATATABLE / CALENDAR) with zero external
data sources or credentials, so any community user can deploy and refresh it in Power BI Desktop
or Microsoft Fabric in under 5 seconds.

Supports --seed N for deterministic parametric data mutation (anti-contamination held-out runs).
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import random
from typing import Any

DEFAULT_OUT = Path(__file__).resolve().parent / "model"


def _dax_val(val: Any, dtype: str) -> str:
    if val is None:
        return "-999999" if dtype in ("INTEGER", "DOUBLE") else '""'
    if dtype == "STRING":
        escaped = str(val).replace('"', '""')
        return f'"{escaped}"'
    if dtype == "DATETIME":
        return f'"{val}"'
    if dtype == "BOOLEAN":
        return "TRUE" if val else "FALSE"
    return str(val)


def _datatable_dax(cols: list[tuple[str, str]], rows: list[tuple[Any, ...]]) -> str:
    """Build a valid DAX DATATABLE(...) expression with constant literals and proper BLANK() mapping."""
    has_nulls = any(v is None for row in rows for v in row)
    header = ", ".join(f'"{name}", {dtype}' for name, dtype in cols)
    row_strs = []
    for row in rows:
        cells = ", ".join(_dax_val(v, dtype) for v, (_, dtype) in zip(row, cols))
        row_strs.append(f"        {{ {cells} }}")
    body = ",\n".join(row_strs)
    raw = f"DATATABLE(\n    {header},\n    {{\n{body}\n    }}\n)"
    if not has_nulls:
        return raw
    # Map numeric -999999 sentinel to true BLANK() via SELECTCOLUMNS so DATATABLE stays literal-only
    sel_cols = []
    for name, dtype in cols:
        if dtype in ("INTEGER", "DOUBLE") and any(
            row[i] is None for row in rows for i, (cn, _) in enumerate(cols) if cn == name
        ):
            sel_cols.append(f'    "{name}", IF([{name}] = -999999, BLANK(), [{name}])')
        else:
            sel_cols.append(f'    "{name}", [{name}]')
    return f"SELECTCOLUMNS(\n{raw},\n" + ",\n".join(sel_cols) + "\n)"


def _tmdl_data_type(dax_type: str) -> str:
    return {
        "INTEGER": "int64",
        "DOUBLE": "double",
        "STRING": "string",
        "DATETIME": "dateTime",
        "BOOLEAN": "boolean",
    }[dax_type]


def _render_datatable_tmdl(
    table_name: str,
    cols: list[tuple[str, str]],
    rows: list[tuple[Any, ...]],
    *,
    key_col: str | None = None,
    measures: list[tuple[str, str, str]] | None = None,
) -> str:
    lines = [f"table '{table_name}'", ""]
    for cname, dtype in cols:
        lines.append(f"\tcolumn '{cname}'")
        lines.append(f"\t\tdataType: {_tmdl_data_type(dtype)}")
        if dtype == "DATETIME":
            lines.append("\t\tformatString: yyyy-mm-dd")
        if key_col and cname == key_col:
            lines.append("\t\tisKey")
        lines.append(f"\t\tsourceColumn: [{cname}]")
        lines.append("")

    if measures:
        for mname, expr, fmt in measures:
            lines.append(f"\tmeasure '{mname}' =")
            for eline in expr.splitlines():
                lines.append(f"\t\t\t{eline}")
            if fmt:
                lines.append(f"\t\tformatString: {fmt}")
            lines.append("")

    dax = _datatable_dax(cols, rows)
    lines.append(f"\tpartition '{table_name}' = calculated")
    lines.append("\t\tmode: import")
    lines.append("\t\tsource =")
    for dline in dax.splitlines():
        lines.append(f"\t\t\t{dline}")
    lines.append("")
    return "\n".join(lines)


def _render_date_tmdl() -> str:
    return """table 'Date'
\tdataCategory: Time

\tcolumn 'Date'
\t\tdataType: dateTime
\t\tisKey
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [Date]

\tcolumn 'Year'
\t\tdataType: int64
\t\tsourceColumn: [Year]

\tcolumn 'FiscalYear'
\t\tdataType: string
\t\tsourceColumn: [FiscalYear]

\tcolumn 'FiscalQuarter'
\t\tdataType: string
\t\tsourceColumn: [FiscalQuarter]

\tcolumn 'YearMonth'
\t\tdataType: string
\t\tsourceColumn: [YearMonth]

\tcolumn 'MonthNumber'
\t\tdataType: int64
\t\tsourceColumn: [MonthNumber]

\tcolumn 'FiscalMonthOrder'
\t\tdataType: int64
\t\tsourceColumn: [FiscalMonthOrder]

\tcolumn 'IsWorkingDay'
\t\tdataType: boolean
\t\tsourceColumn: [IsWorkingDay]

\tpartition 'Date' = calculated
\t\tmode: import
\t\tsource =
\t\t\tADDCOLUMNS(
\t\t\t    CALENDAR(DATE(2024, 7, 1), DATE(2026, 6, 30)),
\t\t\t    "Year", YEAR([Date]),
\t\t\t    "FiscalYear", "FY" & IF(MONTH([Date]) >= 7, YEAR([Date]) + 1, YEAR([Date])),
\t\t\t    "FiscalQuarter",
\t\t\t        "FY" & RIGHT(IF(MONTH([Date]) >= 7, YEAR([Date]) + 1, YEAR([Date])), 2)
\t\t\t        & " Q" & INT((MOD(MONTH([Date]) + 5, 12)) / 3) + 1,
\t\t\t    "YearMonth", FORMAT([Date], "yyyy-MM"),
\t\t\t    "MonthNumber", MONTH([Date]),
\t\t\t    "FiscalMonthOrder", MOD(MONTH([Date]) + 5, 12) + 1,
\t\t\t    "IsWorkingDay", WEEKDAY([Date], 2) <= 5
\t\t\t)
"""


def _render_time_calc_tmdl() -> str:
    return """table 'Time Calc'

\tcalculationGroup
\t\tprecedence: 20

\t\tcalculationItem 'Current' = SELECTEDMEASURE()

\t\tcalculationItem 'FYTD' =
\t\t\t\tCALCULATE(
\t\t\t\t    SELECTEDMEASURE(),
\t\t\t\t    DATESYTD('Date'[Date], "6/30")
\t\t\t\t)

\t\tcalculationItem 'PY' =
\t\t\t\tCALCULATE(
\t\t\t\t    SELECTEDMEASURE(),
\t\t\t\t    SAMEPERIODLASTYEAR('Date'[Date])
\t\t\t\t)

\t\tcalculationItem 'YoY %' =
\t\t\t\tVAR Cur = SELECTEDMEASURE()
\t\t\t\tVAR Prev = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date]))
\t\t\t\tRETURN DIVIDE(Cur - Prev, Prev)

\t\t\tformatStringDefinition = "0.0%"

\tcolumn 'Time Calculation'
\t\tdataType: string
\t\tsourceColumn: Name
\t\tsortByColumn: Ordinal

\tcolumn 'Ordinal'
\t\tdataType: int64
\t\tisHidden
\t\tsourceColumn: Ordinal
"""


def _render_display_scale_tmdl() -> str:
    return '''table 'Display Scale'

\tcalculationGroup
\t\tprecedence: 10

\t\tcalculationItem 'Actual' = SELECTEDMEASURE()

\t\tcalculationItem 'Thousands' =
\t\t\t\tIF(
\t\t\t\t    ISSELECTEDMEASURE([Gross Margin %], [Order Count]),
\t\t\t\t    SELECTEDMEASURE(),
\t\t\t\t    DIVIDE(SELECTEDMEASURE(), 1000)
\t\t\t\t)

\t\t\tformatStringDefinition = IF(ISSELECTEDMEASURE([Gross Margin %], [Order Count]), SELECTEDMEASUREFORMATSTRING(), "#,0.0""K""")

\tcolumn 'Scale'
\t\tdataType: string
\t\tsourceColumn: Name
\t\tsortByColumn: Ordinal

\tcolumn 'Ordinal'
\t\tdataType: int64
\t\tisHidden
\t\tsourceColumn: Ordinal
'''


def _generate_rows(seed: int = 0) -> dict[str, list[tuple[Any, ...]]]:
    rng = random.Random(42 + seed)
    scale = 1.0 if seed == 0 else round(rng.uniform(0.85, 1.25), 2)

    subcategories = [
        (10, "Laptops", "Hardware", 0.22),
        (20, "Monitors", "Hardware", 0.25),
        (30, "Docks & Cables", "Accessories", 0.35),
        (40, "Managed Support", "Services", 0.45),
    ]

    # Deliberately shared Colors across categories, and deliberate missing combos (e.g. Services has no Black)
    products = [
        (1, "HW-LAP-01", "ProBook 14", 10, "Black", round(900.0 * scale, 2), round(1400.0 * scale, 2)),
        (2, "HW-LAP-02", "UltraSlim 13", 10, "Silver", round(1050.0 * scale, 2), round(1600.0 * scale, 2)),
        (3, "HW-MON-01", "ViewMax 27", 20, "Black", round(280.0 * scale, 2), round(450.0 * scale, 2)),
        (4, "HW-MON-02", "CurvePro 34", 20, "Silver", round(520.0 * scale, 2), round(850.0 * scale, 2)),
        (5, "AC-DOC-01", "ThunderDock", 30, "Black", round(110.0 * scale, 2), round(220.0 * scale, 2)),
        (6, "AC-CAB-01", "FiberLink 2m", 30, "Blue", round(18.0 * scale, 2), round(45.0 * scale, 2)),
        (7, "SV-SUP-01", "Gold SLA", 40, "Blue", round(300.0 * scale, 2), round(750.0 * scale, 2)),
        (8, "SV-SUP-02", "Silver SLA", 40, "Silver", round(180.0 * scale, 2), round(450.0 * scale, 2)),
    ]

    stores = [
        (1, "Sydney Flagship", "NSW", "AUD", "Flagship"),
        (2, "Melbourne Central", "VIC", "AUD", "Flagship"),
        (3, "Brisbane Online", "QLD", "AUD", "Online"),
        (4, "Auckland Harbour", "NZ", "NZD", "Outlet"),
    ]

    customers = [
        (1, "Southern Cross Mining", "Enterprise", "NSW"),
        (2, "Tasman Logistics", "Enterprise", "VIC"),
        (3, "Pacific Health Group", "Enterprise", "QLD"),
        (4, "Kauri Retail NZ", "SMB", "NZ"),
        (5, "Harbour Digital", "SMB", "NSW"),
        (6, "Outback Solar", "Retail", "QLD"),
    ]

    segments = [
        (1, "Strategic"),
        (2, "Cloud"),
        (3, "Public"),
        (4, "Partner"),
    ]

    # Many-to-many bridge: Customers 1 & 2 belong to TWO segments (allocations sum to 1.0)
    if seed == 0:
        w1 = 0.60
        w2 = 0.50
    else:
        w1 = round(rng.uniform(0.25, 0.75), 2)
        w2 = round(rng.uniform(0.25, 0.75), 2)
    bridge = [
        (1, 1, w1),
        (1, 2, round(1.0 - w1, 2)),
        (2, 2, w2),
        (2, 4, round(1.0 - w2, 2)),
        (3, 3, 1.00),
        (4, 1, 1.00),
        (5, 4, 1.00),
        (6, 2, 1.00),
    ]

    # Carefully engineered Sales rows (FY2025 + FY2026, orphan ProductKey=999, cross-FY ShipDate,
    # zero-qty credit row, NULL discounts, NZD across FX rate periods, intentional ties)
    sales_base = [
        # FY2025 (2024-07 .. 2025-06)
        (1001, "2024-07-10", "2024-07-14", 1, 1, 1, 5, 1400.0, 200.0, "Direct"),
        (1002, "2024-07-22", "2024-07-25", 3, 2, 2, 8, 450.0, None, "Partner"),
        (1003, "2024-08-05", "2024-08-09", 5, 4, 4, 10, 220.0, 100.0, "Direct"),
        (1004, "2024-08-18", "2024-08-22", 7, 3, 3, 4, 750.0, None, "Direct"),
        (1005, "2024-09-12", "2024-09-15", 2, 1, 5, 3, 1600.0, 150.0, "Partner"),
        (1006, "2024-10-04", "2024-10-08", 4, 2, 1, 4, 850.0, None, "Direct"),
        (1007, "2024-10-28", "2024-11-03", 6, 4, 4, 20, 45.0, 50.0, "Direct"),
        (1008, "2024-11-15", "2024-11-19", 8, 3, 6, 6, 450.0, None, "Partner"),
        (1009, "2024-12-10", "2024-12-14", 1, 1, 2, 4, 1400.0, 100.0, "Direct"),
        (1010, "2025-01-14", "2025-01-18", 3, 4, 4, 6, 450.0, None, "Direct"),
        (1011, "2025-02-08", "2025-02-12", 5, 2, 5, 12, 220.0, 140.0, "Partner"),
        (1012, "2025-03-19", "2025-03-23", 7, 1, 1, 5, 750.0, None, "Direct"),
        (1013, "2025-04-07", "2025-04-11", 2, 3, 3, 3, 1600.0, 200.0, "Direct"),
        (1014, "2025-05-20", "2025-05-25", 4, 4, 4, 5, 850.0, None, "Direct"),
        # Cross-FY boundary: ordered in FY2025 (June 2025), shipped in FY2026 (July 2025)!
        (1015, "2025-06-27", "2025-07-04", 1, 1, 1, 3, 1400.0, 0.0, "Direct"),
        # Orphan ProductKey=999 in FY2025 -> creates real VertiPaq Unknown/Blank Row in Product!
        (1016, "2025-06-15", "2025-06-18", 999, 2, 2, 2, 500.0, None, "Direct"),
        # FY2026 (2025-07 .. 2026-06)
        (2001, "2025-07-09", "2025-07-12", 1, 1, 1, 6, 1400.0, 250.0, "Direct"),
        (2002, "2025-07-18", "2025-07-22", 3, 2, 2, 10, 450.0, None, "Partner"),
        (2003, "2025-08-03", "2025-08-06", 5, 4, 4, 15, 220.0, 150.0, "Direct"),
        (2004, "2025-08-19", "2025-08-24", 7, 3, 3, 5, 750.0, None, "Direct"),
        # Intentional exact revenue tie with Order 2004 (5*750=3750 vs 5*750=3750 on Product 8/6)
        (2005, "2025-09-10", "2025-09-14", 2, 1, 5, 4, 1600.0, 200.0, "Partner"),
        (2006, "2025-09-28", "2025-10-03", 4, 2, 1, 5, 850.0, None, "Direct"),
        (2007, "2025-10-12", "2025-10-16", 6, 4, 4, 30, 45.0, 50.0, "Direct"),
        (2008, "2025-11-06", "2025-11-11", 8, 3, 6, 8, 450.0, None, "Partner"),
        # Zero-quantity sample/credit order -> genuine 0 Net Sales (distinct from BLANK!)
        (2009, "2025-11-20", "2025-11-22", 6, 3, 6, 0, 45.0, 0.0, "Direct"),
        (2010, "2025-12-08", "2025-12-13", 1, 1, 2, 5, 1400.0, 100.0, "Direct"),
        (2011, "2026-01-15", "2026-01-20", 3, 4, 4, 8, 450.0, None, "Direct"),
        (2012, "2026-02-11", "2026-02-16", 5, 2, 5, 14, 220.0, 180.0, "Partner"),
        (2013, "2026-03-09", "2026-03-14", 7, 1, 1, 6, 750.0, None, "Direct"),
        (2014, "2026-04-14", "2026-04-18", 2, 3, 3, 4, 1600.0, 250.0, "Direct"),
        (2015, "2026-05-19", "2026-05-24", 4, 4, 4, 6, 850.0, None, "Direct"),
        # Orphan ProductKey=999 in FY2026 as well
        (2016, "2026-06-05", "2026-06-09", 999, 1, 1, 3, 600.0, 50.0, "Direct"),
        # Unshipped / cross-boundary late June 2026 order
        (2017, "2026-06-25", "2026-06-30", 8, 2, 2, 4, 450.0, None, "Partner"),
    ]
    sales = []
    for oid, od, sd, pk, sk, ck, qty, up, disc, ch in sales_base:
        if seed == 0:
            sales.append((oid, od, sd, pk, sk, ck, qty, round(up * scale, 2), (round(disc * scale, 2) if disc is not None else None), ch))
        else:
            # Structural parametric mutation: perturb quantities (keeping 0-qty witness intact),
            # independent price/discount jitter so ratios genuinely shift across sealed seeds
            q_new = 0 if qty == 0 else max(1, qty + rng.randint(-2, 3))
            p_new = round(up * rng.uniform(0.88, 1.18), 2)
            d_new = None if disc is None else (0.0 if disc == 0.0 else round(disc * rng.uniform(0.75, 1.30), 2))
            sales.append((oid, od, sd, pk, sk, ck, q_new, p_new, d_new, ch))

    # Semi-additive InventorySnapshot with irregular dates, per-store gaps, and genuine 0 stockout!
    inventory = [
        ("2025-07-15", 1, 1, 25, round(900.0 * scale, 2)),
        ("2025-07-15", 1, 2, 18, round(900.0 * scale, 2)),
        ("2025-07-15", 3, 1, 40, round(280.0 * scale, 2)),
        ("2025-07-15", 5, 4, 60, round(110.0 * scale, 2)),
        ("2025-08-01", 1, 1, 20, round(900.0 * scale, 2)),
        ("2025-08-01", 1, 2, 14, round(900.0 * scale, 2)),
        ("2025-08-01", 3, 1, 35, round(280.0 * scale, 2)),
        ("2025-08-01", 5, 4, 52, round(110.0 * scale, 2)),
        # Notice: on 2025-08-20, Store 1 Product 1 hits 0 stockout; Store 2 Product 1 has NO snapshot on 2025-08-20 (last was 2025-08-01 = 14)!
        ("2025-08-20", 1, 1, 0, round(900.0 * scale, 2)),
        ("2025-08-20", 3, 1, 30, round(280.0 * scale, 2)),
        ("2025-09-15", 1, 1, 15, round(900.0 * scale, 2)),
        ("2025-09-15", 1, 2, 12, round(900.0 * scale, 2)),
        ("2025-09-15", 5, 4, 45, round(110.0 * scale, 2)),
        ("2025-12-15", 1, 1, 10, round(900.0 * scale, 2)),
        ("2025-12-15", 3, 1, 22, round(280.0 * scale, 2)),
        ("2025-12-15", 5, 4, 0, round(110.0 * scale, 2)),
        ("2026-03-15", 1, 1, 28, round(900.0 * scale, 2)),
        ("2026-03-15", 1, 2, 19, round(900.0 * scale, 2)),
        ("2026-06-15", 1, 1, 16, round(900.0 * scale, 2)),
        ("2026-06-15", 3, 1, 24, round(280.0 * scale, 2)),
        ("2026-06-15", 5, 4, 38, round(110.0 * scale, 2)),
    ]

    # Disconnected Budget at YearMonth x Category x Region grain
    budget = [
        ("2025-07", "Hardware", "NSW", round(8000.0 * scale, 2)),
        ("2025-07", "Hardware", "VIC", round(5000.0 * scale, 2)),
        ("2025-08", "Accessories", "NZ", round(3500.0 * scale, 2)),
        ("2025-08", "Services", "QLD", round(4000.0 * scale, 2)),
        ("2025-09", "Hardware", "NSW", round(6500.0 * scale, 2)),
        ("2025-09", "Hardware", "VIC", round(4500.0 * scale, 2)),
        ("2025-10", "Accessories", "NZ", round(1500.0 * scale, 2)),
        ("2025-11", "Services", "QLD", round(3800.0 * scale, 2)),
        ("2025-12", "Hardware", "NSW", round(7200.0 * scale, 2)),
        ("2026-01", "Hardware", "NZ", round(3800.0 * scale, 2)),
        ("2026-02", "Accessories", "VIC", round(3000.0 * scale, 2)),
        ("2026-03", "Services", "NSW", round(4800.0 * scale, 2)),
        ("2026-04", "Hardware", "QLD", round(6200.0 * scale, 2)),
        ("2026-05", "Hardware", "NZ", round(5200.0 * scale, 2)),
        ("2026-06", "Services", "VIC", round(2000.0 * scale, 2)),
    ]

    # SCD Type 2 FX Rates to AUD (NZD rate shifts every 6 months; independently perturbed on sealed seeds)
    if seed == 0:
        fx_rates = [
            ("AUD", "2024-07-01", "2026-06-30", 1.00),
            ("NZD", "2024-07-01", "2024-12-31", 0.92),
            ("NZD", "2025-01-01", "2025-06-30", 0.90),
            ("NZD", "2025-07-01", "2025-12-31", 0.88),
            ("NZD", "2026-01-01", "2026-06-30", 0.91),
        ]
    else:
        fx_rates = [
            ("AUD", "2024-07-01", "2026-06-30", 1.00),
            ("NZD", "2024-07-01", "2024-12-31", round(rng.uniform(0.84, 0.96), 2)),
            ("NZD", "2025-01-01", "2025-06-30", round(rng.uniform(0.84, 0.96), 2)),
            ("NZD", "2025-07-01", "2025-12-31", round(rng.uniform(0.84, 0.96), 2)),
            ("NZD", "2026-01-01", "2026-06-30", round(rng.uniform(0.84, 0.96), 2)),
        ]

    thresholds = [(0.05,), (0.10,), (0.15,), (0.20,), (0.25,)]

    return {
        "Subcategory": subcategories,
        "Product": products,
        "Store": stores,
        "Customer": customers,
        "Segment": segments,
        "BridgeCustomerSegment": bridge,
        "Sales": sales,
        "InventorySnapshot": inventory,
        "Budget": budget,
        "FxRate": fx_rates,
        "ThresholdParam": thresholds,
    }


def build_tmdl_model(out_dir: Path = DEFAULT_OUT, *, seed: int = 0, display_name: str = "dax-bench-hard") -> Path:
    """Write the full PBIP / TMDL SemanticModel folder to out_dir."""
    defn = out_dir / "definition"
    tables_dir = defn / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)

    platform = {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
        "metadata": {"type": "SemanticModel", "displayName": display_name},
        "config": {"version": "2.0", "logicalId": f"00000000-0000-0000-0000-{seed:012d}"},
    }
    (out_dir / ".platform").write_text(json.dumps(platform, indent=2) + "\n", encoding="utf-8")

    pbism = {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/definitionProperties/1.0.0/schema.json",
        "version": "4.2",
        "settings": {},
    }
    (out_dir / "definition.pbism").write_text(json.dumps(pbism, indent=2) + "\n", encoding="utf-8")

    (defn / "database.tmdl").write_text("database\n\tcompatibilityLevel: 1604\n", encoding="utf-8")

    table_names = [
        "Date",
        "Subcategory",
        "Product",
        "Store",
        "Customer",
        "Segment",
        "BridgeCustomerSegment",
        "Sales",
        "InventorySnapshot",
        "Budget",
        "FxRate",
        "ThresholdParam",
        "Time Calc",
        "Display Scale",
    ]
    model_lines = [
        "model Model",
        "\tculture: en-AU",
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3",
        "\tdiscourageImplicitMeasures",
        "",
    ] + [f"ref table '{t}'" for t in table_names] + [""]
    (defn / "model.tmdl").write_text("\n".join(model_lines), encoding="utf-8")

    rows = _generate_rows(seed=seed)

    (tables_dir / "Date.tmdl").write_text(_render_date_tmdl(), encoding="utf-8")
    (tables_dir / "Time Calc.tmdl").write_text(_render_time_calc_tmdl(), encoding="utf-8")
    (tables_dir / "Display Scale.tmdl").write_text(_render_display_scale_tmdl(), encoding="utf-8")

    specs = [
        (
            "Subcategory",
            [("SubcategoryKey", "INTEGER"), ("SubcategoryName", "STRING"), ("Category", "STRING"), ("DefaultMarginFloor", "DOUBLE")],
            "SubcategoryKey",
            None,
        ),
        (
            "Product",
            [("ProductKey", "INTEGER"), ("SKU", "STRING"), ("ProductName", "STRING"), ("SubcategoryKey", "INTEGER"), ("Color", "STRING"), ("UnitCost", "DOUBLE"), ("ListPrice", "DOUBLE")],
            "ProductKey",
            None,
        ),
        (
            "Store",
            [("StoreKey", "INTEGER"), ("StoreName", "STRING"), ("Region", "STRING"), ("CurrencyCode", "STRING"), ("StoreType", "STRING")],
            "StoreKey",
            None,
        ),
        (
            "Customer",
            [("CustomerKey", "INTEGER"), ("CustomerName", "STRING"), ("Tier", "STRING"), ("HomeRegion", "STRING")],
            "CustomerKey",
            None,
        ),
        (
            "Segment",
            [("SegmentKey", "INTEGER"), ("SegmentName", "STRING")],
            "SegmentKey",
            None,
        ),
        (
            "BridgeCustomerSegment",
            [("CustomerKey", "INTEGER"), ("SegmentKey", "INTEGER"), ("AllocationPct", "DOUBLE")],
            None,
            None,
        ),
        (
            "Sales",
            [
                ("SalesOrderKey", "INTEGER"),
                ("OrderDate", "DATETIME"),
                ("ShipDate", "DATETIME"),
                ("ProductKey", "INTEGER"),
                ("StoreKey", "INTEGER"),
                ("CustomerKey", "INTEGER"),
                ("Quantity", "INTEGER"),
                ("UnitPrice", "DOUBLE"),
                ("DiscountAmount", "DOUBLE"),
                ("Channel", "STRING"),
            ],
            None,
            [
                ("Net Sales", "SUMX('Sales', 'Sales'[Quantity] * 'Sales'[UnitPrice] - COALESCE('Sales'[DiscountAmount], 0))", "#,0.00"),
                ("Total Units", "SUM('Sales'[Quantity])", "#,0"),
                ("Gross Margin", "SUMX('Sales', 'Sales'[Quantity] * ('Sales'[UnitPrice] - RELATED('Product'[UnitCost])) - COALESCE('Sales'[DiscountAmount], 0))", "#,0.00"),
                ("Gross Margin %", "DIVIDE([Gross Margin], [Net Sales])", "0.0%"),
                ("Order Count", "DISTINCTCOUNT('Sales'[SalesOrderKey])", "#,0"),
            ],
        ),
        (
            "InventorySnapshot",
            [("SnapshotDate", "DATETIME"), ("ProductKey", "INTEGER"), ("StoreKey", "INTEGER"), ("OnHandQty", "INTEGER"), ("UnitSnapshotCost", "DOUBLE")],
            None,
            None,
        ),
        (
            "Budget",
            [("YearMonth", "STRING"), ("Category", "STRING"), ("Region", "STRING"), ("BudgetAmount", "DOUBLE")],
            None,
            None,
        ),
        (
            "FxRate",
            [("CurrencyCode", "STRING"), ("EffectiveFrom", "DATETIME"), ("EffectiveTo", "DATETIME"), ("RateToAUD", "DOUBLE")],
            None,
            None,
        ),
        (
            "ThresholdParam",
            [("ThresholdValue", "DOUBLE")],
            None,
            None,
        ),
    ]

    for tname, cols, key_col, measures in specs:
        tmdl = _render_datatable_tmdl(tname, cols, rows[tname], key_col=key_col, measures=measures)
        (tables_dir / f"{tname}.tmdl").write_text(tmdl, encoding="utf-8")

    rels = """relationship Sales_OrderDate_Date
\tfromColumn: 'Sales'.'OrderDate'
\ttoColumn: 'Date'.'Date'

relationship Sales_ShipDate_Date
\tisActive: false
\tfromColumn: 'Sales'.'ShipDate'
\ttoColumn: 'Date'.'Date'

relationship Sales_ProductKey_Product
\tfromColumn: 'Sales'.'ProductKey'
\ttoColumn: 'Product'.'ProductKey'

relationship Product_SubcategoryKey_Subcategory
\tfromColumn: 'Product'.'SubcategoryKey'
\ttoColumn: 'Subcategory'.'SubcategoryKey'

relationship Sales_StoreKey_Store
\tfromColumn: 'Sales'.'StoreKey'
\ttoColumn: 'Store'.'StoreKey'

relationship Sales_CustomerKey_Customer
\tfromColumn: 'Sales'.'CustomerKey'
\ttoColumn: 'Customer'.'CustomerKey'

relationship Inv_SnapshotDate_Date
\tfromColumn: 'InventorySnapshot'.'SnapshotDate'
\ttoColumn: 'Date'.'Date'

relationship Inv_ProductKey_Product
\tfromColumn: 'InventorySnapshot'.'ProductKey'
\ttoColumn: 'Product'.'ProductKey'

relationship Inv_StoreKey_Store
\tfromColumn: 'InventorySnapshot'.'StoreKey'
\ttoColumn: 'Store'.'StoreKey'

relationship Bridge_CustomerKey_Customer
\tfromColumn: 'BridgeCustomerSegment'.'CustomerKey'
\ttoColumn: 'Customer'.'CustomerKey'

relationship Bridge_SegmentKey_Segment
\tfromColumn: 'BridgeCustomerSegment'.'SegmentKey'
\ttoColumn: 'Segment'.'SegmentKey'
"""
    (defn / "relationships.tmdl").write_text(rels, encoding="utf-8")
    return out_dir


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the self-contained DAX-Bench Hard TMDL semantic model.")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--seed", type=int, default=0, help="0 = canonical public model; >0 = mutated parametric model")
    ap.add_argument("--name", default="dax-bench-hard")
    args = ap.parse_args(argv)
    out = build_tmdl_model(args.out, seed=args.seed, display_name=args.name)
    print(json.dumps({"ok": True, "out": str(out), "seed": args.seed, "name": args.name}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
