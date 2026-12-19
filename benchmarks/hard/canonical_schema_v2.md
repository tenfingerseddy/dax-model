# DAX-Bench Hard v2 Canonical Schema (`dax-bench-hard-v2`)

Self-contained 50,000-row synthetic enterprise semantic model (`benchmarks/hard/model_v2/`, compatibilityLevel 1702, 100 interdependent measures, 6 model-level DAX UDFs in `functions.tmdl`, and 3 Calculation Groups).

## Tables and Columns

1. **`Date`** (marked Date table, 730 days: `2024-07-01` to `2026-06-30`, Australian July to June FY):
   - `Date` (date, key), `Year` (int), `FiscalYear` (`"FY2025"`, `"FY2026"`), `FiscalQuarter` (`"FY25 Q1"` to `"FY26 Q4"`), `YearMonth` (`"2024-07"` to `"2026-06"`), `MonthNumber` (1..12), `FiscalMonthOrder` (1..12, Jul=1..Jun=12), `IsWorkingDay` (boolean)
2. **`Subcategory`** (6 rows, snowflake parent of `Product`):
   - `SubcategoryKey` (int, key: 10..60), `SubcategoryName` (text), `Category` (`"Hardware"`, `"Accessories"`, `"Services"`), `DefaultMarginFloor` (double)
3. **`Product`** (24 physical products, `ProductKey = 1..24`; `Sales` includes 100 orphan `ProductKey = 999` rows creating a real VertiPaq Unknown/Blank Row -> `VALUES` has 25 rows, `DISTINCT` has 24):
   - `ProductKey` (int, key), `SKU` (`"SKU-001"`..`"SKU-024"`), `ProductName` (`"Product 01"`..`"Product 24"`), `SubcategoryKey` (int), `Color` (`"Black"`, `"Silver"`, `"Blue"`, `"Graphite"`; note `"Services"` has no `"Black"` products), `UnitCost` (double), `ListPrice` (double)
4. **`Store`** (8 stores, 2 stores per Region):
   - `StoreKey` (int, key: 1..8), `StoreName` (text), `Region` (`"NSW"`, `"VIC"`, `"QLD"`, `"NZ"`), `CurrencyCode` (`"AUD"`, `"NZD"`), `StoreType` (`"Flagship"`, `"Online"`, `"Outlet"`)
5. **`Customer`** (120 rows, `CustomerKey = 1..120`):
   - `CustomerKey` (int, key), `CustomerName` (`"Account 001"`..`"Account 120"`), `Tier` (`"Enterprise"`, `"SMB"`, `"Retail"`), `HomeRegion` (`"NSW"`, `"VIC"`, `"QLD"`, `"NZ"`)
6. **`Segment`** (4 rows: `1="Strategic"`, `2="Cloud"`, `3="Public"`, `4="Partner"`):
   - `SegmentKey` (int, key), `SegmentName` (text)
7. **`BridgeCustomerSegment`** (180 rows, M2M bridge; odd customers have 1 segment with weight `1.0`, even customers belong to 2 segments summing to `1.0`):
   - `CustomerKey` (int), `SegmentKey` (int), `AllocationPct` (double)
8. **`Sales`** (50,000 rows across 25,000 multi-line orders, 100 orphan `ProductKey = 999` rows, 500 `Quantity = 0` credit/sample rows, 19,500 `BLANK` discount rows):
   - `SalesOrderKey` (int), `OrderDate` (date), `ShipDate` (date, 2 to 10 days after `OrderDate`, crosses month and FY boundaries), `ProductKey` (int), `StoreKey` (int), `CustomerKey` (int), `Quantity` (int), `UnitPrice` (double), `DiscountAmount` (double, nullable), `Channel` (`"Direct"`, `"Partner"`)
9. **`InventorySnapshot`** (7,372 semi-monthly snapshots across 24 products x 8 stores with deliberate missing store-date gaps and genuine `0` stockout rows):
   - `SnapshotDate` (date), `ProductKey` (int), `StoreKey` (int), `OnHandQty` (int), `UnitSnapshotCost` (double)
10. **`Budget`** (240 rows, disconnected, grain = `YearMonth` x `Category` x `Region`, ~17% cells missing):
    - `YearMonth` (text), `Category` (text), `Region` (text), `BudgetAmount` (double)
11. **`FxRate`** (5 rows, disconnected SCD Type 2 effective-date exchange rates to AUD; `AUD = 1.0`, `NZD` shifts every 6 months):
    - `CurrencyCode` (text), `EffectiveFrom` (date), `EffectiveTo` (date), `RateToAUD` (double)
12. **`ThresholdParam`** (5 rows, disconnected):
    - `ThresholdValue` (`0.05`, `0.10`, `0.15`, `0.20`, `0.25`)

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
2. **`Channel View`** (`precedence: 15`, column `'Channel View'[Channel Slice]`):
   - `"All Channels"`: `SELECTEDMEASURE()`
   - `"Direct Only"`: `CALCULATE(SELECTEDMEASURE(), KEEPFILTERS('Sales'[Channel] = "Direct"))`
   - `"Partner Only"`: `CALCULATE(SELECTEDMEASURE(), KEEPFILTERS('Sales'[Channel] = "Partner"))`
   - `"Direct Share %"`: `DIVIDE(CALCULATE(SELECTEDMEASURE(), KEEPFILTERS('Sales'[Channel] = "Direct")), SELECTEDMEASURE())` (format `"0.0%"`)
3. **`Display Scale`** (`precedence: 10`, column `'Display Scale'[Scale]`):
   - `"Actual"`: `SELECTEDMEASURE()`
   - `"Thousands"`: `IF(ISSELECTEDMEASURE([Gross Margin %], [Order Count]), SELECTEDMEASURE(), DIVIDE(SELECTEDMEASURE(), 1000))`

