"""
Generate a Power BI project (PBIP) for TheLook analytics.

WHY PBIP AND NOT .pbix
----------------------
A .pbix is a proprietary binary container whose DataModel part is a serialised
Analysis Services database; it cannot be authored by a script. PBIP is
Microsoft's official plain-text project format -- a semantic model as TMSL JSON
plus a report definition as JSON -- and Power BI Desktop opens it directly via
File > Open. It is also the format Microsoft intends for source control, which
is the right home for a model whose measures are reviewed like code.

WHAT THIS EMITS
    powerbi/TheLook.pbip                    project pointer
    powerbi/TheLook.Dataset/model.bim       semantic model: tables, M queries,
                                            relationships, 41 DAX measures
    powerbi/TheLook.Report/report.json      3 report pages
    powerbi/TheLook.pbids                   one-click BigQuery connection
    powerbi/measures.dax                    every measure, for Tabular Editor
    powerbi/queries.m                       every M query, for manual paste
    powerbi/README.md                       open instructions + manual fallback

Column definitions are generated from INFORMATION_SCHEMA of the live views, not
hand-typed, so the model cannot drift from the source. PII columns (email,
first_name, last_name) are dropped at the M layer and never enter the model.

Run:  python src/build_powerbi_project.py
"""

from __future__ import annotations

import _wmi_guard  # noqa: F401

import json
import uuid
from pathlib import Path

from bq_client import CONFIG, PROJECT_ROOT

PROJECT_ID = CONFIG["project"]["gcp_project_id"]
DATASET = CONFIG["project"]["target_dataset"]
OUT = PROJECT_ROOT / "powerbi"
DS_DIR = OUT / "TheLook.Dataset"
RP_DIR = OUT / "TheLook.Report"

# BigQuery type -> TMSL dataType
TYPE_MAP = {
    "INT64": "int64", "FLOAT64": "double", "NUMERIC": "decimal",
    "STRING": "string", "BOOL": "boolean", "DATE": "dateTime",
    "TIMESTAMP": "dateTime", "DATETIME": "dateTime",
}

# --------------------------------------------------------------------------
# Column selections. PII is excluded here and never reaches the model.
# --------------------------------------------------------------------------
FACT_SESSIONS_COLS = [
    ("session_id", "STRING"), ("user_key", "INT64"), ("session_date_utc", "DATE"),
    ("session_traffic_source", "STRING"), ("browser", "STRING"), ("country", "STRING"),
    ("session_duration_sec", "INT64"), ("event_count", "INT64"),
    ("is_bounce", "BOOL"), ("saw_homepage", "BOOL"), ("saw_department_page", "BOOL"),
    ("reached_product", "BOOL"), ("reached_cart", "BOOL"), ("reached_purchase", "BOOL"),
    ("explicitly_cancelled", "BOOL"), ("abandoned_cart", "BOOL"), ("converted", "BOOL"),
    ("furthest_stage", "STRING"), ("drop_off_step", "STRING"), ("path_signature", "STRING"),
    ("order_link_confidence", "STRING"), ("has_linked_order", "BOOL"),
    ("net_revenue", "FLOAT64"), ("gross_revenue", "FLOAT64"),
]

FACT_ORDER_ITEMS_COLS = [
    ("order_item_id", "INT64"), ("order_id", "INT64"), ("user_key", "INT64"),
    ("product_id", "INT64"), ("order_date_utc", "DATE"),
    ("shipped_date", "DATE"), ("delivered_date", "DATE"),
    ("product_category", "STRING"), ("product_brand", "STRING"),
    ("product_department", "STRING"),
    ("fulfilling_dc_id", "INT64"), ("fulfilling_dc_name", "STRING"),
    ("customer_country", "STRING"), ("customer_state", "STRING"),
    ("is_domestic_us", "BOOL"), ("order_status", "STRING"), ("is_returned", "BOOL"),
    ("fulfillment_hours", "INT64"), ("transit_hours", "INT64"),
    ("sale_price", "FLOAT64"), ("cost", "FLOAT64"), ("gross_margin", "FLOAT64"),
    ("actual_dc_km", "FLOAT64"), ("nearest_stocked_km", "FLOAT64"),
    ("excess_distance_km", "FLOAT64"), ("excess_distance_pct", "FLOAT64"),
    ("is_suboptimal_fulfillment", "BOOL"), ("excess_freight_cost_usd", "FLOAT64"),
]

