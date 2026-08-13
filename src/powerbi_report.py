"""
Report definition generator for the PBIP project.

Power BI stores a report as report.json in which each visual's `config` is
itself a JSON *string*. Hand-writing that escaping is error-prone, so the
structures are built as Python dicts and serialised once, which guarantees the
nesting and escaping are correct.

Page layout follows docs/PHASE4_POWERBI_ARCHITECTURE.md section 3.
Canvas is 1280 x 720 (16:9).
"""

from __future__ import annotations

import json

CANVAS_W, CANVAS_H = 1280, 720
MEAS = "_Measures"

_counter = [0]


def _vid(prefix: str) -> str:
    _counter[0] += 1
    return f"{prefix}{_counter[0]:03d}"


def _src_alias(entity: str) -> str:
    """Short, stable query alias for an entity."""
    return "".join(ch for ch in entity if ch.isupper()).lower() or entity[:2].lower()


def _select_entry(entity: str, field: str, is_measure: bool):
    alias = _src_alias(entity)
    ref = {"Expression": {"SourceRef": {"Source": alias}}, "Property": field}
    node = {"Measure": ref} if is_measure else {"Column": ref}
    node["Name"] = f"{entity}.{field}"
    node["NativeReferenceName"] = field
    return node


def _literal(value) -> dict:
    if isinstance(value, bool):
        return {"expr": {"Literal": {"Value": "true" if value else "false"}}}
    if isinstance(value, (int, float)):
        return {"expr": {"Literal": {"Value": f"{value}D"}}}
    return {"expr": {"Literal": {"Value": f"'{value}'"}}}


def visual(vtype, x, y, w, h, title, fields, *, z=0, sort=None, objects=None):
    """Build one visualContainer.

    `fields` is a list of (role, entity, field, is_measure) tuples, where role is
    a Power BI projection role: Values / Category / Y / Y2 / Series / Rows /
    Columns / Field.
    """
    entities = []
    for _, entity, _, _ in fields:
        if entity not in entities:
            entities.append(entity)

    projections = {}
    select = []
    for role, entity, field, is_measure in fields:
        projections.setdefault(role, []).append({"queryRef": f"{entity}.{field}"})
        select.append(_select_entry(entity, field, is_measure))

    proto = {
        "Version": 2,
        "From": [{"Name": _src_alias(e), "Entity": e, "Type": 0} for e in entities],
        "Select": select,
    }
    if sort:
        s_entity, s_field, s_is_measure, direction = sort
        alias = _src_alias(s_entity)
        ref = {"Expression": {"SourceRef": {"Source": alias}}, "Property": s_field}
        proto["OrderBy"] = [{
            "Direction": 2 if direction == "desc" else 1,
            "Expression": {"Measure": ref} if s_is_measure else {"Column": ref},
        }]

    vc_objects = {
        "title": {
            "properties": {
                "text": _literal(title),
                "show": _literal(True),
                "fontSize": _literal(11),
            }
        }
    }

    config = {
        "name": _vid("v"),
        "layouts": [{"id": 0, "position": {"x": x, "y": y, "z": z,
                                           "width": w, "height": h}}],
        "singleVisual": {
            "visualType": vtype,
            "projections": projections,
            "prototypeQuery": proto,
            "drillFilterOtherVisuals": True,
            "objects": objects or {},
            "vcObjects": vc_objects,
        },
    }

    return {
        "x": float(x), "y": float(y), "z": float(z),
        "width": float(w), "height": float(h),
        "config": json.dumps(config),
        "filters": "[]",
    }


def textbox(x, y, w, h, text, *, size=10, z=0):
    """A static note. Used for the caveat banners the blueprint requires."""
    config = {
        "name": _vid("t"),
        "layouts": [{"id": 0, "position": {"x": x, "y": y, "z": z,
                                           "width": w, "height": h}}],
        "singleVisual": {
            "visualType": "textbox",
            "drillFilterOtherVisuals": True,
            "objects": {
                "general": [{
                    "properties": {
                        "paragraphs": [{
                            "textRuns": [{
                                "value": text,
                                "textStyle": {"fontSize": f"{size}pt", "fontWeight": "normal"},
                            }]
                        }]
                    }
                }]
            },
            "vcObjects": {"title": {"properties": {"show": _literal(False)}}},
        },
    }
    return {
        "x": float(x), "y": float(y), "z": float(z),
        "width": float(w), "height": float(h),
        "config": json.dumps(config),
        "filters": "[]",
    }


def card(x, y, w, h, measure, title):
    return visual("card", x, y, w, h, title, [("Values", MEAS, measure, True)])


