"""Tables of the Sales Invoices app (soft deleted, like everything in the suite)."""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from app.database import Base


class SalesInvoiceCustomer(Base):
    """One ERP customer (account number + name), copied from the ERP so the page can suggest names while typing and
    so a name pattern can be turned into customer codes without a round trip. Refreshed once a day and on demand."""

    __tablename__ = "sales_invoice_customers"

    account_number = Column(String(30), primary_key=True)
    party_name = Column(String(360), nullable=False, index=True)
    status = Column(String(1), nullable=True)           # ERP account status: A = active, I = inactive
    synced_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)   # no longer in the ERP list


class SalesInvoiceCustomerSync(Base):
    """Singleton row, id=1: when the customer list was last copied from the ERP, and how it went."""

    __tablename__ = "sales_invoice_customer_sync"

    id = Column(Integer, primary_key=True)
    last_success_at = Column(DateTime, nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    customer_count = Column(Integer, default=0, nullable=False)
    last_error = Column(Text, nullable=True)
    running_since = Column(DateTime, nullable=True)      # set while a refresh is in progress (guards double starts)
    is_deleted = Column(Boolean, default=False, nullable=False)
