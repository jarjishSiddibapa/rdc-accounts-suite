"""Vendor list run: every listed vendor is searched in the DMS (by GSTIN and by name), its own documents are kept,
"All invoices" or "Sample invoices N for each F.Year" of them are downloaded into one folder per vendor, and an
Excel report (per vendor and per document) goes into the zip."""

from __future__ import annotations

import datetime as dt
import io
import re
import time
import zipfile
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from . import engine
from .input_sheet import ALL, SAMPLE
from .portal import RENEW_AFTER, Hit, PortalError, PortalGone, Session
from app.services.xlsx_autofit import autofit_xlsx

DOWNLOADED = "Downloaded"
PARTLY = "Partly downloaded"
NOT_FOUND = "Not found in DMS"
NONE_IN_YEARS = "None in the years asked"
FAILED = "Download failed"
NOT_RUN = "Not checked"
COLORS = {DOWNLOADED: "FFE2F0D9", PARTLY: "FFFFE699", NOT_FOUND: "FFF8CBAD", NONE_IN_YEARS: "FFFCE4D6",
          FAILED: "FFF4B084", NOT_RUN: "FFD9D9D9"}
PER_VENDOR_LIMIT = 3000                    # documents read for one vendor
INVOICE_SHEET, INVOICE_FOLDER = "Invoice numbers", "Invoice numbers/"        # a mixed list's invoice-number rows
# legal-form and joining words: not needed for a document to belong to the vendor
_FILLER = {"private", "pvt", "pvtltd", "prv", "pte", "limited", "ltd", "ltda", "the", "and", "co", "ms",
           "llp", "inc", "of", "company", "comp", "corp", "corpn", "corporation"}
# (single letters are kept: the M and S of "J M Biotech" or "B S Construction" are part of the name; "M/s" and the
# "(P)" of "(P) Ltd" are taken out by raw_words)
# short forms written for the same word: compared as the long form
_SAME = {"intl": "international", "int": "international", "engg": "engineering", "engrs": "engineers",
         "eng": "engineering", "mfg": "manufacturing", "mfrs": "manufacturers", "bros": "brothers", "inds": "industries",
         "ind": "industries", "indus": "industries", "svcs": "services", "serv": "services", "srvcs": "services",
         "ent": "enterprises", "ents": "enterprises", "entp": "enterprises", "trdg": "trading", "transp": "transport",
         "logi": "logistics", "constn": "construction", "const": "construction", "assoc": "associates",
         "assocs": "associates", "tech": "technologies", "techs": "technologies", "technology": "technologies",
         "sons": "son", "hindusthan": "hindustan", "centre": "center", "minerals": "mineral", "industry": "industries",
         "service": "services", "enterprise": "enterprises", "engineers": "engineering", "logistic": "logistics",
         "solution": "solutions", "product": "products", "chemical": "chemicals", "cement": "cements"}
_DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d-%b-%y", "%d/%m/%y",
                 "%d-%m-%y", "%b %d, %Y", "%d-%B-%Y", "%d %B %Y")
# a date inside other text: the DMS puts a hidden sort code in front of the shown date ("52603060020-Sep-2023")
_DATE_IN_TEXT = (
    (re.compile(r"(\d{1,2})[-/. ]([A-Za-z]{3})[a-z]*[-/. ](\d{4})"), lambda m: f"{m[1]}-{m[2]}-{m[3]}", "%d-%b-%Y"),
    (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), lambda m: f"{m[1]}-{m[2]}-{m[3]}", "%Y-%m-%d"),
    (re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})"), lambda m: f"{m[1]}-{m[2]}-{m[3]}", "%d-%m-%Y"),
)
VENDOR_FIELD = "vendor name"
RENEW_MINUTES = RENEW_AFTER // 60


def raw_words(vendor: str) -> list[str]:
    """The vendor's own words as written (Pvt, Ltd and the like left out): used for the DMS search."""
    text = re.sub(r"\b(m/s|pvt\.?\s*ltd)\b|\(\s*p\s*\)", " ", (vendor or "").lower())
    return [w for w in re.split(r"[^a-z0-9]+", text) if w and w not in _FILLER]


