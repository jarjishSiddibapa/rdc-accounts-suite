"""The card mappings: stored in MySQL, filled from earlier working files or by hand."""

from __future__ import annotations

import collections
import datetime as _dt

import openpyxl
from sqlalchemy.orm import Session

from app.jobs import JobUserError
from app.soft_delete import delete_keyed_row, upsert_keyed_row

from . import statement
from .models import IoclRecoCard

FIELDS = ("location", "vendor_name", "vehicle_type", "vehicle_no")
_LIMITS = {"location": 120, "vendor_name": 180, "vehicle_type": 80, "vehicle_no": 64}


def tidy(value) -> str:
    """One space between words, none around: "Demo Carriers " and "Demo  Carriers" are one vendor."""
    return " ".join(statement.clean(value).split())


def _row(card: IoclRecoCard) -> dict:
    return {"card_no": card.card_no, "location": card.location, "vendor_name": card.vendor_name,
            "vehicle_type": card.vehicle_type, "vehicle_no": card.vehicle_no,
            "as_of": card.as_of.isoformat() if card.as_of else ""}


def load(db: Session) -> dict[str, dict]:
    rows = db.query(IoclRecoCard).filter(IoclRecoCard.is_deleted == False).all()  # noqa: E712
    return {row.card_no: _row(row) for row in rows}


def save(db: Session, card_no: str, values: dict, as_of: _dt.date | None = None, commit: bool = True) -> None:
    fields = {name: tidy(values.get(name))[:_LIMITS[name]] for name in FIELDS}
    fields["as_of"] = as_of or _dt.date.today()
    upsert_keyed_row(db, IoclRecoCard, ("card_no",), card_no, fields)
    if commit:
        db.commit()


def delete(db: Session, card_no: str) -> bool:
    removed = delete_keyed_row(db, IoclRecoCard, ("card_no",), card_no)
    db.commit()
    return removed


# ── reading earlier working files ──────────────────────────────────────────

def _headings(row) -> list[str]:
    return [tidy(v).casefold() for v in row]


def _sheet_entries(sheet) -> list[tuple[str, _dt.date, tuple[str, str, str], str]]:
    """(card, date, (location, vendor, vehicle type), vehicle no) of one sheet; [] when it holds no mapping."""
    rows = sheet.iter_rows(values_only=True)
    head = None
    for number, row in enumerate(rows):
        cells = _headings(row)
        if any(c in ("customer id/card pan", "card no", "card no.", "card number") for c in cells):
            head = cells
            break
        if number >= 8:
            return []
    if head is None:
        return []

    def column(*names):
        return next((i for i, c in enumerate(head) if c.replace(" ", "") in names), None)

    card_at = column("customerid/cardpan", "cardno", "cardno.", "cardnumber")
    vendor_at = column("vendorname", "vendor")
    type_at = column("vehicletype")
    places = [i for i, c in enumerate(head) if c == "location"]
    # A working file has two "Location" columns: the petrol pump's (from the statement) and, after it, ours.
    # A statement on its own has only the pump's, so it gives no mapping.
    if card_at is None or vendor_at is None or not places or (len(places) < 2 and column("txnid") is not None):
        return []
    place_at = places[-1]
    vehicle_at = next((i for i, c in enumerate(head) if c.startswith("vehicle no")), None)
    date_at = column("asof", "txndate")

    entries = []
    for row in rows:
        def cell(i):
            return row[i] if i is not None and i < len(row) else None

        card = statement.card_of(cell(card_at))
        place, vendor, kind = tidy(cell(place_at)), tidy(cell(vendor_at)), tidy(cell(type_at))
        if not card or not place or not vendor or place.startswith("#") or vendor.startswith("#"):
            continue                                                  # "#REF!" / "#N/A": a lookup that broke
        when = statement.as_date(cell(date_at))
        entries.append((card, when.date() if when else _dt.date.min,
                        (place, vendor, "" if kind.startswith("#") else kind), tidy(cell(vehicle_at))))
    return entries


