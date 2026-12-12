"""Background thread that fires the scheduled MySQL backup once a day, at
the admin-configured time, and periodically sweeps stale scratch uploads.

Deliberately a plain daemon thread polling every ~45s (no
APScheduler/Celery), matching the rest of this app's minimal-server-load
design.
"""

import logging
import shutil
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from filelock import FileLock, Timeout

from app import audit_middleware, backup, backup_mail, dev_mode
from app import jobs
from app.config import DATA_DIR, SCRATCH_DIR
from app.database import SessionLocal
from app.models import BackgroundJob, BackupSettings, RateLimitBucket, TrialBalanceUploadToken
from app.regional import now_ist
from app.services.iocl_balance import monitor as iocl_monitor
from app.services.invoice_booking_tracker import monitor as invoice_booking_monitor
from app.services import scheduled_report_mail
from app.services.sales_invoices import customers as sales_invoice_customers

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)

_POLL_SECONDS = 45

# Every router that saves an upload/output under SCRATCH_DIR is supposed to
# delete it once its job finishes and the result has been downloaded, but in
# practice several paths don't (e.g. a user who never clicks Download, or a
# job that errors before its own cleanup runs) - on a server that stays up
# for weeks, that silently accumulates multi-hundred-MB ERP exports forever.
# This is a generous backstop, not the primary cleanup mechanism: anything
# older than the admin-configured BackupSettings.scratch_cleanup_minutes has
# certainly finished (or died) one way or another.
#
# Kept well below the minimum allowed scratch_cleanup_minutes (5) so a short
# retention setting (e.g. 30 min, to match the app's own session length)
# is actually honored close to on time, rather than the sweep's own polling
# cadence silently doubling how long files really stick around.
_SCRATCH_SWEEP_INTERVAL_SECONDS = 5 * 60  # sweep every 5 min
_last_scratch_sweep = 0.0

# unaccounted_txn's combined "generate all 3 reports, preview, then an
# explicit separate confirm-send click" mail workflow (and the same
# preview-then-confirm-send shape in ultrafine_balance_confirmation and
# ultrafine_payment_reminder) writes its attachments into a dedicated
# SCRATCH_DIR / "<prefix>-<uuid>" directory and keeps them there until the
# user actually confirms - there is no time limit on how long someone can
# sit on that preview before sending it. Reaping that directory on the same
# admin-configured scratch_cleanup_minutes as a simple one-shot report
# download (default 30 min) let the sweep delete pending, not-yet-sent
# attachments out from under a real send, which is what caused an email
# with fake/placeholder-looking data and empty attachments to go out - the
# mail body itself is a separate, already-fixed bug, but this half of the
# incident is a bare deletion race. Give every such workflow its own, much
# longer grace period, independent of the general-purpose setting.
_MAIL_PREVIEW_MAX_AGE_SECONDS = 24 * 60 * 60  # 24 hours
_MAIL_PREVIEW_DIR_PREFIXES = ("mail-", "balance-confirm-", "payment-reminder-", "balance-reminder-")


def _sweep_scratch() -> None:
    global _last_scratch_sweep
    now = time.time()
    if now - _last_scratch_sweep < _SCRATCH_SWEEP_INTERVAL_SECONDS:
        return
    _last_scratch_sweep = now

    db = SessionLocal()
    try:
        max_age_seconds = _get_or_create_settings(db).scratch_cleanup_minutes * 60
    finally:
        db.close()

    removed = 0
    for path in SCRATCH_DIR.iterdir():
        try:
            entry_max_age = (
                _MAIL_PREVIEW_MAX_AGE_SECONDS
                if path.is_dir() and path.name.startswith(_MAIL_PREVIEW_DIR_PREFIXES)
                else max_age_seconds
            )
            if path.is_file() and now - path.stat().st_mtime > entry_max_age:
                path.unlink()
                removed += 1
            elif path.is_dir() and now - path.stat().st_mtime > entry_max_age:
                # Some tools (e.g. unaccounted_txn's combined mail workflow)
                # write their output into a whole per-request subdirectory
                # rather than a single file - those are otherwise never
                # reclaimed since they're not a "file" this sweep would
                # otherwise touch.
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue  # another process may be writing/reading it right now
    if removed:
        audit_middleware.log_event("scratch.sweep", details={"files_removed": removed})