def words(vendor: str) -> list[str]:
    """The vendor's own words for comparing names: Pvt, Ltd and the like left out, short forms made long."""
    return [_SAME.get(w, w) for w in raw_words(vendor)]


def _close(a: str, b: str) -> bool:
    """Two words are the same allowing a typing slip: equal, or for longer words (5+ letters) at most one letter in
    five different ("Logistcs", "Infrastucture")."""
    if a == b:
        return True
    if min(len(a), len(b)) < 5:
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.85


def _in_order(need: list[str], have: list[str]) -> bool:
    """Every word of `need` is found (allowing slips) in `have`, in the same order."""
    k = 0
    for w in need:
        while k < len(have) and not _close(w, have[k]):
            k += 1
        if k == len(have):
            return False
        k += 1
    return True


def name_fits(written: str, vendor: str) -> bool:
    """A vendor name as the DMS wrote it is this vendor's name, read loosely:

    - Private / Pvt, Limited / Ltd, Company / Co, M/s and the like are ignored, short forms count as the long ones
      (Engg = Engineering, Inds = Industries, Intl = International, ...), and spaces or punctuation do not matter
      ("RDC CONCRETE(INDIA)");
    - every word of the list's name is in the DMS name, in order, allowing one slip in five letters ("RDC Concrete
      India Pvt Ltd (Raipur)", "XYZ Logistcs Ltd");
    - or the DMS name is a shortened form of at least two words covering most of the name ("RDC CONCRETE" for RDC
      CONCRETE (INDIA) LIMITED);
    - or the two names are nearly the same letter for letter (90 %)."""
    have, need = words(written), words(vendor)
    if not have or not need:
        return False
    joined_have, joined_need = "".join(have), "".join(need)
    if joined_have == joined_need or _in_order(need, have):
        return True
    if len(joined_need) >= 6 and joined_need in joined_have and len(need) >= 2:
        return True                                         # words run together: "RDCCONCRETE INDIA"
    if 2 <= len(have) < len(need) and all(_close(a, b) for a, b in zip(have, need)) \
            and len(joined_have) >= 0.6 * len(joined_need):
        return True                                         # the name's first words: RDC CONCRETE for RDC CONCRETE INDIA
    return len(joined_need) >= 8 and SequenceMatcher(None, joined_have, joined_need).ratio() >= 0.9


def name_queries(vendor: str) -> list[str]:
    """What is typed into the DMS search for a vendor's name, tried in turn until the vendor's documents turn up.

    The DMS reads the documents' text and finds those holding any of the words, so "LIMITED" or "PRIVATE" would bring
    thousands of other vendors' documents: the vendor's own words go in as one phrase in quotes, then the first two
    words, then the first word alone when it is distinctive (5+ letters). Initials ("J M Biotech") are often written
    run together ("JM Biotech"), so that form is tried too, and initials alone are never searched."""
    w = [x.upper() for x in raw_words(vendor)]
    lead = 0
    while lead < len(w) and len(w[lead]) == 1:
        lead += 1
    joined = ["".join(w[:lead])] + w[lead:] if lead > 1 else w     # J M BIOTECH -> JM BIOTECH
    out = []
    if w:
        out.append(f'"{" ".join(w)}"' if len(w) > 1 else w[0])
    if joined is not w and joined:
        out.append(f'"{" ".join(joined)}"' if len(joined) > 1 else joined[0])
    first_two = joined[:2]
    if len(joined) > 2 and len("".join(first_two)) >= 5:
        out.append(f'"{" ".join(first_two)}"')
    if len(joined) > 1 and len(joined[0]) >= 5:
        out.append(joined[0])
    return list(dict.fromkeys(out))


def name_query(vendor: str) -> str:
    return (name_queries(vendor) or [""])[0]


def _vendor_field(hit: Hit) -> str | None:
    return next((v for k, v in hit.fields.items() if k.strip().lower() == VENDOR_FIELD), None)


