# Phase 4 — Power BI Architecture Blueprint

**Source:** the three deployed views in `claude-code-kabir-6035.thelook_analytics`
**Deliverable:** data model, DAX measure library, three executive pages
**Status:** design specification — no `.pbix` is built here

---

## 0. Design brief

The model must serve three audiences from one semantic layer:

| Page | Audience | Decision it supports |
|---|---|---|
| Web Funnel | Growth / Marketing | Where do sessions die, and does channel mix matter? |
| Supply Chain Health | Operations | Which lanes waste freight, and what does service cost? |
| Customer Retention | CRM / Finance | Who is worth keeping, and what is the retention budget? |

Three constraints inherited from Phases 1–3 shape every decision below:

1. **The session↔order link is probabilistic, not a key.** `events` and `orders` have no foreign key; the link is a mutual-nearest-neighbour match graded by `order_link_confidence`. The model must not let a user innocently drag session counts and order revenue into one visual as though they were joined facts.
2. **The RFM/LTV view is a snapshot as of the pinned `ANALYSIS_DATE`.** It is not a time series and must never be sliced by the date dimension.
3. **Some measures are method-correct but generator-driven** (safety stock, lead-time variance). Those are shipped with an on-canvas caveat, not buried.

---

## 1. Data model

### 1.1 Schema overview

```mermaid
erDiagram
    DimDate            ||--o{ FactSessions      : "session_date_utc"
    DimDate            ||--o{ FactOrderItems    : "order_date_utc (active)"
    DimDate            ||--o{ FactOrderItems    : "shipped/delivered (inactive)"
    DimCustomer        ||--o{ FactSessions      : "user_key"
    DimCustomer        ||--o{ FactOrderItems    : "user_key"
    DimCustomer        ||--|| FactCustomerSnap  : "user_key (1:1)"
    DimProduct         ||--o{ FactOrderItems    : "product_id"
    DimDistributionCtr ||--o{ FactOrderItems    : "fulfilling_dc_id"
    DimTrafficSource   ||--o{ FactSessions      : "traffic_source"
    DimFunnelStage     }o..o{ FactSessions      : "disconnected"
    ParamServiceLevel  }o..o{ FactOrderItems    : "disconnected what-if"
```

### 1.2 Tables, grain and source

| Table | Type | Grain | Source | Rows |
|---|---|---|---|---|
| `FactSessions` | Fact | one web session | `vw_session_funnel` | ~681,000 |
| `FactOrderItems` | Fact | one shipped unit | `vw_supply_chain_ops` | ~179,000 |
| `FactCustomerSnap` | Periodic snapshot fact | one customer @ ANALYSIS_DATE | `vw_customer_rfm_ltv` | 100,000 |
| `DimCustomer` | Dimension | one customer | `vw_customer_rfm_ltv` (attributes only) | 100,001 |
| `DimProduct` | Dimension | one product | `products` | ~29,120 |
| `DimDistributionCentre` | Dimension | one DC | `distribution_centers` | 10 |
| `DimTrafficSource` | Dimension | one channel | derived, 5 values | 5 |
| `DimDate` | Dimension | one day | generated | ~2,800 |
| `DimFunnelStage` | Disconnected | one funnel rung | static, 3 rows | 3 |
| `ParamServiceLevel` | Disconnected | what-if | generated 0.80–0.99 | 20 |

### 1.3 The five modelling decisions that matter

**(a) Split the RFM view into a dimension and a snapshot fact.**
`vw_customer_rfm_ltv` is 42 columns of mixed content: descriptive attributes (`gender`, `country`, `acquisition_source`, `rfm_segment`) and additive/semi-additive measures (`historical_ltv_margin`, `predicted_ltv_12m`, `frequency_orders`). Loading it as one table invites users to `SUM` a dimension column.

- `DimCustomer` — keys and attributes only. Used for slicing.
- `FactCustomerSnap` — the numeric RFM/LTV columns, 1:1 to `DimCustomer`.

`FactCustomerSnap` has **no relationship to `DimDate`**. It is a snapshot taken at one instant; joining it to the calendar would let a user filter to March 2024 and see an LTV figure computed as of August 2026. Mark it clearly (`⚠ Snapshot @ 2026-08-13`) in the field list description.

