"""Invoice PDFs made by Microsoft Word: the desktop app's own method, offered next to the drawn pages (render.py).

Word is run the way it can be run on a server with the fewest surprises:

* in a **separate worker process** (word_worker.py) with a hidden Word of its own, so a hung Word can never take the web
  app with it, and a Word a person has open is never touched;
* **one run at a time** on the machine (a lock file), because Word is not made for several automated users;
* **every call has a time limit**: a worker that does not answer (a pop-up nobody can click) is ended together with its
  own Word, a new worker starts with a **new copy** of the template (Word asks "the document caused a serious error the
  last time it was opened" about a file it saw crash - a new file name has no such history) and the invoice is tried
  again; if Word keeps hanging the run says so instead of waiting for ever;
* the run's Cancel button ends the worker at once.

The page is filled exactly as render_invoice.py of the desktop app fills it (same 97 fields, same rules), so the PDFs are
the same pages. The two QR codes are placed on the exported page afterwards, as the desktop app does, and the fonts of
the page are cut down to the letters used (683 KB -> about 140 KB) with the text unchanged.
"""

from __future__ import annotations

import datetime
import decimal
import functools
import logging
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import pickle
from pathlib import Path

import pymupdf
import qrcode

from .assets import ASSET_DIR, TEMPLATE_NAME
from .render import _qr_png, amount_in_words_inr, qr_payload_to_text

logger = logging.getLogger(__name__)

TEMPLATE_FILE = ASSET_DIR / TEMPLATE_NAME            # the desktop app's invoice template, kept by the pictures import
LOCK_FILE = ASSET_DIR / "word.lock"
WORKER = Path(__file__).with_name("word_worker.py")
FIELDS = 97
START_TIMEOUT = 150          # seconds for Word to start
CALL_TIMEOUT = 75            # seconds for one invoice (it normally takes 1-3)
RESTART_EVERY = 150          # a fresh Word after this many invoices (Word leaks a little with every document)
LOCK_WAIT = 3600


class WordFailed(Exception):
    """Word could not make this invoice (or keeps hanging)."""


# ───────────────────────────────────────────────── is Word usable here?

def status() -> dict:
    """{available, reason}: Word installed and automatable here, and the template kept (read from the desktop file)."""
    if sys.platform != "win32":
        return {"available": False, "reason": "Microsoft Word is only available on Windows servers."}
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Word.Application\CLSID"))
    except OSError:
        return {"available": False, "reason": "Microsoft Word is not installed on this server."}
    try:
        import psutil  # noqa: F401
        import win32com.client  # noqa: F401
    except ImportError:
        return {"available": False, "reason": "The pywin32 or psutil library is not installed on this server."}
    if not TEMPLATE_FILE.is_file():
        return {"available": False, "reason": "The invoice template is not stored yet: an administrator reads it once "
                                              "(Invoice pictures, above)."}
    try:
        n = len(tags())
    except Exception as exc:
        return {"available": False, "reason": f"The stored invoice template cannot be read: {exc}"}
    if n != FIELDS:
        return {"available": False, "reason": f"The stored template has {n} fields, {FIELDS} expected: read the current "
                                              "template again."}
    return {"available": True, "reason": ""}


# ───────────────────────────────────────────────── what goes into the 97 fields (the desktop app's rules, unchanged)

_PAT = re.compile(
    r"(?:\{\\\*\\ffname [^}]*\})?"
    r"(?:\{\\\*\\ffdeftext ?([^}]*)\})?"
    r"\{\\\*\\ffstattext ([^}]*)\}"
)
_SIMPLE_TAG = re.compile(r"^<\?([A-Za-z_0-9]+)\?>$")
# 1-based fields of the template that are if / end-if pairs, cut unless the condition holds for the invoice's plant
_PAIR_CONDITIONS = [
    ((2, 3), lambda d: d.get("KFC_ORG") == "Y"),
    ((4, 5), lambda d: d.get("OCI_CIRT") == "Y"),
    ((6, 7), lambda d: d.get("BG_ORG") == "Y"),
    ((8, 9), lambda d: d.get("BG2_ORG") == "Y"),
    ((10, 11), lambda d: d.get("BG3_ORG") == "Y"),
    ((12, 13), lambda d: d.get("TRUCKWISE_FLAG") == "NO"),
    ((14, 15), lambda d: d.get("TRUCKWISE_FLAG") != "NO"),
]
_MONEY_FIELDS = ("UNITPRICE", "CGST", "SGST", "IGST", "GROSS_AMT", "TCS", "KFC", "INV_TOTAL", "TO_ORDQTY", "PROD_QTY",
                 "CUM_QTY")