def belongs(hit: Hit, vendor: str, gstin: str = "") -> bool:
    """The document is the vendor's: its Vendor Name in the DMS is the vendor's name (see name_fits); a document
    without a Vendor Name counts when its file name holds the vendor's name word for word. (A document that the DMS
    finds by the vendor's GSTIN is taken as the vendor's by the run itself.)"""
    written = _vendor_field(hit)
    if written:
        return name_fits(written, vendor)
    need = words(vendor)
    if len(need) < 2 and len("".join(need)) < 5:
        return False                                    # one short word in a file name proves nothing
    return bool(need) and f" {' '.join(need)} " in f" {' '.join(words(hit.file_name))} "


def parse_date(value: str) -> dt.date | None:
    value = re.sub(r"\s+", " ", (value or "").strip())
    if not value:
        return None
    plain = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?(\s*[AP]M)?$", "", value, flags=re.IGNORECASE)   # a time after the date
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(plain, fmt).date()
        except ValueError:
            continue
    for pattern, shape, fmt in _DATE_IN_TEXT:
        for m in reversed(list(pattern.finditer(value))):        # the shown date comes last
            try:
                return dt.datetime.strptime(shape(m), fmt).date()
            except ValueError:
                continue
    return None


def _date_rank(heading: str) -> int | None:
    h = heading.strip().lower()
    if re.search(r"(invoice|bill|document|doc)\s*date", h):
        return 0
    if "period to" in h:
        return 1
    if h in ("created on", "uploaded on"):
        return 2
    return None


def dated(hit: Hit) -> tuple[dt.date | None, str]:
    """-> (the document's date, the DMS field it came from): the invoice date, else the end of the invoice period,
    else the day it was put in the DMS."""
    ranked = sorted((r, k, v) for k, v in hit.fields.items() if (r := _date_rank(k)) is not None)
    for _rank, heading, value in ranked:
        day = parse_date(value)
        if day:
            return day, heading
    return None, ""


def doc_date(hit: Hit) -> dt.date | None:
    return dated(hit)[0]


def fy_of(day: dt.date) -> int:
    return day.year if day.month >= 4 else day.year - 1


def fy_label(start: int) -> str:
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def spread(items: list, n: int) -> list:
    """n items spread evenly over the list (first and last included)."""
    if len(items) <= n:
        return list(items)
    if n == 1:
        return [items[0]]
    step = (len(items) - 1) / (n - 1)
    return [items[round(i * step)] for i in range(n)]


def pick(hits: list[Hit], wanted: str, per_year: int, years: list[int]) -> tuple[list[tuple[Hit, dt.date | None]], str]:
    """-> (documents to download with their dates, remark)."""
    dated = [(h, doc_date(h)) for h in hits]
    undated = [h for h, d in dated if d is None]
    notes = []
    if years:
        inside = [(h, d) for h, d in dated if d is not None and fy_of(d) in years]
        outside = sum(1 for h, d in dated if d is not None and fy_of(d) not in years)
        if outside:
            notes.append(f"{outside} document(s) dated outside the years asked were left out.")
    else:
        inside = [(h, d) for h, d in dated if d is not None]
    if wanted == SAMPLE:
        chosen: list[tuple[Hit, dt.date | None]] = []
        by_year: dict[int, list] = {}
        for h, d in sorted(inside, key=lambda x: x[1]):
            by_year.setdefault(fy_of(d), []).append((h, d))
        for year in (years or sorted(by_year)):
            got = spread(by_year.get(year, []), per_year)
            chosen.extend(got)
            if years:
                notes.append(f"FY {fy_label(year)}: {len(got)} of {len(by_year.get(year, []))}.")
        if undated and not inside:
            chosen.extend((h, None) for h in spread(undated, per_year))
            notes.append(f"The DMS shows no date for {len(undated)} document(s): {min(per_year, len(undated))} of them taken.")
        elif undated:
            notes.append(f"{len(undated)} document(s) without a date in the DMS were not sampled.")
        return chosen, " ".join(notes)
    chosen = sorted(inside, key=lambda x: x[1]) + [(h, None) for h in undated]
    if undated and years:
        notes.append(f"{len(undated)} document(s) have no date in the DMS: downloaded as well, check their year.")
    return chosen, " ".join(notes)


