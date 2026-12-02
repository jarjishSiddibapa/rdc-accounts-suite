"""Word worker of the RDC Sales Invoice Generator (a separate process, started by ``word_render.WordMaker``).

One hidden Word of its own (never the Word a person may have open), one private copy of the invoice template. The
parent sends one request per invoice and waits; if Word hangs (a pop-up nobody can click), the parent ends this process
and Word, and starts a new worker with a new copy of the template.

Run as ``python -I word_worker.py <template copy> <work folder> <parent pid>``. It speaks to the parent through
length-prefixed pickles on stdin/stdout (the parent and this worker are one program, so pickle is safe here):

  parent -> worker   ("render", {remove_pairs, kept, results, extra_rows, fit})   one invoice
                     ("quit",)
  worker -> parent   ("ready", word_pid)                    Word is up
                     ("pdf", bytes)                         the page(s) Word exported
                     ("error", text, word_is_usable)        this invoice failed
  A worker whose Word has died exits; the parent notices and starts another.

The filling of the template is the desktop app's (render_invoice.py), step for step, so the pages are the same.
"""

from __future__ import annotations

import os
import pickle
import struct
import sys
import threading
import time


def _send(out, obj) -> None:
    data = pickle.dumps(obj, protocol=4)
    out.write(struct.pack("<I", len(data)) + data)
    out.flush()


def _recv(inp):
    head = inp.read(4)
    if len(head) < 4:
        return None
    (size,) = struct.unpack("<I", head)
    data = inp.read(size)
    return pickle.loads(data) if len(data) == size else None