# Tracks the last calendar date (YYYY-MM-DD, IST) a scheduled
# backup actually ran, so it fires exactly once even though the loop polls
# several times within the minute that matches backup_time.
_scheduler_thread: threading.Thread | None = None
_start_lock = threading.Lock()
_run_lock = FileLock(str(DATA_DIR / "backup-scheduler.lock"), timeout=0)
_last_run_path = DATA_DIR / "backup-last-run.txt"


def _get_or_create_settings(db) -> BackupSettings:
    settings = db.query(BackupSettings).filter(BackupSettings.id == 1).first()
    if settings is None:
        settings = BackupSettings(id=1, enabled=True, backup_time="03:00", max_backups=30)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    elif settings.is_deleted:
        settings.is_deleted = False
        db.commit()
    return settings


def _tick() -> None:
    db = SessionLocal()
    try:
        settings = _get_or_create_settings(db)
        if not settings.enabled:
            return

        now = now_ist()
        today = now.strftime("%Y-%m-%d")
        current_time = now.strftime("%H:%M")

        if settings.backup_time != current_time:
            return
        max_backups = settings.max_backups
        mail_recipients = settings.mail_recipients
    finally:
        db.close()

    try:
        with _run_lock:
            if _last_run_path.exists() and _last_run_path.read_text(encoding="utf-8").strip() == today:
                return
            _last_run_path.write_text(today, encoding="utf-8")
            ok, message = backup.run_backup_and_prune(max_backups)
            mail_note = ""
            if mail_recipients and dev_mode.is_on():
                mail_note = "Not mailed: dev mode is on."
            elif mail_recipients:
                mail_db = SessionLocal()
                try:
                    _, mail_note = backup_mail.mail_backup(mail_db, mail_recipients, ok, message)
                finally:
                    mail_db.close()
            audit_middleware.log_event("backup.run", details={"ok": ok, "message": message, "mail": mail_note})
    except Timeout:
        return


def _sweep_database_runtime_state() -> None:
    """Soft-delete expired runtime metadata; never hard-delete a DB row."""
    now = _utcnow()
    db = SessionLocal()
    try:
        db.query(RateLimitBucket).filter(
            RateLimitBucket.updated_at < now - timedelta(days=1),
            RateLimitBucket.is_deleted.is_(False),
        ).update(
            {RateLimitBucket.is_deleted: True},
            synchronize_session=False,
        )
        expired_tokens = db.query(TrialBalanceUploadToken).filter(
            TrialBalanceUploadToken.expires_at < now,
            TrialBalanceUploadToken.is_deleted.is_(False),
        ).all()
        for token in expired_tokens:
            token.is_deleted = True
            Path(token.input_path).unlink(missing_ok=True)
            Path(token.parsed_path).unlink(missing_ok=True)
        db.commit()
    finally:
        db.close()
    jobs.prune_expired_jobs()


# The scheduler and the workers log nothing while they are idle, so a night when no scheduled mail was
# produced left no trace of why. One line every 10 minutes says the scheduler is looping and what the job
# queue holds; if the lines stop, the loop is stuck, and if they continue the queue shows what is waiting.
_HEARTBEAT_INTERVAL_SECONDS = 10 * 60
_last_heartbeat = float("-inf")     # the first line is logged on the first pass of the loop