@functools.lru_cache(maxsize=4)
def _tags_of(path: str, mtime: float) -> tuple:
    raw = Path(path).read_bytes().decode("latin-1")
    return tuple((d, s.strip()) for d, s in _PAT.findall(raw))


def tags() -> tuple:
    return _tags_of(str(TEMPLATE_FILE), TEMPLATE_FILE.stat().st_mtime)


def _money(v):
    if v is None:
        return ""
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return str(v)


def _plain(v):
    if v is None:
        return ""
    if isinstance(v, decimal.Decimal):
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.strftime("%d-%m-%Y")
    return str(v)


def _data(q1_row: dict, q2_row: dict | None) -> dict:
    data = dict(q1_row)
    if q2_row:
        for key in ("IRN", "ACK_NO", "ACKDATE", "EWBNO", "EWBDT"):
            data[key] = q2_row.get(key)
    return data


def _classify(tag: str, data: dict):
    """('blank'|'data'|'image_qr'|'image_b', value) of one template field."""
    t = tag.strip()
    if "for-each" in t or t.startswith("if:") or t.startswith("end if") or t.startswith("<?if:") or t.startswith("<?end"):
        return "blank", None
    if "foreign-object" in t and './/B"' in t:
        return "image_b", None
    if "foreign-object" in t and './/I"' in t:
        return "image_qr", None
    if t.startswith("<?xdofx:if CSTMR_GST_NUMBER1"):
        v = data.get("CSTMR_GST_NUMBER1")
        return "data", (v if v else "Not Applicable")
    if t.startswith("<?xdofx:if CSTMR_GST_NUMBER!="):
        return "blank", None            # repeats the IRN printed just before it
    if "position()" in t:
        return "data", "1"
    if "toWordsAmt" in t:
        return "data", amount_in_words_inr(data.get("INV_TOTAL"))
    if t == "<?(PROD_QTY)*(UNITPRICE)?>":
        return "data", _money(float(data.get("PROD_QTY") or 0) * float(data.get("UNITPRICE") or 0))
    m = _SIMPLE_TAG.match(t)
    if m:
        field = m.group(1)
        v = data.get(field)
        return "data", (_money(v) if field in _MONEY_FIELDS else _plain(v))
    return "blank", None


def plan(q1_row: dict, q2_row: dict | None) -> dict:
    """What the worker does for one invoice: the pairs to cut, and the text of every field that stays."""
    data = _data(q1_row, q2_row)
    all_tags = tags()
    if len(all_tags) != FIELDS:
        raise WordFailed(f"The stored template has {len(all_tags)} fields, {FIELDS} expected.")
    pairs = sorted((p for p, keep in _PAIR_CONDITIONS if not keep(data)), reverse=True)
    removed = set()
    for a, b in pairs:
        removed.update(range(a, b + 1))
    kept = [i for i in range(1, FIELDS + 1) if i not in removed]
    fixed = data.get("_FIELD_VALUES") or {}
    results = []
    for field_no in kept:
        kind, value = _classify(all_tags[field_no - 1][1], data)
        if field_no in fixed:
            kind, value = "data", fixed[field_no]
        results.append(value if kind == "data" and value is not None else "")
    return {"remove_pairs": pairs, "kept": kept, "results": results,
            "extra_rows": data.get("_EXTRA_ITEM_ROWS") or [], "fit": list(data.get("_FIT_FIELDS") or ())}


# ───────────────────────────────────────────────── the QR codes and the fonts of the exported page