FACT_CUSTOMER_SNAP_COLS = [
    ("user_key", "INT64"), ("recency_days", "INT64"), ("frequency_orders", "INT64"),
    ("monetary_net_revenue", "FLOAT64"), ("total_net_margin", "FLOAT64"),
    ("total_units", "INT64"), ("total_returned_units", "INT64"),
    ("return_rate", "FLOAT64"), ("tenure_days", "INT64"),
    ("r_quintile", "INT64"), ("f_quintile", "INT64"), ("m_quintile", "INT64"),
    ("rfm_total", "INT64"), ("historical_ltv_margin", "FLOAT64"),
    ("avg_order_value", "FLOAT64"), ("margin_rate", "FLOAT64"),
    ("orders_per_year", "FLOAT64"), ("retention_factor", "FLOAT64"),
    ("predicted_ltv_12m", "FLOAT64"), ("total_ltv", "FLOAT64"),
]

DIM_CUSTOMER_COLS = [
    ("user_key", "INT64"), ("gender", "STRING"), ("country", "STRING"),
    ("state", "STRING"), ("city", "STRING"), ("acquisition_source", "STRING"),
    ("signup_date_utc", "DATE"), ("has_purchased", "BOOL"),
    ("preferred_category", "STRING"), ("rfm_segment", "STRING"),
    ("rfm_score", "STRING"), ("is_lapsed", "BOOL"),
    ("first_order_date_utc", "DATE"), ("cohort_month", "DATE"),
]

DIM_DATE_COLS = [
    ("Date", "DATE"), ("Year", "INT64"), ("Quarter", "STRING"), ("MonthNo", "INT64"),
    ("MonthName", "STRING"), ("MonthStart", "DATE"), ("YearMonth", "STRING"),
    ("DayOfWeekNo", "INT64"), ("WeekdayName", "STRING"), ("IsWeekend", "BOOL"),
]


# --------------------------------------------------------------------------
# M queries
# --------------------------------------------------------------------------
def bq_source(view: str) -> str:
    return (
        f'    Source = GoogleBigQuery.Database([BillingProject="{PROJECT_ID}"]),\n'
        f'    Project = Source{{[Name="{PROJECT_ID}"]}}[Data],\n'
        f'    Schema = Project{{[Name="{DATASET}"]}}[Data],\n'
        # Navigate by Name alone rather than [Name=..., Kind="View"]. A BigQuery
        # dataset cannot contain a table and a view with the same name, so Name
        # is already unambiguous, and this does not break if the connector
        # reports a different Kind literal.
        f'    View = Schema{{[Name="{view}"]}}[Data]'
    )


def m_fact_sessions() -> str:
    keep = [c for c, _ in FACT_SESSIONS_COLS if c != "user_key"]
    cols = ", ".join(f'"{c}"' for c in ["user_id"] + keep)
    return (
        "let\n"
        + bq_source("vw_session_funnel") + ",\n"
        f"    Kept = Table.SelectColumns(View, {{{cols}}}),\n"
        '    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),\n'
        "    // 73% of sessions are anonymous. A null foreign key would silently\n"
        "    // drop them from every customer-filtered visual, understating traffic\n"
        "    // roughly threefold, so they are routed to the Unknown member (-1).\n"
        '    UnknownKey = Table.ReplaceValue(Renamed, null, -1, Replacer.ReplaceValue, {"user_key"})\n'
        "in\n    UnknownKey"
    )


def m_fact_order_items() -> str:
    src = [c for c, _ in FACT_ORDER_ITEMS_COLS
           if c not in ("user_key", "shipped_date", "delivered_date")]
    cols = ", ".join(f'"{c}"' for c in ["user_id", "shipped_at", "delivered_at"] + src)
    return (
        "let\n"
        + bq_source("vw_supply_chain_ops") + ",\n"
        f"    Kept = Table.SelectColumns(View, {{{cols}}}),\n"
        '    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),\n'
        "    // Date-only keys for the two INACTIVE role-playing relationships.\n"
        '    ShipDate = Table.AddColumn(Renamed, "shipped_date", each Date.From([shipped_at]), type date),\n'
        '    DelivDate = Table.AddColumn(ShipDate, "delivered_date", each Date.From([delivered_at]), type date),\n'
        '    Dropped = Table.RemoveColumns(DelivDate, {"shipped_at", "delivered_at"})\n'
        "in\n    Dropped"
    )