def _pid_of_window_titled(title: str) -> int | None:
    """The process that owns the (hidden) top-level window with exactly this title - our Word, found by the name we gave it."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value == title:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append(pid.value)
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None


def _automation_word_pids() -> set[int]:
    import psutil
    found = set()
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() == "winword.exe" and any("/automation" in (a or "").lower() for a in p.info["cmdline"] or []):
                found.add(p.pid)
        except psutil.Error:
            continue
    return found


# ── the desktop app's template steps ─────────────────────────────────────────────────────────────────────────────────

def _find_pos(doc, text, start=0):
    end_of_doc = doc.Content.End
    if start >= end_of_doc:
        return None
    rng = doc.Range(Start=start, End=end_of_doc)
    if rng.Find.Execute(FindText=text, Forward=True, MatchWildcards=False):
        return rng.Start, rng.End
    return None


def _delete_between(doc, start_text, end_text, search_from=0):
    p1 = _find_pos(doc, start_text, start=search_from)
    if not p1:
        return search_from
    p2 = _find_pos(doc, end_text, start=p1[1])
    if not p2:
        return search_from
    doc.Range(Start=p1[0], End=p2[1]).Text = ""
    return p1[0]


def _find_and_delete(doc, text, start=0):
    p = _find_pos(doc, text, start=start)
    if p:
        doc.Range(Start=p[0], End=p[1]).Text = ""


def _strip_template_scaffolding(doc):
    _delete_between(doc, "call-template:XYZ", "end if ?")
    _find_and_delete(doc, "<?template:XYZ?>")
    _delete_between(doc, "<? End", "template:XYZ?>")
    _delete_between(doc, "<?template:ABC?>", "template:ABC?>")
    _find_and_delete(doc, "<?>")


def _add_item_rows(doc, word_app, item_cells, rows):
    table = item_cells["table"]
    cells = {n: v for n, v in item_cells.items() if n != "table"}
    r, c = cells[min(cells)]
    table.Cell(r, c).Range.Select()
    word_app.Selection.InsertRowsBelow(len(rows))
    for k, texts in enumerate(rows, 1):
        for n, (row, col) in cells.items():
            table.Cell(row + k, col).Range.Text = texts[n]


def _fit_cell(cell):
    text = "".join(ch for ch in cell.Range.Text if ch.isprintable()).strip()
    size = cell.Range.Font.Size
    units = sum(0.27 if ch in ".," else 0.52 for ch in text)
    if not text or size > 100 or units * size <= cell.Width - cell.LeftPadding - cell.RightPadding:
        return
    cell.LeftPadding = 0
    cell.RightPadding = 0
    if units * size > cell.Width - 1:
        cell.Range.Font.Size = max(5, int((cell.Width - 1) / units * 2) / 2)


def _make_pdf(word, template: str, request: dict, pdf_path: str) -> None:
    doc = word.Documents.Open(template, ConfirmConversions=False, ReadOnly=False, AddToRecentFiles=False, Visible=False)
    try:
        for start_idx, end_idx in request["remove_pairs"]:          # already in reverse document order
            ffs = doc.FormFields
            rng = doc.Range(Start=ffs.Item(start_idx).Range.Start, End=ffs.Item(end_idx).Range.End)
            rng.Text = ""
        results, kept = request["results"], request["kept"]
        extra_rows = request["extra_rows"]
        fit = set(request["fit"])
        ffs = doc.FormFields
        fields = list(ffs)                      # Item(i) searches from the start on every call
        if len(fields) != len(results):
            raise RuntimeError(f"the template has {len(fields)} fields, {len(results)} expected - is it the current template?")
        extra_text = [{} for _ in extra_rows]
        item_cells: dict = {}
        for i in range(len(results), 0, -1):    # backwards: removing/replacing a field never moves an earlier one
            field_no = kept[i - 1]
            ff = fields[i - 1]
            if field_no in fit or (extra_rows and field_no in extra_rows[0]):
                for k, line in enumerate(extra_rows):
                    ff.Result = line[field_no]
                    extra_text[k][field_no] = ff.Result
                cell = ff.Range.Cells(1)
                item_cells[field_no] = (cell.RowIndex, cell.ColumnIndex)
                if "table" not in item_cells:
                    item_cells["table"] = ff.Range.Tables(1)
            ff.Result = results[i - 1]
        _strip_template_scaffolding(doc)
        if extra_rows:
            _add_item_rows(doc, word, item_cells, extra_text)
        for field_no in sorted(fit & set(item_cells)):
            r, c = item_cells[field_no]
            for k in range(len(extra_rows) + 1):
                _fit_cell(item_cells["table"].Cell(r + k, c))
        doc.ExportAsFixedFormat(OutputFileName=pdf_path, ExportFormat=17)
    finally:
        try:
            doc.Close(False)
        except Exception:
            pass


# ── the process ──────────────────────────────────────────────────────────────────────────────────────────────────────

def main() -> int:
    template, work, parent_pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr                     # nothing but frames may travel on the real stdout

    import psutil
    import pythoncom
    import win32com.client

    state = {"word_pid": None}

    def end_word() -> None:
        pid = state["word_pid"]
        if pid:
            try:
                proc = psutil.Process(pid)
                if (proc.name() or "").lower() == "winword.exe":     # a process number can be reused by something else
                    proc.kill()
            except psutil.Error:
                pass

    def watch_parent() -> None:
        while True:
            time.sleep(3)
            if not psutil.pid_exists(parent_pid):       # the web app is gone: leave no Word behind
                end_word()
                os._exit(1)

    threading.Thread(target=watch_parent, daemon=True).start()

    pythoncom.CoInitialize()
    before = _automation_word_pids()
    word = win32com.client.gencache.EnsureDispatch(win32com.client.DispatchEx("Word.Application"))   # a Word of its own
    word.Visible = False
    word.DisplayAlerts = False
    caption = f"RDC invoice Word {os.getpid()}"       # word_render.sweep_orphans() looks for this name
    word.Caption = caption                      # a name no other Word has: finds our own process exactly
    state["word_pid"] = _pid_of_window_titled(caption)
    if state["word_pid"] is None:               # fall back: the one new automation Word (none if unsure: touch no other)
        time.sleep(1)
        new = _automation_word_pids() - before
        state["word_pid"] = next(iter(new)) if len(new) == 1 else None
    try:
        word.AutomationSecurity = 3             # msoAutomationSecurityForceDisable: no macro or conversion prompts
    except Exception as exc:
        print(f"could not set AutomationSecurity: {exc}", file=sys.stderr)
    _send(out, ("ready", state["word_pid"]))

    n = 0
    while True:
        message = _recv(inp)
        if message is None or message[0] == "quit":
            break
        n += 1
        pdf_path = os.path.join(work, f"word-{os.getpid()}-{n}.pdf")
        try:
            _make_pdf(word, template, message[1], pdf_path)
            with open(pdf_path, "rb") as fh:
                data = fh.read()
            _send(out, ("pdf", data))
        except Exception as exc:
            usable = True
            try:
                word.Documents.Count                 # Word still answers?
            except Exception:
                usable = False
            _send(out, ("error", f"{type(exc).__name__}: {exc}", usable))
            if not usable:
                break
        finally:
            try:
                os.remove(pdf_path)
            except OSError:
                pass
    try:
        word.NormalTemplate.Saved = True        # never a "save changes to Normal.dotm?" prompt
        word.Quit()
    except Exception:
        pass
    time.sleep(1)
    end_word()                                  # Quit refused: end our own Word (never another one)
    return 0


if __name__ == "__main__":
    sys.exit(main())
