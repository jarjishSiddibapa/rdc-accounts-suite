"""Mailing each new database backup to the people an admin named, from the system sender.

Kept apart from backup.py (which only runs mysqldump) so the dump never depends on mail working:
every function here swallows its own errors and reports them as text."""

import logging
import tempfile
import zipfile
from pathlib import Path

from sqlalchemy.orm import Session

from app import system_mailer
from app.regional import now_ist

logger = logging.getLogger(__name__)

# Gmail refuses a message over 25 MB, and an attachment grows by about a third when it is encoded for
# mail, so a file bigger than this is not attached (the mail then says where to download it).
ATTACHMENT_LIMIT_BYTES = 18 * 1024 * 1024
MAX_RECIPIENTS = 10


def split_recipients(text: str | None) -> list[str]:
    """The saved comma-separated list as addresses (blank entries dropped)."""
    return [part.strip() for part in (text or "").replace(";", ",").split(",") if part.strip()]


def _size_text(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024 else f"{max(size // 1024, 1)} KB"


def _zip_for_mail(sql_file: Path) -> tuple[str, bytes] | None:
    """The backup as a .zip (a dump is mostly text and shrinks a lot), or None when even that is too
    large to mail. Built in a temporary file so a huge dump never has to fit in memory."""
    with tempfile.TemporaryDirectory(prefix="backup-mail-") as folder:
        zip_path = Path(folder) / (sql_file.stem + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(sql_file, sql_file.name)
        if zip_path.stat().st_size > ATTACHMENT_LIMIT_BYTES:
            return None
        return zip_path.name, zip_path.read_bytes()


def mail_backup(db: Session, recipients_text: str | None, ok: bool, message: str) -> tuple[bool, str]:
    """Mail the result of a backup run: the backup itself (zipped) when it was made, a failure notice
    when it was not. Returns (sent, text for the admin); ("", False) when nobody is listed. Never
    raises and never affects the backup - the file is already safely on disk."""
    recipients = split_recipients(recipients_text)
    if not recipients:
        return False, ""
    who = ", ".join(recipients)
    try:
        when = f"{now_ist():%d %b %Y, %H:%M} IST"
        if not ok:
            body = "\n".join([
                f"The database backup of the RDC Accounts Suite failed at {when}.",
                "",
                f"Reason: {message[:600]}",
                "",
                "No backup file was created this time. Please check the server.",
            ])
            sent, detail = system_mailer.send_system_email_to_recipients(
                db, recipients, [], "Database backup FAILED - RDC Accounts Suite", body,
            )
        else:
            sql_file = Path(message)
            attachment = _zip_for_mail(sql_file)
            lines = [
                f"A new database backup of the RDC Accounts Suite was created at {when}.",
                "",
                f"File: {sql_file.name} ({_size_text(sql_file.stat().st_size)})",
                "",
            ]
            if attachment is not None:
                lines.append(
                    f"It is attached as a zip ({_size_text(len(attachment[1]))}). Unzip it to get the .sql file."
                )
            else:
                lines.append(
                    "It is too large to send by email, so it is not attached. Download it from "
                    "Admin > System maintenance > Stored backups."
                )
            lines += [
                "",
                "This backup holds all of the suite's data, including account records. "
                "Keep it private and delete this mail once the file is stored safely.",
            ]
            sent, detail = system_mailer.send_system_email_to_recipients(
                db, recipients, [], f"Database backup - {sql_file.name}", "\n".join(lines),
                attachments=[attachment] if attachment else None,
            )
        return sent, (f"Mailed to {who}." if sent else f"Could not mail it to {who}: {detail}")
    except Exception:  # noqa: BLE001 - mailing must never disturb the backup itself
        logger.exception("Mailing the backup failed")
        return False, "The backup was made, but mailing it failed."


def send_test_mail(db: Session, recipients_text: str | None) -> tuple[bool, str]:
    """A short mail to the saved recipients, so an admin can see the setup works before relying on it."""
    recipients = split_recipients(recipients_text)
    if not recipients:
        return False, "Add at least one email address and save first."
    body = "\n".join([
        "This is a test from the RDC Accounts Suite.",
        "",
        "Each new database backup (and a notice if one fails) will be emailed to this address.",
    ])
    sent, detail = system_mailer.send_system_email_to_recipients(
        db, recipients, [], "Backup email test - RDC Accounts Suite", body,
    )
    return sent, (f"Test email sent to {', '.join(recipients)}." if sent else detail)