**(b) `FactSessions` is 73% anonymous — use an Unknown member, not a null.**
Only purchase sessions carry a `user_id` (§4.3 of the project log). A null foreign key silently drops those rows from any customer-filtered visual, which would make "sessions by segment" understate traffic by ~3×.

Handle in the Power Query step:
```
user_key = if [user_id] = null then -1 else [user_id]
```
and add a matching `-1 / "Anonymous / Not signed in"` row to `DimCustomer`. Every customer-sliced session visual then shows the anonymous bucket explicitly rather than hiding it.

**(c) `DimDate` is role-playing — one active relationship, the rest inactive.**
`FactOrderItems` carries four dates: `order_date_utc`, `shipped_at`, `delivered_at`, `returned_at`.

- **Active:** `order_date_utc` → `DimDate[Date]`. Demand is what the business plans on, and Phase 3 established that `orders.created_at` is the correct demand clock.
- **Inactive:** shipped / delivered / returned, activated per measure with `USERELATIONSHIP`.

Do **not** duplicate `DimDate` into `DimShipDate` etc. unless a page genuinely needs two date grains side by side; inactive relationships plus `USERELATIONSHIP` keep one calendar and one set of slicers.

Mark `DimDate` as a date table (`Mark as date table`) so the time-intelligence functions behave.

**(d) Never join `FactSessions` to `FactOrderItems`.**
This is the single most important guardrail in the model. The tables are at different grains (session vs shipped unit) and their linkage is a probabilistic match, not a key. A fact-to-fact relationship would produce plausible, wrong revenue-per-session numbers.

Instead: both facts relate to the **conformed dimensions** (`DimDate`, `DimCustomer`), and any cross-fact metric is expressed as a ratio of two independently-filtered measures. Where session-level revenue is genuinely needed, it comes from `FactSessions`' own `net_revenue` column, which carries `order_link_confidence` alongside it — and the page ships a confidence slicer defaulted to `same_hour` + `same_day`.

**(e) Single-direction filtering everywhere; one bridge, no bidirectional flags.**
All dimension→fact relationships are single-direction (dimension filters fact). Bidirectional filtering is not used, because with two facts sharing `DimCustomer` it creates ambiguous paths — Power BI would resolve `FactSessions → DimCustomer → FactOrderItems` and quietly cross-filter sessions by shipment activity.

Where a many-to-many genuinely arises (a customer belongs to multiple product categories they have bought), resolve it with an explicit **bridge table** `BridgeCustomerCategory (user_key, category)` and `CROSSFILTER` inside the specific measure that needs it, rather than flipping a model-wide switch.

### 1.4 Storage and refresh

- **Import mode.** The whole model is ~860k fact rows — trivially in-memory, and DirectQuery to BigQuery would make every slicer interaction a billed query.
- **Incremental refresh** on `FactOrderItems` and `FactSessions`: archive beyond 3 years, refresh a rolling 30-day window. Requires `RangeStart`/`RangeEnd` parameters folded into the BigQuery query so the predicate pushes down.
- **⚠ Source drift:** §8.2 of the project log documents that TheLook mutates historical rows. Incremental refresh with an archive partition will *freeze* old data — which is desirable for reporting stability, but means the model and a fresh SQL query will diverge. Document this in the report's "About" page.
- **Column hygiene:** drop `email`, `first_name`, `last_name` at the Power Query step. They are PII, they are not used by any visual, and they inflate the model's dictionary. Keep `user_key` only.

---

## 2. DAX measure library

Organised into a dedicated `_Measures` table. Naming: business language, no Hungarian prefixes. Every measure carries an explicit format string.

### 2.1 Base measures

```dax
Sessions = COUNTROWS ( FactSessions )

Units Shipped = COUNTROWS ( FactOrderItems )

Gross Revenue = SUM ( FactOrderItems[sale_price] )

Net Revenue =
CALCULATE (
    SUM ( FactOrderItems[sale_price] ),
    FactOrderItems[is_returned] = FALSE ()
)

COGS =
CALCULATE (
    SUM ( FactOrderItems[cost] ),
    FactOrderItems[is_returned] = FALSE ()
)

Gross Margin = [Net Revenue] - [COGS]

Gross Margin % =
DIVIDE ( [Gross Margin], [Net Revenue] )        -- format: 0.0%
```

