"""The figures of a payment reminder run: from the ERP frames to one reminder per customer group.

Business rules kept from the desktop app (payment-reminder-v2-rdc):

* customers of one customer group get one mail together; with a single customer in it, the mail is in that
  customer's name, otherwise in the group's name;
* an item's age is the as-on date minus its date (the invoice date: the desktop app ran with "Invoice Date"
  bucketing); it is **overdue** when its age is more than the customer's payment term (days);
* outstanding (O/S) is the sum of the invoices, credit and debit memos; unapplied is the receipts not yet
  applied (shown as a positive amount); **net O/S = O/S - unapplied, never below 0** - per customer;
* the mail's figures are the net O/S and the overdue, the totals of the table it shows.

Changed on purpose:

* a customer with no group in the ERP is a reminder of its own (the desktop app never mailed them);
* the 181-360 / 361+ buckets: the desktop app's "> 361" left items exactly 361 days old out of every bucket;
  here 361 and up is "365+" as the label always said (the bucket's name is kept);
* a group that owes nothing (no net O/S and nothing overdue) is listed but not ticked to send;
* recipients are checked, a bad address is dropped with a warning, and an address in To is not repeated in Cc.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.services.rdc_balance_reminder.directory import Customer, clean, group_key

BUCKETS = [
    ("b1", "1-30", None, 30),
    ("b2", "31-60", 31, 60),
    ("b3", "61-90", 61, 90),
    ("b4", "91-120", 91, 120),
    ("b5", "121-150", 121, 150),
    ("b6", "151-180", 151, 180),
    ("b7", "181-365", 181, 360),
    ("b8", "365+", 361, None),
]
BUCKET_KEYS = [b[0] for b in BUCKETS]
CLASS_LABELS = {"INV": "Invoice", "CM": "Credit Memo", "DM": "Debit Memo", "CB": "Chargeback",
                "DEP": "Deposit", "GUAR": "Guarantee", "PMT": "Receipt"}

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def split_emails(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        value = ",".join(str(v) for v in value)
    return [p.strip().strip("<>").strip() for p in re.split(r"[,;\s]+", str(value)) if p.strip()]


def valid_email(address: str) -> bool:
    return bool(_EMAIL_RE.match(address or "")) and ".." not in address


def tidy_emails(values, drop: set[str] | None = None) -> tuple[list[str], list[str]]:
    """(good addresses in order, without repeats or ones in ``drop``; bad ones)."""
    good, bad, seen = [], [], set(a.lower() for a in (drop or set()))
    for address in split_emails(values):
        if address.lower() in ("na", "nan", "n/a", "none", "-") or not re.search(r"[A-Za-z0-9]", address):
            continue
        if not valid_email(address):
            bad.append(address)
            continue
        if address.lower() in seen:
            continue
        seen.add(address.lower())
        good.append(address)
    return good, bad


@dataclass
class Chosen:
    """A customer in the run and the extra Cc addresses it was chosen with."""
    customer: Customer
    cc: list[str] = field(default_factory=list)


def bucket_of(days: np.ndarray) -> np.ndarray:
    """The bucket key of each age in days."""
    conditions = [days <= 30] + [(days >= lo) & (days <= hi) for _, _, lo, hi in BUCKETS[1:-1]] + [days >= 361]
    return np.select(conditions, BUCKET_KEYS, default="b8")


def _r2(value) -> float:
    return float(round(float(value or 0.0) + 0.0, 2))


def build_groups(chosen: list[Chosen], erp: dict, as_on: _dt.date, fixed_cc: list[str],
                 per_customer_mail: bool = False) -> dict:
    """The reminders of a run: ``{"groups": [...], "no_dues": [...customers with nothing open]}``.

    Each group: id, key, name (the mail's name), group (the ERP group label or ""), customers (each with its
    invoices and receipts), totals, to, cc, warnings, owes (anything to collect), and whether it is ticked."""
    by_account = {c.customer.account_id: c for c in chosen}
    items = erp["items"].rename(columns={"class": "cls"})
    items = items[items["account_id"].isin(by_account)].copy()
    terms = {int(a): (None if pd.isna(d) else int(d)) for a, d in erp["terms"].itertuples(index=False)}
    gst = erp["gst"].set_index("customer_trx_id") if not erp["gst"].empty else None
    sales_email = erp["salesperson"]

    as_on_ts = pd.Timestamp(as_on)
    items["days"] = (as_on_ts - items["trx_date"]).dt.days.fillna(0).astype(int)
    items["bucket"] = bucket_of(items["days"].to_numpy())
    items["is_receipt"] = items["cls"].eq("PMT")
    items["term"] = items["account_id"].map(lambda a: terms.get(int(a)))
    items["overdue"] = (~items["is_receipt"]) & (items["days"] > items["term"].fillna(0))
    if gst is not None:
        trx = items["customer_trx_id"]
        items["gst_number"] = trx.map(gst["gst_number"]).fillna("")
        items["invoice_value"] = trx.map(gst["invoice_value"])
    else:
        items["gst_number"] = ""
        items["invoice_value"] = np.nan
    items = items.sort_values(["account_id", "is_receipt", "trx_date", "trx_number"], kind="stable")

    # customers into their mail: their group, or a mail of their own
    mail_key = {}
    for c in chosen:
        together = c.customer.group and not per_customer_mail
        mail_key[c.customer.account_id] = ("g:" + c.customer.group_key) if together else ("c:" + c.customer.code)

    per_customer = _customer_blocks(items, by_account, terms)

    groups: dict[str, list[int]] = {}
    for c in sorted(chosen, key=lambda x: (x.customer.name.casefold(), x.customer.code)):
        groups.setdefault(mail_key[c.customer.account_id], []).append(c.customer.account_id)

    fixed_good, fixed_bad = tidy_emails(fixed_cc)
    out, no_dues = [], []
    for key, accounts in groups.items():
        blocks = [per_customer[a] for a in accounts if a in per_customer]
        for a in accounts:
            if a not in per_customer:
                no_dues.append({"code": by_account[a].customer.code, "name": by_account[a].customer.name,
                                "group": by_account[a].customer.group})
        if not blocks:
            continue
        members = [by_account[a] for a in accounts if a in per_customer]
        group_name = members[0].customer.group
        name = blocks[0]["name"] if len(blocks) == 1 or per_customer_mail else group_name
        totals = _totals(blocks)

        warnings = []
        to_good, to_bad = tidy_emails([m.customer.email for m in members])
        cc_sources = [sales_email.get(m.customer.salesperson, "") for m in members]
        missing_sp = sorted({m.customer.salesperson for m in members
                             if m.customer.salesperson and not sales_email.get(m.customer.salesperson)})
        cc_good, cc_bad = tidy_emails(cc_sources + [a for m in members for a in m.cc] + fixed_good, drop=set(to_good))
        if not to_good:
            warnings.append("No customer e-mail in the ERP: type the To address before sending.")
        if to_bad or cc_bad:
            warnings.append("Left out, not a valid e-mail address: " + ", ".join(to_bad + cc_bad))
        inactive = [m.customer.code for m in members if not m.customer.active]
        if inactive:
            warnings.append("Inactive account in the ERP (" + ", ".join(inactive) + "): check its e-mail is still right.")
        if missing_sp:
            warnings.append("No e-mail in the ERP for sales person " + ", ".join(missing_sp))
        gone = sorted({m.customer.salesperson for m in members
                       if m.customer.salesperson in erp.get("left", ()) and sales_email.get(m.customer.salesperson)})
        if gone:
            warnings.append("Sales person no longer in HR service, still in Cc at the last address: "
                            + ", ".join(f"{n} ({sales_email[n]})" for n in gone))
        owes = totals["net_os"] > 0.005 or totals["overdue"] > 0.005
        if not owes:
            warnings.append("Nothing to collect (the receipts and credits cover the dues): not ticked to send.")
        out.append({
            "key": key, "name": name or blocks[0]["name"], "group": group_name,
            "customers": blocks, "totals": totals,
            "to": to_good, "cc": cc_good, "warnings": warnings, "owes": owes,
            "selected": owes and bool(to_good),
        })
    out.sort(key=lambda g: g["name"].casefold())
    for i, g in enumerate(out, start=1):
        g["id"] = i
    return {"groups": out, "no_dues": no_dues, "fixed_cc_rejected": fixed_bad}


def _customer_blocks(items: pd.DataFrame, by_account: dict, terms: dict) -> dict[int, dict]:
    """Every customer's figures and item lists, worked out over the whole frame at once (a pass per customer
    was 14 s for 1,900 customers; this is well under one)."""
    if items.empty:
        return {}
    signed = items["amount"]
    inv_amt = signed.where(~items["is_receipt"], 0.0)
    rec_amt = signed.where(items["is_receipt"], 0.0)
    frame = pd.DataFrame({
        "account_id": items["account_id"].to_numpy(),
        "os": inv_amt.to_numpy(),
        "overdue": inv_amt.where(items["overdue"], 0.0).to_numpy(),
        "unapplied": rec_amt.to_numpy(),
    })
    sums = frame.groupby("account_id").sum()
    inv_buckets = (pd.DataFrame({"account_id": items["account_id"], "bucket": items["bucket"], "v": inv_amt})
                   .pivot_table(index="account_id", columns="bucket", values="v", aggfunc="sum", fill_value=0.0)
                   .reindex(columns=BUCKET_KEYS, fill_value=0.0))
    rec_buckets = (pd.DataFrame({"account_id": items["account_id"], "bucket": items["bucket"], "v": rec_amt})
                   .pivot_table(index="account_id", columns="bucket", values="v", aggfunc="sum", fill_value=0.0)
                   .reindex(columns=BUCKET_KEYS, fill_value=0.0))

    value = items["invoice_value"]
    records = pd.DataFrame({
        "account_id": items["account_id"].to_numpy(),
        "is_receipt": items["is_receipt"].to_numpy(),
        "number": items["trx_number"].to_numpy(),
        "date": items["trx_date"].dt.strftime("%Y-%m-%d").where(items["trx_date"].notna(), None).to_numpy(),
        "type": items["cls"].map(CLASS_LABELS).fillna("Other").to_numpy(),
        "gst_number": items["gst_number"].where(~items["is_receipt"], "").fillna("").to_numpy(),
        "value": value.where(~items["is_receipt"] & value.notna(), None).round(2).to_numpy(),
        "days": items["days"].astype(int).to_numpy(),
        "amount": items["amount"].round(2).to_numpy(),
        "bucket": items["bucket"].to_numpy(),
        "overdue": items["overdue"].astype(bool).to_numpy(),
    })
    lists: dict[int, tuple[list, list]] = {}
    keys = ["number", "date", "type", "gst_number", "value", "days", "amount", "bucket", "overdue"]
    for row in zip(*(records[k].tolist() for k in ["account_id", "is_receipt"] + keys)):
        entry = dict(zip(keys, row[2:]))
        if entry["value"] is not None and pd.isna(entry["value"]):
            entry["value"] = None
        pair = lists.setdefault(int(row[0]), ([], []))
        pair[1 if row[1] else 0].append(entry)

    out = {}
    for account_id, s in sums.iterrows():
        account_id = int(account_id)
        c = by_account[account_id].customer
        os_amt, overdue, unapplied = _r2(s["os"]), _r2(s["overdue"]), _r2(abs(s["unapplied"]))
        invoices, receipts = lists.get(account_id, ([], []))
        out[account_id] = {
            "code": c.code, "name": c.name, "salesperson": c.salesperson, "term": terms.get(account_id),
            "active": c.active,
            "os": os_amt, "overdue": overdue, "unapplied": unapplied, "net_os": _r2(max(os_amt - unapplied, 0.0)),
            "buckets": {k: _r2(inv_buckets.at[account_id, k]) for k in BUCKET_KEYS},
            "receipt_buckets": {k: _r2(rec_buckets.at[account_id, k]) for k in BUCKET_KEYS},
            "invoices": invoices, "receipts": receipts,
        }
    return out


def _totals(blocks: list[dict]) -> dict:
    t = {k: _r2(sum(b[k] for b in blocks)) for k in ("os", "overdue", "unapplied", "net_os")}
    t["buckets"] = {k: _r2(sum(b["buckets"][k] for b in blocks)) for k in BUCKET_KEYS}
    t["receipt_buckets"] = {k: _r2(sum(b["receipt_buckets"][k] for b in blocks)) for k in BUCKET_KEYS}
    t["invoices"] = sum(len(b["invoices"]) for b in blocks)
    t["receipts"] = sum(len(b["receipts"]) for b in blocks)
    t["customers"] = len(blocks)
    overdue_items = [i for b in blocks for i in b["invoices"] if i["overdue"] and i["amount"] > 0]
    t["oldest_overdue_days"] = max((i["days"] for i in overdue_items), default=0)
    return t


def resolve_selection(selection: list[dict], lookup_code, lookup_group) -> tuple[list[Chosen], list[str]]:
    """The run's customers from what was picked: a customer by code, or every customer of a group; each with the
    Cc typed for it. Returns (customers, problems)."""
    chosen: dict[str, Chosen] = {}
    problems = []
    for entry in selection:
        cc = split_emails(entry.get("cc", ""))
        if entry.get("kind") == "group":
            members = lookup_group(entry.get("key", ""))
            if not members:
                problems.append(f"Group \"{clean(entry.get('label') or entry.get('key'))}\" has no customers in the ERP.")
            for m in members:
                chosen.setdefault(m.code, Chosen(m)).cc.extend(cc)
        else:
            code = clean(entry.get("code", ""))
            customer = lookup_code(code)
            if customer is None:
                problems.append(f"Customer code {code} is not in the ERP.")
                continue
            chosen.setdefault(customer.code, Chosen(customer)).cc.extend(cc)
    return list(chosen.values()), problems


__all__ = ["BUCKETS", "BUCKET_KEYS", "Chosen", "build_groups", "resolve_selection", "split_emails",
           "tidy_emails", "valid_email", "group_key"]
