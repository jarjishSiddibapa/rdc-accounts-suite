"""SQLAlchemy ORM models for the suite's shared database."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Date,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import relationship

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False)  # 'admin' or 'user'
    created_at = Column(DateTime, default=datetime.utcnow)

    # Active/inactive is a reversible admin toggle that blocks login without
    # touching the account (e.g. someone on leave); is_deleted is the
    # application-wide soft-delete flag - nothing is ever hard-deleted, see
    # app/soft_delete.py. Both block login; they're tracked separately
    # because they mean different things to an admin managing users.
    is_active = Column(Boolean, default=True, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)

    # True while the password was chosen by someone else (an admin creating the
    # account or resetting it): the person must pick their own before anything
    # else in the app opens (see auth.get_current_user). Cleared when they do.
    must_change_password = Column(Boolean, default=False, nullable=False)

    # JSON-encoded list of app keys this user may use (see app/permissions.py
    # for the canonical key list). Regular users default to an empty list and
    # receive access only after an admin explicitly grants it. Legacy NULL
    # values are also interpreted as an empty list. Admins always have full
    # access regardless of this field.
    allowed_apps = Column(Text, nullable=True)

    email_settings = relationship(
        "EmailSettings", back_populates="user", uselist=False,
        cascade="save-update, merge",
    )


class Application(Base):
    """Admin-owned metadata for an application in the suite.

    Routing keys remain stable in code, while business ownership can be
    changed centrally without redeploying the frontend. Rows follow the
    suite-wide soft-delete policy.
    """

    __tablename__ = "applications"

    id = Column(Integer, primary_key=True)
    key = Column(String(64), unique=True, index=True, nullable=False)
    label = Column(String(255), nullable=False)
    company = Column(String(32), nullable=False)  # 'RDC' or 'Ultrafine'
    collaborator = Column(String(255), nullable=True)  # footer: "Made by Jarjish & {names}" (heart only when alone), comma separated
    is_active = Column(Boolean, default=True, nullable=False)  # False: switched off for everyone (app_switch.py)
    is_deleted = Column(Boolean, default=False, nullable=False)


class EmailSettings(Base):
    """Per-user email sender identity — each user configures their own Gmail
    address + app password from their own login; nothing here is shared
    across accounts."""
    __tablename__ = "email_settings"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    sender_email = Column(String(255), nullable=True)
    app_password_encrypted = Column(String(255), nullable=True)
    signature = Column(Text, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)

    user = relationship("User", back_populates="email_settings")


class ReportRecipientDefaults(Base):
    """Who generated reports get emailed to — an application-wide business
    rule (e.g. "always CC the accounts group"), NOT a per-user preference:
    whoever is logged in and clicks Send, the recipients stay the same.
    Admin-editable. Singleton row, id=1."""
    __tablename__ = "report_recipient_defaults"

    id = Column(Integer, primary_key=True)
    default_to = Column(Text, nullable=True)  # JSON-encoded list[str]
    default_cc = Column(Text, nullable=True)  # JSON-encoded list[str]
    is_deleted = Column(Boolean, default=False, nullable=False)


class ApplicationEmailRecipient(Base):
    """Admin-managed default To/Cc recipients for one application.

    The unique constraint prevents the same address from appearing twice for
    an application, including once in To and again in Cc. Removing an address
    only sets ``is_deleted``; a later save revives the same row.
    """

    __tablename__ = "application_email_recipients"
    __table_args__ = (
        UniqueConstraint("app_key", "email", name="uq_application_recipient_email"),
    )

    id = Column(Integer, primary_key=True)
    app_key = Column(String(64), ForeignKey("applications.key"), index=True, nullable=False)
    recipient_type = Column(String(8), nullable=False)  # 'to' or 'cc'
    email = Column(String(255), nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class LastMailRecipients(Base):
    """The To / Cc of the last report mail an application actually sent, so
    the next mail starts from them. Separate from the admin-managed defaults
    (ApplicationEmailRecipient), which the automatic mails keep using."""

    __tablename__ = "last_mail_recipients"
    __table_args__ = (
        UniqueConstraint("app_key", name="uq_last_mail_recipients_app_key"),
    )

    id = Column(Integer, primary_key=True)
    app_key = Column(String(64), nullable=False)
    to_list = Column(Text, nullable=True)  # JSON-encoded list[str]
    cc_list = Column(Text, nullable=True)  # JSON-encoded list[str]
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class SystemEmailSettings(Base):
    """The single application-level sender identity (distinct from each
    user's own EmailSettings above) — used for password-reset emails and
    other system notifications, not for sending generated reports. Admin
    panel only. Singleton row, id=1."""
    __tablename__ = "system_email_settings"

    id = Column(Integer, primary_key=True)
    sender_email = Column(String(255), nullable=True)
    app_password_encrypted = Column(String(255), nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)


class AuditLog(Base):
    """One row per recorded action across the whole suite: server
    lifecycle events, logins, and every API request (who did what, when).
    Written automatically by main.py's request-logging middleware, so
    individual routers never need to remember to log anything themselves."""
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    # Denormalized snapshot of the actor's email at the time of the action,
    # so the log stays readable even if that user account is later deleted.
    actor_email = Column(String(255), nullable=True)
    action = Column(String(255), nullable=False)  # e.g. "server.start", "POST /api/tools/.../process"
    status_code = Column(Integer, nullable=True)
    ip_address = Column(String(64), nullable=True)
    details = Column(Text, nullable=True)  # free-form JSON-encoded extra context
    is_deleted = Column(Boolean, default=False, nullable=False)


class BackupSettings(Base):
    """Admin-configurable schedule for automatic full database backups.
    Singleton row, id=1."""
    __tablename__ = "backup_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, default=True, nullable=False)
    backup_time = Column(String(5), default="03:00", nullable=False)  # "HH:MM", 24h, IST
    max_backups = Column(Integer, default=30, nullable=False)
    # Comma-separated addresses that each new backup is mailed to (from the
    # system sender) the moment it is created. Empty = nobody.
    mail_recipients = Column(Text, nullable=True)
    # How long a job's scratch upload/output files sit under backend/data/scratch
    # before the scheduler's sweep deletes them (see app/scheduler.py's
    # _sweep_scratch) - a backstop for jobs whose own router cleanup never ran
    # (error before cleanup, or a result nobody ever downloaded). In minutes
    # (not hours) so it can be set as low as the app's own session length -
    # e.g. 30 minutes, matching the default auto-logout time, so nothing
    # outlives a user's own session on disk.
    scratch_cleanup_minutes = Column(Integer, default=30, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class IoclBalanceSettings(Base):
    """Shared configuration and durable scheduler state for IOCL CCMS."""

    __tablename__ = "iocl_balance_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    login_url = Column(
        String(500),
        default="https://beta.iocxtrapower.com/account/login?returnUrl=%2F",
        nullable=False,
    )
    username = Column(String(255), nullable=True)
    password_encrypted = Column(Text, nullable=True)
    session_state_encrypted = Column(LONGTEXT, nullable=True)
    login_timeout_seconds = Column(Integer, default=60, nullable=False)

    check_interval_minutes = Column(Integer, default=30, nullable=False)
    next_check_at = Column(DateTime, nullable=True, index=True)
    check_lock_token = Column(String(36), nullable=True)
    check_lock_expires_at = Column(DateTime, nullable=True, index=True)

    # Legacy sender ownership from the first release. It is retained so
    # existing production databases can be migrated without dropping data,
    # but runtime delivery uses the dedicated admin-owned fields below.
    sender_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    sender_email = Column(String(255), nullable=True)
    sender_app_password_encrypted = Column(Text, nullable=True)

    daily_email_enabled = Column(Boolean, default=True, nullable=False)
    daily_email_time = Column(String(5), default="08:00", nullable=False)
    daily_to = Column(Text, nullable=True)
    daily_cc = Column(Text, nullable=True)
    daily_subject_template = Column(Text, nullable=False)
    daily_body_template = Column(LONGTEXT, nullable=False)
    last_daily_sent_date = Column(Date, nullable=True)
    last_daily_attempt_at = Column(DateTime, nullable=True)

    alerts_enabled = Column(Boolean, default=True, nullable=False)
    alert_start_amount = Column(Numeric(14, 2), default=500000, nullable=False)
    # alert_step_amount is retained for non-destructive compatibility with
    # the first threshold-crossing release. Runtime behavior now uses a
    # time-based reminder while the balance remains below the threshold.
    alert_step_amount = Column(Numeric(14, 2), default=50000, nullable=False)
    # Minute-based recurring reminder cadence. The legacy
    # ``alert_repeat_hours`` database column is kept by the additive
    # migration for rollback compatibility, but runtime code no longer uses
    # it.
    alert_repeat_minutes = Column(Integer, default=30, nullable=False)
    alert_to = Column(Text, nullable=True)
    alert_cc = Column(Text, nullable=True)
    alert_subject_template = Column(Text, nullable=False)
    alert_body_template = Column(LONGTEXT, nullable=False)

    last_balance = Column(Numeric(14, 2), nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_check_status = Column(String(20), nullable=True)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    version = Column(Integer, default=1, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class IoclBalanceCheck(Base):
    """Append-only (soft deletable) history of portal balance checks."""

    __tablename__ = "iocl_balance_checks"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    trigger = Column(String(20), nullable=False)  # scheduled/manual
    status = Column(String(20), nullable=False)  # success/error/skipped
    balance = Column(Numeric(14, 2), nullable=True)
    error_message = Column(Text, nullable=True)
    checked_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    duration_seconds = Column(Float, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class IoclBalanceNotification(Base):
    """Durable, idempotent mail occurrence/outbox for IOCL notifications."""

    __tablename__ = "iocl_balance_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_iocl_balance_notification_key"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    notification_key = Column(String(160), nullable=False)
    check_id = Column(BigInteger, ForeignKey("iocl_balance_checks.id"), nullable=True, index=True)
    notification_type = Column(String(20), nullable=False, index=True)  # daily/threshold
    threshold_amount = Column(Numeric(14, 2), nullable=True)
    balance = Column(Numeric(14, 2), nullable=False)
    subject = Column(Text, nullable=False)
    body = Column(LONGTEXT, nullable=False)
    to_recipients = Column(Text, nullable=False)
    cc_recipients = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, index=True)  # pending/sending/sent/failed
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    attempted_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class InvoiceBookingTrackerSettings(Base):
    """Singleton, administrator-owned DMS tracker and mail configuration."""

    __tablename__ = "invoice_booking_tracker_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    login_url = Column(String(500), default="https://dms.rdc.in/", nullable=False)
    username = Column(String(255), nullable=True)
    password_encrypted = Column(Text, nullable=True)
    session_state_encrypted = Column(LONGTEXT, nullable=True)
    login_timeout_seconds = Column(Integer, default=90, nullable=False)

    sender_email = Column(String(255), nullable=True)
    sender_app_password_encrypted = Column(Text, nullable=True)
    signature = Column(Text, nullable=True)
    scheduled_email_enabled = Column(Boolean, default=True, nullable=False)
    scheduled_email_time = Column(String(5), default="08:00", nullable=False)
    mail_to = Column(Text, nullable=True)
    mail_cc = Column(Text, nullable=True)
    subject_template = Column(Text, nullable=False)
    body_template = Column(LONGTEXT, nullable=False)
    last_scheduled_sent_date = Column(Date, nullable=True)
    last_scheduled_attempt_date = Column(Date, nullable=True)

    check_lock_token = Column(String(36), nullable=True)
    check_lock_expires_at = Column(DateTime, nullable=True, index=True)
    last_total_pending = Column(Integer, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_check_status = Column(String(20), nullable=True)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    version = Column(Integer, default=1, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class InvoiceBookingTrackerMapping(Base):
    """Centralized, editable DMS work-queue to tracker-row mapping."""

    __tablename__ = "invoice_booking_tracker_mappings"
    __table_args__ = (
        UniqueConstraint("location_key", name="uq_invoice_booking_tracker_location_key"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    location_key = Column(String(255), nullable=False)
    location = Column(String(255), nullable=False)
    responsible_person = Column(String(255), nullable=False)
    queue_label = Column(String(500), nullable=False)
    queue_key = Column(String(500), nullable=True)
    sort_order = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class InvoiceBookingTrackerCheck(Base):
    """Append-only history for manual and scheduled DMS scans."""

    __tablename__ = "invoice_booking_tracker_checks"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    trigger = Column(String(20), nullable=False, index=True)
    status = Column(String(20), nullable=False, index=True)
    total_pending = Column(Integer, nullable=True)
    total_records_scanned = Column(Integer, nullable=True)
    total_pages_scanned = Column(Integer, nullable=True)
    result_json = Column(LONGTEXT, nullable=True)
    error_message = Column(Text, nullable=True)
    checked_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    duration_seconds = Column(Float, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class InvoiceBookingTrackerNotification(Base):
    """Idempotent scheduled-mail outbox and delivery history."""

    __tablename__ = "invoice_booking_tracker_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_invoice_booking_tracker_notification_key"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    notification_key = Column(String(160), nullable=False)
    check_id = Column(BigInteger, ForeignKey("invoice_booking_tracker_checks.id"), nullable=True, index=True)
    subject = Column(Text, nullable=False)
    body = Column(LONGTEXT, nullable=False)
    to_recipients = Column(Text, nullable=False)
    cc_recipients = Column(Text, nullable=True)
    result_json = Column(LONGTEXT, nullable=False)
    attachment_filename = Column(String(500), nullable=False)
    status = Column(String(20), nullable=False, index=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    attempted_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class ScheduledReportMail(Base):
    """Automatic report mail of one application (see
    app.services.scheduled_report_mail): which weekdays and at what time it is
    sent, the wording, and the outcome of the latest run. The To/Cc recipients
    are not stored here - they are the application's admin-managed defaults
    (ApplicationEmailRecipient). One row per application."""

    __tablename__ = "scheduled_report_mail"
    __table_args__ = (
        UniqueConstraint("app_key", name="uq_scheduled_report_mail_app_key"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    app_key = Column(String(64), ForeignKey("applications.key"), nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)
    send_days = Column(String(20), default="0,1,2,3,4,5", nullable=False)  # weekdays, 0 = Monday
    send_time = Column(String(5), default="08:30", nullable=False)  # HH:MM, IST
    subject_template = Column(Text, nullable=False)
    intro_template = Column(Text, nullable=False)
    signature = Column(Text, nullable=True)
    send_when_unmapped = Column(Boolean, default=True, nullable=False)
    # whose own email (Settings) sends the automatic mail; None = the system email
    sender_user_id = Column(Integer, nullable=True)
    # schedule beyond weekdays + one time: "weekly" (send_days) or "monthly" (send_month_days, 0 = last day),
    # and several times a day (send_times, "08:30,14:00"; None = just send_time)
    send_mode = Column(String(10), default="weekly", nullable=False, server_default="weekly")
    send_month_days = Column(String(100), nullable=True)
    send_times = Column(String(100), nullable=True)
    # a second, independent schedule that can run alongside the days / times above: a mail every
    # send_every_hours hours (2-23), day and night, the first at send_every_start. send_times_enabled
    # switches the days / times schedule off for a report that is only sent every few hours.
    send_times_enabled = Column(Boolean, default=True, nullable=False, server_default="1")
    send_every_hours = Column(Integer, nullable=True)
    send_every_start = Column(String(5), nullable=True)
    last_every_slot = Column(String(16), nullable=True)  # "YYYY-MM-DD HH:MM" of the last every-few-hours slot started

    last_attempt_date = Column(Date, nullable=True)
    last_attempt_slot = Column(String(16), nullable=True)  # "YYYY-MM-DD HH:MM" of the last slot started
    running_since = Column(DateTime, nullable=True)
    last_run_at = Column(DateTime, nullable=True)
    last_trigger = Column(String(20), nullable=True)
    last_status = Column(String(20), nullable=True)  # sent / failed / held
    last_error = Column(Text, nullable=True)
    last_detail = Column(Text, nullable=True)  # JSON: counts, unmapped values, attachment note
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)


class MailSchedule(Base):
    """One scheduled mail of an application that can have several (see app.services.mail_schedules): when it goes out,
    to whom, the wording, the date its report is as on (where the report can be as on a date) and - for the Debtors
    Reports - which of its three reports it sends. The schedule and run-state columns are named exactly like those of
    ScheduledReportMail, so the scheduler's functions work on either. The table was called debtors_mail_plan while
    only the Debtors Reports had them."""

    __tablename__ = "mail_schedule"

    id         = Column(Integer, primary_key=True)
    app_key    = Column(String(64), nullable=False, index=True, default="debtors-reports-auto-mailer")
    name       = Column(String(60), nullable=False)
    # the date the report is as on: "today", "last_month_end" or a fixed "date" (only for reports that have one)
    as_on_mode = Column(String(20), default="today", nullable=False)
    as_on_date = Column(Date, nullable=True)
    # the days the report covers (the Sales Register only): "auto", "last_month" or a picked "range" (first/last day)
    period_mode = Column(String(20), default="auto", nullable=False)
    period_from = Column(Date, nullable=True)
    period_to   = Column(Date, nullable=True)
    # the month the report is of (the Ultrafine Cashflow only): "current", "last" or a picked "month" ("YYYY-MM")
    month_mode  = Column(String(20), default="current", nullable=False)
    month_value = Column(String(7), nullable=True)
    # the Unaccounted / Pending MRN / Expense PO mail only: the day the ERP is read from (NULL: the start of the
    # quarter before the cut-off month's) and the Expense PO's Organization Name (NULL: every organization)
    erp_from        = Column(Date, nullable=True)
    po_organization = Column(String(240), nullable=True)
    # which of its (up to three) reports a schedule sends, in the order of the application's report choices
    ageing     = Column(Boolean, default=True, nullable=False)      # the ageing with the GST invoice numbers
    unapplied  = Column(Boolean, default=True, nullable=False)      # the Unapplied Receipts report
    untagged   = Column(Boolean, default=True, nullable=False)      # the Untagged Invoices report (with Below 1k)
    report_4   = Column(Boolean, default=True, nullable=False)      # a fourth and fifth report, where an application
    report_5   = Column(Boolean, default=True, nullable=False)      # has that many (the Creditors Reports)
    # who gets it (JSON lists of addresses)
    to_list    = Column(Text, nullable=True)
    cc_list    = Column(Text, nullable=True)
    # whose own email sends it; None = the system email (always, for a report with a fixed sender)
    sender_user_id = Column(Integer, nullable=True)
    # when
    enabled    = Column(Boolean, default=False, nullable=False)
    send_mode  = Column(String(10), default="weekly", nullable=False)
    send_days  = Column(String(20), default="0,1,2,3,4,5", nullable=False)
    send_month_days = Column(String(100), nullable=True)
    send_time  = Column(String(5), default="08:30", nullable=False)
    send_times = Column(String(100), nullable=True)
    send_times_enabled = Column(Boolean, default=True, nullable=False)
    send_every_hours   = Column(Integer, nullable=True)
    send_every_start   = Column(String(5), nullable=True)
    last_every_slot    = Column(String(16), nullable=True)
    # the wording
    subject_template = Column(Text, nullable=False)
    intro_template   = Column(Text, nullable=False)
    signature        = Column(Text, nullable=True)
    send_when_unmapped = Column(Boolean, default=True, nullable=False)
    # the state of the runs
    last_attempt_date = Column(Date, nullable=True)
    last_attempt_slot = Column(String(16), nullable=True)
    running_since     = Column(DateTime, nullable=True)
    last_run_at       = Column(DateTime, nullable=True)
    last_trigger      = Column(String(20), nullable=True)
    last_status       = Column(String(20), nullable=True)
    last_error        = Column(Text, nullable=True)
    last_detail       = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_by = Column(String(255), nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)


class MappingAlertRecipients(Base):
    """Who is mailed when a scheduled mail finds values with no mapping (see app.services.mapping_alerts). The row
    "*" is the suite-wide list; a row of an application's key replaces it for that application."""

    __tablename__ = "mapping_alert_recipients"

    app_key    = Column(String(64), primary_key=True)
    to_list    = Column(Text, nullable=True)
    cc_list    = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_by = Column(String(255), nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)


class ScheduledReportMailLog(Base):
    """Append-only history of every automatic or on-demand report mail run:
    when it started and finished, who asked, what happened, who it went to and
    each message actually sent."""

    __tablename__ = "scheduled_report_mail_log"

    # BIGINT on MySQL; plain INTEGER on SQLite, which only auto-numbers that
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    app_key = Column(String(64), ForeignKey("applications.key"), nullable=False, index=True)
    schedule_id = Column("plan_id", Integer, nullable=True, index=True)  # the mail schedule it belongs to, else None (the column kept its first name)
    trigger = Column(String(20), nullable=False)  # scheduled / manual
    requested_by = Column(String(255), nullable=True)  # the admin's email for a manual run
    status = Column(String(20), nullable=False, index=True)  # running / sent / failed / held / skipped
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    finished_at = Column(DateTime, nullable=True)
    to_recipients = Column(Text, nullable=True)  # JSON list, as used for this run
    cc_recipients = Column(Text, nullable=True)  # JSON list
    messages = Column(Text, nullable=True)  # JSON: [{subject, sent_at, attachments: [{name, bytes}]}]
    detail = Column(Text, nullable=True)  # JSON: row counts, attachment note, unmapped values
    error_message = Column(Text, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)


class BackgroundJob(Base):
    """Durable work queue shared by every API and worker process."""

    __tablename__ = "background_jobs"

    id = Column(String(36), primary_key=True)
    # not tied to users: what the scheduler queues has no person behind it (owner 0)
    owner_id = Column(Integer, nullable=False, index=True)
    task_name = Column(String(255), nullable=False)
    args_json = Column(LONGTEXT, nullable=False)
    kwargs_json = Column(LONGTEXT, nullable=False)
    resource_key = Column(String(64), nullable=True, index=True)
    client_tab_id = Column(String(64), nullable=True, index=True)
    client_heartbeat_at = Column(DateTime, nullable=True, index=True)
    cancel_on_disconnect = Column(Boolean, default=False, nullable=False)
    status = Column(String(20), nullable=False, index=True)  # queued/running/done/error/cancelled
    progress = Column(Float, default=0.0, nullable=False)
    phase = Column(String(255), default="Queued", nullable=False)
    result_json = Column(LONGTEXT, nullable=True)
    error = Column(Text, nullable=True)
    cancel_requested = Column(Boolean, default=False, nullable=False)
    priority = Column(Integer, default=100, nullable=False, index=True)
    not_before = Column(DateTime, nullable=True, index=True)
    attempts = Column(Integer, default=0, nullable=False)
    lease_owner = Column(String(128), nullable=True, index=True)
    lease_expires_at = Column(DateTime, nullable=True, index=True)
    heartbeat_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    started_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    finished_at = Column(DateTime, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class BackgroundJobAction(Base):
    """Database-backed idempotency claim for irreversible job actions."""

    __tablename__ = "background_job_actions"
    __table_args__ = (
        UniqueConstraint("job_id", "action", name="uq_background_job_action"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    job_id = Column(String(36), ForeignKey("background_jobs.id"), nullable=False, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    action = Column(String(100), nullable=False)
    status = Column(String(20), nullable=False)  # in_progress/completed/failed
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class BackgroundResourceSlot(Base):
    """A durable semaphore slot for globally constrained dependencies."""

    __tablename__ = "background_resource_slots"
    __table_args__ = (
        UniqueConstraint("resource_key", "slot_number", name="uq_background_resource_slot"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    resource_key = Column(String(64), nullable=False, index=True)
    slot_number = Column(Integer, nullable=False)
    job_id = Column(String(36), ForeignKey("background_jobs.id"), nullable=True, index=True)
    lease_owner = Column(String(128), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class RateLimitBucket(Base):
    """One locked row per rate-limit key, shared across all API workers."""

    __tablename__ = "rate_limit_buckets"

    limiter_key = Column(String(255), primary_key=True)
    events_json = Column(LONGTEXT, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class TrialBalanceUploadToken(Base):
    """Durable metadata for Trial Balance's upload -> selection workflow."""

    __tablename__ = "trial_balance_upload_tokens"

    token = Column(String(36), primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    input_path = Column(Text, nullable=False)
    parsed_path = Column(Text, nullable=False)
    download_filename = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


# NOTE: the IT POs Lookup application was removed (2026-09-18). Its two
# tables, po_lookup_statement_uploads and po_lookup_bank_transactions - an
# append-only audit trail of every bank statement Accounts had uploaded, plus
# every parsed transaction line from them - and the now-orphaned
# users.po_lookup_role column were deliberately left in the live database
# rather than dropped, since dropping them is destructive and irreversible.
# See deployment/mysql/20260918_remove_it_po_lookup.sql for the optional
# migration to actually drop them once that data is confirmed no longer
# needed.


class DmsDownloaderLogin(Base):
    """A user's own saved DMS sign-in for the DMS Invoice Downloader (one row per suite user).

    The password is encrypted with the server key and is never sent back to a browser.
    """

    __tablename__ = "dms_downloader_logins"

    owner_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    dms_user_id = Column(String(120), nullable=False)
    password_encrypted = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)