def section(idx, name, display, visuals):
    return {
        "id": idx,
        "name": name,
        "displayName": display,
        "filters": "[]",
        "ordinal": idx,
        "visualContainers": visuals,
        "config": json.dumps({"visibility": 0}),
        "displayOption": 1,
        "width": CANVAS_W,
        "height": CANVAS_H,
    }


# ==========================================================================
# Page 1 — Web Funnel
# ==========================================================================
def page_funnel():
    v = []
    # KPI row
    v.append(card(12, 12, 300, 100, "Sessions", "Sessions"))
    v.append(card(324, 12, 300, 100, "Session Conversion Rate", "Session conversion rate"))
    v.append(card(636, 12, 300, 100, "Product to Cart Rate", "Product to cart"))
    v.append(card(948, 12, 320, 100, "Bounce Rate", "Bounce rate"))

    # Funnel ladder (driven by the disconnected stage table)
    v.append(visual("barChart", 12, 124, 620, 220,
                    "Conversion ladder (Product to Cart to Purchase)",
                    [("Category", "DimFunnelStage", "StageName", False),
                     ("Y", MEAS, "Funnel Sessions", True)]))

    # Channel comparison
    v.append(visual("barChart", 644, 124, 624, 220,
                    "Session conversion rate by traffic source",
                    [("Category", "FactSessions", "session_traffic_source", False),
                     ("Y", MEAS, "Session Conversion Rate", True)],
                    sort=(MEAS, "Session Conversion Rate", True, "desc")))

    # Drop-off + archetypes
    v.append(visual("clusteredColumnChart", 12, 356, 400, 220,
                    "Sessions by drop-off step",
                    [("Category", "FactSessions", "drop_off_step", False),
                     ("Y", MEAS, "Sessions", True)],
                    sort=(MEAS, "Sessions", True, "desc")))

    v.append(visual("clusteredColumnChart", 424, 356, 420, 220,
                    "Path archetypes",
                    [("Category", "FactSessions", "path_signature", False),
                     ("Y", MEAS, "Sessions", True)],
                    sort=(MEAS, "Sessions", True, "desc")))

    v.append(visual("lineChart", 856, 356, 412, 220,
                    "Sessions and conversions over time",
                    [("Category", "DimDate", "YearMonth", False),
                     ("Y", MEAS, "Sessions", True),
                     ("Y", MEAS, "Sessions Reached Purchase", True)]))

    # Slicers
    v.append(visual("slicer", 12, 588, 300, 120, "Traffic source",
                    [("Values", "FactSessions", "session_traffic_source", False)]))
    v.append(visual("slicer", 324, 588, 300, 120, "Year",
                    [("Values", "DimDate", "Year", False)]))

    v.append(textbox(
        636, 588, 632, 120,
        "Channels are statistically indistinguishable: omnibus chi-square p = 0.345, "
        "and every Bonferroni-corrected pairwise comparison against Organic returns "
        "p = 1.000. Allocate spend on cost-per-session and reachable volume, not on "
        "conversion rate. Note there is deliberately no Homepage rung: path analysis "
        "found 'home' in only 12.91% of sessions and 'product' in 100%, so a "
        "Homepage-first funnel would fabricate an 87% step-one drop-off."))

    return section(0, "ReportSectionFunnel", "Web Funnel", v)


# ==========================================================================
# Page 2 — Supply Chain Health
# ==========================================================================
def page_supply_chain():
    v = []
    v.append(card(12, 12, 300, 100, "Units Shipped", "Units shipped"))
    v.append(card(324, 12, 300, 100, "Avg Fulfillment Hours", "Avg fulfillment (hours)"))
    v.append(card(636, 12, 300, 100, "% Suboptimal Fulfillment", "% suboptimal fulfillment"))
    v.append(card(948, 12, 320, 100, "Excess Freight Cost", "Avoidable freight cost"))

    v.append(visual("barChart", 12, 124, 620, 210,
                    "Avoidable freight cost by distribution centre",
                    [("Category", "FactOrderItems", "fulfilling_dc_name", False),
                     ("Y", MEAS, "Excess Freight Cost", True)],
                    sort=(MEAS, "Excess Freight Cost", True, "desc")))

    v.append(visual("clusteredColumnChart", 644, 124, 624, 210,
                    "Avoidable distance %: US domestic vs international",
                    [("Category", "FactOrderItems", "is_domestic_us", False),
                     ("Y", MEAS, "Avoidable Distance %", True)]))

    v.append(visual("tableEx", 12, 346, 620, 230,
                    "Category performance",
                    [("Values", "FactOrderItems", "product_category", False),
                     ("Values", MEAS, "Units Shipped", True),
                     ("Values", MEAS, "Net Revenue", True),
                     ("Values", MEAS, "Gross Margin %", True),
                     ("Values", MEAS, "Excess Freight Cost", True)],
                    sort=(MEAS, "Units Shipped", True, "desc")))

    v.append(visual("lineChart", 644, 346, 624, 230,
                    "Units shipped and gross margin % by month",
                    [("Category", "DimDate", "YearMonth", False),
                     ("Y", MEAS, "Units Shipped", True)]))

    # Inventory policy strip with the what-if slider
    v.append(visual("slicer", 12, 588, 240, 120, "Service level (what-if)",
                    [("Values", "ParamServiceLevel", "ServiceLevel", False)]))
    v.append(card(264, 588, 200, 120, "Safety Stock Units", "Safety stock (units)"))
    v.append(card(476, 588, 200, 120, "Safety Stock Coverage Days", "Days of cover"))
    v.append(card(688, 588, 200, 120, "Lead Time Share of Variance",
                  "Lead-time share of variance"))

    v.append(textbox(
        900, 588, 368, 120,
        "WARNING: 81-94% of safety-stock variance comes from lead-time variability, "
        "which is a synthetic discrete-uniform draw over 0-71h in this dataset "
        "(Phase 2). Use 'Safety Stock (Demand Only)' as the defensible floor. "
        "No DC league table is shown: Welch p = 0.616 means lead times carry no "
        "distribution-centre effect to rank.", size=9))

    return section(1, "ReportSectionSupplyChain", "Supply Chain Health", v)


