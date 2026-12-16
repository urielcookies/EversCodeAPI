import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import UUID

from core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EversVozUsage(Base):
    __tablename__ = "eversvoz_usage"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clerk_user_id = Column(String, unique=True, nullable=False)
    email = Column(String, unique=True, nullable=False)
    tier_type = Column(String, default="FREE_TIER", nullable=False)
    monthly_request_count = Column(Integer, default=0, nullable=False)
    total_request_count = Column(Integer, default=0, nullable=False)
    reset_monthly_requests_date = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class EversVozArchivedUser(Base):
    """Credits of a deleted account, restored if the same email signs up again."""

    __tablename__ = "eversvoz_archived_users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String, unique=True, nullable=False)
    phone = Column(String, nullable=True)
    tier_type = Column(String, default="FREE_TIER", nullable=False)
    monthly_request_count = Column(Integer, default=0, nullable=False)
    total_request_count = Column(Integer, default=0, nullable=False)
    reset_monthly_requests_date = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