SAME_NAME, OTHER_NAME, NO_NAME = "Same name as your list", "Another name", "No Vendor Name in DMS"


def name_kind(written: str, vendor: str) -> str:
    """Is the DMS's Vendor Name the list's name (Pvt/Ltd, case, spaces and punctuation aside) or another form of it?"""
    if not (written or "").strip():
        return NO_NAME
    return SAME_NAME if "".join(raw_words(written)) == "".join(raw_words(vendor)) else OTHER_NAME


def _describe(r: dict, mine: list[Hit], years: list[int]) -> None:
    """Notes on what the DMS holds for the vendor: under which names, found how, and per financial year."""
    vendor = r.get("vendor") or ""
    names = Counter((_vendor_field(h) or "").strip() for h in mine)
    same = sum(c for n, c in names.items() if n and name_kind(n, vendor) == SAME_NAME)
    other = [(n, c) for n, c in names.most_common() if n and name_kind(n, vendor) == OTHER_NAME]
    blank = names.get("", 0)
    r["names"] = "; ".join(f"{n or '(no Vendor Name)'} ({c})" for n, c in names.most_common())
    by_year: Counter = Counter()
    for h in mine:
        d = doc_date(h)
        by_year[fy_label(fy_of(d)) if d else "no date"] += 1
    asked = {fy_label(y) for y in years}
    r["found_by_year"] = ", ".join(f"{y}: {c}" + ("" if not asked or y in asked or y == "no date" else " (not asked)")
                                   for y, c in sorted(by_year.items()))
    if not mine:
        r["summary"] = ""
        return
    parts = [f"{len(mine)} document(s) of this vendor found in the DMS"]
    if same:
        parts.append(f"{same} under the same name as your list")
    if other:
        parts.append(f"{sum(c for _, c in other)} under other names: " + "; ".join(f"'{n}' ({c})" for n, c in other))
    if blank:
        parts.append(f"{blank} with no Vendor Name in the DMS (matched by GSTIN or file name)")
    r["summary"] = ", ".join(parts) + f". By financial year: {r['found_by_year']}."


def _safe(name: str, limit: int = 100) -> str:
    return engine._safe(name, limit)


def folder_name(r: dict) -> str:
    name = _safe(r.get("vendor") or r.get("gstin") or "Vendor", 80)
    return f"{name} - {r['gstin']}" if r.get("gstin") and r.get("vendor") else name