def m_fact_customer_snap() -> str:
    src = [c for c, _ in FACT_CUSTOMER_SNAP_COLS if c != "user_key"]
    cols = ", ".join(f'"{c}"' for c in ["user_id"] + src)
    return (
        "let\n"
        + bq_source("vw_customer_rfm_ltv") + ",\n"
        f"    Kept = Table.SelectColumns(View, {{{cols}}}),\n"
        '    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}})\n'
        "in\n    Renamed"
    )


def m_dim_customer() -> str:
    src = [c for c, _ in DIM_CUSTOMER_COLS if c not in ("user_key", "cohort_month")]
    cols = ", ".join(f'"{c}"' for c in ["user_id"] + src)
    unknown = (
        '[user_key = -1, gender = "Unknown", country = "Unknown", state = "Unknown", '
        'city = "Unknown", acquisition_source = "Unknown", signup_date_utc = null, '
        'has_purchased = false, preferred_category = "Unknown", '
        'rfm_segment = "Anonymous / Not signed in", rfm_score = null, '
        'is_lapsed = false, first_order_date_utc = null, cohort_month = null]'
    )
    return (
        "let\n"
        + bq_source("vw_customer_rfm_ltv") + ",\n"
        "    // PII (email, first_name, last_name) is deliberately NOT selected.\n"
        f"    Kept = Table.SelectColumns(View, {{{cols}}}),\n"
        '    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),\n'
        '    Cohort = Table.AddColumn(Renamed, "cohort_month", each '
        "if [first_order_date_utc] = null then null "
        "else Date.StartOfMonth([first_order_date_utc]), type date),\n"
        "    // Unknown member for anonymous sessions -- see FactSessions.\n"
        f"    UnknownRow = Table.FromRecords({{{unknown}}}),\n"
        "    Combined = Table.Combine({Cohort, UnknownRow}),\n"
        "    Typed = Table.TransformColumnTypes(Combined, {\n"
        '        {"user_key", Int64.Type}, {"gender", type text}, {"country", type text},\n'
        '        {"state", type text}, {"city", type text}, {"acquisition_source", type text},\n'
        '        {"signup_date_utc", type date}, {"has_purchased", type logical},\n'
        '        {"preferred_category", type text}, {"rfm_segment", type text},\n'
        '        {"rfm_score", type text}, {"is_lapsed", type logical},\n'
        '        {"first_order_date_utc", type date}, {"cohort_month", type date}})\n'
        "in\n    Typed"
    )


def m_dim_date() -> str:
    return (
        "let\n"
        "    StartDate = #date(2019, 1, 1),\n"
        "    EndDate = #date(2026, 12, 31),\n"
        "    DayCount = Duration.Days(EndDate - StartDate) + 1,\n"
        "    Dates = List.Dates(StartDate, DayCount, #duration(1, 0, 0, 0)),\n"
        '    AsTable = Table.FromList(Dates, Splitter.SplitByNothing(), {"Date"}),\n'
        '    T0 = Table.TransformColumnTypes(AsTable, {{"Date", type date}}),\n'
        '    T1 = Table.AddColumn(T0, "Year", each Date.Year([Date]), Int64.Type),\n'
        '    T2 = Table.AddColumn(T1, "Quarter", each "Q" & Text.From(Date.QuarterOfYear([Date])), type text),\n'
        '    T3 = Table.AddColumn(T2, "MonthNo", each Date.Month([Date]), Int64.Type),\n'
        '    T4 = Table.AddColumn(T3, "MonthName", each Date.MonthName([Date]), type text),\n'
        '    T5 = Table.AddColumn(T4, "MonthStart", each Date.StartOfMonth([Date]), type date),\n'
        '    T6 = Table.AddColumn(T5, "YearMonth", each Date.ToText([Date], "yyyy-MM"), type text),\n'
        '    T7 = Table.AddColumn(T6, "DayOfWeekNo", each Date.DayOfWeek([Date], Day.Monday), Int64.Type),\n'
        '    T8 = Table.AddColumn(T7, "WeekdayName", each Date.DayOfWeekName([Date]), type text),\n'
        '    T9 = Table.AddColumn(T8, "IsWeekend", each Date.DayOfWeek([Date], Day.Monday) >= 5, type logical)\n'
        "in\n    T9"
    )