> `Net Revenue` excludes returned lines deliberately. Phase 1 established that gross revenue flatters high-return customers, who can be value-destroying once reverse logistics is priced in.

### 2.2 Funnel measures (Page 1)

```dax
Sessions Reached Product =
CALCULATE ( [Sessions], FactSessions[reached_product] = TRUE () )

Sessions Reached Cart =
CALCULATE ( [Sessions], FactSessions[reached_cart] = TRUE () )

Sessions Reached Purchase =
CALCULATE ( [Sessions], FactSessions[reached_purchase] = TRUE () )

Product to Cart Rate =
DIVIDE ( [Sessions Reached Cart], [Sessions Reached Product] )

Cart to Purchase Rate =
DIVIDE ( [Sessions Reached Purchase], [Sessions Reached Cart] )

Session Conversion Rate =
DIVIDE ( [Sessions Reached Purchase], [Sessions] )

Bounce Rate =
DIVIDE ( CALCULATE ( [Sessions], FactSessions[is_bounce] = TRUE () ), [Sessions] )

Explicit Cart Abandonment Rate =
DIVIDE (
    CALCULATE ( [Sessions], FactSessions[abandoned_cart] = TRUE () ),
    [Sessions Reached Cart]
)
```

**The funnel visual is driven by a disconnected stage table**, so one bar chart renders all three rungs:

```dax
-- DimFunnelStage: (StageOrder, StageName)
--   1, "Product View"   2, "Add to Cart"   3, "Purchase"

Funnel Sessions =
SWITCH (
    SELECTEDVALUE ( DimFunnelStage[StageOrder] ),
    1, [Sessions Reached Product],
    2, [Sessions Reached Cart],
    3, [Sessions Reached Purchase],
    BLANK ()
)

Funnel Step Conversion =
SWITCH (
    SELECTEDVALUE ( DimFunnelStage[StageOrder] ),
    1, 1,                                  -- entry rung is the 100% base
    2, [Product to Cart Rate],
    3, [Cart to Purchase Rate],
    BLANK ()
)

Funnel Drop-off Sessions =
VAR ThisStage = [Funnel Sessions]
VAR PriorStage =
    SWITCH (
        SELECTEDVALUE ( DimFunnelStage[StageOrder] ),
        1, [Sessions],
        2, [Sessions Reached Product],
        3, [Sessions Reached Cart]
    )
RETURN
    PriorStage - ThisStage
```

> **Deliberately absent: a Homepage rung.** Phase 1 path analysis found `home` in only 12.91% of sessions and `product` in 100%. A four-rung funnel starting at Homepage would show a fictitious 87% drop-off at step one.

### 2.3 Supply chain measures (Page 2)

```dax
Avg Fulfillment Hours = AVERAGE ( FactOrderItems[fulfillment_hours] )

Avg Fulfillment Days = DIVIDE ( [Avg Fulfillment Hours], 24 )

Avg Transit Hours = AVERAGE ( FactOrderItems[transit_hours] )

Units Delivered =                      -- uses the INACTIVE delivery relationship
CALCULATE (
    [Units Shipped],
    USERELATIONSHIP ( FactOrderItems[delivered_at], DimDate[Date] ),
    NOT ISBLANK ( FactOrderItems[delivered_at] )
)

% Suboptimal Fulfillment =
DIVIDE (
    CALCULATE ( [Units Shipped], FactOrderItems[is_suboptimal_fulfillment] = TRUE () ),
    [Units Shipped]
)

Excess Freight Cost =
SUM ( FactOrderItems[excess_freight_cost_usd] )     -- format: \$#,0

Avoidable Distance % =
DIVIDE (
    SUM ( FactOrderItems[excess_distance_km] ),
    SUM ( FactOrderItems[actual_dc_km] )
)

Return Rate =
DIVIDE ( CALCULATE ( [Units Shipped], FactOrderItems[is_returned] = TRUE () ), [Units Shipped] )
```

