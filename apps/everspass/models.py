import secrets
import string
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint, false, text,
)

from core.database import Base

ID_ALPHABET = string.ascii_lowercase + string.digits


NEW_KEY = text("replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')")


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
    # Shared links carry one of these. Viewing only takes the ID
    editor_key = Column(String, nullable=False, server_default=NEW_KEY)
    owner_key = Column(String, nullable=False, server_default=NEW_KEY)
    # False for albums made before the keys existed
    is_protected = Column(Boolean, nullable=False, default=False, server_default=false())
    # Of the page it was made on, for emails. Empty for older albums
    language = Column(String(2))
    # Of the account it belongs to, from its login, for the email before the end. Gone together with the album
    owner_email = Column(String)
    # The end that its owner already got an email about
    reminded_for = Column(DateTime(timezone=True))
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
    # As shown on screen. Empty for photos added before these existed, and for formats that can't be read
    width = Column(Integer)
    height = Column(Integer)
    # When the owner pinned it to the cover, or empty
    pinned_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("session_id", "original_filename", name="uq_everspass_photos_session_filename"),)


class ProblemReport(Base):
    __tablename__ = "everspass_problem_reports"

    id = Column(String(15), primary_key=True, default=new_id)
    # Which part of the app
    area = Column(String, nullable=False, default="video", server_default="video")
    kind = Column(String, nullable=False)
    often = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    # Only when someone wants an answer
    email = Column(String, nullable=False, default="")
    device = Column(Text, nullable=False, default="")
    # For the daily limit, and emptied after a day
    address_hash = Column(String)
    browser_hash = Column(String)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)


class AiKey(Base):
    """The key of an account for an AI company. Only ai_keys.py can read it."""

    __tablename__ = "everspass_ai_keys"

    # The Clerk user ID, so there is only one key each
    account_id = Column(String, primary_key=True)
    encrypted_key = Column(LargeBinary, nullable=False)
    # The last 4 characters, to show which one it is
    key_end = Column(String(4), nullable=False)
    company = Column(String, nullable=False)
    model = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
