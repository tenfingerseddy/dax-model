"""Generate the self-contained 50,000-row open synthetic TMDL Semantic Model for DAX-Bench Hard v2.

Uses pure deterministic inline DAX calculated tables (GENERATESERIES + modular arithmetic) with
zero external data sources or credentials, so the entire TMDL folder stays under 30 KiB in Git
while materializing 50,000 Sales rows and 12,000 InventorySnapshot rows in VertiPaq memory on
Power BI Desktop or Microsoft Fabric in under 10 seconds.

Key v2 upgrades over v1:
  - 50,000 Sales rows across 25,000 multi-line orders (exposes real O(N^2) / callback slowdowns)
  - 2 stores per region (8 stores across 4 regions) so store-grain vs region-grain traps bite
  - 24 physical products across 6 subcategories + 100 orphan ProductKey=999 rows (real Unknown Row)
  - 120 customers with deterministic M2M BridgeCustomerSegment splits + 12,000 InventorySnapshot rows
  - Structural --seed N mutations that shift quantities, prices, dates, FX rates, and M2M weights
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enterprise_catalog import ENTERPRISE_FUNCTIONS, ENTERPRISE_MEASURES  # noqa: E402

DEFAULT_OUT = Path(__file__).resolve().parent / "model_v2"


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


def _render_channel_view_tmdl() -> str:
    return """table 'Channel View'

\tcalculationGroup
\t\tprecedence: 15

\t\tcalculationItem 'All Channels' = SELECTEDMEASURE()

\t\tcalculationItem 'Direct Only' =
\t\t\t\tCALCULATE(
\t\t\t\t    SELECTEDMEASURE(),
\t\t\t\t    KEEPFILTERS('Sales'[Channel] = "Direct")
\t\t\t\t)

\t\tcalculationItem 'Partner Only' =
\t\t\t\tCALCULATE(
\t\t\t\t    SELECTEDMEASURE(),
\t\t\t\t    KEEPFILTERS('Sales'[Channel] = "Partner")
\t\t\t\t)

\tcolumn 'Channel View'
\t\tdataType: string
\t\tsourceColumn: Name
\t\tsortByColumn: Ordinal

\tcolumn 'Ordinal'
\t\tdataType: int64
\t\tisHidden
\t\tsourceColumn: Ordinal
"""


def _render_functions_tmdl() -> str:
    lines: list[str] = []
    for fname, body in ENTERPRISE_FUNCTIONS.items():
        lines.append(f"function {fname} = {body}")
        lines.append("")
    return "\n".join(lines)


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


def _render_subcategory_tmdl() -> str:
    return """table 'Subcategory'

\tcolumn 'SubcategoryKey'
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: [SubcategoryKey]

\tcolumn 'SubcategoryName'
\t\tdataType: string
\t\tsourceColumn: [SubcategoryName]

\tcolumn 'Category'
\t\tdataType: string
\t\tsourceColumn: [Category]

\tcolumn 'DefaultMarginFloor'
\t\tdataType: double
\t\tsourceColumn: [DefaultMarginFloor]

\tpartition 'Subcategory' = calculated
\t\tmode: import
\t\tsource =
\t\t\tDATATABLE(
\t\t\t    "SubcategoryKey", INTEGER, "SubcategoryName", STRING, "Category", STRING, "DefaultMarginFloor", DOUBLE,
\t\t\t    {
\t\t\t        { 10, "Laptops", "Hardware", 0.22 },
\t\t\t        { 20, "Monitors", "Hardware", 0.25 },
\t\t\t        { 30, "Docks & Hubs", "Accessories", 0.34 },
\t\t\t        { 40, "Cables & Adapters", "Accessories", 0.40 },
\t\t\t        { 50, "Managed Support", "Services", 0.45 },
\t\t\t        { 60, "Advisory & Setup", "Services", 0.50 }
\t\t\t    }
\t\t\t)
"""


def _render_product_tmdl(seed: int) -> str:
    # 24 physical products across 6 subcategories; deliberate missing Category+Color pairs (Services has no Black)
    cost_bump = seed * 3
    return f"""table 'Product'