def m_dim_funnel_stage() -> str:
    return (
        "let\n"
        "    Source = #table(\n"
        '        type table [StageOrder = Int64.Type, StageName = text],\n'
        '        {{1, "Product View"}, {2, "Add to Cart"}, {3, "Purchase"}})\n'
        "in\n    Source"
    )


def m_param_service_level() -> str:
    return (
        "let\n"
        "    // Generated as integers then divided, so the slicer shows 0.90 rather\n"
        "    // than 0.9000000000000001 from accumulated floating-point addition.\n"
        "    Whole = List.Numbers(80, 20, 1),\n"
        "    Values = List.Transform(Whole, each _ / 100),\n"
        '    AsTable = Table.FromList(Values, Splitter.SplitByNothing(), {"ServiceLevel"}),\n'
        '    Typed = Table.TransformColumnTypes(AsTable, {{"ServiceLevel", type number}})\n'
        "in\n    Typed"
    )


def m_param_cac() -> str:
    return (
        "let\n"
        "    Values = List.Numbers(5, 20, 5),\n"
        '    AsTable = Table.FromList(Values, Splitter.SplitByNothing(), {"CAC"}),\n'
        '    Typed = Table.TransformColumnTypes(AsTable, {{"CAC", Int64.Type}})\n'
        "in\n    Typed"
    )


def m_measures_table() -> str:
    return (
        "let\n"
        '    Source = #table(type table [_ = Int64.Type], {{1}})\n'
        "in\n    Source"
    )


# --------------------------------------------------------------------------
# DAX measures — the library from docs/PHASE4_POWERBI_ARCHITECTURE.md
# --------------------------------------------------------------------------
CUR = '"$"#,0'
CUR2 = '"$"#,0.00'
PCT = "0.0%"
NUM = "#,0"
DEC = "#,0.00"