def write_report(rows: list[dict], docs: list[dict], meta: dict, invoices: list[dict] | None = None) -> bytes:
    wb = openpyxl.Workbook()
    head_font, head_fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor="FF305496")

    def heads(ws, names, widths):
        ws.append(names)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(vertical="center", wrap_text=True)
        for i, w in enumerate(widths):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = w
        ws.freeze_panes = "A2"

    ws = wb.active
    if invoices:                                    # a mixed list: its invoice-number rows get a sheet of their own
        ws.title = INVOICE_SHEET
        engine.report_sheet(ws, invoices)
        ws = wb.create_sheet("Vendors")
    ws.title = "Vendors"
    heads(ws, ["#", "Row in your list", "GSTIN", "Vendor", "Invoices required", "Status", "Documents the searches found",
               "Vendor's documents in DMS", "Files downloaded", "Names it is under in the DMS (documents)",
               "Vendor's documents by year", "Downloaded by year", "Notes", "Searched in the DMS (results)", "Folder"],
          (5, 9, 18, 40, 22, 22, 12, 12, 12, 50, 30, 30, 90, 50, 50))
    for n, r in enumerate(rows, 1):
        ws.append([n, r["row"], r.get("gstin") or "", r.get("vendor") or "", r.get("required") or "(blank: all invoices)",
                   r["status"], r.get("found", 0), r.get("kept", 0), len(r.get("files") or []), r.get("names") or "",
                   r.get("found_by_year") or "", r.get("downloaded_by_year") or "", r.get("remark") or "",
                   r.get("searched") or "", r.get("folder") or ""])
        line = ws[ws.max_row]
        line[5].fill = PatternFill("solid", fgColor=COLORS.get(r["status"], "FFFFFFFF"))
        for c in line:
            c.alignment = Alignment(vertical="top", wrap_text=True)
    ws.auto_filter.ref = ws.dimensions

    d = wb.create_sheet("Documents")
    heads(d, ["#", "GSTIN", "Vendor", "File", "DMS invoice number", "Date in DMS", "Date taken from", "Financial year",
              "Vendor Name in the DMS", "Name in DMS vs your list", "Why it is this vendor's", "Details in the DMS"],
          (6, 18, 36, 60, 22, 13, 16, 10, 36, 22, 40, 90))
    for n, x in enumerate(docs, 1):
        d.append([n, x["gstin"], x["vendor"], x["file"], x["invoice_no"], x["date"], x.get("date_from") or "", x["fy"],
                  x.get("dms_name") or "", x.get("name_kind") or "", x.get("matched") or "", x["details"]])
        if x.get("name_kind") == OTHER_NAME:
            d.cell(d.max_row, 10).fill = PatternFill("solid", fgColor="FFFFE699")
        if x["date"]:
            d.cell(d.max_row, 6).number_format = "dd-mm-yyyy"
    d.auto_filter.ref = d.dimensions

    s = wb.create_sheet("Summary")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    s.append(["Vendors in the list", len(rows)])
    for status in (DOWNLOADED, PARTLY, NOT_FOUND, NONE_IN_YEARS, FAILED, NOT_RUN):
        if counts.get(status):
            s.append([status, counts[status]])
    if invoices:
        by_status = Counter(r["status"] for r in invoices)
        s.append([])
        s.append(["Invoice numbers in the list", len(invoices)])
        for status in engine.STATUSES:
            if by_status.get(status):
                s.append([status, by_status[status]])
        s.append([])
    s.append(["Files downloaded", meta["files"]])
    s.append(["Financial years", ", ".join(fy_label(y) for y in meta["years"]) or "All years"])
    s.append([])
    s.append(["Made on", meta["made_at"]])
    s["B" + str(s.max_row)].number_format = "dd-mm-yyyy hh:mm"
    s.append(["DMS", meta["url"]])
    s.append(["DMS ID used", meta["user_id"]])
    if meta.get("sign_ins"):
        s.append(["DMS sessions", f"{meta['sign_ins']} (the DMS ends a session after 15 minutes, so the run signs out "
                                  f"and in again every {RENEW_MINUTES} minutes)"])
    if meta.get("signed_out") is not None:
        s.append(["Signed out of the DMS", "Yes, confirmed" if meta["signed_out"] else
                  "Not confirmed: the DMS may keep this ID signed in for about 15 minutes"])
    s.append(["Input file", meta["input_name"]])
    s.append(["How it matched", "Each vendor was searched in the DMS by its GSTIN and by its name. A document was kept "
                                "when the DMS found the GSTIN in it, or when its Vendor Name in the DMS is the vendor's "
                                "name read loosely: Private/Pvt, Limited/Ltd, Company/Co, M/s ignored; short forms "
                                "such as Engg, Inds, Intl taken as the full word; spaces and punctuation ignored; one "
                                "typing slip in five letters allowed; a shortened form of at least two words accepted. "
                                "The name was searched as one phrase and by its first two words (and by its first word "
                                "alone when those found none of the vendor's documents). Sample invoices are spread over each "
                                "financial year (April to March) by the document's Invoice Date in the DMS (else the end "
                                "of the invoice period, else the day it was put in the DMS)."])
    if invoices:
        s.append(["Invoice numbers", engine.HOW_NUMBERS + " Their files are in the folder "
                                     f"'{INVOICE_FOLDER.rstrip('/')}'; the financial years do not apply to them."])
    s.column_dimensions["A"].width = 26
    s.column_dimensions["B"].width = 110
    for c in s["A"]:
        c.font = Font(bold=True)
    out = io.BytesIO()
    wb.save(out)
    autofit_xlsx(out)
    return out.getvalue()


