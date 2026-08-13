"""
Static validator for the generated Power BI project.

Power BI Desktop is not installed on this machine, so the project cannot be
opened to confirm it works. What CAN be checked mechanically is every reference
in it -- and broken references are precisely what makes a model fail to open or
fail to refresh. This validator therefore proves the internal consistency of the
artifact, and is explicit that it is not a substitute for opening the file.

Checks performed
  1. Every JSON file parses, including the embedded config STRINGS in report.json
  2. Every relationship endpoint (table + column) exists
  3. Every Table[Column] reference in every DAX measure resolves
  4. Every bare [Measure] reference in every DAX measure resolves
  5. No measure references itself (direct circularity)
  6. Every sortByColumn target exists
  7. Every report visual's entities exist in the model
  8. Every field a visual projects exists on that entity as a column or measure
  9. Every M partition is present and non-empty
 10. No PII column leaked into the model

Run:  python src/validate_powerbi_project.py
Exit: 0 if all checks pass, 1 otherwise.
"""

from __future__ import annotations

import _wmi_guard  # noqa: F401

import json
import re
import sys
from pathlib import Path

from bq_client import PROJECT_ROOT

OUT = PROJECT_ROOT / "powerbi"
PII = {"email", "first_name", "last_name"}

COL_REF = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\[([^\]]+)\]")
BARE_REF = re.compile(r"(?<![A-Za-z0-9_\]])\[([^\]]+)\]")

failures: list[str] = []
warnings: list[str] = []
checks_run = 0


def check(condition: bool, message: str) -> bool:
    global checks_run
    checks_run += 1
    if not condition:
        failures.append(message)
    return condition