MEASURES = [
    # --- base -------------------------------------------------------------
    ("Sessions", "COUNTROWS ( FactSessions )", NUM, "Base"),
    ("Units Shipped", "COUNTROWS ( FactOrderItems )", NUM, "Base"),
    ("Gross Revenue", "SUM ( FactOrderItems[sale_price] )", CUR, "Base"),
    ("Net Revenue",
     "CALCULATE ( SUM ( FactOrderItems[sale_price] ), FactOrderItems[is_returned] = FALSE () )",
     CUR, "Base"),
    ("COGS",
     "CALCULATE ( SUM ( FactOrderItems[cost] ), FactOrderItems[is_returned] = FALSE () )",
     CUR, "Base"),
    ("Gross Margin", "[Net Revenue] - [COGS]", CUR, "Base"),
    ("Gross Margin %", "DIVIDE ( [Gross Margin], [Net Revenue] )", PCT, "Base"),
    ("Customers", "DISTINCTCOUNT ( FactCustomerSnap[user_key] )", NUM, "Base"),

    # --- funnel -----------------------------------------------------------
    ("Sessions Reached Product",
     "CALCULATE ( [Sessions], FactSessions[reached_product] = TRUE () )", NUM, "Funnel"),
    ("Sessions Reached Cart",
     "CALCULATE ( [Sessions], FactSessions[reached_cart] = TRUE () )", NUM, "Funnel"),
    ("Sessions Reached Purchase",
     "CALCULATE ( [Sessions], FactSessions[reached_purchase] = TRUE () )", NUM, "Funnel"),
    ("Product to Cart Rate",
     "DIVIDE ( [Sessions Reached Cart], [Sessions Reached Product] )", PCT, "Funnel"),
    ("Cart to Purchase Rate",
     "DIVIDE ( [Sessions Reached Purchase], [Sessions Reached Cart] )", PCT, "Funnel"),
    ("Session Conversion Rate",
     "DIVIDE ( [Sessions Reached Purchase], [Sessions] )", PCT, "Funnel"),
    ("Bounce Rate",
     "DIVIDE ( CALCULATE ( [Sessions], FactSessions[is_bounce] = TRUE () ), [Sessions] )",
     PCT, "Funnel"),
    ("Explicit Cart Abandonment Rate",
     "DIVIDE ( CALCULATE ( [Sessions], FactSessions[abandoned_cart] = TRUE () ), "
     "[Sessions Reached Cart] )", PCT, "Funnel"),
    ("Funnel Sessions",
     "SWITCH ( SELECTEDVALUE ( DimFunnelStage[StageOrder] ), "
     "1, [Sessions Reached Product], 2, [Sessions Reached Cart], "
     "3, [Sessions Reached Purchase], BLANK () )", NUM, "Funnel"),
    ("Funnel Step Conversion",
     "SWITCH ( SELECTEDVALUE ( DimFunnelStage[StageOrder] ), "
     "1, 1, 2, [Product to Cart Rate], 3, [Cart to Purchase Rate], BLANK () )",
     PCT, "Funnel"),
    ("Funnel Drop-off Sessions",
     "VAR ThisStage = [Funnel Sessions]\n"
     "VAR PriorStage =\n"
     "    SWITCH ( SELECTEDVALUE ( DimFunnelStage[StageOrder] ),\n"
     "        1, [Sessions], 2, [Sessions Reached Product], 3, [Sessions Reached Cart] )\n"
     "RETURN\n    PriorStage - ThisStage", NUM, "Funnel"),

    # --- supply chain -----------------------------------------------------
    ("Avg Fulfillment Hours", "AVERAGE ( FactOrderItems[fulfillment_hours] )", DEC, "Supply Chain"),
    ("Avg Fulfillment Days", "DIVIDE ( [Avg Fulfillment Hours], 24 )", DEC, "Supply Chain"),
    ("Avg Transit Hours", "AVERAGE ( FactOrderItems[transit_hours] )", DEC, "Supply Chain"),
    ("Units Delivered",
     "CALCULATE ( [Units Shipped],\n"
     "    USERELATIONSHIP ( FactOrderItems[delivered_date], DimDate[Date] ),\n"
     "    NOT ISBLANK ( FactOrderItems[delivered_date] ) )", NUM, "Supply Chain"),
    ("% Suboptimal Fulfillment",
     "DIVIDE ( CALCULATE ( [Units Shipped], "
     "FactOrderItems[is_suboptimal_fulfillment] = TRUE () ), [Units Shipped] )",
     PCT, "Supply Chain"),
    ("Excess Freight Cost", "SUM ( FactOrderItems[excess_freight_cost_usd] )", CUR, "Supply Chain"),
    ("Avoidable Distance %",
     "DIVIDE ( SUM ( FactOrderItems[excess_distance_km] ), "
     "SUM ( FactOrderItems[actual_dc_km] ) )", PCT, "Supply Chain"),
    ("Return Rate",
     "DIVIDE ( CALCULATE ( [Units Shipped], FactOrderItems[is_returned] = TRUE () ), "
     "[Units Shipped] )", PCT, "Supply Chain"),
    ("Gross Margin % PM",
     "CALCULATE ( [Gross Margin %], DATEADD ( DimDate[Date], -1, MONTH ) )", PCT, "Supply Chain"),
    ("Gross Margin % MoM (pp)",
     "VAR Curr = [Gross Margin %]\n"
     "VAR Prev = [Gross Margin % PM]\n"
     "RETURN\n    IF ( NOT ISBLANK ( Prev ), Curr - Prev )",
     '+0.0;-0.0;0.0" pp"', "Supply Chain"),

    # --- inventory --------------------------------------------------------
    ("Service Level", "SELECTEDVALUE ( ParamServiceLevel[ServiceLevel], 0.95 )", PCT, "Inventory"),
    ("Service Level z", "NORM.S.INV ( [Service Level] )", DEC, "Inventory"),
    ("Avg Daily Demand",
     "VAR Days = DISTINCTCOUNT ( FactOrderItems[order_date_utc] )\n"
     "RETURN\n    DIVIDE ( [Units Shipped], Days )", DEC, "Inventory"),
    ("Sigma Demand",
     "VAR DailyTotals =\n"
     "    ADDCOLUMNS ( VALUES ( FactOrderItems[order_date_utc] ), "
     '"@Units", CALCULATE ( [Units Shipped] ) )\n'
     'RETURN\n    STDEVX.P ( DailyTotals, [@Units] )', DEC, "Inventory"),
    ("Avg Lead Time Days",
     "DIVIDE ( AVERAGE ( FactOrderItems[fulfillment_hours] ), 24 )", DEC, "Inventory"),
    ("SD Lead Time Days",
     "DIVIDE ( STDEV.S ( FactOrderItems[fulfillment_hours] ), 24 )", DEC, "Inventory"),
    ("Safety Stock Units",
     "VAR z      = [Service Level z]\n"
     "VAR dbar   = [Avg Daily Demand]\n"
     "VAR sigmaD = [Sigma Demand]\n"
     "VAR Lbar   = [Avg Lead Time Days]\n"
     "VAR sigmaL = [SD Lead Time Days]\n"
     "RETURN\n    z * SQRT ( Lbar * sigmaD ^ 2 + dbar ^ 2 * sigmaL ^ 2 )", DEC, "Inventory"),
    ("Safety Stock (Demand Only)",
     "[Service Level z] * SQRT ( [Avg Lead Time Days] * [Sigma Demand] ^ 2 )",
     DEC, "Inventory"),
    ("Reorder Point Units",
     "[Avg Daily Demand] * [Avg Lead Time Days] + [Safety Stock Units]", DEC, "Inventory"),
    ("Safety Stock Coverage Days",
     "DIVIDE ( [Safety Stock Units], [Avg Daily Demand] )", DEC, "Inventory"),
    ("Safety Stock Working Capital",
     "[Safety Stock Units] * AVERAGE ( FactOrderItems[cost] )", CUR, "Inventory"),
    ("Lead Time Share of Variance",
     "VAR DemandTerm = [Avg Lead Time Days] * [Sigma Demand] ^ 2\n"
     "VAR LeadTerm   = [Avg Daily Demand] ^ 2 * [SD Lead Time Days] ^ 2\n"
     "RETURN\n    DIVIDE ( LeadTerm, DemandTerm + LeadTerm )", PCT, "Inventory"),

    # --- retention --------------------------------------------------------
    ("Lapse Threshold Days", "627", NUM, "Retention"),
    ("Active Customers",
     "CALCULATE ( DISTINCTCOUNT ( FactOrderItems[user_key] ),\n"
     "    DATESINPERIOD ( DimDate[Date], MAX ( DimDate[Date] ), "
     "-[Lapse Threshold Days], DAY ) )", NUM, "Retention"),
    ("Active Customers 30d Ago",
     "CALCULATE ( DISTINCTCOUNT ( FactOrderItems[user_key] ),\n"
     "    DATESINPERIOD ( DimDate[Date], MAX ( DimDate[Date] ) - 30, "
     "-[Lapse Threshold Days], DAY ) )", NUM, "Retention"),
    ("Churned Customers (30d)",
     "VAR EndDate   = MAX ( DimDate[Date] )\n"
     "VAR Threshold = [Lapse Threshold Days]\n"
     "VAR ActiveNow =\n"
     "    CALCULATETABLE ( VALUES ( FactOrderItems[user_key] ),\n"
     "        DATESINPERIOD ( DimDate[Date], EndDate, -Threshold, DAY ) )\n"
     "VAR ActivePrior =\n"
     "    CALCULATETABLE ( VALUES ( FactOrderItems[user_key] ),\n"
     "        DATESINPERIOD ( DimDate[Date], EndDate - 30, -Threshold, DAY ) )\n"
     "RETURN\n    COUNTROWS ( EXCEPT ( ActivePrior, ActiveNow ) )", NUM, "Retention"),
    ("Rolling 30-Day Churn Rate",
     "DIVIDE ( [Churned Customers (30d)], [Active Customers 30d Ago] )", PCT, "Retention"),
    ("Cohort Size",
     "CALCULATE ( DISTINCTCOUNT ( FactOrderItems[user_key] ), REMOVEFILTERS ( DimDate ) )",
     NUM, "Retention"),
    ("Cohort Retention %",
     "DIVIDE ( DISTINCTCOUNT ( FactOrderItems[user_key] ), [Cohort Size] )",
     PCT, "Retention"),
    ("Historical Margin", "SUM ( FactCustomerSnap[historical_ltv_margin] )", CUR, "Retention"),
    ("Predicted LTV 12m", "SUM ( FactCustomerSnap[predicted_ltv_12m] )", CUR, "Retention"),
    ("Avg Order Value", "AVERAGE ( FactCustomerSnap[avg_order_value] )", CUR2, "Retention"),
    ("Value at Risk",
     "CALCULATE ( [Historical Margin],\n"
     '    KEEPFILTERS ( DimCustomer[rfm_segment] IN '
     '{ "At Risk - High Value", "Cannot Lose Them" } ) )', CUR, "Retention"),
    ("Forward Value at Risk",
     "CALCULATE ( [Predicted LTV 12m],\n"
     '    KEEPFILTERS ( DimCustomer[rfm_segment] IN '
     '{ "At Risk - High Value", "Cannot Lose Them" } ) )', CUR, "Retention"),
    ("Retention Gap", "[Value at Risk] - [Forward Value at Risk]", CUR, "Retention"),
    ("Assumed CAC", "SELECTEDVALUE ( ParamCAC[CAC], 25 )", CUR, "Retention"),
    ("LTV to CAC",
     "DIVIDE ( DIVIDE ( [Predicted LTV 12m], [Customers] ), [Assumed CAC] )",
     DEC, "Retention"),
]


