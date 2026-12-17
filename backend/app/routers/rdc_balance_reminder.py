"""RDC Customer Balance Reminder routes (the desktop app "RDC Payment Reminder V2", in the suite).

Pick customers or whole groups from the ERP and a date; the preview reads the ERP and shows every reminder with its
To, Cc and figures; nothing is mailed until the user confirms. The work is in app/services/rdc_balance_reminder/.
"""

import json
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.jobs import JobUserError, cancel_job, claim_job_action, finish_job_action, get_job, submit_job
from app.permissions import require_app_access
from app.regional import today_ist
from app.services import mailer_shared, send_history
from app.services.rdc_balance_reminder import directory, letter, render, runner
from app.services.rdc_balance_reminder.models import BalanceReminderList

logger = logging.getLogger(__name__)

APP_KEY = runner.APP_KEY
router = APIRouter(
    prefix="/api/tools/rdc-balance-reminder",
    tags=["rdc-balance-reminder"],
    dependencies=[Depends(require_app_access(APP_KEY))],
)

_ERP_DOWN = "The ERP could not be reached. Check the network connection to it and try again."


# ── job bodies (run by the worker) ───────────────────────────────────────────────

def _job_preview(request: dict, user_id: int, progress_cb=None, cancel_event=None) -> dict:
    settings = mailer_shared.get_email_settings(user_id)
    folder = runner.new_run_dir()
    result = runner.prepare(request, folder, settings.get("signature", ""), today_ist(), progress_cb, cancel_event)
    result["from_email"] = settings["email"]
    return result


def _job_statement(run_name: str, group_id: int, progress_cb=None) -> dict:
    folder = runner.run_dir(run_name)
    data = runner.load(folder)
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    if group is None:
        raise JobUserError("The list has changed. Build the preview again.")

    def drawn(done: int, total: int) -> None:
        if progress_cb:
            progress_cb(0.05 + 0.9 * done / total, "Drawing the statement...")

    files = runner.statements(folder, data, [group], False, drawn, letters=False)[group_id]
    if not files:
        raise JobUserError("This preview was built without the ageing, so it has no statement PDF.")
    return {"status": "file", "run": run_name, "file": files[0].relative_to(folder).as_posix()}


def _job_letter(run_name: str, group_id: int, progress_cb=None) -> dict:
    folder = runner.run_dir(run_name)
    data = runner.load(folder)
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    if group is None:
        raise JobUserError("The list has changed. Build the preview again.")
    if not runner.options_of(data)["letter"] or not letter.customers_of(group):
        raise JobUserError("There is no confirmation letter for this reminder.")
    if progress_cb:
        progress_cb(0.3, "Drawing the confirmation letter...")
    runner.statements(folder, {**data, "options": {**runner.options_of(data), "ageing": False}}, [group], False)
    path = runner.letter_file(folder, group, runner.as_on_of(data))
    return {"status": "file", "run": run_name, "file": path.relative_to(folder).as_posix()}


def _job_ledger(run_name: str, group_id: int, progress_cb=None) -> dict:
    folder = runner.run_dir(run_name)
    data = runner.load(folder)
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    if group is None:
        raise JobUserError("The list has changed. Build the preview again.")
    if progress_cb:
        progress_cb(0.3, "Writing the customer ledger...")
    path = runner.ledger_file(folder, group, runner.as_on_of(data))
    if path is None:
        raise JobUserError("This preview holds no ledger for this reminder. Build the preview again.")
    return {"status": "file", "run": run_name, "file": path.relative_to(folder).as_posix()}


def _job_zip(run_name: str, group_ids: list[int], progress_cb=None) -> dict:
    folder = runner.run_dir(run_name)
    name = runner.bundle(folder, runner.load(folder), group_ids, progress_cb)
    return {"status": "file", "run": run_name, "file": name}


