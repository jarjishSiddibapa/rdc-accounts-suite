"""SQLAlchemy engine/session setup for the suite's single shared MySQL
database. Every table used across the whole suite (users, per-user email
settings, and every tool's mapping tables) lives in this one MySQL database
so mapping data is safe under concurrent LAN access and isn't scattered
across per-desktop files anymore."""

from urllib.parse import quote_plus

import pymysql
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app import config


def _ensure_database_exists() -> None:
    """Create the target MySQL database if it doesn't exist yet (first run).

    Uses utf8mb4_bin (exact byte comparison), not a *_ci Unicode collation:
    the mapping tables need uniqueness to match Python's exact string
    equality (the app already does its own case-insensitive lookups via
    .upper() in the service layer). A _ci collation's Unicode-aware
    comparison can treat visually-similar-but-different characters (e.g.
    a non-breaking space vs a regular space inside a vendor site code) as
    equal, which silently breaks unique constraints on real business data
    that Python itself would never consider a duplicate.
    """
    conn = pymysql.connect(
        host=config.MYSQL_HOST,
        port=config.MYSQL_PORT,
        user=config.MYSQL_USER,
        password=config.MYSQL_PASSWORD,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{config.MYSQL_DATABASE}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
            )
        conn.commit()
    finally:
        conn.close()


_ensure_database_exists()

_DATABASE_URL = (
    f"mysql+pymysql://{quote_plus(config.MYSQL_USER)}:{quote_plus(config.MYSQL_PASSWORD)}"
    f"@{config.MYSQL_HOST}:{config.MYSQL_PORT}/{config.MYSQL_DATABASE}?charset=utf8mb4"
)