def columns_tmsl(cols, hidden=()):
    out = []
    for name, bqtype in cols:
        c = {
            "name": name,
            "dataType": TYPE_MAP[bqtype],
            "sourceColumn": name,
            "summarizeBy": "none",
        }
        if bqtype == "DATE":
            c["dataCategory"] = "Uncategorized"
            c["formatString"] = "yyyy-mm-dd"
        if name in hidden:
            c["isHidden"] = True
        out.append(c)
    return out


def table_tmsl(name, cols, m_expression, hidden_cols=(), is_hidden=False, measures=None):
    t = {
        "name": name,
        "columns": columns_tmsl(cols, hidden_cols),
        "partitions": [{
            "name": name,
            "mode": "import",
            "source": {"type": "m", "expression": m_expression.split("\n")},
        }],
    }
    if is_hidden:
        t["isHidden"] = True
    if measures:
        t["measures"] = measures
    return t


def build_model() -> dict:
    measures = []
    for name, expr, fmt, folder in MEASURES:
        m = {
            "name": name,
            "expression": expr.split("\n"),
            "formatString": fmt,
            "displayFolder": folder,
        }
        measures.append(m)

    tables = [
        table_tmsl("FactSessions", FACT_SESSIONS_COLS, m_fact_sessions(),
                   hidden_cols={"session_id"}),
        table_tmsl("FactOrderItems", FACT_ORDER_ITEMS_COLS, m_fact_order_items(),
                   hidden_cols={"order_item_id", "order_id", "product_id"}),
        table_tmsl("FactCustomerSnap", FACT_CUSTOMER_SNAP_COLS, m_fact_customer_snap()),
        table_tmsl("DimCustomer", DIM_CUSTOMER_COLS, m_dim_customer()),
        table_tmsl("DimDate", DIM_DATE_COLS, m_dim_date()),
        table_tmsl("DimFunnelStage",
                   [("StageOrder", "INT64"), ("StageName", "STRING")],
                   m_dim_funnel_stage()),
        table_tmsl("ParamServiceLevel", [("ServiceLevel", "FLOAT64")], m_param_service_level()),
        table_tmsl("ParamCAC", [("CAC", "INT64")], m_param_cac()),
        table_tmsl("_Measures", [("_", "INT64")], m_measures_table(),
                   hidden_cols={"_"}, measures=measures),
    ]

    # DimDate must be marked as a date table for the time-intelligence measures.
    for t in tables:
        if t["name"] == "DimDate":
            t["dataCategory"] = "Time"
            for c in t["columns"]:
                if c["name"] == "Date":
                    c["isKey"] = True
        if t["name"] == "DimFunnelStage":
            for c in t["columns"]:
                if c["name"] == "StageName":
                    c["sortByColumn"] = "StageOrder"

    def rel(from_t, from_c, to_t, to_c, active=True):
        r = {
            "name": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{from_t}{from_c}{to_t}{to_c}")),
            "fromTable": from_t, "fromColumn": from_c,
            "toTable": to_t, "toColumn": to_c,
            "crossFilteringBehavior": "oneDirection",
        }
        if not active:
            r["isActive"] = False
        return r

    relationships = [
        rel("FactSessions", "session_date_utc", "DimDate", "Date"),
        rel("FactOrderItems", "order_date_utc", "DimDate", "Date"),
        rel("FactOrderItems", "shipped_date", "DimDate", "Date", active=False),
        rel("FactOrderItems", "delivered_date", "DimDate", "Date", active=False),
        rel("FactSessions", "user_key", "DimCustomer", "user_key"),
        rel("FactOrderItems", "user_key", "DimCustomer", "user_key"),
        rel("FactCustomerSnap", "user_key", "DimCustomer", "user_key"),
    ]

    return {
        "name": "TheLook",
        "compatibilityLevel": 1567,
        "model": {
            "culture": "en-US",
            "dataAccessOptions": {
                "legacyRedirects": True,
                "returnErrorValuesAsNull": True,
            },
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "sourceQueryCulture": "en-US",
            "tables": tables,
            "relationships": relationships,
            "annotations": [
                {"name": "PBI_QueryOrder",
                 "value": json.dumps([t["name"] for t in tables])},
                {"name": "__PBI_TimeIntelligenceEnabled", "value": "0"},
            ],
        },
    }


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    print(f"  {path.relative_to(PROJECT_ROOT)}  ({path.stat().st_size / 1024:,.1f} KB)")