\tcolumn 'ProductKey'
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: [ProductKey]

\tcolumn 'SKU'
\t\tdataType: string
\t\tsourceColumn: [SKU]

\tcolumn 'ProductName'
\t\tdataType: string
\t\tsourceColumn: [ProductName]

\tcolumn 'SubcategoryKey'
\t\tdataType: int64
\t\tsourceColumn: [SubcategoryKey]

\tcolumn 'Color'
\t\tdataType: string
\t\tsourceColumn: [Color]

\tcolumn 'UnitCost'
\t\tdataType: double
\t\tsourceColumn: [UnitCost]

\tcolumn 'ListPrice'
\t\tdataType: double
\t\tsourceColumn: [ListPrice]

\tpartition 'Product' = calculated
\t\tmode: import
\t\tsource =
\t\t\tSELECTCOLUMNS(
\t\t\t    GENERATESERIES(1, 24, 1),
\t\t\t    "ProductKey", [Value],
\t\t\t    "SKU", "SKU-" & FORMAT([Value], "000"),
\t\t\t    "ProductName", "Product " & FORMAT([Value], "00"),
\t\t\t    "SubcategoryKey", (INT(([Value] - 1) / 4) + 1) * 10,
\t\t\t    "Color",
\t\t\t        IF(
\t\t\t            [Value] >= 17,
\t\t\t            SWITCH(MOD([Value], 3), 0, "Blue", 1, "Silver", "Graphite"),
\t\t\t            SWITCH(MOD([Value], 4), 0, "Black", 1, "Silver", 2, "Blue", "Graphite")
\t\t\t        ),
\t\t\t    "UnitCost", CONVERT(50 + MOD([Value] * 73 + {cost_bump}, 650), DOUBLE),
\t\t\t    "ListPrice", CONVERT(95 + MOD([Value] * 73 + {cost_bump}, 650) * 1.55, DOUBLE)
\t\t\t)
"""


def _render_store_tmdl() -> str:
    # 8 stores (2 per region!) so store-grain vs region-grain checks genuinely diverge
    return """table 'Store'

\tcolumn 'StoreKey'
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: [StoreKey]

\tcolumn 'StoreName'
\t\tdataType: string
\t\tsourceColumn: [StoreName]

\tcolumn 'Region'
\t\tdataType: string
\t\tsourceColumn: [Region]

\tcolumn 'CurrencyCode'
\t\tdataType: string
\t\tsourceColumn: [CurrencyCode]

\tcolumn 'StoreType'
\t\tdataType: string
\t\tsourceColumn: [StoreType]

\tpartition 'Store' = calculated
\t\tmode: import
\t\tsource =
\t\t\tDATATABLE(
\t\t\t    "StoreKey", INTEGER, "StoreName", STRING, "Region", STRING, "CurrencyCode", STRING, "StoreType", STRING,
\t\t\t    {
\t\t\t        { 1, "Sydney CBD", "NSW", "AUD", "Flagship" },
\t\t\t        { 2, "Parramatta Hub", "NSW", "AUD", "Outlet" },
\t\t\t        { 3, "Melbourne Central", "VIC", "AUD", "Flagship" },
\t\t\t        { 4, "Geelong Online", "VIC", "AUD", "Online" },
\t\t\t        { 5, "Brisbane Metro", "QLD", "AUD", "Flagship" },
\t\t\t        { 6, "Gold Coast Direct", "QLD", "AUD", "Online" },
\t\t\t        { 7, "Auckland Harbour", "NZ", "NZD", "Flagship" },
\t\t\t        { 8, "Wellington Outlet", "NZ", "NZD", "Outlet" }
\t\t\t    }
\t\t\t)
"""


def _render_customer_tmdl() -> str:
    return """table 'Customer'

\tcolumn 'CustomerKey'
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: [CustomerKey]

\tcolumn 'CustomerName'
\t\tdataType: string
\t\tsourceColumn: [CustomerName]

\tcolumn 'Tier'
\t\tdataType: string
\t\tsourceColumn: [Tier]

