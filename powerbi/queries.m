// ======================================================================
// FactSessions
// ======================================================================
let
    Source = GoogleBigQuery.Database([BillingProject="claude-code-kabir-6035"]),
    Project = Source{[Name="claude-code-kabir-6035"]}[Data],
    Schema = Project{[Name="thelook_analytics"]}[Data],
    View = Schema{[Name="vw_session_funnel"]}[Data],
    Kept = Table.SelectColumns(View, {"user_id", "session_id", "session_date_utc", "session_traffic_source", "browser", "country", "session_duration_sec", "event_count", "is_bounce", "saw_homepage", "saw_department_page", "reached_product", "reached_cart", "reached_purchase", "explicitly_cancelled", "abandoned_cart", "converted", "furthest_stage", "drop_off_step", "path_signature", "order_link_confidence", "has_linked_order", "net_revenue", "gross_revenue"}),
    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),
    // 73% of sessions are anonymous. A null foreign key would silently
    // drop them from every customer-filtered visual, understating traffic
    // roughly threefold, so they are routed to the Unknown member (-1).
    UnknownKey = Table.ReplaceValue(Renamed, null, -1, Replacer.ReplaceValue, {"user_key"})
in
    UnknownKey

// ======================================================================
// FactOrderItems
// ======================================================================
let
    Source = GoogleBigQuery.Database([BillingProject="claude-code-kabir-6035"]),
    Project = Source{[Name="claude-code-kabir-6035"]}[Data],
    Schema = Project{[Name="thelook_analytics"]}[Data],
    View = Schema{[Name="vw_supply_chain_ops"]}[Data],
    Kept = Table.SelectColumns(View, {"user_id", "shipped_at", "delivered_at", "order_item_id", "order_id", "product_id", "order_date_utc", "product_category", "product_brand", "product_department", "fulfilling_dc_id", "fulfilling_dc_name", "customer_country", "customer_state", "is_domestic_us", "order_status", "is_returned", "fulfillment_hours", "transit_hours", "sale_price", "cost", "gross_margin", "actual_dc_km", "nearest_stocked_km", "excess_distance_km", "excess_distance_pct", "is_suboptimal_fulfillment", "excess_freight_cost_usd"}),
    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),
    // Date-only keys for the two INACTIVE role-playing relationships.
    ShipDate = Table.AddColumn(Renamed, "shipped_date", each Date.From([shipped_at]), type date),
    DelivDate = Table.AddColumn(ShipDate, "delivered_date", each Date.From([delivered_at]), type date),
    Dropped = Table.RemoveColumns(DelivDate, {"shipped_at", "delivered_at"})
in
    Dropped

// ======================================================================
// FactCustomerSnap
// ======================================================================
let
    Source = GoogleBigQuery.Database([BillingProject="claude-code-kabir-6035"]),
    Project = Source{[Name="claude-code-kabir-6035"]}[Data],
    Schema = Project{[Name="thelook_analytics"]}[Data],
    View = Schema{[Name="vw_customer_rfm_ltv"]}[Data],
    Kept = Table.SelectColumns(View, {"user_id", "recency_days", "frequency_orders", "monetary_net_revenue", "total_net_margin", "total_units", "total_returned_units", "return_rate", "tenure_days", "r_quintile", "f_quintile", "m_quintile", "rfm_total", "historical_ltv_margin", "avg_order_value", "margin_rate", "orders_per_year", "retention_factor", "predicted_ltv_12m", "total_ltv"}),
    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}})
in
    Renamed