def _job_send(user_id: int, run_name: str, selections: list[dict], test: Optional[dict] = None,
              progress_cb=None) -> dict:
    settings = mailer_shared.get_email_settings(user_id)
    if not settings.get("configured"):
        raise JobUserError("Your email sender is no longer configured. Update Settings and try again.")
    folder = runner.run_dir(run_name)
    started = send_history.utcnow()
    try:
        report = runner.send(folder, runner.load(folder), selections, settings, progress_cb, test=test)
    except ValueError as exc:
        raise JobUserError(str(exc)) from exc
    except Exception as exc:
        send_history.record(APP_KEY, user_id, started, "failed", str(exc)[:1900],
                            detail={"sent_from": settings["email"]})
        raise
    send_history.record_bulk(APP_KEY, user_id, started, report,
                             {"sent_from": settings["email"], **({"test": True, "test_to": test} if test else {})})
    return {
        "status": "sent", "test": bool(test), "report": report,
        **{state: sum(1 for r in report if r["status"] == state) for state in ("sent", "failed", "skipped")},
    }


# ── picking customers ────────────────────────────────────────────────────────────

def _load_directory() -> None:
    try:
        directory.ensure_loaded()
    except Exception as exc:  # noqa: BLE001 - shown to the user as one plain message
        logger.exception("Could not read the ERP customer list")
        raise HTTPException(status_code=503, detail=_ERP_DOWN) from exc


@router.get("/defaults")
def defaults(user=Depends(get_current_user)):
    settings = mailer_shared.get_email_settings(user.id)
    return {"today": today_ist().isoformat(), "email_configured": settings["configured"],
            "from_email": settings["email"]}


@router.get("/search")
def search(q: str = Query("", max_length=120)):
    _load_directory()
    return directory.search(q)


class CodesBody(BaseModel):
    codes: list[str] = Field(max_length=runner.MAX_CUSTOMERS)


@router.post("/codes")
def by_codes(body: CodesBody):
    """Pasted customer codes: the ones the ERP has, and the ones it does not."""
    _load_directory()
    found, missing, seen = [], [], set()
    for code in (directory.clean(c) for c in body.codes):
        if not code or code in seen:
            continue
        seen.add(code)
        customer = directory.customer(code)
        if customer is None:
            missing.append(code)
        else:
            found.append(directory.describe(customer))
    return {"customers": found, "missing": missing}


# ── preview ──────────────────────────────────────────────────────────────────────

class Pick(BaseModel):
    kind: Literal["customer", "group"]
    code: str = Field("", max_length=60)
    key: str = Field("", max_length=300)
    label: str = Field("", max_length=300)
    cc: str = Field("", max_length=2000)


class PreviewBody(BaseModel):
    selection: list[Pick] = Field(min_length=1, max_length=runner.MAX_CUSTOMERS)
    as_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    fixed_cc: str = Field("", max_length=2000)
    split: Literal["group", "customer"] = "group"
    attach: Literal["both", "group"] = "both"
    include_ageing: bool = False
    include_ledger: bool = True
    include_letter: bool = True


@router.post("/preview")
def preview(body: PreviewBody, user=Depends(get_current_user)):
    try:
        as_on = datetime.strptime(body.as_on, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Pick a valid as-on date.") from exc
    if as_on > today_ist():
        raise HTTPException(status_code=400, detail="The as-on date cannot be in the future.")
    if not (body.include_ageing or body.include_ledger or body.include_letter):
        raise HTTPException(status_code=400,
                            detail="Switch on at least one of Ageing, Customer GL or Balance confirmation.")
    return {"job_id": submit_job(_job_preview, body.model_dump(), user.id, owner_id=user.id)}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, user=Depends(get_current_user)):
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, user=Depends(get_current_user)):
    job = cancel_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _preview_of(job_id: str, user_id: int) -> tuple[dict, "runner.Path"]:
    """The finished preview of this user's job and its folder."""
    job = get_job(job_id, owner_id=user_id)
    result = (job or {}).get("result") or {}
    if not job or job.get("status") != "done" or result.get("status") != "preview":
        raise HTTPException(status_code=404, detail="Build the preview again.")
    try:
        return result, runner.run_dir(result["run"])
    except JobUserError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc


@router.get("/runs/{job_id}/mail/{group_id}")
def mail_preview(job_id: str, group_id: int, user=Depends(get_current_user)):
    """The mail exactly as it would be sent."""
    _, folder = _preview_of(job_id, user.id)
    data = runner.load(folder)
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    if group is None:
        raise HTTPException(status_code=404, detail="Build the preview again.")
    return {"subject": group["subject"],
            "html": render.mail_html(group, runner.as_on_of(data), data.get("signature", ""), runner.options_of(data))}