def read_working_files(files: list[tuple[str, str]]) -> tuple[dict[str, dict], list[str]]:
    """``files`` is (shown name, saved path). Each card gets the mapping used most in the latest month it appears
    in. Returns ({card: values with "as_of"}, the names of the files that held no mapping)."""
    entries: dict[str, list] = collections.defaultdict(list)
    empty = []
    for name, path in files:
        try:
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise JobUserError(f"'{name}' could not be opened. Upload the working file as .xlsx.") from exc
        found = 0
        try:
            for sheet in book.worksheets:
                for card, when, value, vehicle in _sheet_entries(sheet):
                    entries[card].append((when, value, vehicle))
                    found += 1
        finally:
            book.close()
        if not found:
            empty.append(name)

    cards = {}
    for card, rows in entries.items():
        latest = max(when for when, _, _ in rows)
        month = [r for r in rows if (r[0].year, r[0].month) == (latest.year, latest.month)]
        place, vendor, kind = collections.Counter(value for _, value, _ in month).most_common(1)[0][0]
        vehicle = next((v for _, _, v in sorted(rows, key=lambda r: r[0], reverse=True) if v), "")
        cards[card] = {"location": place, "vendor_name": vendor, "vehicle_type": kind, "vehicle_no": vehicle,
                       "as_of": latest}
    return cards, empty


def apply_import(db: Session, found: dict[str, dict]) -> dict:
    """Add new cards and update the ones the files know better. A mapping saved from newer data (or edited by hand
    after the files' dates) is left alone."""
    current = load(db)
    result = {"added": [], "changed": [], "unchanged": 0, "kept_newer": []}
    for card, values in sorted(found.items()):
        old = current.get(card)
        as_of = values["as_of"] if values["as_of"] != _dt.date.min else None
        if old is None:
            save(db, card, values, as_of or _dt.date(2000, 1, 1), commit=False)
            result["added"].append(card)
            continue
        same = all(tidy(values[n]).casefold() == old[n].casefold() for n in ("location", "vendor_name", "vehicle_type"))
        old_date = _dt.date.fromisoformat(old["as_of"]) if old["as_of"] else _dt.date.min
        newer = as_of is not None and as_of >= old_date
        if same:
            result["unchanged"] += 1
            if newer and as_of > old_date:
                save(db, card, old, as_of, commit=False)
        elif newer:
            save(db, card, {**values, "vehicle_no": values["vehicle_no"] or old["vehicle_no"]}, as_of, commit=False)
            result["changed"].append({"card_no": card,
                                      "from": f"{old['location']} / {old['vendor_name']} / {old['vehicle_type']}",
                                      "to": f"{values['location']} / {values['vendor_name']} / {values['vehicle_type']}"})
        else:
            result["kept_newer"].append(card)
    db.commit()
    return result


EXPORT_HEADINGS = ("Card No", "Vehicle No", "Location", "Vendor Name", "Vehicle Type", "As Of")


def export(db: Session, path) -> None:
    """The mappings as a workbook that the import reads back (to move them to another server)."""
    from openpyxl.styles import Font

    from app.services.xlsx_autofit import autofit_xlsx

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Card mappings"
    sheet.append(EXPORT_HEADINGS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    cards = sorted(load(db).values(), key=lambda c: (c["location"].casefold(), c["vendor_name"].casefold(), c["card_no"]))
    for card in cards:
        sheet.append([card["card_no"], card["vehicle_no"], card["location"], card["vendor_name"], card["vehicle_type"],
                      _dt.date.fromisoformat(card["as_of"]) if card["as_of"] else None])
        row = sheet.max_row
        for column in range(1, 6):
            if isinstance(sheet.cell(row, column).value, str):
                sheet.cell(row, column).data_type = "s"            # never a formula, whatever it starts with
        sheet.cell(row, 6).number_format = "dd-mmm-yyyy"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    book.save(path)
    autofit_xlsx(path)