def _queue_summary() -> str:
    now = _utcnow()
    db = SessionLocal()
    try:
        live = db.query(BackgroundJob).filter(BackgroundJob.is_deleted.is_(False))
        queued = live.filter(BackgroundJob.status == "queued").order_by(BackgroundJob.created_at.asc()).all()
        running = live.filter(BackgroundJob.status == "running").order_by(BackgroundJob.started_at.asc()).all()
        parts = [f"{len(queued)} queued, {len(running)} running"]
        for job in queued[:3]:
            parts.append(
                f"queued {job.task_name.rsplit('.', 1)[-1]} waiting {int((now - job.created_at).total_seconds())}s "
                f"({job.phase})"
            )
        for job in running[:5]:
            lease = int((job.lease_expires_at - now).total_seconds()) if job.lease_expires_at else None
            parts.append(
                f"running {job.task_name.rsplit('.', 1)[-1]} on {job.lease_owner} for "
                f"{int((now - (job.started_at or now)).total_seconds())}s (lease {lease}s)"
            )
        return "; ".join(parts)
    finally:
        db.close()


def _log_heartbeat() -> None:
    global _last_heartbeat
    if time.monotonic() - _last_heartbeat < _HEARTBEAT_INTERVAL_SECONDS:
        return
    _last_heartbeat = time.monotonic()
    logger.info("[scheduler] alive; jobs: %s", _queue_summary())


def _loop() -> None:
    while True:
        try:
            _log_heartbeat()
        except Exception:  # noqa: BLE001 - a diagnostic line must never stop the scheduling
            logger.exception("[scheduler] heartbeat failed")
        try:
            _tick()
        except Exception:  # noqa: BLE001 - one bad tick must not kill the thread
            logger.exception("[scheduler] backup tick failed")
        try:
            _sweep_scratch()
        except Exception:  # noqa: BLE001 - one bad tick must not kill the thread
            logger.exception("[scheduler] scratch sweep failed")
        try:
            _sweep_database_runtime_state()
        except Exception:  # noqa: BLE001 - one bad sweep must not stop scheduling
            logger.exception("[scheduler] runtime-state sweep failed")
        # Dev mode (an admin switch, per server): nothing that checks a portal or mails people starts by itself.
        automatic = not dev_mode.is_on()
        try:
            job_id = iocl_monitor.enqueue_due_check() if automatic else None
            if job_id:
                logger.info("[scheduler] queued the IOCL balance check %s", job_id)
        except Exception:  # noqa: BLE001 - portal scheduling must not stop other duties
            logger.exception("[scheduler] IOCL balance scheduling failed")
        try:
            job_id = invoice_booking_monitor.enqueue_due_check() if automatic else None
            if job_id:
                logger.info("[scheduler] queued the invoice booking tracker check %s", job_id)
        except Exception:  # noqa: BLE001 - tracker scheduling must not stop other duties
            logger.exception("[scheduler] invoice booking tracker scheduling failed")
        try:
            job_id = sales_invoice_customers.enqueue_due_refresh()
            if job_id:
                logger.info("[scheduler] queued the Sales Invoices customer list refresh %s", job_id)
        except Exception:  # noqa: BLE001 - the customer list refresh must not stop other duties
            logger.exception("[scheduler] Sales Invoices customer refresh scheduling failed")
        try:
            started = scheduled_report_mail.enqueue_due_checks() if automatic else []
            if started:
                logger.info("[scheduler] queued the automatic report mail for %s", ", ".join(started))
        except Exception:  # noqa: BLE001 - report mail scheduling must not stop other duties
            logger.exception("[scheduler] automatic report mail scheduling failed")
        time.sleep(_POLL_SECONDS)


def run_forever() -> None:
    """Run the scheduler in its one dedicated supervised process."""
    _loop()


def start_scheduler() -> None:
    global _scheduler_thread
    with _start_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        _scheduler_thread = threading.Thread(
            target=_loop,
            daemon=True,
            name="backup-scheduler",
        )
        _scheduler_thread.start()