@router.get("/runs/{job_id}/page/{group_id}")
def statement_page(job_id: str, group_id: int, full: bool = False, user=Depends(get_current_user)):
    """The group's PDF to look at on the screen (the statement with the ageing, else the confirmation letter): its
    first page, or all of it. Same layout as the PDF."""
    _, folder = _preview_of(job_id, user.id)
    data = runner.load(folder)
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    if group is None:
        raise HTTPException(status_code=404, detail="Build the preview again.")
    as_on, options, logo = runner.as_on_of(data), runner.options_of(data), render.logo_data_uri()
    if options["ageing"]:
        return {"kind": "statement", "html": render.statement_screen_html(group, as_on, logo, not full)}
    if not options["letter"] or not letter.customers_of(group):
        raise HTTPException(status_code=404, detail="No PDF goes with this mail.")
    sent_on = datetime.strptime(data["letter_date"], "%Y-%m-%d").date()
    return {"kind": "letter",
            "html": letter.letters_html(group, as_on, sent_on, logo, screen=True, first_page=not full)}


@router.get("/runs/{job_id}/excel")
def excel(job_id: str, user=Depends(get_current_user)):
    result, folder = _preview_of(job_id, user.id)
    path = folder / result["excel"]
    if not path.is_file():
        raise HTTPException(status_code=410, detail="This preview has expired. Build the preview again.")
    return FileResponse(path, filename=path.name)


class StatementBody(BaseModel):
    group_id: int


@router.post("/runs/{job_id}/statement")
def statement(job_id: str, body: StatementBody, user=Depends(get_current_user)):
    result, _ = _preview_of(job_id, user.id)
    return {"job_id": submit_job(_job_statement, result["run"], body.group_id, owner_id=user.id)}


@router.post("/runs/{job_id}/letter")
def confirmation_letter(job_id: str, body: StatementBody, user=Depends(get_current_user)):
    """The balance confirmation letter (PDF) that goes with a reminder."""
    result, _ = _preview_of(job_id, user.id)
    return {"job_id": submit_job(_job_letter, result["run"], body.group_id, owner_id=user.id)}


@router.post("/runs/{job_id}/ledger")
def ledger(job_id: str, body: StatementBody, user=Depends(get_current_user)):
    """The customer ledger (Excel) that goes with a reminder, to look at before it is sent."""
    result, _ = _preview_of(job_id, user.id)
    return {"job_id": submit_job(_job_ledger, result["run"], body.group_id, owner_id=user.id)}


class ZipBody(BaseModel):
    group_ids: list[int] = Field(default_factory=list, max_length=runner.MAX_CUSTOMERS)


@router.post("/runs/{job_id}/zip")
def zip_statements(job_id: str, body: ZipBody, user=Depends(get_current_user)):
    result, _ = _preview_of(job_id, user.id)
    return {"job_id": submit_job(_job_zip, result["run"], body.group_ids, owner_id=user.id)}


@router.get("/download/{job_id}")
def download(job_id: str, user=Depends(get_current_user)):
    """The file a finished statement or zip job made."""
    job = get_job(job_id, owner_id=user.id)
    result = (job or {}).get("result") or {}
    if not job or job.get("status") != "done" or result.get("status") != "file":
        raise HTTPException(status_code=404, detail="File not found.")
    try:
        folder = runner.run_dir(result["run"]).resolve()
    except JobUserError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    path = (folder / result["file"]).resolve()
    if folder not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(path, filename=path.name)


# ── sending ──────────────────────────────────────────────────────────────────────

class Selection(BaseModel):
    id: int
    to: list[str] = Field(default_factory=list, max_length=100)
    cc: list[str] = Field(default_factory=list, max_length=100)


class SendBody(BaseModel):
    job_id: str
    selections: list[Selection] = Field(min_length=1, max_length=runner.MAX_CUSTOMERS)


class TestSendBody(SendBody):
    """``to`` and ``cc`` are the only addresses a test writes to; those on the selections are ignored."""
    to: list[str] = Field(default_factory=list, max_length=20)
    cc: list[str] = Field(default_factory=list, max_length=20)


