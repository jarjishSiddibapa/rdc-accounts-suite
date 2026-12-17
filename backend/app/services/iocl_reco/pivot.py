"""The "Pivot" sheet: a real Excel PivotTable with Location and Vendor Name as rows and Sum of Amount as values.

openpyxl cannot make a PivotTable, so its parts are written directly (the same way as
app/services/unaccounted/vendorwise_pivot.py): the finished figures are put in the cells first, then the pivot
definition is laid over them. Excel rebuilds the pivot cache from the Data sheet when the file is opened; no
program other than this one is needed to write the file.
"""

from __future__ import annotations

import posixpath
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import quoteattr

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SHEET = "Pivot"
DATA_SHEET = "Data"
TOP = 3                                   # the pivot's heading row

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_NS = f'xmlns="{_MAIN}" xmlns:r="{_REL}"'
_HEAD_FILL = PatternFill("solid", fgColor="B3EBF2")


def write_cells(sheet, tree: list[dict]) -> None:
    """The pivot as it reads before Excel refreshes it: compact form, a location's total on its own line."""
    def line(row, label, value, bold=False, indent=0, fill=False):
        a, b = sheet.cell(row, 1), sheet.cell(row, 2)
        a.value, b.value = label, value
        if isinstance(label, str) and label.startswith("="):
            a.data_type = "s"
        a.alignment = Alignment(indent=indent)
        if isinstance(value, float):
            b.number_format = "#,##0.00"
        for cell in (a, b):
            if bold:
                cell.font = Font(bold=True)
            if fill:
                cell.fill = _HEAD_FILL

    row = TOP
    line(row, "Row Labels", "Sum of Amount", bold=True, fill=True)
    for place in tree:
        row += 1
        line(row, place["location"], float(place["total"]), bold=True)
        for vendor in place["vendors"]:
            row += 1
            line(row, vendor["vendor"], float(vendor["amount"]), indent=1)
    row += 1
    line(row, "Grand Total", float(round(sum(p["total"] for p in tree), 2)), bold=True, fill=True)
    sheet.column_dimensions["A"].width = 34
    sheet.column_dimensions["B"].width = 18


def _field_names(headings: list[str]) -> list[str]:
    """Excel names pivot fields after the headings and numbers a repeated one: Location, Location2."""
    seen: dict[str, int] = {}
    names = []
    for heading in headings:
        key = heading.casefold()
        seen[key] = seen.get(key, 0) + 1
        names.append(heading if seen[key] == 1 else f"{heading}{seen[key]}")
    return names


def _definitions(headings: list[str], rows: list[dict], tree: list[dict]) -> tuple[str, str]:
    vendor_at, place_at = len(headings) - 3, len(headings) - 2        # Vendor Name, Location, Vehicle Type
    amount_at = headings.index("Amount")
    places = [p["location"] for p in tree]                            # already in alphabetical order
    vendors = sorted({v["vendor"] for p in tree for v in p["vendors"]}, key=str.casefold)
    amounts = [item["row"]["Amount"] for item in rows]

    def strings(values):
        inner = "".join(f"<s v={quoteattr(v)}/>" for v in values)
        return f'<sharedItems count="{len(values)}">{inner}</sharedItems>'

    fields = []
    for index, name in enumerate(_field_names(headings)):
        if index == place_at:
            shared = strings(places)
        elif index == vendor_at:
            shared = strings(vendors)
        elif index == amount_at:
            shared = ('<sharedItems containsSemiMixedTypes="0" containsString="0" containsNumber="1" '
                      f'minValue="{min(amounts)}" maxValue="{max(amounts)}"/>')
        else:
            shared = "<sharedItems/>"
        fields.append(f'<cacheField name={quoteattr(name)} numFmtId="0">{shared}</cacheField>')
    cache = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<pivotCacheDefinition {_NS} saveData="0" refreshOnLoad="1" createdVersion="3" refreshedVersion="3" '
        'minRefreshableVersion="3">'
        f'<cacheSource type="worksheet"><worksheetSource ref="A1:{get_column_letter(len(headings))}{len(rows) + 1}" '
        f'sheet="{DATA_SHEET}"/></cacheSource>'
        f'<cacheFields count="{len(headings)}">{"".join(fields)}</cacheFields></pivotCacheDefinition>'
    )

    def axis(count):
        items = "".join(f'<item x="{i}"/>' for i in range(count)) + '<item t="default"/>'
        return f'<pivotField axis="axisRow" showAll="0"><items count="{count + 1}">{items}</items></pivotField>'

    pivot_fields = []
    for index in range(len(headings)):
        if index == place_at:
            pivot_fields.append(axis(len(places)))
        elif index == vendor_at:
            pivot_fields.append(axis(len(vendors)))
        elif index == amount_at:
            pivot_fields.append('<pivotField dataField="1" showAll="0"/>')
        else:
            pivot_fields.append('<pivotField showAll="0"/>')

    def x(value):
        return "<x/>" if value == 0 else f'<x v="{value}"/>'

    vendor_index = {v: i for i, v in enumerate(vendors)}
    lines = []
    for i, place in enumerate(tree):
        lines.append(f"<i>{x(i)}</i>")
        lines.extend(f'<i r="1">{x(vendor_index[v["vendor"]])}</i>' for v in place["vendors"])
    lines.append('<i t="grand"><x/></i>')
    end = TOP + len(lines)
    table = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<pivotTableDefinition {_NS} name="IoclPivot" cacheId="1" applyNumberFormats="0" applyBorderFormats="0" '
        'applyFontFormats="0" applyPatternFormats="0" applyAlignmentFormats="0" applyWidthHeightFormats="1" '
        'dataCaption="Values" updatedVersion="3" minRefreshableVersion="3" showCalcMbrs="0" useAutoFormatting="1" '
        'itemPrintTitles="1" createdVersion="3" indent="0" outline="1" outlineData="1" multipleFieldFilters="0">'
        f'<location ref="A{TOP}:B{end}" firstHeaderRow="1" firstDataRow="1" firstDataCol="1"/>'
        f'<pivotFields count="{len(headings)}">{"".join(pivot_fields)}</pivotFields>'
        f'<rowFields count="2"><field x="{place_at}"/><field x="{vendor_at}"/></rowFields>'
        f'<rowItems count="{len(lines)}">{"".join(lines)}</rowItems>'
        '<colItems count="1"><i/></colItems>'
        f'<dataFields count="1"><dataField name="Sum of Amount" fld="{amount_at}" baseField="0" baseItem="0" '
        'numFmtId="4"/></dataFields>'
        '<pivotTableStyleInfo name="PivotStyleLight16" showRowHeaders="1" showColHeaders="1" showRowStripes="0" '
        'showColStripes="0" showLastColumn="1"/></pivotTableDefinition>'
    )
    return cache, table


