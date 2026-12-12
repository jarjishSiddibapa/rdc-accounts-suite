"""An invoice number given together with its vendor (name and/or GSTIN): only that vendor's document answers it.

The number is searched in the DMS and, when that does not turn it up, looked for among all of the vendor's documents,
where it may be written a little differently. A document with the number under another vendor's name is never passed off
as the vendor's: it is left out, or kept apart to be checked when the name is close or missing."""

from __future__ import annotations

import re
import time
from collections import Counter

from . import engine, vendor_run
from .portal import Hit

MAX_OTHER = 3               # documents under another / no vendor name, taken for checking: more than this, none is taken

_RANGE = re.compile(r"(?<!\d)(\d{5,})\s*(?:to|-|–)\s*(\d{5,})(?!\d)", re.IGNORECASE)
_FY_END = re.compile(r"[/\-\s]+(?:FY\s*)?(?:20)?2[0-7]\s*[-/]?\s*(?:20)?2[1-8]$", re.IGNORECASE)
# words too common in vendor names to say that two names are the same firm
_GENERIC = {"enterprise", "enterprises", "logistics", "construction", "trading", "traders", "transport", "services",
            "engineering", "industries", "india", "supplier", "suppliers", "works", "stone", "crusher", "infra"}


def loose(number: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (number or "").upper()).lstrip("0")


def parts(number: str) -> list[str]:
    """Letters and numbers apart, leading zeros dropped: RI/UM/09/24-25 is RI/UM/9/24-25."""
    return [x.lstrip("0") or "0" for x in re.findall(r"\d+|[A-Z]+", (number or "").upper())]


def year_off(number: str) -> str:
    """The number without a financial year at its end."""
    return loose(_FY_END.sub("", re.sub(r"\.0$", "", (number or "").strip())))


def listed_in(field: str, invoice: str) -> bool:
    """The DMS field holds several numbers ("70021 70022 70025 to 70031") and `invoice` is one of them."""
    want = re.sub(r"\s", "", invoice)
    if not want.isdigit() or len(want) < 5:
        return False
    numbers = re.findall(r"\d{5,}", field)
    if want in numbers and len(numbers) > 1:
        return True
    return any(len(a) == len(b) == len(want) and 0 < int(b) - int(a) <= 1000 and int(a) <= int(want) <= int(b)
               for a, b in _RANGE.findall(field))


def in_short_list(field: str, invoice: str) -> bool:
    """"SSE/1031/23-24, 1032" or "BE-12, BE-13": `invoice` is one of the items."""
    items = [x for x in re.split(r"\s*(?:,|&|;|\bAND\b)\s*", (field or "").upper()) if x.strip()]
    if len(items) < 2:
        return False
    want = parts(invoice)
    for item in items:
        if parts(item) == want:
            return True
        if item.isdigit():                              # shorthand: the item replaces the first item's number
            for m in re.finditer(r"\d+", items[0]):
                if len(m.group()) == len(item) and parts(items[0][:m.start()] + item + items[0][m.end():]) == want:
                    return True
    return False


def match(invoice: str, docs: list[Hit]) -> tuple[list[Hit], bool, str]:
    """The invoice among ONE vendor's documents -> (documents, needs a check, note). Loose forms are safe only here,
    where every document is already the vendor's."""
    numbered = [h for h in docs if h.invoice_no]
    want = engine.norm(invoice)
    same = [h for h in numbered if engine.norm(h.invoice_no) == want]
    if same:
        return same, False, ""
    inside = [h for h in numbered if listed_in(h.invoice_no, invoice) or in_short_list(h.invoice_no, invoice)]
    if inside:
        return inside, False, "One of several numbers on this document: " + inside[0].invoice_no[:120] + "."
    if len(loose(invoice)) >= 4:
        punct = [h for h in numbered if loose(h.invoice_no) == loose(invoice) or parts(h.invoice_no) == parts(invoice)]
        if punct:
            return punct, False, "The DMS writes it as " + ", ".join(sorted({h.invoice_no for h in punct})) + "."
    if len(invoice.strip()) >= 15:                      # GST numbers stop at 16 letters: the list may have cut it
        longer = [h for h in numbered if loose(h.invoice_no).startswith(loose(invoice))
                  and 0 < len(loose(h.invoice_no)) - len(loose(invoice)) <= 2]
        if longer:
            return longer, False, "The DMS writes it in full as " + ", ".join(sorted({h.invoice_no for h in longer})) + "."
    bare = year_off(invoice)
    if len(bare) >= 4 and re.search(r"\d", bare):
        yearless = [h for h in numbered if year_off(h.invoice_no) == bare]
        if yearless and len(yearless) <= MAX_OTHER:
            return yearless, True, ("Matched without the financial year: the DMS writes "
                                    + ", ".join(sorted({h.invoice_no for h in yearless})) + ". Check it is the same invoice.")
    return [], False, ""


def similar_name(vendor: str, written: str) -> bool:
    """Worth a look although the names differ: a telling word in common, or nearly the same letters."""
    a, b = vendor_run.words(vendor), vendor_run.words(written)
    if not a or not b:
        return False
    if any(len(w) >= 4 and w not in _GENERIC and any(vendor_run._close(w, x) for x in b) for w in a):
        return True
    return vendor_run.SequenceMatcher(None, "".join(a), "".join(b)).ratio() >= 0.7


def _has_gstin(hit: Hit, gstin: str) -> bool:
    return bool(gstin) and gstin in re.sub(r"\s", "", (hit.file_name + " " + " ".join(hit.fields.values())).upper())


def _is_vendors(hit: Hit, vendor: str, gstin: str) -> bool:
    return _has_gstin(hit, gstin) or bool(vendor) and vendor_run.belongs(hit, vendor, gstin)