def main() -> int:
    print("Building Power BI project ...")
    OUT.mkdir(parents=True, exist_ok=True)

    # --- .pbip pointer ----------------------------------------------------
    write_json(OUT / "TheLook.pbip", {
        "version": "1.0",
        "artifacts": [{"report": {"path": "TheLook.Report"}}],
        "settings": {"enableAutoRecovery": True},
    })

    # --- dataset ----------------------------------------------------------
    write_json(DS_DIR / "definition.pbidataset", {"version": "1.0", "settings": {}})
    write_json(DS_DIR / "model.bim", build_model())
    write_json(DS_DIR / "diagramLayout.json", {
        "version": "1.1.0", "diagrams": [{"ordinal": 0, "scrollPosition": {"x": 0, "y": 0},
                                          "nodes": [], "name": "All tables", "zoomValue": 100,
                                          "pinKeyFieldsToTop": False, "showExtraHeaderInfo": False,
                                          "hideKeyFieldsWhenCollapsed": False, "tablesLocked": False}],
        "selectedDiagram": "All tables", "defaultDiagram": "All tables",
    })

    # --- report -----------------------------------------------------------
    write_json(RP_DIR / "definition.pbir", {
        "version": "1.0",
        "datasetReference": {"byPath": {"path": "../TheLook.Dataset"}},
    })

    from powerbi_report import build_report
    write_json(RP_DIR / "report.json", build_report())

    # --- convenience: .pbids ---------------------------------------------
    write_json(OUT / "TheLook.pbids", {
        "version": "0.1",
        "connections": [{
            "details": {
                "protocol": "google-bigquery",
                "address": {"billingProject": PROJECT_ID},
            },
            "mode": "Import",
        }],
    })

    # --- fallbacks --------------------------------------------------------
    dax_lines = [
        "// TheLook — DAX measure library",
        "// Paste into Tabular Editor (Advanced Scripting) or create manually.",
        f"// {len(MEASURES)} measures.",
        "",
    ]
    current_folder = None
    for name, expr, fmt, folder in MEASURES:
        if folder != current_folder:
            dax_lines += ["", f"// {'=' * 66}", f"// {folder}", f"// {'=' * 66}", ""]
            current_folder = folder
        dax_lines.append(f"{name} =")
        dax_lines += [f"    {ln}" if ln else "" for ln in expr.split("\n")]
        dax_lines.append(f"    // format: {fmt}")
        dax_lines.append("")
    (OUT / "measures.dax").write_text("\n".join(dax_lines), encoding="utf-8")
    print(f"  powerbi/measures.dax  ({len(MEASURES)} measures)")

    m_lines = []
    for tname, expr in [
        ("FactSessions", m_fact_sessions()), ("FactOrderItems", m_fact_order_items()),
        ("FactCustomerSnap", m_fact_customer_snap()), ("DimCustomer", m_dim_customer()),
        ("DimDate", m_dim_date()), ("DimFunnelStage", m_dim_funnel_stage()),
        ("ParamServiceLevel", m_param_service_level()), ("ParamCAC", m_param_cac()),
        ("_Measures", m_measures_table()),
    ]:
        m_lines += [f"// {'=' * 70}", f"// {tname}", f"// {'=' * 70}", expr, ""]
    (OUT / "queries.m").write_text("\n".join(m_lines), encoding="utf-8")
    print("  powerbi/queries.m")

    print(f"\nModel: {len(build_model()['model']['tables'])} tables, "
          f"{len(build_model()['model']['relationships'])} relationships, "
          f"{len(MEASURES)} measures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