**Month-over-month margin**, the measure the brief calls for:

```dax
Gross Margin % PM =
CALCULATE ( [Gross Margin %], DATEADD ( DimDate[Date], -1, MONTH ) )

Gross Margin % MoM (pp) =
VAR Curr = [Gross Margin %]
VAR Prev = [Gross Margin % PM]
RETURN
    IF ( NOT ISBLANK ( Prev ), Curr - Prev )        -- format: +0.0;-0.0 " pp"
```

> Reported in **percentage points**, not as a percent-of-a-percent. "Margin fell 2 pp" is unambiguous; "margin fell 4%" is not.

**Inventory policy with a what-if service level:**

```dax
-- ParamServiceLevel = GENERATESERIES ( 0.80, 0.99, 0.01 )

Service Level = SELECTEDVALUE ( ParamServiceLevel[Service Level], 0.95 )

Service Level z = NORM.S.INV ( [Service Level] )

Avg Daily Demand =
VAR Days = DISTINCTCOUNT ( FactOrderItems[order_date_utc] )
RETURN DIVIDE ( [Units Shipped], Days )

Sigma Demand =
VAR DailyTotals =
    ADDCOLUMNS (
        VALUES ( FactOrderItems[order_date_utc] ),
        "@Units", CALCULATE ( [Units Shipped] )
    )
RETURN
    STDEVX.P ( DailyTotals, [@Units] )

Avg Lead Time Days = DIVIDE ( AVERAGE ( FactOrderItems[fulfillment_hours] ), 24 )

SD Lead Time Days = DIVIDE ( STDEV.S ( FactOrderItems[fulfillment_hours] ), 24 )

Safety Stock Units =
VAR z      = [Service Level z]
VAR dbar   = [Avg Daily Demand]
VAR sigmaD = [Sigma Demand]
VAR Lbar   = [Avg Lead Time Days]
VAR sigmaL = [SD Lead Time Days]
RETURN
    z * SQRT ( Lbar * sigmaD ^ 2 + dbar ^ 2 * sigmaL ^ 2 )

Safety Stock (Demand Only) =                -- the trustworthy floor, see caveat
[Service Level z] * SQRT ( [Avg Lead Time Days] * [Sigma Demand] ^ 2 )

Reorder Point Units =
[Avg Daily Demand] * [Avg Lead Time Days] + [Safety Stock Units]

Safety Stock Coverage Days =
DIVIDE ( [Safety Stock Units], [Avg Daily Demand] )

Safety Stock Working Capital =
[Safety Stock Units] * AVERAGE ( FactOrderItems[cost] )

Lead Time Share of Variance =
VAR DemandTerm = [Avg Lead Time Days] * [Sigma Demand] ^ 2
VAR LeadTerm   = [Avg Daily Demand] ^ 2 * [SD Lead Time Days] ^ 2
RETURN
    DIVIDE ( LeadTerm, DemandTerm + LeadTerm )
```

> **`Lead Time Share of Variance` exists to be displayed, not hidden.** Phase 3 measured it at 81–94%, driven by a synthetic uniform lead-time draw. The page shows it beside the safety-stock KPI so no one quotes the headline number without seeing what backs it.

### 2.4 Retention measures (Page 3)

The lapse threshold is the **data-derived 627 days** from Phase 1 (p80 of the observed inter-purchase gap), not the textbook 180.

```dax
Lapse Threshold Days = 627

Active Customers =
CALCULATE (
    DISTINCTCOUNT ( FactOrderItems[user_key] ),
    DATESINPERIOD ( DimDate[Date], MAX ( DimDate[Date] ), -[Lapse Threshold Days], DAY )
)

Active Customers 30d Ago =
CALCULATE (
    DISTINCTCOUNT ( FactOrderItems[user_key] ),
    DATESINPERIOD ( DimDate[Date], MAX ( DimDate[Date] ) - 30, -[Lapse Threshold Days], DAY )
)

Churned Customers (30d) =
VAR EndDate   = MAX ( DimDate[Date] )
VAR Threshold = [Lapse Threshold Days]
VAR ActiveNow =
    CALCULATETABLE (
        VALUES ( FactOrderItems[user_key] ),
        DATESINPERIOD ( DimDate[Date], EndDate, -Threshold, DAY )
    )
VAR ActivePrior =
    CALCULATETABLE (
        VALUES ( FactOrderItems[user_key] ),
        DATESINPERIOD ( DimDate[Date], EndDate - 30, -Threshold, DAY )
    )
RETURN
    COUNTROWS ( EXCEPT ( ActivePrior, ActiveNow ) )

Rolling 30-Day Churn Rate =
DIVIDE ( [Churned Customers (30d)], [Active Customers 30d Ago] )
```