def _named(hit: Hit) -> str:
    return vendor_run._vendor_field(hit) or "(no Vendor Name)"


class Vendors:
    """Each vendor's documents, read from the DMS at most once in a run: up front for a vendor with many rows (it saves
    a search per invoice), else only when a number search has not found the invoice."""

    UP_FRONT = 4

    def __init__(self, rows: list[dict]):
        self._rows = Counter(self._key(r) for r in rows if r.get("invoice"))
        self._read: dict[tuple, list[Hit]] = {}

    @staticmethod
    def _key(r: dict) -> tuple:
        return " ".join(vendor_run.words(r.get("vendor") or "")) or (r.get("vendor") or "").upper(), r.get("gstin") or ""

    def documents(self, portal, r: dict, needed: bool) -> list[Hit] | None:
        key = self._key(r)
        if key not in self._read and (needed or self._rows[key] >= self.UP_FRONT):
            self._read[key] = _read_vendor(portal, r.get("vendor") or "", r.get("gstin") or "")
        return self._read.get(key)


def _read_vendor(portal, vendor: str, gstin: str) -> list[Hit]:
    found: dict[str, Hit] = {}
    if gstin:                                   # what the DMS finds by the GSTIN is the vendor's
        _, hits, _ = portal.search_all(gstin, limit=vendor_run.PER_VENDOR_LIMIT, pause=engine.PAUSE)
        found.update((h.doc_id, h) for h in hits)
        time.sleep(engine.PAUSE)
    named = False
    for k, query in enumerate(vendor_run.name_queries(vendor)):
        if k == 2 and named:
            break
        _, hits, _ = portal.search_all(query, limit=vendor_run.PER_VENDOR_LIMIT, pause=engine.PAUSE)
        for h in hits:
            if vendor_run.belongs(h, vendor):
                found.setdefault(h.doc_id, h)
                named = True
        time.sleep(engine.PAUSE)
    return list(found.values())


def _by_number(portal, invoice: str, vendor: str, gstin: str):
    """Search the DMS for the number -> (this vendor's documents, needs a check, note, other vendors', found any)."""
    want = engine.norm(invoice)

    def sort(hits):
        mine = [h for h in hits if _is_vendors(h, vendor, gstin)]
        ids = {h.doc_id for h in mine}
        own, check, note = match(invoice, mine)
        return own, check, note, [h for h in hits if h.doc_id not in ids and h.invoice_no
                                  and engine.norm(h.invoice_no) == want]

    count, hits = portal.search(engine.search_text(invoice))
    time.sleep(engine.PAUSE)
    own, check, note, other = sort(hits)
    if not own and count and count > len(hits):           # more results than the first page: read them
        count, hits, _ = portal.search_all(engine.search_text(invoice), limit=600, pause=engine.PAUSE)
        own, check, note, other = sort(hits)
        if count and count > len(hits) + 10:
            note = (note + f" The DMS counted {count} results and listed {len(hits)}.").strip()
    return own, check, note, other, bool(hits)


def _own(invoice: str, found: list[Hit], check: bool, note: str, max_docs: int) -> tuple[str, list[Hit], str]:
    if len(found) > max_docs:
        parties = "; ".join(h.details(120) or h.file_name for h in found[:8])
        return engine.SEVERAL, [], (f"{len(found)} documents of this vendor have this invoice number (more than "
                                    f"{max_docs}): raise the limit to take them. First ones: {parties}")
    notes = [note] if note else []
    written = sorted({h.invoice_no for h in found if engine.norm(h.invoice_no) == engine.norm(invoice)
                      and h.invoice_no.strip().upper() != invoice.strip().upper()})
    if written:
        notes.append("Written in the DMS as " + ", ".join(written) + ".")
    if len(found) > 1:
        notes.append(f"{len(found)} documents of this vendor have this number: all downloaded.")
    return engine.CHECK if check else engine.DOWNLOADED, found, " ".join(notes)


def find(portal, r: dict, max_docs: int, vendors: Vendors) -> tuple[str, list[Hit], str]:
    """One row with an invoice number and a vendor -> (status, documents to download, remark)."""
    invoice, vendor, gstin = r["invoice"], r.get("vendor") or "", r.get("gstin") or ""
    docs = vendors.documents(portal, r, False)
    if docs:
        found, check, note = match(invoice, docs)
        if found:
            return _own(invoice, found, check, note, max_docs)
    own, check, note, other, any_hits = _by_number(portal, invoice, vendor, gstin)
    if own:
        return _own(invoice, own, check, note, max_docs)
    if docs is None:
        docs = vendors.documents(portal, r, True)
        found, check, extra = match(invoice, docs)
        if found:
            return _own(invoice, found, check, extra, max_docs)
    looked = f" Also looked through {len(docs)} document(s) of this vendor."
    near = [h for h in other if not vendor_run._vendor_field(h) or similar_name(vendor, _named(h))]
    if near and len(near) <= MAX_OTHER:
        names = ", ".join(sorted({_named(h) for h in near}))
        return engine.CHECK, near, (f"{note} The vendor name in the DMS is not the one in your list: {names}. "
                                    f"Check it is the right document.{looked}").strip()
    if other:
        names = ", ".join(sorted({_named(h) for h in other})[:6])
        return engine.OTHERS, [], (f"{note} {len(other)} document(s) have this number, none under this vendor's name, "
                                   f"e.g. {names}.{looked}").strip()
    none = ("The search found documents, none with this as Invoice Number." if any_hits
            else "The DMS search found no documents.")
    return engine.NOT_FOUND, [], f"{note} {none}{looked}".strip()
