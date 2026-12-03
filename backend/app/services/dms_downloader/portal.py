"""Talking to the DMS (KRYSTAL): sign in, search, download, sign out.

Sign-in and sign-out are the Invoice Booking Tracker's (the same portal, the same single-session rule: an ID that is
already signed in elsewhere is refused by the portal). After sign-in the requests go through the browser's own
session: ``GET /console/search?txtSearch=`` (the "Search documents" box) and ``POST /console/bulkdownload`` with the
document's id, its class and the form's CSRF value (the portal's own Download button), which answers with a zip.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin

import lxml.html

DEFAULT_URL = "https://dms.rdc.in/"


class PortalError(Exception):
    """The DMS refused or failed; the text is shown to the user."""


@dataclass
class Hit:
    """One document row of a search result."""
    doc_id: str
    class_id: str
    csrf: str
    file_name: str
    invoice_no: str | None                     # the row's Invoice Number field (None: its class has no such field)
    fields: dict[str, str] = field(default_factory=dict)

    def details(self, limit: int = 300) -> str:
        text = "; ".join(f"{k}: {v}" for k, v in self.fields.items() if v and k)
        return text if len(text) <= limit else text[: limit - 1] + "…"


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.text_content() or "").strip()


def parse_search(html: str) -> tuple[int | None, list[Hit]]:
    """-> (the count the page says it found, the document rows on the page)."""
    doc = lxml.html.fromstring(html or "<html></html>")
    m = re.search(r"(\d[\d,]*)\s*document\(s\)\s*found", _text(doc), re.IGNORECASE)
    count = int(m.group(1).replace(",", "")) if m else None
    hits: list[Hit] = []
    for form in doc.iter("form"):
        if not (form.get("action") or "").rstrip("/").lower().endswith("bulkdownload"):
            continue
        class_id = next(iter(form.xpath(".//input[@name='classid']/@value")), "")
        csrf = next(iter(form.xpath(".//input[@name='_CSRF_']/@value")), "")
        for table in form.iter("table"):
            heads = [re.sub(r":.*$", "", _text(th)).strip() for th in table.xpath(".//thead//th")]
            invoice_col = next((i for i, h in enumerate(heads) if re.match(r"^invoice\s*n", h, re.IGNORECASE)), None)
            for tr in table.xpath(".//tbody/tr"):
                box = tr.xpath(".//input[@name='chkDocumentId']")
                if not box:
                    continue
                cells = [_text(td) for td in tr.xpath("./td|./th")]
                hits.append(Hit(
                    doc_id=box[0].get("value") or "",
                    class_id=class_id,
                    csrf=csrf,
                    file_name=cells[2] if len(cells) > 2 else "",
                    invoice_no=(cells[invoice_col] if invoice_col is not None and invoice_col < len(cells) else None),
                    fields={heads[i]: cells[i] for i in range(min(len(heads), len(cells))) if i > 0 and heads[i]},
                ))
    return count, hits


def unpack(data: bytes, content_type: str, fallback_name: str) -> list[tuple[str, bytes]]:
    """The files of one download: the zip's members, or the answer itself when the portal sent the file directly."""
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                files = [(info.filename.rsplit("/", 1)[-1], zf.read(info)) for info in zf.infolist() if not info.is_dir()]
        except zipfile.BadZipFile as exc:
            raise PortalError("The DMS sent a damaged zip file") from exc
        if files:
            return files
        raise PortalError("The DMS sent an empty zip file")
    if data[:5] == b"%PDF-" or "pdf" in (content_type or "").lower():
        return [(fallback_name if fallback_name.lower().endswith(".pdf") else fallback_name + ".pdf", data)]
    if b"<html" in data[:2000].lower():
        raise PortalError("The DMS answered with a page instead of the file (the session may have ended)")
    return [(fallback_name or "document", data)]


class Portal:
    """A signed-in DMS session in a headless browser. Use as a context manager: signing out always happens."""

    def __init__(self, url: str, user_id: str, password: str, login_timeout: int = 60):
        self.url = url if url.endswith("/") else url + "/"
        self.user_id, self.password, self.login_timeout = user_id, password, login_timeout
        self._pw = self._browser = self._context = self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        from app.services.invoice_booking_tracker.monitor import ACCOUNT_IN_USE_ERROR_PREFIX, _login

        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            self.page = self._context.new_page()
            try:
                self.page.goto(self.url, wait_until="domcontentloaded", timeout=60_000)
            except Exception as exc:
                raise PortalError(f"The DMS at {self.url} could not be opened from the server ({type(exc).__name__}).") from exc
            try:
                _login(self.page, self.user_id, self.password, self.login_timeout)
            except RuntimeError as exc:
                text = str(exc)
                if text.startswith(ACCOUNT_IN_USE_ERROR_PREFIX):
                    raise PortalError("This DMS ID is already signed in somewhere else (the DMS allows one session per "
                                      "ID). Sign out of the DMS there, or wait for that session to end, and run again.") from exc
                if "timed out" in text:
                    raise PortalError("The DMS did not accept the sign-in. Check the DMS ID and password (an expired "
                                      "password also stops it).") from exc
                raise PortalError(f"Signing in to the DMS failed: {text}") from exc
            except Exception as exc:     # the browser itself failed (for example the page crashed): say so plainly
                raise PortalError(f"Signing in to the DMS failed: the browser on the server stopped "
                                  f"({type(exc).__name__}). Run it again.") from exc
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        from app.services.invoice_booking_tracker.monitor import _logout

        try:
            if self._context is not None:
                signed_out = False
                for page in reversed(self._context.pages):
                    if not page.is_closed() and _logout(page):   # free the single DMS session for the person using this ID
                        signed_out = True
                        break
                if not signed_out:       # every page closed or crashed: a fresh page still carries the session cookie
                    try:
                        page = self._context.new_page()
                        page.goto(self.url, wait_until="domcontentloaded", timeout=15_000)
                        _logout(page)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            for closer in (self._browser.close if self._browser else None, self._pw.stop if self._pw else None):
                try:
                    if closer:
                        closer()
                except Exception:
                    pass
            self._pw = self._browser = self._context = self.page = None

    def _signed_out(self, response) -> bool:
        url = (response.url or "").lower()
        return "/console" not in url and ("login" in url or url.rstrip("/") == self.url.rstrip("/").lower())

    def search(self, text: str) -> tuple[int | None, list[Hit]]:
        response = self.page.request.get(urljoin(self.url, "console/search?txtSearch=" + quote(text, safe="")), timeout=60_000)
        if response.status != 200:
            raise PortalError(f"The DMS search answered HTTP {response.status}")
        if self._signed_out(response):
            raise PortalError("The DMS ended the session (signed out) during the run")
        return parse_search(response.text())

    def download(self, hit: Hit) -> list[tuple[str, bytes]]:
        response = self.page.request.post(
            urljoin(self.url, "console/bulkdownload"),
            form={"chkDocumentId": hit.doc_id, "_CSRF_": hit.csrf, "classid": hit.class_id}, timeout=120_000)
        if response.status != 200:
            raise PortalError(f"the DMS answered HTTP {response.status}")
        return unpack(response.body(), response.headers.get("content-type", ""), hit.file_name)