\tcolumn 'HomeRegion'
\t\tdataType: string
\t\tsourceColumn: [HomeRegion]

\tpartition 'Customer' = calculated
\t\tmode: import
\t\tsource =
\t\t\tSELECTCOLUMNS(
\t\t\t    GENERATESERIES(1, 120, 1),
\t\t\t    "CustomerKey", [Value],
\t\t\t    "CustomerName", "Account " & FORMAT([Value], "000"),
\t\t\t    "Tier", SWITCH(MOD([Value], 3), 0, "Enterprise", 1, "SMB", "Retail"),
\t\t\t    "HomeRegion", SWITCH(MOD([Value], 4), 0, "NSW", 1, "VIC", 2, "QLD", "NZ")
\t\t\t)
"""


def _render_segment_tmdl() -> str:
    return """table 'Segment'

\tcolumn 'SegmentKey'
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: [SegmentKey]

\tcolumn 'SegmentName'
\t\tdataType: string
\t\tsourceColumn: [SegmentName]

\tpartition 'Segment' = calculated
\t\tmode: import
\t\tsource =
\t\t\tDATATABLE(
\t\t\t    "SegmentKey", INTEGER, "SegmentName", STRING,
\t\t\t    {
\t\t\t        { 1, "Strategic" },
\t\t\t        { 2, "Cloud" },
\t\t\t        { 3, "Public" },
\t\t\t        { 4, "Partner" }
\t\t\t    }
\t\t\t)
"""


def _render_bridge_tmdl(seed: int) -> str:
    w_shift = (seed % 5) * 0.05
    w_primary = round(0.60 - w_shift, 2)
    w_secondary = round(1.0 - w_primary, 2)
    return f"""table 'BridgeCustomerSegment'

\tcolumn 'CustomerKey'
\t\tdataType: int64
\t\tsourceColumn: [CustomerKey]

\tcolumn 'SegmentKey'
\t\tdataType: int64
\t\tsourceColumn: [SegmentKey]

\tcolumn 'AllocationPct'
\t\tdataType: double
\t\tsourceColumn: [AllocationPct]

\tpartition 'BridgeCustomerSegment' = calculated
\t\tmode: import
\t\tsource =
\t\t\tUNION(
\t\t\t    SELECTCOLUMNS(
\t\t\t        FILTER(GENERATESERIES(1, 120, 1), MOD([Value], 2) = 1),
\t\t\t        "CustomerKey", [Value],
\t\t\t        "SegmentKey", MOD([Value], 4) + 1,
\t\t\t        "AllocationPct", 1.0
\t\t\t    ),
\t\t\t    SELECTCOLUMNS(
\t\t\t        FILTER(GENERATESERIES(1, 120, 1), MOD([Value], 2) = 0),
\t\t\t        "CustomerKey", [Value],
\t\t\t        "SegmentKey", MOD([Value], 4) + 1,
\t\t\t        "AllocationPct", {w_primary}
\t\t\t    ),
\t\t\t    SELECTCOLUMNS(
\t\t\t        FILTER(GENERATESERIES(1, 120, 1), MOD([Value], 2) = 0),
\t\t\t        "CustomerKey", [Value],
\t\t\t        "SegmentKey", MOD([Value] + 1, 4) + 1,
\t\t\t        "AllocationPct", {w_secondary}
\t\t\t    )
\t\t\t)
"""


def _render_sales_tmdl(seed: int, n_rows: int = 50000) -> str:
    salt = seed * 17
    measure_blocks: list[str] = []
    for mname, expr, fmt in ENTERPRISE_MEASURES:
        measure_blocks.append(f"\tmeasure '{mname}' =")
        for line in expr.splitlines():
            measure_blocks.append(f"\t\t\t{line}")
        if fmt:
            measure_blocks.append(f"\t\tformatString: {fmt}")
        measure_blocks.append("")
    measures_tmdl = "\n".join(measure_blocks)
    return f"""table 'Sales'

\tcolumn 'SalesOrderKey'
\t\tdataType: int64
\t\tsourceColumn: [SalesOrderKey]

\tcolumn 'OrderDate'
\t\tdataType: dateTime
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [OrderDate]