def _ready_to_send(body: SendBody, user_id: int, test: Optional[dict] = None) -> tuple[dict, list[dict]]:
    if not mailer_shared.get_email_settings(user_id).get("configured"):
        raise HTTPException(status_code=400, detail="You haven't set up your email sender yet. Go to Settings.")
    result, folder = _preview_of(body.job_id, user_id)
    selections = [s.model_dump() for s in body.selections]
    try:
        if test is None:
            runner.check_recipients(runner.load(folder), selections)
        else:
            runner.check_test_recipients(runner.load(folder), selections, test)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result, selections


@router.post("/send")
def send(body: SendBody, user=Depends(get_current_user)):
    """The only route that writes to customers. One send per preview, so a double click or a second tab cannot
    mail anyone twice."""
    result, selections = _ready_to_send(body, user.id)
    claim_state, _ = claim_job_action(body.job_id, owner_id=user.id, action="confirm-send")
    if claim_state != "claimed":
        detail = {
            "in_progress": "These reminders are already being sent from another tab.",
            "completed": "This preview has already been sent. Build a new preview to send again.",
            "failed": "The previous send did not finish safely. Check the history, then build a new preview.",
        }.get(claim_state, "Job not found.")
        raise HTTPException(status_code=404 if claim_state == "missing" else 409, detail=detail)
    succeeded = False
    try:
        job_id = submit_job(_job_send, user.id, result["run"], selections, None, owner_id=user.id)
        succeeded = True
    finally:
        finish_job_action(body.job_id, owner_id=user.id, action="confirm-send", succeeded=succeeded)
    return {"job_id": job_id}


@router.post("/send-test")
def send_test(body: TestSendBody, user=Depends(get_current_user)):
    """The ticked reminders to the typed test addresses only, to see them arrive before writing to anyone. It does
    not use up the preview, so it can be repeated."""
    test = {"to": body.to, "cc": body.cc}
    result, selections = _ready_to_send(body, user.id, test)
    return {"job_id": submit_job(_job_send, user.id, result["run"], selections, test, owner_id=user.id)}


@router.get("/mail/log")
def mail_log(limit: int = Query(10, ge=1, le=100), offset: int = Query(0, ge=0),
             db: Session = Depends(get_db), user=Depends(get_current_user)):
    return send_history.view(db, APP_KEY, limit, offset)


# ── saved lists ──────────────────────────────────────────────────────────────────

class ListBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    entries: list[Pick] = Field(min_length=1, max_length=runner.MAX_CUSTOMERS)
    fixed_cc: str = Field("", max_length=2000)
    replace: bool = False


def _list_out(row: BalanceReminderList) -> dict:
    return {"id": row.id, "name": row.name, "entries": json.loads(row.entries or "[]"), "fixed_cc": row.fixed_cc,
            "updated_at": row.updated_at.isoformat(timespec="seconds") + "Z"}


@router.get("/lists")
def lists(db: Session = Depends(get_db)):
    rows = (db.query(BalanceReminderList).filter(BalanceReminderList.is_deleted == False)  # noqa: E712
            .order_by(BalanceReminderList.name).all())
    return [_list_out(row) for row in rows]


@router.post("/lists")
def save_list(body: ListBody, db: Session = Depends(get_db), user=Depends(get_current_user)):
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(status_code=400, detail="Give the list a name.")
    row: Optional[BalanceReminderList] = db.query(BalanceReminderList).filter(BalanceReminderList.name == name).first()
    if row is not None and not row.is_deleted and not body.replace:
        raise HTTPException(status_code=409, detail=f"A list called \"{row.name}\" already exists.")
    if row is None:
        row = BalanceReminderList(name=name)
        db.add(row)
    row.entries = json.dumps([p.model_dump() for p in body.entries])
    row.fixed_cc, row.updated_by, row.updated_at, row.is_deleted = body.fixed_cc, user.id, datetime.utcnow(), False
    db.commit()
    return _list_out(row)


@router.delete("/lists/{list_id}")
def delete_list(list_id: int, db: Session = Depends(get_db)):
    row = db.query(BalanceReminderList).filter(BalanceReminderList.id == list_id,
                                               BalanceReminderList.is_deleted == False).first()  # noqa: E712
    if row is None:
        raise HTTPException(status_code=404, detail="List not found.")
    row.is_deleted = True
    db.commit()
    return {"ok": True}