def main() -> int:
    print("Validating Power BI project ...\n")

    # ---- 1. JSON parses ---------------------------------------------------
    files = {
        "pbip": OUT / "TheLook.pbip",
        "dataset_def": OUT / "TheLook.Dataset" / "definition.pbidataset",
        "model": OUT / "TheLook.Dataset" / "model.bim",
        "report_def": OUT / "TheLook.Report" / "definition.pbir",
        "report": OUT / "TheLook.Report" / "report.json",
        "pbids": OUT / "TheLook.pbids",
    }
    parsed = {}
    for key, path in files.items():
        if not check(path.exists(), f"missing file: {path}"):
            continue
        try:
            parsed[key] = json.loads(path.read_text(encoding="utf-8"))
            check(True, "")
        except json.JSONDecodeError as exc:
            check(False, f"{path.name} is not valid JSON: {exc}")

    if "model" not in parsed or "report" not in parsed:
        print("FATAL: model or report missing; cannot continue.")
        return 1

    model = parsed["model"]["model"]
    tables = {t["name"]: t for t in model["tables"]}
    columns = {name: {c["name"] for c in t.get("columns", [])} for name, t in tables.items()}
    measures = {}
    for tname, t in tables.items():
        for m in t.get("measures", []):
            measures[m["name"]] = (tname, m)

    print(f"  model: {len(tables)} tables, {len(measures)} measures, "
          f"{len(model['relationships'])} relationships")

    # ---- 2. Relationship endpoints ---------------------------------------
    for r in model["relationships"]:
        for side in ("from", "to"):
            t, c = r[f"{side}Table"], r[f"{side}Column"]
            check(t in tables, f"relationship references unknown table '{t}'")
            check(c in columns.get(t, set()),
                  f"relationship references unknown column '{t}[{c}]'")

    # ---- 3/4/5. DAX references -------------------------------------------
    for mname, (mtable, m) in measures.items():
        expr = "\n".join(m["expression"]) if isinstance(m["expression"], list) else m["expression"]

        for tbl, col in COL_REF.findall(expr):
            if tbl in measures:      # e.g. a measure name followed by [..] is not a thing
                continue
            if not check(tbl in tables, f"[{mname}] references unknown table '{tbl}'"):
                continue
            check(col in columns[tbl],
                  f"[{mname}] references unknown column '{tbl}[{col}]'")

        masked = COL_REF.sub("", expr)
        for ref in BARE_REF.findall(masked):
            if ref.startswith("@"):   # ADDCOLUMNS-created column, valid in scope
                continue
            check(ref in measures, f"[{mname}] references unknown measure '[{ref}]'")
            check(ref != mname, f"[{mname}] references itself (circular)")

    # ---- 6. sortByColumn --------------------------------------------------
    for tname, t in tables.items():
        for c in t.get("columns", []):
            if "sortByColumn" in c:
                check(c["sortByColumn"] in columns[tname],
                      f"{tname}[{c['name']}] sorts by missing column '{c['sortByColumn']}'")

    # ---- 9. partitions ----------------------------------------------------
    for tname, t in tables.items():
        parts = t.get("partitions", [])
        if not check(len(parts) == 1, f"{tname} should have exactly 1 partition"):
            continue
        src = parts[0].get("source", {})
        check(src.get("type") == "m", f"{tname} partition is not an M query")
        expr = src.get("expression")
        check(bool(expr), f"{tname} has an empty M expression")

    # ---- 10. PII ----------------------------------------------------------
    for tname, cols in columns.items():
        leaked = PII & cols
        check(not leaked, f"PII column(s) {leaked} present in {tname}")
    all_m = "\n".join(
        "\n".join(t["partitions"][0]["source"]["expression"])
        if isinstance(t["partitions"][0]["source"]["expression"], list)
        else t["partitions"][0]["source"]["expression"]
        for t in tables.values() if t.get("partitions")
    )
    for p in PII:
        check(f'"{p}"' not in all_m, f"PII column '{p}' selected in an M query")

    # ---- 7/8. report visuals ---------------------------------------------
    report = parsed["report"]
    n_visuals = 0
    for sec in report["sections"]:
        for vc in sec["visualContainers"]:
            n_visuals += 1
            try:
                cfg = json.loads(vc["config"])
            except json.JSONDecodeError as exc:
                check(False, f"visual config not valid JSON on page "
                             f"'{sec['displayName']}': {exc}")
                continue
            sv = cfg.get("singleVisual", {})
            proto = sv.get("prototypeQuery")
            if not proto:
                continue  # textboxes carry no query

            aliases = {f["Name"]: f["Entity"] for f in proto["From"]}
            for f in proto["From"]:
                check(f["Entity"] in tables,
                      f"page '{sec['displayName']}' visual references unknown "
                      f"table '{f['Entity']}'")

            for sel in proto["Select"]:
                node = sel.get("Measure") or sel.get("Column")
                is_measure = "Measure" in sel
                alias = node["Expression"]["SourceRef"]["Source"]
                prop = node["Property"]
                entity = aliases.get(alias)
                if not check(entity is not None,
                             f"page '{sec['displayName']}': alias '{alias}' not in From"):
                    continue
                if is_measure:
                    check(prop in measures,
                          f"page '{sec['displayName']}': unknown measure "
                          f"'{entity}.{prop}'")
                else:
                    check(prop in columns.get(entity, set()),
                          f"page '{sec['displayName']}': unknown column "
                          f"'{entity}[{prop}]'")

    print(f"  report: {len(report['sections'])} pages, {n_visuals} visuals")

    # ---- report/dataset wiring -------------------------------------------
    check(parsed["report_def"]["datasetReference"]["byPath"]["path"] == "../TheLook.Dataset",
          "definition.pbir does not point at ../TheLook.Dataset")
    check(parsed["pbip"]["artifacts"][0]["report"]["path"] == "TheLook.Report",
          ".pbip does not point at TheLook.Report")
    check((OUT / "TheLook.Dataset").is_dir(), "dataset folder missing")
    check((OUT / "TheLook.Report").is_dir(), "report folder missing")

    # ---- DimDate is a proper date table ----------------------------------
    dd = tables.get("DimDate", {})
    check(dd.get("dataCategory") == "Time", "DimDate is not marked as a date table")
    check(any(c.get("isKey") for c in dd.get("columns", [])),
          "DimDate has no key column marked")

    # ---- report -----------------------------------------------------------
    print()
    if failures:
        print(f"FAILED — {len(failures)} problem(s) across {checks_run} checks:\n")
        for f in failures:
            print(f"  x {f}")
        return 1

    print(f"PASSED — all {checks_run} checks.")
    for w in warnings:
        print(f"  ! {w}")
    print("\nNote: this proves internal consistency only. Power BI Desktop is not")
    print("installed here, so the project has NOT been opened or refreshed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
