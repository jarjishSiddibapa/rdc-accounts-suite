"""The application's own system-level email sender - distinct from each
user's personal EmailSettings (used only for sending generated reports).
This one sends password-reset links and other system notifications, using
a single admin-configured identity (SystemEmailSettings, see models.py)."""

import logging
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from sqlalchemy.orm import Session

from app import security
from app.models import SystemEmailSettings

logger = logging.getLogger(__name__)

# Two admin-managed sender identities live in SystemEmailSettings: the platform's own (password
# resets, notifications) and the no-reply address report mails can go out from. Only the address
# is seeded; the app password is entered by an administrator under Email administration.
SYSTEM_ACCOUNT_ID = 1
NO_REPLY_ACCOUNT_ID = 2
NO_REPLY_DEFAULT_ADDRESS = "no-reply@rdc.in"


def seed_system_email(db: Session) -> None:
    """Create the sender rows without embedding any credentials."""
    for account_id, address in ((SYSTEM_ACCOUNT_ID, None), (NO_REPLY_ACCOUNT_ID, NO_REPLY_DEFAULT_ADDRESS)):
        if db.query(SystemEmailSettings).filter(SystemEmailSettings.id == account_id).first() is None:
            db.add(SystemEmailSettings(id=account_id, sender_email=address, app_password_encrypted=None))
    db.commit()


def get_no_reply_email_settings(db: Session) -> dict:
    return get_system_email_settings(db, NO_REPLY_ACCOUNT_ID)


def get_system_email_settings(db: Session, account_id: int = SYSTEM_ACCOUNT_ID) -> dict:
    row = db.query(SystemEmailSettings).filter(
        SystemEmailSettings.id == account_id,
        SystemEmailSettings.is_deleted == False,  # noqa: E712
    ).first()
    if row is None or not row.sender_email or not row.app_password_encrypted:
        return {"sender_email": None, "app_password": None, "configured": False}
    return {
        "sender_email": row.sender_email,
        "app_password": security.decrypt(row.app_password_encrypted),
        "configured": True,
    }


def test_smtp_connection(email: str, app_password: str) -> tuple[bool, str]:
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
            s.ehlo()
            s.starttls()
            s.login(email.strip(), app_password.strip())
        return True, "Connection and authentication successful."
    except smtplib.SMTPAuthenticationError:
        return False, (
            "Authentication failed. Check the Gmail address and app password. "
            "For Gmail: Google Account -> Security -> 2-Step Verification -> App Passwords."
        )
    except Exception:  # noqa: BLE001 - network failures are intentionally normalized
        logger.exception("System SMTP connection test failed")
        return False, "Connection failed. Check the network and SMTP settings, then try again."


def send_system_email_to_recipients(
    db: Session,
    to_emails: list[str],
    cc_emails: list[str],
    subject: str,
    body_text: str,
    attachments: list[tuple[str, bytes]] | None = None,
) -> tuple[bool, str]:
    """Sends a plain-text system email (password reset, notifications), with
    optional ``(filename, bytes)`` attachments. Returns (ok, message). Never
    raises - callers should treat a failed send as a soft error (log it,
    don't crash the request)."""
    settings = get_system_email_settings(db)
    if not settings["configured"]:
        return False, "System email is not configured yet - ask an admin to set it up."

    if attachments:
        msg = MIMEMultipart()
        msg.attach(MIMEText(body_text, "plain"))
        for filename, data in attachments:
            part = MIMEApplication(data)
            part.add_header("Content-Disposition", "attachment", filename=filename)
            msg.attach(part)
    else:
        msg = MIMEText(body_text, "plain")
    msg["Subject"] = subject
    msg["From"] = settings["sender_email"]
    clean_to = list(dict.fromkeys(email.strip() for email in to_emails if email.strip()))
    clean_cc = [
        email for email in dict.fromkeys(email.strip() for email in cc_emails if email.strip())
        if email not in clean_to
    ]
    if not clean_to:
        return False, "At least one To recipient is required."
    msg["To"] = ", ".join(clean_to)
    if clean_cc:
        msg["Cc"] = ", ".join(clean_cc)

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
            s.ehlo()
            s.starttls()
            s.login(settings["sender_email"], settings["app_password"])
            s.sendmail(settings["sender_email"], [*clean_to, *clean_cc], msg.as_string())
        return True, "Sent."
    except Exception:  # noqa: BLE001
        logger.exception("System email delivery failed")
        return False, "Email delivery failed. Check the system email settings and network connection."


def send_system_email(db: Session, to_email: str, subject: str, body_text: str) -> tuple[bool, str]:
    return send_system_email_to_recipients(db, [to_email], [], subject, body_text)


def send_welcome_email(
    db: Session, to_email: str, first_name: str | None, app_url: str | None, set_password_link: str | None,
) -> tuple[bool, str]:
    """Tells a person their account now exists. The password the admin chose is never put in the mail:
    the person either signs in with the one the admin gives them (and is made to change it at once) or
    follows the link and sets their own."""
    lines = [f"Hello {first_name}," if first_name else "Hello,", "", "An account has been created for you on the RDC Accounts Suite."]
    lines += ["", f"Your sign-in ID: {to_email}"]
    if app_url:
        lines += [f"Address: {app_url}"]
    if set_password_link:
        lines += [
            "",
            "Set your own password here (the link works for 7 days, once):",
            set_password_link,
            "",
            "Or sign in with the temporary password your administrator gives you - you will be asked to "
            "choose your own password straight away.",
        ]
    else:
        lines += ["", "Your administrator will give you a temporary password. You will be asked to choose your own at your first sign-in."]
    lines += ["", "If you were not expecting this, please tell your administrator."]
    return send_system_email(
        db, to_email, "Your RDC Accounts Suite account has been created", "\n".join(lines),
    )


def send_password_reset_email(db: Session, to_email: str, reset_link: str) -> tuple[bool, str]:
    body = (
        "A password reset was requested for your RDC Accounts Suite account.\n\n"
        f"Reset your password using this link (valid for 1 hour):\n{reset_link}\n\n"
        "If you didn't request this, you can safely ignore this email."
    )
    return send_system_email(db, to_email, "Password Reset - RDC Accounts Suite", body)
