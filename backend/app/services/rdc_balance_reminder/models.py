"""The saved customer lists of the RDC Customer Balance Reminder: what was an Excel file of customer codes (with a Cc
column) in the desktop app is a named list of picks, shared by everyone who has the application."""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text
from sqlalchemy.dialects.mysql import LONGTEXT

from app.database import Base


class BalanceReminderList(Base):
    """One saved list. ``entries`` is the JSON of the picks (customers by code, or whole groups, each with its
    own Cc); soft-delete aware, and saving a deleted name again revives its row."""

    __tablename__ = "rdc_balance_reminder_lists"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), unique=True, nullable=False)
    entries = Column(Text().with_variant(LONGTEXT, "mysql"), nullable=False, default="[]")
    fixed_cc = Column(Text, nullable=False, default="")
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    is_deleted = Column(Boolean, default=False, nullable=False)