\tcolumn 'ShipDate'
\t\tdataType: dateTime
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [ShipDate]

\tcolumn 'ProductKey'
\t\tdataType: int64
\t\tsourceColumn: [ProductKey]

\tcolumn 'StoreKey'
\t\tdataType: int64
\t\tsourceColumn: [StoreKey]

\tcolumn 'CustomerKey'
\t\tdataType: int64
\t\tsourceColumn: [CustomerKey]

\tcolumn 'Quantity'
\t\tdataType: int64
\t\tsourceColumn: [Quantity]

\tcolumn 'UnitPrice'
\t\tdataType: double
\t\tsourceColumn: [UnitPrice]

\tcolumn 'DiscountAmount'
\t\tdataType: double
\t\tsourceColumn: [DiscountAmount]

\tcolumn 'Channel'
\t\tdataType: string
\t\tsourceColumn: [Channel]

{measures_tmdl}
\tpartition 'Sales' = calculated
\t\tmode: import
\t\tsource =
\t\t\tSELECTCOLUMNS(
\t\t\t    GENERATESERIES(1, {n_rows}, 1),
\t\t\t    "SalesOrderKey", INT(([Value] - 1) / 2) + 100001,
\t\t\t    "OrderDate", DATE(2024, 7, 1) + MOD((INT(([Value] - 1) / 2) * 37 + {salt}), 718),
\t\t\t    "ShipDate", DATE(2024, 7, 1) + MOD((INT(([Value] - 1) / 2) * 37 + {salt}), 718) + MOD([Value] + {salt}, 9) + 2,
\t\t\t    "ProductKey", IF(MOD([Value], 500) = 0, 999, MOD([Value] * 7 + {salt}, 24) + 1),
\t\t\t    "StoreKey", MOD(INT(([Value] - 1) / 2) * 5 + {salt}, 8) + 1,
\t\t\t    "CustomerKey", MOD(INT(([Value] - 1) / 2) * 13 + {salt}, 120) + 1,
\t\t\t    "Quantity", IF(MOD([Value], 100) = 0, 0, MOD([Value] * 11 + {salt}, 12) + 1),
\t\t\t    "UnitPrice",
\t\t\t        VAR pk = IF(MOD([Value], 500) = 0, 12, MOD([Value] * 7 + {salt}, 24) + 1)
\t\t\t        RETURN CONVERT(95 + MOD(pk * 73 + {seed * 3}, 650) * 1.55, DOUBLE),
\t\t\t    "DiscountAmount",
\t\t\t        IF(
\t\t\t            MOD([Value], 100) = 0,
\t\t\t            0.0,
\t\t\t            IF(MOD([Value], 5) < 2, BLANK(), CONVERT(MOD([Value] * 19 + {salt}, 85) + 5, DOUBLE))
\t\t\t        ),
\t\t\t    "Channel", IF(MOD([Value] + {salt}, 3) = 0, "Partner", "Direct")
\t\t\t)
"""


def _render_inventory_tmdl(seed: int) -> str:
    # 24 products x 8 stores x 48 semi-monthly dates (~7,500 rows after deliberate missing-store gaps + 0 stockouts)
    salt = seed * 11
    return f"""table 'InventorySnapshot'

\tcolumn 'SnapshotDate'
\t\tdataType: dateTime
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [SnapshotDate]

\tcolumn 'ProductKey'
\t\tdataType: int64
\t\tsourceColumn: [ProductKey]

\tcolumn 'StoreKey'
\t\tdataType: int64
\t\tsourceColumn: [StoreKey]

\tcolumn 'OnHandQty'
\t\tdataType: int64
\t\tsourceColumn: [OnHandQty]

\tcolumn 'UnitSnapshotCost'
\t\tdataType: double
\t\tsourceColumn: [UnitSnapshotCost]

