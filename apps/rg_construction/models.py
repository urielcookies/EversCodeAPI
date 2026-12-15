import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID

from core.database import Base


class QuoteRequest(Base):
    __tablename__ = "rg_construction_quote_requests"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String, nullable=False)
    # The visitor gives a phone, an email or both, so either one may be empty
    phone = Column(String, nullable=False, default="")
    email = Column(String, nullable=False, default="")
    city = Column(String, nullable=False, default="")
    service = Column(String, nullable=False, default="")
    message = Column(Text, nullable=False)
    ip_address = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    # The rate limit counts recent requests per IP
    __table_args__ = (Index("ix_rg_construction_quote_requests_ip_created", "ip_address", "created_at"),)
