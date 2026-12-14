import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID

from core.database import Base


class ContactSubmission(Base):
    __tablename__ = "portfolio_contact_submissions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String, nullable=False)
    email = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    ip_address = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    # The 24-hour limit looks up recent submissions by IP or by email
    __table_args__ = (
        Index("ix_portfolio_contact_submissions_ip_created", "ip_address", "created_at"),
        Index("ix_portfolio_contact_submissions_email_created", "email", "created_at"),
    )