\tpartition 'InventorySnapshot' = calculated
\t\tmode: import
\t\tsource =
\t\t\tSELECTCOLUMNS(
\t\t\t    FILTER(
\t\t\t        CROSSJOIN(
\t\t\t            SELECTCOLUMNS(GENERATESERIES(0, 47, 1), "_m", [Value]),
\t\t\t            SELECTCOLUMNS(GENERATESERIES(1, 24, 1), "_p", [Value]),
\t\t\t            SELECTCOLUMNS(GENERATESERIES(1, 8, 1), "_s", [Value])
\t\t\t        ),
\t\t\t        MOD([_m] * 3 + [_p] + [_s] + {salt}, 5) <> 0
\t\t\t    ),
\t\t\t    "SnapshotDate", DATE(2024, 7, 1) + [_m] * 15 + MOD([_s], 3),
\t\t\t    "ProductKey", [_p],
\t\t\t    "StoreKey", [_s],
\t\t\t    "OnHandQty", IF(MOD([_m] + [_p] * 2 + [_s] + {salt}, 17) = 0, 0, MOD([_m] * 7 + [_p] * 5 + [_s] * 3 + {salt}, 60) + 5),
\t\t\t    "UnitSnapshotCost", CONVERT(50 + MOD([_p] * 73 + {seed * 3}, 650), DOUBLE)
\t\t\t)
"""


def _render_budget_tmdl(seed: int) -> str:
    salt = seed * 19
    return f"""table 'Budget'

\tcolumn 'YearMonth'
\t\tdataType: string
\t\tsourceColumn: [YearMonth]

\tcolumn 'Category'
\t\tdataType: string
\t\tsourceColumn: [Category]

\tcolumn 'Region'
\t\tdataType: string
\t\tsourceColumn: [Region]

\tcolumn 'BudgetAmount'
\t\tdataType: double
\t\tsourceColumn: [BudgetAmount]

\tpartition 'Budget' = calculated
\t\tmode: import
\t\tsource =
\t\t\tSELECTCOLUMNS(
\t\t\t    FILTER(
\t\t\t        CROSSJOIN(
\t\t\t            SELECTCOLUMNS(GENERATESERIES(0, 23, 1), "_mi", [Value]),
\t\t\t            DATATABLE("_cat", STRING, {{{{"Hardware"}}, {{"Accessories"}}, {{"Services"}}}}),
\t\t\t            DATATABLE("_reg", STRING, {{{{"NSW"}}, {{"VIC"}}, {{"QLD"}}, {{"NZ"}}}})
\t\t\t        ),
\t\t\t        MOD([_mi] * 7 + LEN([_cat]) + LEN([_reg]) + {salt}, 6) <> 0
\t\t\t    ),
\t\t\t    "YearMonth", FORMAT(EDATE(DATE(2024, 7, 1), [_mi]), "yyyy-MM"),
\t\t\t    "Category", [_cat],
\t\t\t    "Region", [_reg],
\t\t\t    "BudgetAmount", CONVERT(85000 + MOD([_mi] * 1300 + LEN([_cat]) * 7000 + LEN([_reg]) * 4500 + {salt * 500}, 95000), DOUBLE)
\t\t\t)
"""


def _render_fx_tmdl(seed: int) -> str:
    d = (seed % 5) * 0.01
    r1 = round(0.92 - d, 2)
    r2 = round(0.90 + d, 2)
    r3 = round(0.88 - d, 2)
    r4 = round(0.91 + d, 2)
    return f"""table 'FxRate'

\tcolumn 'CurrencyCode'
\t\tdataType: string
\t\tsourceColumn: [CurrencyCode]

\tcolumn 'EffectiveFrom'
\t\tdataType: dateTime
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [EffectiveFrom]

\tcolumn 'EffectiveTo'
\t\tdataType: dateTime
\t\tformatString: yyyy-mm-dd
\t\tsourceColumn: [EffectiveTo]

\tcolumn 'RateToAUD'
\t\tdataType: double
\t\tsourceColumn: [RateToAUD]