> `EXCEPT` computes a genuine set difference — customers who *were* active and no longer are. Subtracting two counts would net off new customers against churned ones and understate churn whenever acquisition is healthy.

**Cohort retention**, driven by `DimCustomer[Cohort Month]` (calculated column from `first_order_date_utc`):

```dax
Cohort Size =
CALCULATE (
    DISTINCTCOUNT ( FactOrderItems[user_key] ),
    REMOVEFILTERS ( DimDate )
)

Months Since First Order =
VAR CohortStart = MIN ( DimCustomer[Cohort Month] )
VAR ThisMonth   = MIN ( DimDate[MonthStart] )
RETURN DATEDIFF ( CohortStart, ThisMonth, MONTH )

Cohort Retention % =
DIVIDE ( DISTINCTCOUNT ( FactOrderItems[user_key] ), [Cohort Size] )
```

**Value measures** (from the snapshot fact — never date-sliced):

```dax
Historical Margin  = SUM ( FactCustomerSnap[historical_ltv_margin] )
Predicted LTV 12m  = SUM ( FactCustomerSnap[predicted_ltv_12m] )
Customers          = DISTINCTCOUNT ( FactCustomerSnap[user_key] )
Avg Order Value    = AVERAGE ( FactCustomerSnap[avg_order_value] )

Value at Risk =
CALCULATE (
    [Historical Margin],
    FactCustomerSnap[rfm_segment] IN { "At Risk - High Value", "Cannot Lose Them" }
)

Forward Value at Risk =
CALCULATE (
    [Predicted LTV 12m],
    FactCustomerSnap[rfm_segment] IN { "At Risk - High Value", "Cannot Lose Them" }
)

Retention Gap =
[Value at Risk] - [Forward Value at Risk]
```

> `Retention Gap` is the headline of Page 3. Measured on the current snapshot: **7,772 customers** in those two segments hold **$869,378** of historical margin against just **$2,650** of forward 12-month value — a gap of **$866,728**. That number *is* the business case for a retention budget.
>
> (Absolute figures drift between refreshes — see §8.2 of the project log — so the card is built from the measure, never a typed constant.)

**LTV:CAC — with an honest dependency:**

```dax
-- ParamCAC = GENERATESERIES ( 5, 100, 5 )
Assumed CAC = SELECTEDVALUE ( ParamCAC[CAC], 25 )

LTV to CAC =
DIVIDE ( DIVIDE ( [Predicted LTV 12m], [Customers] ), [Assumed CAC] )
```

> ⚠ **TheLook contains no marketing spend**, so CAC cannot be derived — it is a what-if input, and the visual is labelled "assumed CAC" with the parameter slicer adjacent. Presenting a computed-looking LTV:CAC from data that has no cost side would be fabrication.

---

## 3. Page layouts

Common chrome on every page: a slim header (report title, `DimDate` range slicer, last-refresh timestamp), and a footer strip carrying the pinned `ANALYSIS_DATE` and a link to the methodology page.

### 3.1 Page 1 — Web Funnel