def run(spec: dict, password: str, output_path: str, report_path: str, progress=lambda f, p: None,
        cancelled=lambda: False, portal_factory=None) -> dict:
    """spec: {url, user_id, rows, years, input_name, max_docs}. Rows with an "invoice" are one invoice each, the rest
    are vendors (a list may mix them). -> result for the page."""
    from .portal import Portal

    portal_factory = portal_factory or Portal
    years = list(spec.get("years") or [])
    rows = [dict(r, status=NOT_RUN, files=[], remark="", folder="") for r in spec["rows"]]
    docs: list[dict] = []
    counter = [0]
    from .invoice_match import Vendors

    vendors, used_names = Vendors(rows), set()
    mixed = any(r.get("invoice") for r in rows)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    stopped = ""
    used_portal: list = []
    progress(0.02, "Signing in to the DMS")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        try:
            with Session(spec["url"], spec["user_id"], password, factory=portal_factory) as portal:
                used_portal.append(portal)
                for i, r in enumerate(rows):
                    if cancelled():
                        from app.jobs import JobCancelled
                        raise JobCancelled("Job cancelled by user")
                    label = r.get("invoice") or r.get("vendor") or r.get("gstin")
                    progress(0.03 + 0.95 * i / max(1, len(rows)),
                             f"{'Row' if mixed else 'Vendor'} {i + 1} of {len(rows)}: {label}")
                    if r.get("invoice"):
                        counter[0] += engine.take_invoice(portal, r, spec.get("max_docs") or 5, zf, used_names, vendors,
                                                          INVOICE_FOLDER)
                        continue
                    try:
                        _one_vendor(portal, r, years, zf, docs, counter)
                    except PortalError as exc:
                        if isinstance(exc, PortalGone) or "ended the session" in str(exc):
                            raise
                        r.update(status=FAILED if not r["files"] else PARTLY, remark=(r["remark"] + " " + str(exc)).strip())
        except PortalError as exc:
            if not any(r["status"] != NOT_RUN for r in rows):
                raise
            stopped = f"Stopped: {exc}"
        for r in rows:
            if r["status"] == NOT_RUN and stopped:
                r["remark"] = stopped
        files_total = counter[0]
        signed_out = getattr(used_portal[0], "signed_out", None) if used_portal else None
        meta = {"files": files_total, "made_at": dt.datetime.now().replace(microsecond=0), "url": spec["url"],
                "user_id": spec["user_id"], "input_name": spec.get("input_name") or "", "years": years,
                "signed_out": signed_out, "sign_ins": getattr(used_portal[0], "sign_ins", 0) if used_portal else 0}
        report = write_report([r for r in rows if not r.get("invoice")], docs, meta,
                              [r for r in rows if r.get("invoice")])
        zf.writestr(engine.REPORT_NAME, report)
    Path(report_path).write_bytes(report)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    progress(1.0, "Done")
    return {"mode": "mixed" if mixed else "vendor", "counts": counts, "files": files_total, "total": len(rows),
            "stopped": stopped,
            "rows": [{"row": r["row"], "invoice": r.get("invoice") or r.get("vendor") or r.get("gstin"),
                      "vendor": (r.get("vendor") or r.get("gstin") or "") if r.get("invoice") else r.get("gstin") or "",
                      "status": r["status"], "files": r["files"][:50], "remark": r["remark"]} for r in rows[:2000]]}