\tpartition 'FxRate' = calculated
\t\tmode: import
\t\tsource =
\t\t\tDATATABLE(
\t\t\t    "CurrencyCode", STRING, "EffectiveFrom", DATETIME, "EffectiveTo", DATETIME, "RateToAUD", DOUBLE,
\t\t\t    {{
\t\t\t        {{ "AUD", "2024-07-01", "2026-06-30", 1.00 }},
\t\t\t        {{ "NZD", "2024-07-01", "2024-12-31", {r1} }},
\t\t\t        {{ "NZD", "2025-01-01", "2025-06-30", {r2} }},
\t\t\t        {{ "NZD", "2025-07-01", "2025-12-31", {r3} }},
\t\t\t        {{ "NZD", "2026-01-01", "2026-06-30", {r4} }}
\t\t\t    }}
\t\t\t)
"""


def _render_threshold_tmdl() -> str:
    return """table 'ThresholdParam'

\tcolumn 'ThresholdValue'
\t\tdataType: double
\t\tsourceColumn: [ThresholdValue]

\tpartition 'ThresholdParam' = calculated
\t\tmode: import
\t\tsource =
\t\t\tDATATABLE(
\t\t\t    "ThresholdValue", DOUBLE,
\t\t\t    {
\t\t\t        { 0.05 },
\t\t\t        { 0.10 },
\t\t\t        { 0.15 },
\t\t\t        { 0.20 },
\t\t\t        { 0.25 }
\t\t\t    }
\t\t\t)
"""


def build_tmdl_model_v2(
    out_dir: Path = DEFAULT_OUT,
    *,
    seed: int = 0,
    n_sales_rows: int = 50000,
    display_name: str = "dax-bench-hard-v2",
) -> Path:
    """Write the self-contained 50,000-row DAX-Bench Hard v2 PBIP/TMDL model folder."""
    defn = out_dir / "definition"
    tables_dir = defn / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)

    platform = {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
        "metadata": {"type": "SemanticModel", "displayName": display_name},
        "config": {"version": "2.0", "logicalId": f"00000000-0000-0000-0002-{seed:012d}"},
    }
    (out_dir / ".platform").write_text(json.dumps(platform, indent=2) + "\n", encoding="utf-8")

    pbism = {
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/definitionProperties/1.0.0/schema.json",
        "version": "4.2",
        "settings": {},
    }
    (out_dir / "definition.pbism").write_text(json.dumps(pbism, indent=2) + "\n", encoding="utf-8")
    (defn / "database.tmdl").write_text("database\n\tcompatibilityLevel: 1702\n", encoding="utf-8")
    (defn / "functions.tmdl").write_text(_render_functions_tmdl(), encoding="utf-8")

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
        "Channel View",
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

    files = {
        "Date.tmdl": _render_date_tmdl(),
        "Time Calc.tmdl": _render_time_calc_tmdl(),
        "Channel View.tmdl": _render_channel_view_tmdl(),
        "Display Scale.tmdl": _render_display_scale_tmdl(),
        "Subcategory.tmdl": _render_subcategory_tmdl(),
        "Product.tmdl": _render_product_tmdl(seed),
        "Store.tmdl": _render_store_tmdl(),
        "Customer.tmdl": _render_customer_tmdl(),
        "Segment.tmdl": _render_segment_tmdl(),
        "BridgeCustomerSegment.tmdl": _render_bridge_tmdl(seed),
        "Sales.tmdl": _render_sales_tmdl(seed, n_rows=n_sales_rows),
        "InventorySnapshot.tmdl": _render_inventory_tmdl(seed),
        "Budget.tmdl": _render_budget_tmdl(seed),
        "FxRate.tmdl": _render_fx_tmdl(seed),
        "ThresholdParam.tmdl": _render_threshold_tmdl(),
    }
    for fname, content in files.items():
        (tables_dir / fname).write_text(content, encoding="utf-8")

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
    ap = argparse.ArgumentParser(description="Build the 50,000-row DAX-Bench Hard v2 TMDL semantic model.")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--sales-rows", type=int, default=50000)
    ap.add_argument("--name", default="dax-bench-hard-v2")
    args = ap.parse_args(argv)
    out = build_tmdl_model_v2(args.out, seed=args.seed, n_sales_rows=args.sales_rows, display_name=args.name)
    print(json.dumps({"ok": True, "out": str(out), "seed": args.seed, "sales_rows": args.sales_rows}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