engine = create_engine(
    _DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=600,
    pool_size=config.DB_POOL_SIZE,
    max_overflow=config.DB_MAX_OVERFLOW,
    pool_timeout=config.DB_POOL_TIMEOUT_SECONDS,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
Base = declarative_base()


def get_db():
    """FastAPI dependency: yields a DB session, always closed afterward."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _rename_debtors_mail_plan_table() -> None:
    """The Debtors Reports' "mail plans" table is now every application's mail schedules: rename it, keeping its
    rows (and so their ids, which the send log refers to)."""
    tables = set(inspect(engine).get_table_names())
    if "debtors_mail_plan" in tables and "mail_schedule" not in tables:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE `debtors_mail_plan` RENAME TO `mail_schedule`"))


def _apply_additive_schema_updates() -> None:
    """Add non-destructive columns/constraints missing from older installs."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables or "is_deleted" not in table.c:
                continue
            columns = {column["name"] for column in inspector.get_columns(table.name)}
            if "is_deleted" not in columns:
                connection.execute(
                    text(
                        f"ALTER TABLE `{table.name}` ADD COLUMN `is_deleted` "
                        "BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )

    # These user-management fields predate the migration helper and may be
    # absent on installations upgraded from the original desktop port.
    # Existing accounts remain active. Application access now fails closed:
    # a missing/legacy NULL allowed_apps value grants a regular user nothing.
    inspector = inspect(engine)
    if "users" in existing_tables:
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        with engine.begin() as connection:
            if "is_active" not in user_columns:
                connection.execute(
                    text(
                        "ALTER TABLE `users` ADD COLUMN `is_active` "
                        "BOOLEAN NOT NULL DEFAULT TRUE"
                    )
                )
            if "allowed_apps" not in user_columns:
                connection.execute(
                    text("ALTER TABLE `users` ADD COLUMN `allowed_apps` TEXT NULL")
                )
            if "must_change_password" not in user_columns:
                connection.execute(
                    text(
                        "ALTER TABLE `users` ADD COLUMN `must_change_password` "
                        "BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )
            if "first_name" not in user_columns:
                connection.execute(
                    text("ALTER TABLE `users` ADD COLUMN `first_name` VARCHAR(100) NULL")
                )
            if "last_name" not in user_columns:
                connection.execute(
                    text("ALTER TABLE `users` ADD COLUMN `last_name` VARCHAR(100) NULL")
                )

    # applications.collaborator predates the migration helper too — installs
    # whose `applications` table was created before the footer-credit feature
    # existed won't have this column yet.
    if "applications" in existing_tables:
        application_columns = {column["name"] for column in inspector.get_columns("applications")}
        if "collaborator" not in application_columns:
            with engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE `applications` ADD COLUMN `collaborator` VARCHAR(255) NULL")
                )
        if "is_active" not in application_columns:
            with engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE `applications` ADD COLUMN `is_active` BOOLEAN NOT NULL DEFAULT TRUE")
                )

    # The formatter was briefly exercised on development before subgroup
    # classification became an explicit centralized mapping field.  Keep the
    # upgrade additive for that early table as well as for normal production.
    if "trial_balance_formatter_ledger_natures" in existing_tables:
        formatter_columns = {
            column["name"]
            for column in inspector.get_columns("trial_balance_formatter_ledger_natures")
        }
        if "is_subgroup" not in formatter_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `trial_balance_formatter_ledger_natures` "
                        "ADD COLUMN `is_subgroup` BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )

    # backup_settings.scratch_cleanup_hours predates the migration helper too.
    if "backup_settings" in existing_tables:
        backup_columns = {column["name"] for column in inspector.get_columns("backup_settings")}
        if "scratch_cleanup_hours" not in backup_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `backup_settings` ADD COLUMN `scratch_cleanup_hours` "
                        "INT NOT NULL DEFAULT 6"
                    )
                )
            backup_columns.add("scratch_cleanup_hours")

        if "mail_recipients" not in backup_columns:
            with engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE `backup_settings` ADD COLUMN `mail_recipients` TEXT NULL")
                )
            backup_columns.add("mail_recipients")

        # Superseded by scratch_cleanup_minutes below (minute granularity -
        # the old hours-only column couldn't express e.g. "30 minutes", to
        # match the app's own session-timeout length). The old column is
        # left in place, unused, rather than dropped - no destructive
        # schema change for a settings field this minor.
        if "scratch_cleanup_minutes" not in backup_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `backup_settings` ADD COLUMN `scratch_cleanup_minutes` "
                        "INT NOT NULL DEFAULT 30"
                    )
                )
                # Carry forward whatever an admin had already configured in
                # the old hours-based field, rather than silently resetting
                # everyone's existing setting to the new 30-minute default.
                connection.execute(
                    text(
                        "UPDATE `backup_settings` SET `scratch_cleanup_minutes` = "
                        "`scratch_cleanup_hours` * 60"
                    )
                )

    # Browser-tab ownership was added after the durable queue first shipped.
    # Existing jobs remain detached (cancel_on_disconnect=FALSE); only newly
    # submitted jobs carrying a valid tab identity opt into client leasing.
    if "background_jobs" in existing_tables:
        job_columns = {
            column["name"] for column in inspector.get_columns("background_jobs")
        }
        owner_rules = [
            key["name"] for key in inspector.get_foreign_keys("background_jobs")
            if key.get("name") and key.get("referred_table") == "users" and key.get("constrained_columns") == ["owner_id"]
        ]
        with engine.begin() as connection:
            # A database created while the owner was tied to users refuses the scheduler's own jobs (owner 0), so no
            # scheduled mail or check could ever start on it.
            for rule in owner_rules:
                connection.execute(text(f"ALTER TABLE `background_jobs` DROP FOREIGN KEY `{rule}`"))
            if "client_tab_id" not in job_columns:
                connection.execute(
                    text(
                        "ALTER TABLE `background_jobs` ADD COLUMN `client_tab_id` "
                        "VARCHAR(64) NULL"
                    )
                )
                connection.execute(
                    text(
                        "CREATE INDEX `ix_background_jobs_client_tab_id` "
                        "ON `background_jobs` (`client_tab_id`)"
                    )
                )
            if "client_heartbeat_at" not in job_columns:
                connection.execute(
                    text(
                        "ALTER TABLE `background_jobs` ADD COLUMN `client_heartbeat_at` "
                        "DATETIME NULL"
                    )
                )
                connection.execute(
                    text(
                        "CREATE INDEX `ix_background_jobs_client_heartbeat_at` "
                        "ON `background_jobs` (`client_heartbeat_at`)"
                    )
                )
            if "cancel_on_disconnect" not in job_columns:
                connection.execute(
                    text(
                        "ALTER TABLE `background_jobs` ADD COLUMN `cancel_on_disconnect` "
                        "BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )

    if "scheduled_report_mail" in existing_tables:
        report_mail_columns = {
            column["name"] for column in inspector.get_columns("scheduled_report_mail")
        }
        if "sender_user_id" not in report_mail_columns:
            with engine.begin() as connection:
                connection.execute(
                    text("ALTER TABLE `scheduled_report_mail` ADD COLUMN `sender_user_id` INT NULL")
                )
        for column, definition in (
            ("send_mode", "VARCHAR(10) NOT NULL DEFAULT 'weekly'"),
            ("send_month_days", "VARCHAR(100) NULL"),
            ("send_times", "VARCHAR(100) NULL"),
            ("last_attempt_slot", "VARCHAR(16) NULL"),
            ("send_times_enabled", "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("send_every_hours", "INT NULL"),
            ("send_every_start", "VARCHAR(5) NULL"),
            ("last_every_slot", "VARCHAR(16) NULL"),
        ):
            if column not in report_mail_columns:
                with engine.begin() as connection:
                    connection.execute(
                        text(f"ALTER TABLE `scheduled_report_mail` ADD COLUMN `{column}` {definition}")
                    )

    if "mail_schedule" in existing_tables:
        schedule_columns = {column["name"] for column in inspector.get_columns("mail_schedule")}
        # the table began as the Debtors Reports' "mail plans": its rows keep that application
        for column, definition in (
            ("app_key", "VARCHAR(64) NOT NULL DEFAULT 'debtors-reports-auto-mailer'"),
            ("sender_user_id", "INT NULL"),
            # the days the Sales Register's report covers
            ("period_mode", "VARCHAR(20) NOT NULL DEFAULT 'auto'"),
            ("period_from", "DATE NULL"),
            ("period_to", "DATE NULL"),
            # the month the Ultrafine Cashflow's mail is of
            ("month_mode", "VARCHAR(20) NOT NULL DEFAULT 'current'"),
            ("month_value", "VARCHAR(7) NULL"),
            # what the Unaccounted / MRN / PO mail reads from the ERP
            ("erp_from", "DATE NULL"),
            ("po_organization", "VARCHAR(240) NULL"),
            # the fourth and fifth report ticks (the Creditors Reports)
            ("report_4", "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("report_5", "BOOLEAN NOT NULL DEFAULT TRUE"),
        ):
            if column not in schedule_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE `mail_schedule` ADD COLUMN `{column}` {definition}"))
                    if column == "app_key":
                        connection.execute(text("CREATE INDEX `ix_mail_schedule_app_key` ON `mail_schedule` (`app_key`)"))

    if "scheduled_report_mail_log" in existing_tables:
        log_columns = {column["name"] for column in inspector.get_columns("scheduled_report_mail_log")}
        if "plan_id" not in log_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE `scheduled_report_mail_log` ADD COLUMN `plan_id` INT NULL"))
                connection.execute(text(
                    "CREATE INDEX `ix_scheduled_report_mail_log_plan_id` ON `scheduled_report_mail_log` (`plan_id`)"
                ))

    # Kept additive because the IOCL monitor was exercised against the live
    # portal during development before its daily retry-cooldown field was
    # introduced. It is harmless on a fresh install and protects any early
    # deployment from a missing-column startup failure.
    if "iocl_balance_settings" in existing_tables:
        iocl_columns = {
            column["name"] for column in inspector.get_columns("iocl_balance_settings")
        }
        needs_iocl_sender_backfill = (
            "sender_email" not in iocl_columns
            or "sender_app_password_encrypted" not in iocl_columns
        )
        if "last_daily_attempt_at" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `last_daily_attempt_at` DATETIME NULL"
                    )
                )
        if "sender_user_id" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `sender_user_id` INT NULL"
                    )
                )
        if "sender_email" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `sender_email` VARCHAR(255) NULL"
                    )
                )
        if "sender_app_password_encrypted" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `sender_app_password_encrypted` TEXT NULL"
                    )
                )
        if "alert_repeat_hours" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `alert_repeat_hours` INT NOT NULL DEFAULT 30"
                    )
                )
        if "alert_repeat_minutes" not in iocl_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE `iocl_balance_settings` "
                        "ADD COLUMN `alert_repeat_minutes` INT NOT NULL DEFAULT 30"
                    )
                )
                # Administrators entered the old numeric value believing it
                # was minutes. Preserve that number unchanged: 30 becomes a
                # 30-minute reminder, not 1,800 minutes.
                connection.execute(
                    text(
                        "UPDATE `iocl_balance_settings` "
                        "SET `alert_repeat_minutes` = "
                        "GREATEST(1, LEAST(43200, `alert_repeat_hours`))"
                    )
                )
        if needs_iocl_sender_backfill:
            # One-time migration only: never repopulate a sender that an
            # administrator deliberately cleared after the schema upgrade.
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE `iocl_balance_settings` s "
                        "JOIN `email_settings` e ON e.user_id = s.sender_user_id "
                        "SET s.sender_email = e.sender_email, "
                        "s.sender_app_password_encrypted = e.app_password_encrypted "
                        "WHERE s.id = 1 AND s.sender_email IS NULL "
                        "AND e.is_deleted = FALSE AND e.sender_email IS NOT NULL "
                        "AND e.app_password_encrypted IS NOT NULL"
                    )
                )
                connection.execute(
                    text(
                        "UPDATE `iocl_balance_settings` s "
                        "JOIN `system_email_settings` e ON e.id = 1 "
                        "SET s.sender_email = e.sender_email, "
                        "s.sender_app_password_encrypted = e.app_password_encrypted "
                        "WHERE s.id = 1 AND s.sender_email IS NULL "
                        "AND e.is_deleted = FALSE AND e.sender_email IS NOT NULL "
                        "AND e.app_password_encrypted IS NOT NULL"
                    )
                )

    if "users" not in existing_tables:
        return

    inspector = inspect(engine)
    has_unique_email = any(
        constraint.get("column_names") == ["email"]
        for constraint in inspector.get_unique_constraints("users")
    )
    if has_unique_email:
        return

    with engine.begin() as connection:
        duplicate = connection.execute(
            text(
                "SELECT LOWER(email) AS normalized_email, COUNT(*) AS total "
                "FROM users GROUP BY LOWER(email) HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).first()
        if duplicate is not None:
            raise RuntimeError(
                "Cannot add the required unique user-email constraint because duplicate "
                f"accounts exist for {duplicate.normalized_email!r}. Resolve them without "
                "deleting history, then restart."
            )
        connection.execute(
            text("ALTER TABLE `users` ADD CONSTRAINT `uq_users_email` UNIQUE (`email`)")
        )


def _init_db_unlocked():
    """Create all tables (if missing) and seed initial data.

    `auth`/`system_mailer` are imported lazily here (rather than at module
    load) because they import models.py which imports this module —
    importing them eagerly at the top of database.py would create a
    circular import.
    """
    # Register every model on Base.metadata before create_all/migrations.
    # Importing shared models after migration would leave existing installs
    # without new shared columns such as users.is_deleted/is_active.
    from app import models as _shared_models  # noqa: F401
    from app.services.rdc_payables import models as _rdc_models  # noqa: F401
    from app.services.unaccounted import models as _unaccounted_models  # noqa: F401
    from app.services.trial_balance import models as _trial_balance_models  # noqa: F401
    from app.services.gstr2b import models as _gstr2b_models  # noqa: F401
    from app.services.iocl_reco import models as _iocl_reco_models  # noqa: F401
    from app.services.unapplied_receipts import models as _unapplied_receipts_models  # noqa: F401
    from app.services.ultrafine_balance_confirmation import models as _ultrafine_bc_models  # noqa: F401
    from app.services.ultrafine_payment_reminder import models as _ultrafine_pr_models  # noqa: F401
    from app.services.creditors_ageing import models as _creditors_ageing_models  # noqa: F401
    from app.services.trial_balance_formatter import models as _trial_balance_formatter_models  # noqa: F401
    from app.services.untagged_invoices import models as _untagged_invoices_models  # noqa: F401
    from app.services.debtors_mailer import models as _debtors_mailer_models  # noqa: F401
    from app.services.ultrafine_fse_reminder import models as _ultrafine_fse_reminder_models  # noqa: F401
    from app.services.ultrafine_cashflow import models as _ultrafine_cashflow_models  # noqa: F401
    from app.services.hsbc_tradepay import models as _hsbc_tradepay_models  # noqa: F401
    from app.services.sales_invoices import models as _sales_invoices_models  # noqa: F401
    from app.services.bank_reco import models as _bank_reco_models  # noqa: F401
    from app.services.rdc_balance_reminder import models as _balance_reminder_models  # noqa: F401

    _rename_debtors_mail_plan_table()
    Base.metadata.create_all(bind=engine)
    _apply_additive_schema_updates()

    from app import auth, system_mailer  # lazy import to avoid circular import
    from app.services.iocl_balance import monitor as iocl_monitor
    from app.services.invoice_booking_tracker import monitor as invoice_booking_monitor
    from app.models import BackgroundResourceSlot
    from app.permissions import seed_applications
    from app.services.rdc_payables import mapping_store as payables_mappings
    from app.services.unaccounted import mappings as unaccounted_mappings
    from app.services.trial_balance import mapping_store as trial_balance_mappings
    from app.services.creditors_ageing import mapping_store as creditors_ageing_mappings
    from app.services.trial_balance_formatter import mapping_store as trial_balance_formatter_mappings
    from app.services.ultrafine_cashflow import seed as ultrafine_cashflow_seed
    from app.services.bank_reco import banks as bank_reco_banks
    from app.services import mail_schedules, shared_mappings

    db = SessionLocal()
    try:
        auth.seed_initial_users(db)
        seed_applications(db)
        mail_schedules.migrate_all_legacy(db)
        system_mailer.seed_system_email(db)
        iocl_monitor.seed_settings(db)
        invoice_booking_monitor.seed_settings(db)
        # Add only legacy natural keys that have never existed. Existing and
        # soft-deleted mappings are intentionally left untouched so admin
        # edits/archives always take precedence over bundled seed data.
        payables_mappings.seed_missing_from_excel(db)
        unaccounted_mappings.seed_missing_from_json(db)
        trial_balance_mappings.seed_missing_from_excel(db)
        creditors_ageing_mappings.seed_missing_from_template(db)
        trial_balance_formatter_mappings.seed_missing_from_json(db)
        ultrafine_cashflow_seed.seed_missing_from_json(db)
        # one set of mappings for the AR applications and one for the AP applications (after the seeds above)
        shared_mappings.join_old_copies(db)
        bank_reco_banks.seed_missing(db)
        from app.services.bank_reco import statement_store as bank_reco_statements
        bank_reco_statements.repair_day_order(db)
        # A database-backed semaphore prevents separate worker processes from
        # multiplying the GST tool's own eight-connection Oracle pool. Slots
        # are never deleted; reducing the configured limit soft-deletes only
        # currently-free excess rows.
        for slot_number in range(1, config.ORACLE_GST_JOB_CONCURRENCY + 1):
            slot = db.query(BackgroundResourceSlot).filter(
                BackgroundResourceSlot.resource_key == "oracle-gst",
                BackgroundResourceSlot.slot_number == slot_number,
            ).first()
            if slot is None:
                db.add(
                    BackgroundResourceSlot(
                        resource_key="oracle-gst",
                        slot_number=slot_number,
                        is_deleted=False,
                    )
                )
            else:
                slot.is_deleted = False
        db.query(BackgroundResourceSlot).filter(
            BackgroundResourceSlot.resource_key == "oracle-gst",
            BackgroundResourceSlot.slot_number > config.ORACLE_GST_JOB_CONCURRENCY,
            BackgroundResourceSlot.job_id.is_(None),
            BackgroundResourceSlot.is_deleted.is_(False),
        ).update(
            {BackgroundResourceSlot.is_deleted: True},
            synchronize_session=False,
        )
        # The DMS allows one session per ID: DMS Invoice Downloader runs go one at a time.
        dms_slot = db.query(BackgroundResourceSlot).filter(
            BackgroundResourceSlot.resource_key == "dms-portal",
            BackgroundResourceSlot.slot_number == 1,
        ).first()
        if dms_slot is None:
            db.add(BackgroundResourceSlot(resource_key="dms-portal", slot_number=1, is_deleted=False))
        else:
            dms_slot.is_deleted = False
        db.commit()
    finally:
        db.close()


def init_db():
    """Initialize/upgrade once, serialized across all server processes."""
    lock_name = f"{config.MYSQL_DATABASE}:schema-init"
    # Use a raw connection outside SQLAlchemy's deliberately-small role pool
    # so the named lock never consumes application query capacity.
    lock_connection = pymysql.connect(
        host=config.MYSQL_HOST,
        port=config.MYSQL_PORT,
        user=config.MYSQL_USER,
        password=config.MYSQL_PASSWORD,
        database=config.MYSQL_DATABASE,
    )
    try:
        with lock_connection.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 60)", (lock_name,))
            acquired = cursor.fetchone()[0]
        if acquired != 1:
            raise RuntimeError("Could not acquire the MySQL schema-initialization lock")
        try:
            _init_db_unlocked()
        finally:
            with lock_connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
    finally:
        lock_connection.close()
