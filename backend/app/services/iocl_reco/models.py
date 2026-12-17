"""The card mapping of Ultrafine IOCL Reco: which location, vendor and vehicle type a fuel card belongs to.

The rows are the company's own data: they are entered or imported through the application and never kept in the
code. "Removing" one only flags it (app/soft_delete.py).
"""

import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, Integer, String

from app.database import Base


class IoclRecoCard(Base):
    __tablename__ = "iocl_reco_cards"

    id = Column(Integer, primary_key=True)
    card_no = Column(String(32), unique=True, index=True, nullable=False)
    vehicle_no = Column(String(64), nullable=False, default="")
    location = Column(String(120), nullable=False, default="")
    vendor_name = Column(String(180), nullable=False, default="")
    vehicle_type = Column(String(80), nullable=False, default="")
    # the date of the data this mapping came from: an import of older data does not replace it
    as_of = Column(Date, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)
    is_deleted = Column(Boolean, default=False, nullable=False)