def _sheet_part(parts: dict[str, bytes]) -> str:
    workbook = ET.fromstring(parts["xl/workbook.xml"])
    rid = next(s.get(f"{{{_REL}}}id") for s in workbook.iter(f"{{{_MAIN}}}sheet") if s.get("name") == SHEET)
    rels = ET.fromstring(parts["xl/_rels/workbook.xml.rels"])
    target = next(r.get("Target") for r in rels.iter(f"{{{_PKG}}}Relationship") if r.get("Id") == rid)
    return target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"xl/{target}")


def _relationships(*items: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<Relationships xmlns="{_PKG}">{"".join(items)}</Relationships>')


def _relationship(rid: str, kind: str, target: str) -> str:
    return f'<Relationship Id="{rid}" Type="{_REL}/{kind}" Target="{target}"/>'


def attach(path, headings: list[str], rows: list[dict], tree: list[dict]) -> None:
    """Add the pivot to the saved workbook at ``path`` (which already holds its cells, see write_cells)."""
    path = Path(path)
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    cache, table = _definitions(headings, rows, tree)
    sheet = _sheet_part(parts)
    sheet_rels = sheet.replace("worksheets/", "worksheets/_rels/") + ".rels"

    sheet_link = _relationship("rIdPivot1", "pivotTable", "../pivotTables/pivotTable1.xml")
    existing = parts.get(sheet_rels)
    parts[sheet_rels] = (existing.decode("utf-8").replace("</Relationships>", sheet_link + "</Relationships>")
                         if existing else _relationships(sheet_link)).encode("utf-8")

    workbook_rels = parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
    cache_link = _relationship("rIdPivotCache1", "pivotCacheDefinition", "/xl/pivotCache/pivotCacheDefinition1.xml")
    parts["xl/_rels/workbook.xml.rels"] = workbook_rels.replace(
        "</Relationships>", cache_link + "</Relationships>").encode("utf-8")

    workbook = parts["xl/workbook.xml"].decode("utf-8")
    declared = f'<pivotCaches><pivotCache cacheId="1" xmlns:r="{_REL}" r:id="rIdPivotCache1"/></pivotCaches>'
    parts["xl/workbook.xml"] = workbook.replace("</workbook>", declared + "</workbook>").encode("utf-8")

    types = parts["[Content_Types].xml"].decode("utf-8")
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    overrides = (f'<Override PartName="/xl/pivotCache/pivotCacheDefinition1.xml" '
                 f'ContentType="{kind}pivotCacheDefinition+xml"/>'
                 f'<Override PartName="/xl/pivotTables/pivotTable1.xml" ContentType="{kind}pivotTable+xml"/>')
    parts["[Content_Types].xml"] = types.replace("</Types>", overrides + "</Types>").encode("utf-8")

    parts["xl/pivotCache/pivotCacheDefinition1.xml"] = cache.encode("utf-8")
    parts["xl/pivotTables/pivotTable1.xml"] = table.encode("utf-8")
    parts["xl/pivotTables/_rels/pivotTable1.xml.rels"] = _relationships(
        _relationship("rId1", "pivotCacheDefinition", "../pivotCache/pivotCacheDefinition1.xml")).encode("utf-8")

    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder) / "pivot.xlsx"
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as out:
            for name, data in parts.items():
                out.writestr(name, data)
        temporary.replace(path)
