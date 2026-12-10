"""The bank list of the RDC Bank Reco Application (managed on the page by an administrator)."""

from datetime import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT

from app.database import Base


class BankRecoBank(Base):
    """One bank (one ERP cash GL account) the reconciliation can be run for.

    gl_code      the ERP cash GL account (e.g. 120109); the bank account is found from it in the ERP
    erp_account  optional: the ERP bank account number, when one GL account has several open bank accounts
    layout       which statement layout the bank's own file has (statements.LAYOUTS)
    is_active    only active banks are in a company-wide run; inactive ones are kept, not deleted
    """

    __tablename__ = "bank_reco_banks"
    __table_args__ = (UniqueConstraint("name", name="uq_bank_reco_banks_name"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False)
    gl_code = Column(String(40), nullable=True)
    erp_account = Column(String(80), nullable=True)
    layout = Column(String(20), nullable=False, default="generic")
    is_active = Column(Boolean, default=True, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)


class BankRecoStatement(Base):
    """One bank statement file that was uploaded for a bank (the file itself is not kept; its lines are).

    A bank's lines are kept for good, from every upload, and each report uses the lines of its own period. A line that
    is already stored (same date, narration, debit, credit and running balance) is not stored again: an upload only adds
    the lines the bank does not have yet. ``line_count`` is how many lines this upload added, ``already_stored_lines``
    how many of its lines were there already.
    """

    __tablename__ = "bank_reco_statements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    bank_id = Column(Integer, nullable=False, index=True)
    filename = Column(String(255), nullable=False)
    layout = Column(String(20), nullable=False, default="generic")
    account_number = Column(String(80), nullable=True)
    first_date = Column(Date, nullable=True)
    last_date = Column(Date, nullable=True)
    opening = Column(Numeric(18, 2), nullable=True)
    closing = Column(Numeric(18, 2), nullable=True)
    total_credits = Column(Numeric(18, 2), nullable=False, default=0)
    total_debits = Column(Numeric(18, 2), nullable=False, default=0)
    proves = Column(Boolean, nullable=False, default=True)
    proof_difference = Column(Numeric(18, 2), nullable=False, default=0)
    line_count = Column(Integer, nullable=False, default=0)  # lines this upload added (and still held)
    uploaded_lines = Column(Integer, nullable=False, default=0)
    already_stored_lines = Column(Integer, nullable=False, default=0)
    warnings_json = Column(Text, nullable=True)
    uploaded_by = Column(Integer, nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class BankRecoStatementLine(Base):
    """One line of a bank statement, kept so that any later period can be reconciled from it."""

    __tablename__ = "bank_reco_statement_lines"
    __table_args__ = (Index("ix_bank_reco_lines_bank_date", "bank_id", "line_date"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    statement_id = Column(Integer, nullable=False, index=True)
    bank_id = Column(Integer, nullable=False)
    line_no = Column(Integer, nullable=False)  # position in its statement, oldest first
    day_seq = Column(Integer, nullable=False, default=0)  # order within its day, across every upload of the bank
    line_date = Column(Date, nullable=False)
    line_time = Column(String(20), nullable=True)
    narration = Column(Text, nullable=True)
    reference = Column(String(255), nullable=True)
    debit = Column(Numeric(18, 2), nullable=False, default=0)
    credit = Column(Numeric(18, 2), nullable=False, default=0)
    balance = Column(Numeric(18, 2), nullable=True)


class BankRecoDashboard(Base):
    """The Dashboard of a finished run, kept so the page can show the last one (and offer its Excel) without a new run.

    ``rows_json`` is the page's row of every bank (figures, status, note...). Only the latest few are kept.
    """

    __tablename__ = "bank_reco_dashboards"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cutoff = Column(Date, nullable=False)
    from_date = Column(Date, nullable=True)
    rows_json = Column(Text, nullable=False)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class BankRecoDashboardDetail(Base):
    """The open items of every bank behind a stored Dashboard (the company-wide reconciliation workbook is rebuilt
    from them). Kept apart from the Dashboard row because it can be large: LONGTEXT on MySQL."""

    __tablename__ = "bank_reco_dashboard_details"

    dashboard_id = Column(Integer, primary_key=True, autoincrement=False)
    details_json = Column(Text().with_variant(LONGTEXT(), "mysql"), nullable=False)
