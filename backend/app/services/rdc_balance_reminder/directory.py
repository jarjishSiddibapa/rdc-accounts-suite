"""The ERP customer directory, for the search box: every customer account with its name, code and group.

The whole directory is about 50,000 accounts and reads in under a second, so it is kept in memory and searched
there (each keystroke answers at once instead of a query per letter). It is re-read in the background after
``_TTL`` so new customers show up. The open balance of each customer (one aggregate over the open payment
schedules, about 5 seconds) is read in the background too and added to the suggestions once it is in.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field

from app.services.erp_ageing import oracle_config
from app.services.unapplied_receipts.processor import _connect_oracle, _init_oracle_client

logger = logging.getLogger(__name__)

_TTL = 15 * 60          # seconds a read of the directory is used before it is read again (in the background)
_BALANCE_TTL = 10 * 60

# hp.party_name, not the view's customer_name, which is cut off at 50 characters
DIRECTORY_SQL = """
SELECT hca.cust_account_id, hca.account_number, hp.party_name, hca.global_attribute2 customer_group,
       hca.global_attribute1 customer_email, hca.attribute10 salesperson, hca.status
FROM apps.hz_cust_accounts hca, apps.ar_customers arc, apps.hz_parties hp
WHERE arc.customer_id = hca.cust_account_id
  AND hp.party_id = hca.party_id
