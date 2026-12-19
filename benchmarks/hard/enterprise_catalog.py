"""Canonical 100-measure + 6-UDF enterprise DAX catalog for DAX-Bench Hard v2.

Organized into 6 real architectural dependency layers so changing a Layer 0/1 measure or a
shared DAX UDF ripples across dozens of downstream KPIs (true SWE-bench blast radius).
"""

from __future__ import annotations

ENTERPRISE_FUNCTIONS: dict[str, str] = {
    "FxConvert": "(amount : DOUBLE, rate : DOUBLE) => IF(NOT ISBLANK(amount) && NOT ISBLANK(rate) && rate > 0, amount * rate)",
    "SafeRatio": "(num : DOUBLE, den : DOUBLE) => IF(NOT ISBLANK(num) && NOT ISBLANK(den) && den <> 0, DIVIDE(num, den))",
    "MarginGap": "(actualMargin : DOUBLE, salesAmt : DOUBLE, floorPct : DOUBLE) => IF(NOT ISBLANK(actualMargin) && NOT ISBLANK(salesAmt), actualMargin - salesAmt * floorPct)",
    "AllocShare": "(amount : DOUBLE, weightCell : DOUBLE, weightOuter : DOUBLE) => IF(NOT ISBLANK(amount) && weightCell > 0 && weightOuter > 0, amount * DIVIDE(weightCell, weightOuter))",
    "DiscountRate": "(disc : DOUBLE, gross : DOUBLE) => IF(NOT ISBLANK(disc) && gross > 0, DIVIDE(disc, gross))",
    "VarianceStrict": "(actual : DOUBLE, target : DOUBLE) => IF(NOT ISBLANK(actual) && NOT ISBLANK(target), actual - target)",
}