# ==========================================================================
# Page 3 — Customer Retention
# ==========================================================================
def page_retention():
    v = []
    v.append(card(12, 12, 300, 100, "Customers", "Customers"))
    v.append(card(324, 12, 300, 100, "Retention Gap", "Retention gap"))
    v.append(card(636, 12, 300, 100, "Value at Risk", "Historical margin at risk"))
    v.append(card(948, 12, 320, 100, "Rolling 30-Day Churn Rate", "Rolling 30-day churn"))

    v.append(visual("barChart", 12, 124, 620, 240,
                    "Historical margin by RFM segment",
                    [("Category", "DimCustomer", "rfm_segment", False),
                     ("Y", MEAS, "Historical Margin", True)],
                    sort=(MEAS, "Historical Margin", True, "desc")))

    v.append(visual("barChart", 644, 124, 624, 240,
                    "Forward 12-month LTV by RFM segment",
                    [("Category", "DimCustomer", "rfm_segment", False),
                     ("Y", MEAS, "Predicted LTV 12m", True)],
                    sort=(MEAS, "Predicted LTV 12m", True, "desc")))

    v.append(visual("tableEx", 12, 376, 620, 200,
                    "Segment detail",
                    [("Values", "DimCustomer", "rfm_segment", False),
                     ("Values", MEAS, "Customers", True),
                     ("Values", MEAS, "Historical Margin", True),
                     ("Values", MEAS, "Predicted LTV 12m", True),
                     ("Values", MEAS, "Avg Order Value", True)],
                    sort=(MEAS, "Historical Margin", True, "desc")))

    v.append(visual("matrix", 644, 376, 624, 200,
                    "RFM matrix: recency quintile x customers",
                    [("Rows", "FactCustomerSnap", "r_quintile", False),
                     ("Columns", "FactCustomerSnap", "m_quintile", False),
                     ("Values", MEAS, "Customers", True)]))

    v.append(visual("slicer", 12, 588, 260, 120, "Acquisition source",
                    [("Values", "DimCustomer", "acquisition_source", False)]))
    v.append(visual("slicer", 284, 588, 220, 120, "Assumed CAC (what-if)",
                    [("Values", "ParamCAC", "CAC", False)]))
    v.append(card(516, 588, 200, 120, "LTV to CAC", "LTV : CAC"))

    v.append(textbox(
        728, 588, 540, 120,
        "Lapse threshold is 627 days, derived from the p80 of the observed "
        "inter-purchase gap distribution, not the textbook 180. 20,105 registered "
        "users have never purchased and are retained on-canvas as the activation "
        "pool. Value measures read from a snapshot taken at the pinned analysis "
        "date and therefore do not respond to the date slicer by design. "
        "LTV:CAC uses an ASSUMED CAC - the dataset carries no marketing spend.",
        size=9))

    return section(2, "ReportSectionRetention", "Customer Retention", v)


def build_report() -> dict:
    return {
        "id": 0,
        "resourcePackages": [],
        "sections": [page_funnel(), page_supply_chain(), page_retention()],
        "config": json.dumps({
            "version": "5.43",
            "themeCollection": {},
            "activeSectionIndex": 0,
            "defaultDrillFilterOtherVisuals": True,
            "settings": {"useStylableVisualContainerHeader": True},
        }),
        "layoutOptimization": 0,
        "publicCustomVisuals": [],
    }
