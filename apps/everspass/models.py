import secrets
import string
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from core.database import Base

ID_ALPHABET = string.ascii_lowercase + string.digits


def new_id() -> str:
    """Same shape as PocketBase IDs, so imported and new records look alike in shared links."""
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(15))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PhotoSession(Base):
    __tablename__ = "everspass_sessions"

    id = Column(String(15), primary_key=True, default=new_id)
    device_id = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    total_photos = Column(Integer, nullable=False, default=0)
    total_photos_bytes = Column(BigInteger, nullable=False, default=0)
    # Everything ever uploaded, even if deleted since. The storage limit uses total_photos_bytes instead
    quota_bytes_used = Column(BigInteger, nullable=False, default=0)
    short_code_viewer = Column(String, unique=True)
    short_code_editor = Column(String, unique=True)
    short_code_owner = Column(String, unique=True)
    full_url_viewer = Column(Text)
    full_url_editor = Column(Text)
    full_url_owner = Column(Text)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class Photo(Base):
    __tablename__ = "everspass_photos"

    id = Column(String(15), primary_key=True, default=new_id)
    session_id = Column(String(15), ForeignKey("everspass_sessions.id", ondelete="CASCADE"), nullable=False)
    original_filename = Column(String, nullable=False)
    size = Column(BigInteger, nullable=False)
    media_type = Column(String, nullable=False)
    likes = Column(Integer, nullable=False, default=0)
    file_key = Column(String, nullable=False)
    thumb_420_key = Column(String)
    thumb_800_key = Column(String)
    thumb_1200_key = Column(String)
    poster_key = Column(String)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("session_id", "original_filename", name="uq_everspass_photos_session_filename"),)