# Ordered list of (measure_name, dax_expression, format_string) — exactly 100 interdependent measures on 'Sales'
ENTERPRISE_MEASURES: list[tuple[str, str, str]] = [
    # --- Layer 0: Core & Physical Foundation (1..20) ---
    ("Net Sales", "SUMX('Sales', 'Sales'[Quantity] * 'Sales'[UnitPrice] - COALESCE('Sales'[DiscountAmount], 0))", "#,0.00"),
    ("Gross Sales", "SUMX('Sales', 'Sales'[Quantity] * 'Sales'[UnitPrice])", "#,0.00"),
    ("Total Discount", "SUM('Sales'[DiscountAmount])", "#,0.00"),
    ("Total Units", "SUM('Sales'[Quantity])", "#,0"),
    ("Total Cost", "SUMX('Sales', 'Sales'[Quantity] * RELATED('Product'[UnitCost]))", "#,0.00"),
    ("Gross Margin", "SUMX('Sales', 'Sales'[Quantity] * ('Sales'[UnitPrice] - RELATED('Product'[UnitCost])) - COALESCE('Sales'[DiscountAmount], 0))", "#,0.00"),
    ("Gross Margin %", "SafeRatio([Gross Margin], [Net Sales])", "0.0%"),
    ("Order Count", "DISTINCTCOUNT('Sales'[SalesOrderKey])", "#,0"),
    ("Line Count", "COUNTROWS('Sales')", "#,0"),
    ("Active Customer Count", "DISTINCTCOUNT('Sales'[CustomerKey])", "#,0"),
    ("Active Product Count", "CALCULATE(COUNTROWS(DISTINCT('Product'[ProductKey])), CROSSFILTER('Sales'[ProductKey], 'Product'[ProductKey], Both))", "#,0"),
    ("Active Store Count", "DISTINCTCOUNT('Sales'[StoreKey])", "#,0"),
    ("Orphan Sales", "CALCULATE([Net Sales], KEEPFILTERS(ISBLANK('Product'[ProductKey])))", "#,0.00"),
    ("Orphan Line Count", "CALCULATE(COUNTROWS('Sales'), KEEPFILTERS(ISBLANK('Product'[ProductKey])))", "#,0"),
    ("Physical Net Sales", "CALCULATE([Net Sales], KEEPFILTERS(FILTER(VALUES('Product'[ProductKey]), NOT ISBLANK('Product'[ProductKey]))))", "#,0.00"),
    ("Physical Gross Margin", "CALCULATE([Gross Margin], KEEPFILTERS(FILTER(VALUES('Product'[ProductKey]), NOT ISBLANK('Product'[ProductKey]))))", "#,0.00"),
    ("Physical Gross Margin %", "SafeRatio([Physical Gross Margin], [Physical Net Sales])", "0.0%"),
    ("Physical Units", "CALCULATE([Total Units], KEEPFILTERS(FILTER(VALUES('Product'[ProductKey]), NOT ISBLANK('Product'[ProductKey]))))", "#,0"),
    ("Physical Order Count", "CALCULATE([Order Count], KEEPFILTERS(FILTER(VALUES('Product'[ProductKey]), NOT ISBLANK('Product'[ProductKey]))))", "#,0"),
    ("Zero Qty Line Count", "CALCULATE(COUNTROWS('Sales'), KEEPFILTERS('Sales'[Quantity] = 0))", "#,0"),

    # --- Layer 1: Channel, Pricing, Discounts & Realization (21..35) ---
    ("Direct Net Sales", "CALCULATE([Net Sales], KEEPFILTERS('Sales'[Channel] = \"Direct\"))", "#,0.00"),
    ("Partner Net Sales", "CALCULATE([Net Sales], KEEPFILTERS('Sales'[Channel] = \"Partner\"))", "#,0.00"),
    ("Direct Share %", "SafeRatio([Direct Net Sales], [Net Sales])", "0.0%"),
    ("Partner Share %", "SafeRatio([Partner Net Sales], [Net Sales])", "0.0%"),
    ("Average Order Value", "SafeRatio([Net Sales], [Order Count])", "#,0.00"),
    ("Average Selling Price", "SafeRatio([Net Sales], [Total Units])", "#,0.00"),
    ("Average Unit Cost", "SafeRatio([Total Cost], [Total Units])", "#,0.00"),
    ("List Revenue", "SUMX('Sales', 'Sales'[Quantity] * RELATED('Product'[ListPrice]))", "#,0.00"),
    ("Price Realization %", "SafeRatio([Physical Net Sales], [List Revenue])", "0.0%"),
    ("Discounted Line Count", "CALCULATE(COUNTROWS('Sales'), KEEPFILTERS(NOT ISBLANK('Sales'[DiscountAmount]) && 'Sales'[DiscountAmount] > 0))", "#,0"),
    ("Discounted Sales", "CALCULATE([Net Sales], KEEPFILTERS(NOT ISBLANK('Sales'[DiscountAmount]) && 'Sales'[DiscountAmount] > 0))", "#,0.00"),
    ("Discount Rate %", "DiscountRate([Total Discount], [Gross Sales])", "0.0%"),
    ("High Discount Sales", "VAR __cut = SELECTEDVALUE('ThresholdParam'[ThresholdValue])\nRETURN IF(NOT ISBLANK(__cut), SUMX(FILTER('Sales', VAR __g = 'Sales'[Quantity] * 'Sales'[UnitPrice] VAR __r = DiscountRate('Sales'[DiscountAmount], __g) RETURN NOT ISBLANK(__r) && __r >= __cut), 'Sales'[Quantity] * 'Sales'[UnitPrice] - 'Sales'[DiscountAmount]))", "#,0.00"),
    ("High Discount Share %", "SafeRatio([High Discount Sales], [Net Sales])", "0.0%"),
    ("Net Sales per Customer", "SafeRatio([Net Sales], [Active Customer Count])", "#,0.00"),

    # --- Layer 2: Shipped Date, SCD2 FX & Open Backlog (36..50) ---
    ("Shipped Net Sales", "CALCULATE([Net Sales], USERELATIONSHIP('Sales'[ShipDate], 'Date'[Date]))", "#,0.00"),
    ("Shipped Units", "CALCULATE([Total Units], USERELATIONSHIP('Sales'[ShipDate], 'Date'[Date]))", "#,0"),
    ("Shipped Order Count", "CALCULATE([Order Count], USERELATIONSHIP('Sales'[ShipDate], 'Date'[Date]))", "#,0"),
    ("Order Net Sales AUD", "SUMX('Sales', VAR __dt = 'Sales'[OrderDate] VAR __ccy = RELATED('Store'[CurrencyCode]) VAR __rate = MAXX(FILTER('FxRate', 'FxRate'[CurrencyCode] = __ccy && 'FxRate'[EffectiveFrom] <= __dt && 'FxRate'[EffectiveTo] >= __dt), 'FxRate'[RateToAUD]) RETURN FxConvert('Sales'[Quantity] * 'Sales'[UnitPrice] - COALESCE('Sales'[DiscountAmount], 0), __rate))", "#,0.00"),
    ("Order Gross Margin AUD", "SUMX('Sales', VAR __dt = 'Sales'[OrderDate] VAR __ccy = RELATED('Store'[CurrencyCode]) VAR __rate = MAXX(FILTER('FxRate', 'FxRate'[CurrencyCode] = __ccy && 'FxRate'[EffectiveFrom] <= __dt && 'FxRate'[EffectiveTo] >= __dt), 'FxRate'[RateToAUD]) RETURN FxConvert('Sales'[Quantity] * ('Sales'[UnitPrice] - RELATED('Product'[UnitCost])) - COALESCE('Sales'[DiscountAmount], 0), __rate))", "#,0.00"),
    ("Shipped Net Sales AUD", "CALCULATE(SUMX('Sales', VAR __dt = 'Sales'[ShipDate] VAR __ccy = RELATED('Store'[CurrencyCode]) VAR __rate = MAXX(FILTER('FxRate', 'FxRate'[CurrencyCode] = __ccy && 'FxRate'[EffectiveFrom] <= __dt && 'FxRate'[EffectiveTo] >= __dt), 'FxRate'[RateToAUD]) RETURN FxConvert('Sales'[Quantity] * 'Sales'[UnitPrice] - COALESCE('Sales'[DiscountAmount], 0), __rate)), USERELATIONSHIP('Sales'[ShipDate], 'Date'[Date]))", "#,0.00"),
    ("Shipped Gross Margin AUD", "CALCULATE(SUMX('Sales', VAR __dt = 'Sales'[ShipDate] VAR __ccy = RELATED('Store'[CurrencyCode]) VAR __rate = MAXX(FILTER('FxRate', 'FxRate'[CurrencyCode] = __ccy && 'FxRate'[EffectiveFrom] <= __dt && 'FxRate'[EffectiveTo] >= __dt), 'FxRate'[RateToAUD]) RETURN FxConvert('Sales'[Quantity] * ('Sales'[UnitPrice] - RELATED('Product'[UnitCost])) - COALESCE('Sales'[DiscountAmount], 0), __rate)), USERELATIONSHIP('Sales'[ShipDate], 'Date'[Date]))", "#,0.00"),
    ("Shipped Gross Margin % AUD", "SafeRatio([Shipped Gross Margin AUD], [Shipped Net Sales AUD])", "0.0%"),
    ("FX Impact on Orders", "VarianceStrict([Order Net Sales AUD], [Net Sales])", "#,0.00"),
    ("FX Impact on Shipped", "VarianceStrict([Shipped Net Sales AUD], [Shipped Net Sales])", "#,0.00"),
    ("Backlog Cutoff Date", "MAX('Date'[Date])", "yyyy-mm-dd"),
    ("Open Backlog Sales", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), CALCULATE([Net Sales], REMOVEFILTERS('Date'), 'Sales'[OrderDate] <= __cut, 'Sales'[ShipDate] > __cut))", "#,0.00"),
    ("Open Backlog Sales AUD", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), CALCULATE([Order Net Sales AUD], REMOVEFILTERS('Date'), 'Sales'[OrderDate] <= __cut, 'Sales'[ShipDate] > __cut))", "#,0.00"),
    ("Open Backlog Order Count", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), CALCULATE([Order Count], REMOVEFILTERS('Date'), 'Sales'[OrderDate] <= __cut, 'Sales'[ShipDate] > __cut))", "#,0"),
    ("Backlog Share of Shipped AUD", "SafeRatio([Open Backlog Sales AUD], [Shipped Net Sales AUD])", "0.0%"),

    # --- Layer 3: Semi-Additive Inventory & Working Capital (51..65) ---
    ("Latest Snapshot Date", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), CALCULATE(MAX('InventorySnapshot'[SnapshotDate]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45))", "yyyy-mm-dd"),
    ("Closing On-Hand Units", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), SUMX(SUMMARIZE(CALCULATETABLE('InventorySnapshot', REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45), 'InventorySnapshot'[ProductKey], 'InventorySnapshot'[StoreKey]), VAR __pk = 'InventorySnapshot'[ProductKey] VAR __sk = 'InventorySnapshot'[StoreKey] VAR __ld = CALCULATE(MAX('InventorySnapshot'[SnapshotDate]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk) RETURN CALCULATE(SUM('InventorySnapshot'[OnHandQty]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] = __ld, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk)))", "#,0"),
    ("Closing Inventory Cost Local", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), SUMX(SUMMARIZE(CALCULATETABLE('InventorySnapshot', REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45), 'InventorySnapshot'[ProductKey], 'InventorySnapshot'[StoreKey]), VAR __pk = 'InventorySnapshot'[ProductKey] VAR __sk = 'InventorySnapshot'[StoreKey] VAR __ld = CALCULATE(MAX('InventorySnapshot'[SnapshotDate]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk) RETURN CALCULATE(SUMX('InventorySnapshot', 'InventorySnapshot'[OnHandQty] * 'InventorySnapshot'[UnitSnapshotCost]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] = __ld, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk)))", "#,0.00"),
    ("Closing Inventory Cost AUD", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), SUMX(SUMMARIZE(CALCULATETABLE('InventorySnapshot', REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45), 'InventorySnapshot'[ProductKey], 'InventorySnapshot'[StoreKey]), VAR __pk = 'InventorySnapshot'[ProductKey] VAR __sk = 'InventorySnapshot'[StoreKey] VAR __ld = CALCULATE(MAX('InventorySnapshot'[SnapshotDate]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk) RETURN CALCULATE(SUMX('InventorySnapshot', VAR __dt = 'InventorySnapshot'[SnapshotDate] VAR __ccy = RELATED('Store'[CurrencyCode]) VAR __rate = MAXX(FILTER('FxRate', 'FxRate'[CurrencyCode] = __ccy && 'FxRate'[EffectiveFrom] <= __dt && 'FxRate'[EffectiveTo] >= __dt), 'FxRate'[RateToAUD]) RETURN FxConvert('InventorySnapshot'[OnHandQty] * 'InventorySnapshot'[UnitSnapshotCost], __rate)), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] = __ld, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk)))", "#,0.00"),
    ("Stockout Pair Count", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), SUMX(SUMMARIZE(CALCULATETABLE('InventorySnapshot', REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45), 'InventorySnapshot'[ProductKey], 'InventorySnapshot'[StoreKey]), VAR __pk = 'InventorySnapshot'[ProductKey] VAR __sk = 'InventorySnapshot'[StoreKey] VAR __ld = CALCULATE(MAX('InventorySnapshot'[SnapshotDate]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk) VAR __q = CALCULATE(SUM('InventorySnapshot'[OnHandQty]), REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] = __ld, 'InventorySnapshot'[ProductKey] = __pk, 'InventorySnapshot'[StoreKey] = __sk) RETURN IF(__q = 0, 1, 0)))", "#,0"),
    ("Reported Store Product Pairs", "VAR __cut = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__cut), COUNTROWS(SUMMARIZE(CALCULATETABLE('InventorySnapshot', REMOVEFILTERS('Date'), REMOVEFILTERS('InventorySnapshot'[SnapshotDate]), 'Date'[Date] <= __cut, 'Date'[Date] >= __cut - 45), 'InventorySnapshot'[ProductKey], 'InventorySnapshot'[StoreKey])))", "#,0"),
    ("Stockout Rate %", "SafeRatio([Stockout Pair Count], [Reported Store Product Pairs])", "0.0%"),
    ("Average Closing Unit Cost AUD", "SafeRatio([Closing Inventory Cost AUD], [Closing On-Hand Units])", "#,0.00"),
    ("Inventory Coverage Ratio", "SafeRatio([Shipped Net Sales AUD], [Closing Inventory Cost AUD])", "0.00"),
    ("Working Capital Net AUD", "VarianceStrict([Shipped Net Sales AUD], [Closing Inventory Cost AUD])", "#,0.00"),
    ("Hardware Closing Inventory AUD", "CALCULATE([Closing Inventory Cost AUD], KEEPFILTERS('Subcategory'[Category] = \"Hardware\"))", "#,0.00"),
    ("Accessories Closing Inventory AUD", "CALCULATE([Closing Inventory Cost AUD], KEEPFILTERS('Subcategory'[Category] = \"Accessories\"))", "#,0.00"),
    ("Direct Margin Less Inventory AUD", "VarianceStrict(CALCULATE([Order Gross Margin AUD], KEEPFILTERS('Sales'[Channel] = \"Direct\")), [Closing Inventory Cost AUD])", "#,0.00"),
    ("Inventory to Backlog Ratio", "SafeRatio([Closing Inventory Cost AUD], [Open Backlog Sales AUD])", "0.00"),
    ("Closing Units per Active Store", "SafeRatio([Closing On-Hand Units], [Active Store Count])", "#,0.0"),

    # --- Layer 4: Disconnected Budget, Grain Guards & Variance (66..78) ---
    ("Is Below Budget Grain", "INT(ISFILTERED('Product') || ISFILTERED('Subcategory'[SubcategoryKey]) || ISFILTERED('Subcategory'[SubcategoryName]) || ISFILTERED('Subcategory'[DefaultMarginFloor]) || ISFILTERED('Store'[StoreKey]) || ISFILTERED('Store'[StoreName]) || ISFILTERED('Store'[CurrencyCode]) || ISFILTERED('Store'[StoreType]) || ISFILTERED('Customer') || ISFILTERED('Segment') || ISFILTERED('BridgeCustomerSegment') || ISFILTERED('Sales'[Channel]))", "0"),
    ("Is Whole Month Selection", "INT(COUNTROWS('Date') = CALCULATE(COUNTROWS('Date'), REMOVEFILTERS('Date'), VALUES('Date'[YearMonth])))", "0"),
    ("Matched Budget Amount", "IF([Is Below Budget Grain] = 0 && [Is Whole Month Selection] = 1, CALCULATE(SUM('Budget'[BudgetAmount]), TREATAS(VALUES('Date'[YearMonth]), 'Budget'[YearMonth]), TREATAS(VALUES('Subcategory'[Category]), 'Budget'[Category]), TREATAS(VALUES('Store'[Region]), 'Budget'[Region])))", "#,0.00"),
    ("Budget Variance Local", "VarianceStrict([Physical Net Sales], [Matched Budget Amount])", "#,0.00"),
    ("Budget Achievement %", "SafeRatio([Physical Net Sales], [Matched Budget Amount])", "0.0%"),
    ("Budget Variance AUD", "VarianceStrict([Order Net Sales AUD], [Matched Budget Amount])", "#,0.00"),
    ("FYTD Matched Budget", "CALCULATE([Matched Budget Amount], DATESYTD('Date'[Date], \"6/30\"))", "#,0.00"),
    ("FYTD Physical Sales", "CALCULATE([Physical Net Sales], DATESYTD('Date'[Date], \"6/30\"))", "#,0.00"),
    ("FYTD Budget Variance", "VarianceStrict([FYTD Physical Sales], [FYTD Matched Budget])", "#,0.00"),
    ("FYTD Budget Achievement %", "SafeRatio([FYTD Physical Sales], [FYTD Matched Budget])", "0.0%"),
    ("Hardware Budget Amount", "CALCULATE([Matched Budget Amount], KEEPFILTERS('Subcategory'[Category] = \"Hardware\"))", "#,0.00"),
    ("Services Budget Amount", "CALCULATE([Matched Budget Amount], KEEPFILTERS('Subcategory'[Category] = \"Services\"))", "#,0.00"),
    ("Budget Coverage Share %", "SafeRatio([Matched Budget Amount], CALCULATE([Matched Budget Amount], ALLSELECTED('Store'[Region])))", "0.0%"),

    # --- Layer 5: M2M Segment Allocation, Floor Margins, Time Intel & Executive KPIs (79..100) ---
    ("Segment Weight Here", "SUM('BridgeCustomerSegment'[AllocationPct])", "0.00"),
    ("Segment Weight Outer", "CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), ALLSELECTED('Segment'[SegmentName]))", "0.00"),
    ("Allocated Segment Sales", "VAR __outer = ALLSELECTED('Segment'[SegmentName])\nRETURN SUMX(VALUES('Customer'[CustomerKey]), VAR __wh = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct])) VAR __wo = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), __outer) RETURN AllocShare([Net Sales], __wh, __wo))", "#,0.00"),
    ("Allocated Segment Sales AUD", "VAR __outer = ALLSELECTED('Segment'[SegmentName])\nRETURN SUMX(VALUES('Customer'[CustomerKey]), VAR __wh = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct])) VAR __wo = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), __outer) RETURN AllocShare([Order Net Sales AUD], __wh, __wo))", "#,0.00"),
    ("Allocated Direct Segment Sales", "VAR __outer = ALLSELECTED('Segment'[SegmentName])\nRETURN SUMX(VALUES('Customer'[CustomerKey]), VAR __wh = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct])) VAR __wo = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), __outer) RETURN AllocShare([Direct Net Sales], __wh, __wo))", "#,0.00"),
    ("Allocated Segment Margin AUD", "VAR __outer = ALLSELECTED('Segment'[SegmentName])\nRETURN SUMX(VALUES('Customer'[CustomerKey]), VAR __wh = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct])) VAR __wo = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), __outer) RETURN AllocShare([Order Gross Margin AUD], __wh, __wo))", "#,0.00"),
    ("Allocated Segment Margin %", "SafeRatio([Allocated Segment Margin AUD], [Allocated Segment Sales AUD])", "0.0%"),
    ("Allocated Segment Share of Outer", "VAR __outer = ALLSELECTED('Segment'[SegmentName])\nVAR __num = [Allocated Segment Sales AUD]\nVAR __den = SUMX(VALUES('Customer'[CustomerKey]), VAR __wo = CALCULATE(SUM('BridgeCustomerSegment'[AllocationPct]), __outer) RETURN IF(__wo > 0, [Order Net Sales AUD]))\nRETURN SafeRatio(__num, __den)", "0.0%"),
    ("Expected Floor Margin", "SUMX(SUMMARIZE(ALLNOBLANKROW('Product'), 'Subcategory'[SubcategoryKey], 'Subcategory'[DefaultMarginFloor]), [Physical Net Sales] * 'Subcategory'[DefaultMarginFloor])", "#,0.00"),
    ("Excess Margin Over Floor", "MarginGap([Physical Gross Margin], [Physical Net Sales], SafeRatio([Expected Floor Margin], [Physical Net Sales]))", "#,0.00"),
    ("Excess Margin Share of Outer Region", "SafeRatio([Excess Margin Over Floor], CALCULATE([Physical Net Sales], ALLSELECTED('Store')))", "0.0%"),
    ("FYTD Net Sales", "CALCULATE([Net Sales], DATESYTD('Date'[Date], \"6/30\"))", "#,0.00"),
    ("PY Net Sales", "CALCULATE([Net Sales], SAMEPERIODLASTYEAR('Date'[Date]))", "#,0.00"),
    ("YoY Net Sales Delta", "VarianceStrict([Net Sales], [PY Net Sales])", "#,0.00"),
    ("YoY Net Sales %", "SafeRatio([YoY Net Sales Delta], [PY Net Sales])", "0.0%"),
    ("FYTD Gross Margin AUD", "CALCULATE([Order Gross Margin AUD], DATESYTD('Date'[Date], \"6/30\"))", "#,0.00"),
    ("PY Gross Margin AUD", "CALCULATE([Order Gross Margin AUD], SAMEPERIODLASTYEAR('Date'[Date]))", "#,0.00"),
    ("YoY Gross Margin AUD %", "SafeRatio(VarianceStrict([Order Gross Margin AUD], [PY Gross Margin AUD]), [PY Gross Margin AUD])", "0.0%"),
    ("Rolling 90D Net Sales", "VAR __end = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__end), CALCULATE([Net Sales], DATESINPERIOD('Date'[Date], __end, -90, DAY)))", "#,0.00"),
    ("Rolling 90D Physical Sales", "VAR __end = [Backlog Cutoff Date]\nRETURN IF(NOT ISBLANK(__end), CALCULATE([Physical Net Sales], DATESINPERIOD('Date'[Date], __end, -90, DAY)))", "#,0.00"),
    ("Executive Margin Efficiency", "SafeRatio([Excess Margin Over Floor], [Physical Gross Margin])", "0.0%"),
    ("Board Working Capital Index", "SafeRatio([Working Capital Net AUD], [Order Net Sales AUD])", "0.0%"),
]

assert len(ENTERPRISE_MEASURES) == 100, f"Expected 100 measures, got {len(ENTERPRISE_MEASURES)}"
assert len({m[0] for m in ENTERPRISE_MEASURES}) == 100, "Duplicate measure names in ENTERPRISE_MEASURES"