```
┌──────────────────────────────────────────────────────────────────────────┐
│ WEB FUNNEL                    [Date range] [Channel] [Country] [Device]  │
├──────────┬──────────┬──────────┬──────────┬──────────────────────────────┤
│ Sessions │ CVR      │ Cart     │ Bounce   │  KPI row (4 cards + sparkline)│
│ 680,950  │ 26.32%   │ 63.27%   │ 18.38%   │                              │
├──────────┴──────────┴──────────┴──────────┴──────────────────────────────┤
│  FUNNEL (DimFunnelStage bar)         │  CONVERSION BY CHANNEL           │
│  Product View  ████████████ 680,949  │  (bar + 95% Wilson error bars)   │
│  Add to Cart   ███████▌     430,806  │  Facebook 26.55% ├─┤             │
│  Purchase      ███▏         179,212  │  Organic  26.43% ├─┤             │
│                                      │  Email    26.35% ├─┤             │
│  step conv: 63.27% → 41.60%          │  YouTube  26.28% ├─┤             │
│                                      │  Adwords  26.18% ├─┤             │
├──────────────────────────────────────┼──────────────────────────────────┤
│  DROP-OFF BY STEP (waterfall)        │  PATH ARCHETYPES (treemap)       │
│  drop_off_step × Sessions            │  path_signature × Sessions       │
├──────────────────────────────────────┴──────────────────────────────────┤
│  ⓘ Channels are statistically indistinguishable (χ² p = 0.345).          │
│     Allocate on cost-per-session, not conversion rate.                   │
└──────────────────────────────────────────────────────────────────────────┘
```

- **Slicers:** date range, `DimTrafficSource`, `DimCustomer[country]`, `FactSessions[browser]`.
- **Error bars are mandatory** on the channel chart. Phase 2 showed the whole channel spread is ~0.4pp and statistically indistinguishable; a bare bar chart would invite a spurious "Facebook is our best channel" conclusion. The bars make the overlap visible, and the callout states the test result.
- **Drill-through** from any funnel rung → a session-detail page filtered to that stage.
- **Not built:** revenue-per-session by channel. Session→order attribution is probabilistic; that visual would look authoritative and be unsound.

### 3.2 Page 2 — Supply Chain Health

```
┌──────────────────────────────────────────────────────────────────────────┐
│ SUPPLY CHAIN HEALTH        [Date] [DC] [Category] [US / International]   │
├──────────┬──────────┬──────────┬──────────┬──────────────────────────────┤
│ Units    │ Avg lead │ % subopt │ Excess   │  KPI row                     │
│ 179.2K   │ 35.5 h   │ 79.5%    │ $2.80M   │                              │
├──────────┴──────────┴──────────┴──────────┴──────────────────────────────┤
│  NETWORK EFFICIENCY (grouped bar, US vs International)                   │
│  actual_dc_km  vs  nearest_stocked_km  per segment                       │
│  US: 1,755 → 398 km   ⇒ 67.3% avoidable        International: 12.8%     │
├──────────────────────────────────────┬──────────────────────────────────┤
│  EXCESS FREIGHT BY DC (bar, ranked)  │  MAP: customer state → DC lane   │
│  excess_freight_cost_usd by DC       │  bubble = excess_distance_km     │
├──────────────────────────────────────┼──────────────────────────────────┤
│  DEMAND FORECAST (line + PI band)    │  INVENTORY POLICY (table)        │
│  actual vs 90-day forecast           │  category │ SS │ ROP │ EOQ │ WC  │
│                                      │  [service level what-if slider]  │
├──────────────────────────────────────┴──────────────────────────────────┤
│  ⚠ 81–94% of safety-stock variance comes from lead-time variability,     │
│    which is synthetic in this dataset. Demand-only floor shown in grey.  │
└──────────────────────────────────────────────────────────────────────────┘
```

- **The what-if slider is the centrepiece.** Dragging service level 90 → 99% updates safety stock, working capital and coverage days live. That is the executive trade-off from Phase 3 made interactive.
- **The caveat banner is a permanent visual**, not a tooltip. `Lead Time Share of Variance` renders beside the safety-stock KPI, and `Safety Stock (Demand Only)` renders as a grey reference bar behind the headline figure.
- **Not built:** a Memphis-vs-Houston DC performance comparison. Phase 2 showed lead times are a uniform random draw with no DC effect (Welch p = 0.616); a "DC league table" would rank pure noise and invite someone to manage a warehouse against it.

### 3.3 Page 3 — Customer Retention