## Model-Level DAX User-Defined Functions (`functions.tmdl`)

1. `FxConvert(amount: NUMERIC VAL, ccy: STRING VAL, asOfDate: DATETIME VAL)` -> Converts `amount` from `ccy` to AUD using SCD Type 2 `FxRate` active on `asOfDate`.
2. `SafeRatio(num: NUMERIC VAL, den: NUMERIC VAL)` -> Returns `IF(ISBLANK(num) || ISBLANK(den) || den = 0, BLANK(), DIVIDE(num, den))`.
3. `MarginGap(actualMargin: NUMERIC VAL, actualSales: NUMERIC VAL, floorRate: NUMERIC VAL)` -> Returns `SafeRatio(actualMargin, actualSales) - floorRate`.
4. `AllocShare(baseExpr: NUMERIC EXPR, weightCell: NUMERIC VAL)` -> Evaluates `baseExpr` scaled by `weightCell` (`IF(ISBLANK(weightCell), BLANK(), baseExpr * weightCell)`).
5. `DiscountRate(discAmt: NUMERIC VAL, grossAmt: NUMERIC VAL)` -> Returns `SafeRatio(discAmt, grossAmt)`.
6. `VarianceStrict(actualVal: NUMERIC VAL, targetVal: NUMERIC VAL)` -> Returns `IF(ISBLANK(targetVal) || targetVal = 0, BLANK(), DIVIDE(actualVal - targetVal, targetVal))`.

## Enterprise 100-Measure Catalog (on `'Sales'`)

The full model defines **100 interdependent measures** across 6 architectural layers (see `benchmarks/hard/model_v2/definition/tables/Sales.tmdl`):

- **Layer 1 (Core Primitives, 15 measures):** `[Gross Sales]`, `[Total Discount]`, `[Net Sales]`, `[Total Units]`, `[Total COGS]`, `[Gross Margin]`, `[Gross Margin %]`, `[Order Count]`, `[Line Count]`, `[Active Customers]`, `[Discount Rate %]`, `[Avg Unit Price]`, `[Avg Order Value]`, `[Shipped Net Sales]`, `[Shipped Units]`.
- **Layer 2 (Channel, Fulfillment, & Data-Quality Splits, 15 measures):** `[Direct Net Sales]`, `[Partner Net Sales]`, `[Direct Mix %]`, `[Partner Mix %]`, `[Direct Gross Margin]`, `[Partner Gross Margin]`, `[Direct Margin %]`, `[Partner Margin %]`, `[Zero Qty Line Count]`, `[Orphan Product Sales]`, `[Orphan Product Lines]`, `[Clean Product Net Sales]`, `[Clean Product Margin]`, `[Clean Product Margin %]`, `[Discounted Line Share %]`.
- **Layer 3 (Time Intelligence & Fiscal Running Totals, 20 measures):** `[Net Sales FYTD]`, `[Net Sales PY]`, `[Net Sales YoY]`, `[Net Sales YoY %]`, `[Gross Margin FYTD]`, `[Gross Margin PY]`, `[Gross Margin YoY %]`, `[Units FYTD]`, `[Units PY]`, `[Orders FYTD]`, `[Orders PY]`, `[Orders YoY %]`, `[Shipped Sales FYTD]`, `[Shipped Sales PY]`, `[Net Sales R30D]`, `[Net Sales R90D]`, `[Net Sales PQ]`, `[Net Sales QoQ %]`, `[Working Day Count]`, `[Sales Per Working Day]`.
- **Layer 4 (FX Conversion, Segment Bridge, & Budget Variance, 20 measures):** `[Net Sales AUD]`, `[Gross Margin AUD]`, `[Gross Margin AUD %]`, `[Net Sales AUD FYTD]`, `[Net Sales AUD PY]`, `[Net Sales AUD YoY %]`, `[FX Impact on Sales]`, `[Budget Total]`, `[Budget Scoped]`, `[Budget Variance]`, `[Budget Variance %]`, `[Budget Attainment %]`, `[Budget Variance AUD]`, `[Segment Allocated Sales]`, `[Segment Allocated Margin]`, `[Segment Allocated Margin %]`, `[Segment Allocated Sales AUD]`, `[Segment Allocated FYTD]`, `[Segment Allocated PY]`, `[Segment Allocated YoY %]`.
- **Layer 5 (Semi-Additive Inventory, Stockouts, & Working Capital, 15 measures):** `[Latest Snapshot Date]`, `[Ending On Hand Units]`, `[Ending Inventory Value]`, `[Inventory Stockout Count]`, `[Active SKU Store Pairs]`, `[In Stock Rate %]`, `[Avg Daily Units R30D]`, `[Days of Inventory]`, `[Inventory Turnover R90D]`, `[Inventory Cover Flag]`, `[Ending Inventory Value AUD]`, `[Margin to Inventory Ratio]`, `[Working Capital Efficiency]`, `[Stockout Risk Sales]`, `[Clean Inventory Value]`.
- **Layer 6 (Executive KPIs, Category Shares, & Margin Floors, 15 measures):** `[Category Net Sales]`, `[Share of Category Sales %]`, `[Region Net Sales]`, `[Share of Region Sales %]`, `[Weighted Margin Floor %]`, `[Margin Floor Gap %]`, `[Floor Compliant Flag]`, `[Net Sales Above Threshold]`, `[Store Net Sales Rank]`, `[Customer Tier Net Sales]`, `[Customer Share of Tier %]`, `[Direct vs Partner Margin Spread]`, `[Executive Health Index]`, `[AUD Budget Attainment %]`, `[Clean AUD Margin %]`.