"""

OPEN_BALANCE_SQL = """
SELECT apsa.customer_id, SUM(apsa.acctd_amount_due_remaining), COUNT(*)
FROM apps.ar_payment_schedules_all apsa
WHERE apsa.status = 'OP' AND apsa.amount_due_remaining <> 0
GROUP BY apsa.customer_id
"""


def group_key(name: str | None) -> str:
    """Two spellings of one group that differ only in spaces or case ("ABC Infra " / "ABC INFRA") are one group."""
    return " ".join(str(name or "").split()).casefold()


def clean(text) -> str:
    return " ".join(str(text or "").split())


@dataclass(frozen=True)
class Customer:
    account_id: int
    code: str
    name: str
    group: str          # as typed in the ERP, spaces tidied; "" when the customer has no group
    email: str
    salesperson: str
    active: bool

    @property
    def group_key(self) -> str:
        return group_key(self.group)


@dataclass
class _State:
    customers: list[Customer] = field(default_factory=list)
    by_code: dict[str, Customer] = field(default_factory=dict)
    by_group: dict[str, list[Customer]] = field(default_factory=dict)
    group_label: dict[str, str] = field(default_factory=dict)
    loaded_at: float = 0.0
    balances: dict[int, tuple[float, int]] | None = None
    balances_at: float = 0.0


_state = _State()
_lock = threading.Lock()
_refreshing = threading.Event()
_balances_loading = threading.Event()


def _read_directory() -> list[Customer]:
    cfg = oracle_config()
    _init_oracle_client(cfg.instant_client_dir)
    conn = _connect_oracle(cfg)
    try:
        cur = conn.cursor()
        cur.arraysize = 10_000
        cur.execute(DIRECTORY_SQL)
        rows = cur.fetchall()
    finally:
        conn.close()
    out = []
    for account_id, code, name, group, email, salesperson, status in rows:
        code = clean(code)
        if not code:
            continue
        out.append(Customer(int(account_id), code, clean(name), clean(group), clean(email), clean(salesperson),
                            (status or "").upper() == "A"))
    return out


def _install(customers: list[Customer]) -> None:
    by_group: dict[str, list[Customer]] = {}
    spellings: dict[str, dict[str, int]] = {}
    for c in customers:
        if c.group:
            by_group.setdefault(c.group_key, []).append(c)
            spellings.setdefault(c.group_key, {}).setdefault(c.group, 0)
            spellings[c.group_key][c.group] += 1
    # a group's label is its most used spelling
    labels = {key: max(names.items(), key=lambda kv: (kv[1], kv[0]))[0] for key, names in spellings.items()}
    with _lock:
        _state.customers = customers
        _state.by_code = {c.code: c for c in customers}
        _state.by_group = by_group
        _state.group_label = labels
        _state.loaded_at = time.monotonic()


def _read_balances() -> None:
    try:
        cfg = oracle_config()
        _init_oracle_client(cfg.instant_client_dir)
        conn = _connect_oracle(cfg)
        try:
            cur = conn.cursor()
            cur.arraysize = 10_000
            cur.execute(OPEN_BALANCE_SQL)
            balances = {int(cid): (float(total or 0), int(n)) for cid, total, n in cur.fetchall() if cid is not None}
        finally:
            conn.close()
        with _lock:
            _state.balances = balances
            _state.balances_at = time.monotonic()
    except Exception:  # noqa: BLE001 - the suggestions work without balances
        logger.exception("Could not read the customers' open balances for the balance reminder search")
    finally:
        _balances_loading.clear()


def _start_balances() -> None:
    if _balances_loading.is_set():
        return
    _balances_loading.set()
    threading.Thread(target=_read_balances, daemon=True, name="rdc-cbr-balances").start()


def _background_refresh() -> None:
    try:
        _install(_read_directory())
    except Exception:  # noqa: BLE001 - the old directory stays in use
        logger.exception("Could not re-read the ERP customer directory")
    finally:
        _refreshing.clear()


def ensure_loaded() -> None:
    """Read the directory the first time (blocking); later, re-read it in the background when it is old."""
    with _lock:
        loaded = bool(_state.customers)
        age = time.monotonic() - _state.loaded_at
        balances_age = time.monotonic() - _state.balances_at if _state.balances is not None else None
    if not loaded:
        _install(_read_directory())
    elif age > _TTL and not _refreshing.is_set():
        _refreshing.set()
        threading.Thread(target=_background_refresh, daemon=True, name="rdc-cbr-directory").start()
    if balances_age is None or balances_age > _BALANCE_TTL:
        _start_balances()


def install_for_tests(customers: list[Customer], balances: dict[int, tuple[float, int]] | None = None) -> None:
    _install(customers)
    with _lock:
        _state.balances = balances
        _state.balances_at = time.monotonic() if balances is not None else 0.0


def customer(code: str) -> Customer | None:
    with _lock:
        return _state.by_code.get(clean(code))


def group_members(key: str) -> list[Customer]:
    with _lock:
        return list(_state.by_group.get(group_key(key), []))


def group_label(key: str) -> str:
    with _lock:
        return _state.group_label.get(group_key(key), clean(key))


def balance(account_id: int) -> tuple[float, int] | None:
    with _lock:
        if _state.balances is None:
            return None
        return _state.balances.get(account_id, (0.0, 0))


def balances_ready() -> bool:
    with _lock:
        return _state.balances is not None


def _rank(text: str, query: str, words: list[str]) -> int | None:
    """0 best. None: no match. Every word of the query must appear."""
    t = text.casefold()
    if not all(w in t for w in words):
        return None
    if t == query:
        return 0
    if t.startswith(query):
        return 1
    if re.search(r"(^|[\s.,&(/-])" + re.escape(words[0]), t):
        return 2
    return 3


def search(query: str, limit_customers: int = 25, limit_groups: int = 10) -> dict:
    """Customers and groups whose name, code or group has every word of ``query`` in it. Groups first; within
    each, the best match first, then the ones with the most open."""
    q = clean(query).casefold()
    if len(q) < 2:
        return {"groups": [], "customers": [], "balances_ready": balances_ready()}
    words = q.split()
    with _lock:
        customers = _state.customers
        by_group = _state.by_group
        labels = _state.group_label
        balances = _state.balances

    def open_of(c: Customer) -> tuple[float, int]:
        if balances is None:
            return (0.0, 0)
        return balances.get(c.account_id, (0.0, 0))

    found = []
    for c in customers:
        code_hit = c.code.casefold().startswith(q)
        r = 0 if code_hit and c.code.casefold() == q else (1 if code_hit else _rank(c.name, q, words))
        group_hit = _rank(c.group, q, words) if c.group else None
        if r is None and group_hit is None:
            continue
        found.append((r if r is not None else 4, c))
    found.sort(key=lambda rc: (rc[0], -abs(open_of(rc[1])[0]), not rc[1].active, rc[1].name))

    group_hits = []
    for key, members in by_group.items():
        r = _rank(labels[key], q, words)
        # a "group" of one account is that customer, already listed below
        if r is None or len(members) < 2:
            continue
        total = sum(open_of(m)[0] for m in members)
        with_dues = sum(1 for m in members if open_of(m)[1])
        group_hits.append((r, -abs(total), labels[key], key, members, total, with_dues))
    group_hits.sort(key=lambda g: g[:3])

    return {
        "groups": [
            {"key": key, "name": label, "members": len(members),
             "with_dues": with_dues if balances is not None else None,
             "open_amount": round(total, 2) if balances is not None else None}
            for _, _, label, key, members, total, with_dues in group_hits[:limit_groups]
        ],
        "customers": [describe(c, balances) for _, c in found[:limit_customers]],
        "balances_ready": balances is not None,
    }


def describe(c: Customer, balances: dict | None = ...) -> dict:
    if balances is ...:
        with _lock:
            balances = _state.balances
    open_amount, open_items = (balances.get(c.account_id, (0.0, 0)) if balances is not None else (None, None))
    return {
        "code": c.code, "name": c.name, "group": c.group, "group_key": c.group_key,
        "email": c.email, "salesperson": c.salesperson, "active": c.active,
        "open_amount": round(open_amount, 2) if open_amount is not None else None,
        "open_items": open_items,
    }
