# DAX-Bench Hard Canonical Schema (`dax-bench-hard`)

All tasks in `benchmarks/hard/dax_bench_hard_v1.json` target this self-contained synthetic semantic model (`benchmarks/hard/model/`).

## Tables and Columns

1. **`Date`** (marked Date table, `2024-07-01` to `2026-06-30`, Australian July to June FY):
   - `Date` (date, key), `Year` (int), `FiscalYear` (text: `"FY2025"`, `"FY2026"`), `FiscalQuarter` (text: `"FY25 Q1"` to `"FY26 Q4"`), `YearMonth` (text: `"2024-07"` to `"2026-06"`), `MonthNumber` (int 1 to 12), `FiscalMonthOrder` (int 1 to 12, Jul=1 to Jun=12), `IsWorkingDay` (boolean)
2. **`Subcategory`** (snowflake parent of `Product`):
   - `SubcategoryKey` (int, key), `SubcategoryName` (text), `Category` (text: `"Hardware"`, `"Accessories"`, `"Services"`), `DefaultMarginFloor` (double)
3. **`Product`**:
   - `ProductKey` (int, key: `1..8`; `Sales` includes unmatched orphan `ProductKey = 999` not present in `Product`, creating a real VertiPaq Unknown/Blank Row)
   - `SKU` (text), `ProductName` (text), `SubcategoryKey` (int), `Color` (text: `"Black"`, `"Silver"`, `"Blue"`), `UnitCost` (double), `ListPrice` (double)
4. **`Store`**:
   - `StoreKey` (int, key: `1..4`), `StoreName` (text), `Region` (text: `"NSW"`, `"VIC"`, `"QLD"`, `"NZ"`), `CurrencyCode` (text: `"AUD"`, `"NZD"`), `StoreType` (text: `"Flagship"`, `"Online"`, `"Outlet"`)
5. **`Customer`**:
   - `CustomerKey` (int, key: `1..6`), `CustomerName` (text), `Tier` (text: `"Enterprise"`, `"SMB"`, `"Retail"`), `HomeRegion` (text)
6. **`Segment`**:
   - `SegmentKey` (int, key: `1..4`), `SegmentName` (text: `"Strategic"`, `"Cloud"`, `"Public"`, `"Partner"`)
7. **`BridgeCustomerSegment`** (many-to-many bridge; shared customers belong to two segments with `AllocationPct` summing to `1.0` per customer):
   - `CustomerKey` (int), `SegmentKey` (int), `AllocationPct` (double)
8. **`Sales`** (fact table):
   - `SalesOrderKey` (int), `OrderDate` (date), `ShipDate` (date), `ProductKey` (int, includes orphan `999`), `StoreKey` (int), `CustomerKey` (int), `Quantity` (int, includes a zero-quantity row), `UnitPrice` (double), `DiscountAmount` (double, nullable/BLANK), `Channel` (text: `"Direct"`, `"Partner"`)
9. **`InventorySnapshot`** (semi-additive periodic snapshot with irregular dates, per-store gaps, and genuine `0` stockout rows distinct from `BLANK`):
   - `SnapshotDate` (date), `ProductKey` (int), `StoreKey` (int), `OnHandQty` (int), `UnitSnapshotCost` (double)
10. **`Budget`** (disconnected table, grain = `YearMonth` x `Category` x `Region`):
    - `YearMonth` (text), `Category` (text), `Region` (text), `BudgetAmount` (double)
11. **`FxRate`** (disconnected SCD Type 2 effective-date exchange rates to AUD):
    - `CurrencyCode` (text: `"AUD"`, `"NZD"`), `EffectiveFrom` (date), `EffectiveTo` (date), `RateToAUD` (double)
12. **`ThresholdParam`** (disconnected what-if parameter table):
    - `ThresholdValue` (double: `0.05`, `0.10`, `0.15`, `0.20`, `0.25`)

## Relationships (single-direction Many -> One)

- `Sales[OrderDate] -> Date[Date]` (Active)
- `Sales[ShipDate] -> Date[Date]` (Inactive)
- `Sales[ProductKey] -> Product[ProductKey]` (Active, orphan `999` triggers VertiPaq Unknown/Blank Row)
- `Product[SubcategoryKey] -> Subcategory[SubcategoryKey]` (Active snowflake)
- `Sales[StoreKey] -> Store[StoreKey]` (Active)
- `Sales[CustomerKey] -> Customer[CustomerKey]` (Active)
- `InventorySnapshot[SnapshotDate] -> Date[Date]` (Active)
- `InventorySnapshot[ProductKey] -> Product[ProductKey]` (Active)
- `InventorySnapshot[StoreKey] -> Store[StoreKey]` (Active)
- `BridgeCustomerSegment[CustomerKey] -> Customer[CustomerKey]` (Active, single-direction `Bridge -> Customer`)
- `BridgeCustomerSegment[SegmentKey] -> Segment[SegmentKey]` (Active, single-direction `Bridge -> Segment`)

## Calculation Groups

1. **`Time Calc`** (`precedence: 20`, column `'Time Calc'[Time Calculation]`):
   - `"Current"`: `SELECTEDMEASURE()`
   - `"FYTD"`: `CALCULATE(SELECTEDMEASURE(), DATESYTD('Date'[Date], "6/30"))`
   - `"PY"`: `CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date]))`
   - `"YoY %"`: `VAR Cur = SELECTEDMEASURE() VAR Prev = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date])) RETURN DIVIDE(Cur - Prev, Prev)` (format `"0.0%"`)
2. **`Display Scale`** (`precedence: 10`, column `'Display Scale'[Scale]`):
   - `"Actual"`: `SELECTEDMEASURE()`
   - `"Thousands"`: `IF(ISSELECTEDMEASURE([Gross Margin %], [Order Count]), SELECTEDMEASURE(), DIVIDE(SELECTEDMEASURE(), 1000))`

## Base Measures (on `'Sales'`)

- `[Net Sales]` = `SUMX('Sales', 'Sales'[Quantity] * 'Sales'[UnitPrice] - COALESCE('Sales'[DiscountAmount], 0))`
- `[Total Units]` = `SUM('Sales'[Quantity])`
- `[Gross Margin]` = `SUMX('Sales', 'Sales'[Quantity] * ('Sales'[UnitPrice] - RELATED('Product'[UnitCost])) - COALESCE('Sales'[DiscountAmount], 0))`
- `[Gross Margin %]` = `DIVIDE([Gross Margin], [Net Sales])`
- `[Order Count]` = `DISTINCTCOUNT('Sales'[SalesOrderKey])`