# the two empty QR boxes of the exported layout (PDF points, top-left origin), measured on the Word output by the desktop app
_TOP_QR_BOX = (445.66, 26.64, 582.24, 120.5)
_BOTTOM_QR_BOX = (159.86, 571.78, 296.59, 623.86)
_SIGNATURE_ANCHOR_Y0 = 578.1        # where "For RDC Concrete" sits on the page the boxes were measured on


def _centered_square(box, pad=6.0):
    x0, y0, x1, y1 = box
    side = min(x1 - x0 - 2 * pad, y1 - y0 - 2 * pad)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return pymupdf.Rect(cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)


def finish_page(pdf: bytes, order_no, qr_text) -> bytes:
    """Place the two QR codes on the exported page (the template cannot print them), then cut the fonts down."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[0]
        words = page.get_text("words")

        def place(box, png):
            rect = _centered_square(box)
            for w in words:
                if rect.intersects(pymupdf.Rect(w[:4])):
                    raise WordFailed(f"QR box overlaps the text {w[4]!r}")
            page.insert_image(rect, stream=png, keep_proportion=True)

        if order_no:
            place(_TOP_QR_BOX, _qr_png(str(order_no), qrcode.constants.ERROR_CORRECT_M))
        if qr_text:
            hits = page.search_for("For RDC Concrete")
            if not hits:
                raise WordFailed("the signature row was not found on the page")
            dy = hits[0].y0 - _SIGNATURE_ANCHOR_Y0
            x0, y0, x1, y1 = _BOTTOM_QR_BOX
            place((x0, y0 + dy, x1, y1 + dy), _qr_png(qr_text, qrcode.constants.ERROR_CORRECT_L))
        stamped = doc.tobytes(garbage=3, deflate=True)
        texts = [p.get_text() for p in doc]
        try:
            doc.subset_fonts()
            small = doc.tobytes(garbage=4, deflate=True)
            check = pymupdf.open(stream=small, filetype="pdf")
            try:
                same = check.page_count == len(texts) and all(p.get_text() == t for p, t in zip(check, texts))
            finally:
                check.close()
            return small if same and len(small) < len(stamped) else stamped
        except Exception:
            logger.warning("Sales Invoices: the fonts of a Word page were not cut down", exc_info=True)
            return stamped
    finally:
        doc.close()


# ───────────────────────────────────────────────── one Word at a time on this machine

class _MachineLock:
    """A lock file: released when the run ends, or by Windows if the web app dies."""

    def __init__(self):
        self.fh = None

    def acquire(self, cancelled, notify) -> None:
        try:
            import msvcrt
        except ImportError:
            return
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        fh = open(LOCK_FILE, "a+b")
        waited, told = 0.0, False
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                self.fh = fh
                return
            except OSError:
                if cancelled():
                    fh.close()
                    raise InterruptedError()
                if not told:
                    notify("Waiting for another run that is using Microsoft Word")
                    told = True
                if waited > LOCK_WAIT:
                    fh.close()
                    raise WordFailed("Another run kept Microsoft Word busy for over an hour.")
                time.sleep(2)
                waited += 2

    def release(self) -> None:
        if self.fh is not None:
            try:
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            except (ImportError, OSError):
                pass
            self.fh.close()
            self.fh = None


# ───────────────────────────────────────────────── the worker, supervised

def _kill_tree(pid: int | None) -> None:
    if not pid:
        return
    import psutil
    try:
        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        proc.kill()
    except psutil.Error:
        pass


def _kill_word(pid: int | None) -> None:
    """End one Word process - only if it still is a Word (a process number can be reused)."""
    if not pid:
        return
    import psutil
    try:
        proc = psutil.Process(pid)
        if (proc.name() or "").lower() == "winword.exe":
            proc.kill()
    except psutil.Error:
        pass


CAPTION_PREFIX = "RDC invoice Word "         # the worker names its own Word "<prefix><worker pid>" (see word_worker.py)


def _titled_windows(prefix: str) -> list[tuple[int, str]]:
    """(process id, title) of every top-level window - hidden ones too - whose title starts with prefix."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value.startswith(prefix):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append((pid.value, buffer.value))
        return True

    user32.EnumWindows(visit, 0)
    return found