def _one_vendor(portal, r: dict, years: list[int], zf: zipfile.ZipFile, docs: list[dict], counter: list[int]) -> None:
    found: dict[str, Hit] = {}
    by_gstin: set[str] = set()
    cut = []
    vendor = r.get("vendor") or ""
    how: dict[str, str] = {}
    searched = []

    def search(kind: str, q: str) -> int:
        """-> how many of the vendor's documents this search added."""
        count, hits, _pages = portal.search_all(q, limit=PER_VENDOR_LIMIT, pause=engine.PAUSE)
        searched.append(f"{q} ({count if count is not None else len(hits)})")
        if count and count > len(hits) + 10:
            cut.append(f"for {q} the DMS counted {count} but listed {len(hits)}")
        added = 0
        for h in hits:
            found.setdefault(h.doc_id, h)
            if h.doc_id in how:
                continue
            if kind == "gstin":
                by_gstin.add(h.doc_id)
                how[h.doc_id] = "GSTIN found in the document"
            elif belongs(h, vendor):
                written = _vendor_field(h)
                how[h.doc_id] = f"Vendor Name in DMS: {written}" if written else "Vendor's name in the file name"
            else:
                continue
            added += 1
        time.sleep(engine.PAUSE)
        return added

    if r.get("gstin"):
        search("gstin", r["gstin"])
    # the whole name and its first two words are both searched: the DMS reads "RDC CONCRETE(INDIA)" as other words
    # than "RDC CONCRETE INDIA", so the whole-name phrase alone misses such documents; the first word alone only
    # when neither found any of the vendor's documents
    queries = name_queries(vendor)
    for k, q in enumerate(queries):
        if k == 2 and how:
            break
        search("name", q)
    r["searched"] = "; ".join(searched)
    mine = [h for h in found.values() if h.doc_id in how]
    r.update(found=len(found), kept=len(mine))
    _describe(r, mine, years)
    if not mine:
        r["status"] = NOT_FOUND
        others = Counter(_vendor_field(h) or "(no Vendor Name)" for h in found.values())
        r["remark"] = (f"The DMS searches found {len(found)} document(s), none of them this vendor's (their Vendor "
                       f"Names: " + "; ".join(f"{n} ({c})" for n, c in others.most_common(5)) + ")."
                       if found else "The DMS searches found no documents for this vendor.")
        return
    chosen, remark = pick(mine, r.get("wanted") or ALL, r.get("per_year") or 0, years)
    notes = [r["summary"]] + ([remark] if remark else [])
    if cut:
        notes.append("Search cut short: " + "; ".join(cut) + " (documents beyond those listed were not seen).")
    if not chosen:
        r["status"] = NONE_IN_YEARS
        r["remark"] = " ".join(notes + ["None of the vendor's documents is in the years asked."])
        return
    folder = folder_name(r)
    r["folder"] = folder
    used: set[str] = set()
    failed = []
    got_years: Counter = Counter()
    for hit, day in chosen:
        before = len(r["files"])
        try:
            for name, data in portal.download(hit):
                stem = f"{_safe(hit.invoice_no, 50)} - {name}" if hit.invoice_no else name
                target = _safe(stem, 140)
                base, dot, ext = target.rpartition(".")
                k = 2
                while target.lower() in used:
                    target = f"{base} ({k}).{ext}" if dot else f"{target} ({k})"
                    k += 1
                used.add(target.lower())
                zf.writestr(f"{folder}/{target}", data)
                r["files"].append(target)
                counter[0] += 1
                written = _vendor_field(hit) or ""
                docs.append({"gstin": r.get("gstin") or "", "vendor": vendor, "file": f"{folder}/{target}",
                             "invoice_no": hit.invoice_no or "", "date": day, "fy": fy_label(fy_of(day)) if day else "",
                             "date_from": dated(hit)[1], "matched": how.get(hit.doc_id, ""),
                             "dms_name": written, "name_kind": name_kind(written, vendor),
                             "details": hit.details(400)})
        except PortalGone:
            raise
        except PortalError as exc:
            text = str(exc)
            if "HTTP 401" in text or "HTTP 403" in text:
                code = "401" if "HTTP 401" in text else "403"
                text = (f"the DMS refused it (HTTP {code}), also after reading a fresh result page: this DMS ID "
                        "may have no access to that document")
            failed.append(f"{hit.file_name or hit.doc_id}: {text}")
        if len(r["files"]) > before:
            got_years[fy_label(fy_of(day)) if day else "no date"] += 1
        time.sleep(engine.PAUSE)
    done = sum(got_years.values())
    r["downloaded_by_year"] = ", ".join(f"{y}: {c}" for y, c in sorted(got_years.items()))
    notes.insert(1, f"Downloaded {done} document(s) ({len(r['files'])} file(s))"
                    + (f": {r['downloaded_by_year']}." if got_years else "."))
    if failed:
        notes.append(f"Could not download {len(failed)}: " + "; ".join(failed[:5]))
    r["status"] = (PARTLY if r["files"] else FAILED) if failed else DOWNLOADED
    r["remark"] = " ".join(notes)