// ======================================================================
// DimCustomer
// ======================================================================
let
    Source = GoogleBigQuery.Database([BillingProject="claude-code-kabir-6035"]),
    Project = Source{[Name="claude-code-kabir-6035"]}[Data],
    Schema = Project{[Name="thelook_analytics"]}[Data],
    View = Schema{[Name="vw_customer_rfm_ltv"]}[Data],
    // PII (email, first_name, last_name) is deliberately NOT selected.
    Kept = Table.SelectColumns(View, {"user_id", "gender", "country", "state", "city", "acquisition_source", "signup_date_utc", "has_purchased", "preferred_category", "rfm_segment", "rfm_score", "is_lapsed", "first_order_date_utc"}),
    Renamed = Table.RenameColumns(Kept, {{"user_id", "user_key"}}),
    Cohort = Table.AddColumn(Renamed, "cohort_month", each if [first_order_date_utc] = null then null else Date.StartOfMonth([first_order_date_utc]), type date),
    // Unknown member for anonymous sessions -- see FactSessions.
    UnknownRow = Table.FromRecords({[user_key = -1, gender = "Unknown", country = "Unknown", state = "Unknown", city = "Unknown", acquisition_source = "Unknown", signup_date_utc = null, has_purchased = false, preferred_category = "Unknown", rfm_segment = "Anonymous / Not signed in", rfm_score = null, is_lapsed = false, first_order_date_utc = null, cohort_month = null]}),
    Combined = Table.Combine({Cohort, UnknownRow}),
    Typed = Table.TransformColumnTypes(Combined, {
        {"user_key", Int64.Type}, {"gender", type text}, {"country", type text},
        {"state", type text}, {"city", type text}, {"acquisition_source", type text},
        {"signup_date_utc", type date}, {"has_purchased", type logical},
        {"preferred_category", type text}, {"rfm_segment", type text},
        {"rfm_score", type text}, {"is_lapsed", type logical},
        {"first_order_date_utc", type date}, {"cohort_month", type date}})
in
    Typed

// ======================================================================
// DimDate
// ======================================================================
let
    StartDate = #date(2019, 1, 1),
    EndDate = #date(2026, 12, 31),
    DayCount = Duration.Days(EndDate - StartDate) + 1,
    Dates = List.Dates(StartDate, DayCount, #duration(1, 0, 0, 0)),
    AsTable = Table.FromList(Dates, Splitter.SplitByNothing(), {"Date"}),
    T0 = Table.TransformColumnTypes(AsTable, {{"Date", type date}}),
    T1 = Table.AddColumn(T0, "Year", each Date.Year([Date]), Int64.Type),
    T2 = Table.AddColumn(T1, "Quarter", each "Q" & Text.From(Date.QuarterOfYear([Date])), type text),
    T3 = Table.AddColumn(T2, "MonthNo", each Date.Month([Date]), Int64.Type),
    T4 = Table.AddColumn(T3, "MonthName", each Date.MonthName([Date]), type text),
    T5 = Table.AddColumn(T4, "MonthStart", each Date.StartOfMonth([Date]), type date),
    T6 = Table.AddColumn(T5, "YearMonth", each Date.ToText([Date], "yyyy-MM"), type text),
    T7 = Table.AddColumn(T6, "DayOfWeekNo", each Date.DayOfWeek([Date], Day.Monday), Int64.Type),
    T8 = Table.AddColumn(T7, "WeekdayName", each Date.DayOfWeekName([Date]), type text),
    T9 = Table.AddColumn(T8, "IsWeekend", each Date.DayOfWeek([Date], Day.Monday) >= 5, type logical)
in
    T9

// ======================================================================
// DimFunnelStage
// ======================================================================
let
    Source = #table(
        type table [StageOrder = Int64.Type, StageName = text],
        {{1, "Product View"}, {2, "Add to Cart"}, {3, "Purchase"}})
in
    Source

// ======================================================================
// ParamServiceLevel
// ======================================================================
let
    // Generated as integers then divided, so the slicer shows 0.90 rather
    // than 0.9000000000000001 from accumulated floating-point addition.
    Whole = List.Numbers(80, 20, 1),
    Values = List.Transform(Whole, each _ / 100),
    AsTable = Table.FromList(Values, Splitter.SplitByNothing(), {"ServiceLevel"}),
    Typed = Table.TransformColumnTypes(AsTable, {{"ServiceLevel", type number}})
in
    Typed

// ======================================================================
// ParamCAC
// ======================================================================
let
    Values = List.Numbers(5, 20, 5),
    AsTable = Table.FromList(Values, Splitter.SplitByNothing(), {"CAC"}),
    Typed = Table.TransformColumnTypes(AsTable, {{"CAC", Int64.Type}})
in
    Typed

// ======================================================================
// _Measures
// ======================================================================
let
    Source = #table(type table [_ = Int64.Type], {{1}})
in
    Source