def sweep_orphans() -> int:
    """End a Word of ours whose worker is gone (the web app and its worker were killed together, nobody quit Word).
    Only a Word carrying our own name is touched - never a Word someone is using. -> how many were ended."""
    if sys.platform != "win32":
        return 0
    import psutil

    ended = 0
    for pid, title in _titled_windows(CAPTION_PREFIX):
        owner = title[len(CAPTION_PREFIX):].strip()
        if owner.isdigit() and not psutil.pid_exists(int(owner)):
            _kill_word(pid)
            ended += 1
    return ended


class WordMaker:
    """Makes invoice PDFs with Word, one after the other. Use as a context manager; Word starts with the first invoice."""

    def __init__(self, work_dir: Path, cancelled=lambda: False, notify=lambda text: None,
                 start_timeout: float = START_TIMEOUT, call_timeout: float = CALL_TIMEOUT, worker_command=None):
        self.work = Path(work_dir) / "word"
        self.cancelled, self.notify = cancelled, notify
        self.start_timeout, self.call_timeout = start_timeout, call_timeout
        self.worker_command = worker_command          # tests: the program to run instead of word_worker.py
        self.lock = _MachineLock()
        self.proc: subprocess.Popen | None = None
        self.word_pid: int | None = None
        self.ready = False                # the current worker has said its Word is up
        self.frames: queue.Queue = queue.Queue()
        self.made = 0                  # invoices made by the current worker
        self.total = 0
        self.restarts = 0
        self.hangs_in_a_row = 0
        self.broken = ""
        self._copy: Path | None = None
        self._n = 0

    # -- life cycle ---------------------------------------------------------------------------------------------------
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self._stop_worker(polite=True)
        self.lock.release()
        shutil.rmtree(self.work, ignore_errors=True)

    def _check_cancel(self) -> None:
        if self.cancelled():
            self._stop_worker(polite=False, learn_word=True)
            raise InterruptedError()

    def _learn_word_pid(self, proc: subprocess.Popen, limit: float = 30.0) -> None:
        """Cancel came while Word was still starting: the worker has not said yet which Word is its own. Give it a moment
        to say, so that Word can be ended with the worker (a killed worker cannot end it, and nothing else knows it)."""
        end = time.monotonic() + limit
        while time.monotonic() < end and proc.poll() is None:
            try:
                frame = self.frames.get(timeout=0.5)
            except queue.Empty:
                continue
            if frame[0] == "ready":
                self.word_pid = frame[1]
                return
            if frame[0] == "exit":
                return

    def _start_worker(self, retry: bool = False) -> None:
        self._check_cancel()
        if not self.lock.fh:
            self.lock.acquire(self.cancelled, self.notify)
            try:
                if sweep_orphans():
                    logger.warning("Sales Invoices: ended a Word left behind by an earlier run that was killed")
            except Exception:
                logger.warning("Sales Invoices: looking for a left-behind Word failed", exc_info=True)
        self._n += 1
        folder = self.work / f"w{self._n}"
        folder.mkdir(parents=True, exist_ok=True)
        self._copy = folder / f"invoice-template-{uuid.uuid4().hex[:8]}.rtf.doc"      # a new name: no crash history
        shutil.copyfile(TEMPLATE_FILE, self._copy)
        command = self.worker_command or [sys.executable, "-I", str(WORKER)]
        log = open(folder / "worker.log", "ab")
        self.frames = queue.Queue()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen([*command, str(self._copy), str(folder), str(os.getpid())], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=log, creationflags=flags)
        log.close()
        threading.Thread(target=self._read_frames, args=(self.proc, self.frames), daemon=True).start()
        self.made = 0
        self.ready = False
        kind = self._wait(self.start_timeout, "Word did not start")
        if kind[0] != "ready":
            self._stop_worker(polite=False)
            if kind[0] == "exit" and not retry:        # a start that just stops now and then: once more, new template copy
                logger.warning("Sales Invoices: the Word worker stopped while starting; trying once more")
                return self._start_worker(retry=True)
            self.broken = "Microsoft Word could not be started on this server (" + str(kind[1] if len(kind) > 1 else kind[0]) + ")."
            raise WordFailed(self.broken)
        self.word_pid = kind[1]
        self.ready = True

    @staticmethod
    def _read_frames(proc: subprocess.Popen, frames: queue.Queue) -> None:
        out = proc.stdout
        while True:
            head = out.read(4)
            if len(head) < 4:
                frames.put(("exit",))
                return
            (size,) = struct.unpack("<I", head)
            data = out.read(size)
            if len(data) < size:
                frames.put(("exit",))
                return
            frames.put(pickle.loads(data))

    def _stop_worker(self, polite: bool, learn_word: bool = False) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if learn_word and not self.ready and self.word_pid is None and proc.poll() is None:
            self._learn_word_pid(proc)
        if polite and proc.poll() is None:
            try:
                data = pickle.dumps(("quit",), protocol=4)
                proc.stdin.write(struct.pack("<I", len(data)) + data)
                proc.stdin.flush()
                proc.wait(timeout=20)
            except Exception:
                pass
        if proc.poll() is None:
            _kill_tree(proc.pid)
        _kill_word(self.word_pid)
        self.word_pid = None
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except Exception:
                pass

    def _wait(self, limit: float, what: str):
        """The next frame from the worker; ('timeout',) when it does not answer in time, ('exit',) when it died."""
        end = time.monotonic() + limit
        while True:
            self._check_cancel()
            try:
                return self.frames.get(timeout=0.5)
            except queue.Empty:
                if time.monotonic() > end:
                    return ("timeout", what)

    # -- one invoice --------------------------------------------------------------------------------------------------
    def render(self, q1_row: dict, q2_row: dict | None, qr_payload) -> tuple[bytes, str | None]:
        """-> (pdf, text of the e-invoice QR). Raises WordFailed when Word cannot make this invoice."""
        if self.broken:
            raise WordFailed(self.broken)
        request = plan(q1_row, q2_row)
        data = _data(q1_row, q2_row)
        qr_text = qr_payload_to_text(qr_payload)
        last = ""
        for attempt in (1, 2, 3):
            try:
                if self.proc is None or self.proc.poll() is not None or self.made >= RESTART_EVERY:
                    self._stop_worker(polite=True)
                    self._start_worker()
                    self.restarts += 1 if attempt > 1 else 0
                self._send(("render", request))
                reply = self._wait(self.call_timeout, "Word did not answer")
            except InterruptedError:                    # Cancel: not a failure of Word
                raise
            except OSError as exc:                      # the pipe to a dead worker
                reply = ("exit", str(exc))
            if reply[0] == "pdf":
                self.made += 1
                self.total += 1
                self.hangs_in_a_row = 0
                return finish_page(reply[1], data.get("ORDER_NO"), qr_text), qr_text
            if reply[0] == "error":
                last = str(reply[1])
                if reply[2] and attempt >= 2:           # Word is fine and says the same again: it is this invoice
                    raise WordFailed(last)
                if reply[2]:
                    continue                            # once more on the same Word
            elif reply[0] == "timeout":
                last = "Word stopped answering (a hidden pop-up or a hang)"
                self.hangs_in_a_row += 1
                logger.error("Sales Invoices: Word hung (attempt %s); ending it and starting a new one", attempt)
            else:
                last = "Word ended unexpectedly"
            self._stop_worker(polite=False)
        if self.hangs_in_a_row >= 2:
            self.broken = ("Microsoft Word keeps hanging on this server, so the run stopped using it. "
                           "Choose 'Drawn by the app' or ask the administrator to check Word. Last problem: " + last)
            raise WordFailed(self.broken)
        raise WordFailed(last)

    def _send(self, message) -> None:
        data = pickle.dumps(message, protocol=4)
        self.proc.stdin.write(struct.pack("<I", len(data)) + data)
        self.proc.stdin.flush()