```
┌──────────────────────────────────────────────────────────────────────────┐
│ CUSTOMER RETENTION      [Segment] [Acquisition source] [Country] [Cohort]│
├──────────┬──────────┬──────────┬──────────┬──────────────────────────────┤
│ Customers│ Active   │ 30d churn│ Retention│  KPI row                     │
│ 100,000  │ measure  │ measure  │ GAP      │                              │
│          │          │          │ $866,728 │  ← the headline              │
├──────────┴──────────┴──────────┴──────────┴──────────────────────────────┤
│  RFM SEGMENT MATRIX (5×5 heatmap: R quintile × FM score)                 │
│  cell colour = Historical Margin, cell label = customer count            │
├──────────────────────────────────────┬──────────────────────────────────┤
│  SEGMENT VALUE (butterfly bar)       │  COHORT RETENTION (triangle)     │
│  historical margin ◀ │ ▶ forward LTV │  cohort month × months since     │
│  exposes the At-Risk gap visually    │  colour = Cohort Retention %     │
├──────────────────────────────────────┼──────────────────────────────────┤
│  ROLLING 30-DAY CHURN (line)         │  LTV : CAC  [assumed CAC slider] │
├──────────────────────────────────────┴──────────────────────────────────┤
│  ⓘ Lapse threshold = 627 days, derived from the p80 inter-purchase gap.  │
│     20,105 registered users have never purchased — the activation pool.  │
└──────────────────────────────────────────────────────────────────────────┘
```

- **The butterfly bar is the argument.** Historical margin on the left, forward LTV on the right, per segment. `At Risk - High Value` and `Cannot Lose Them` show long left bars and stubs on the right — the retention case in one glance, without a single number needing explanation.
- **Drill-through** from any segment → customer list (user_key, recency, frequency, monetary, preferred category), export-enabled for CRM campaign upload.
- **`Prospect - Never Purchased` is kept on-canvas**, not filtered out. It is 20.1% of the base and the largest single activation opportunity.
- All Page 3 value visuals read from `FactCustomerSnap` and therefore **ignore the date slicer by design**; the page carries a `⚠ Snapshot @ 2026-08-13` badge so the absence of date responsiveness reads as intentional rather than broken.

---

## 4. Governance

| Concern | Decision |
|---|---|
| PII | `email`, `first_name`, `last_name` dropped in Power Query — never enter the model |
| RLS | Role `Regional` filters `DimCustomer[country]` via `USERNAME()` lookup; facts inherit through the single-direction relationship |
| Measure organisation | One `_Measures` table, display folders per page (`Funnel`, `Supply Chain`, `Retention`, `Parameters`) |
| Format strings | Set on every measure at definition; percentages `0.0%`, currency `\$#,0`, deltas `+0.0;-0.0` |
| Hidden columns | All raw key and boolean columns hidden from report view; only measures and slicer attributes exposed |
| Certification | Dataset published as a shared semantic model, endorsed **Certified**, reports connect live |

---

## 5. What this model deliberately will not do

A short list, because the omissions carry as much design intent as the inclusions:

1. **No fact-to-fact relationship** between sessions and order items — the link is probabilistic (§1.3d).
2. **No Homepage funnel rung** — it appears in 12.91% of sessions and would fabricate an 87% step-one drop-off.
3. **No DC performance league table** — lead times are a uniform random draw with no DC effect.
4. **No date relationship on the customer snapshot** — it would let users read an August-2026 LTV as though it were a March-2024 fact.
5. **No computed LTV:CAC** — the dataset has no cost side; CAC is an explicit what-if input.
6. **No revenue-per-session by channel** — combines a probabilistic link with a ratio, and looks far more authoritative than it is.

---

## 6. Build order

1. `DimDate` (generated, marked as date table) → `DimCustomer` (+ Unknown member) → remaining dimensions.
2. `FactOrderItems`, then `FactSessions`, then `FactCustomerSnap`.
3. Relationships: single-direction; set the three inactive date relationships.
4. `_Measures`: base → funnel → supply chain → retention, testing each in a matrix against a known SQL result before moving on.
5. Disconnected tables (`DimFunnelStage`, `ParamServiceLevel`, `ParamCAC`).
6. Pages in order 1 → 2 → 3; drill-through pages last.
7. Reconcile: every KPI card on every page must match the corresponding number in `outputs/results/*.json` or a validation query. That reconciliation is the acceptance test.
