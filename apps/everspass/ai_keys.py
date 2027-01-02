"""
The AI keys that people save in their account, one each. They are encrypted, and only the server can read them.

The key for that is made from R2_SECRET_ACCESS_KEY: Cloudflare made it, so it's long and random, and without it
there are no photos either. When it's too short to be safe, everything about AI answers "not available". When it
changes, people have to paste their AI keys again.
"""

import logging
import os
import re
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from apps.everspass.models import AiKey, utcnow
from core.config import settings

logger = logging.getLogger("everspass.ai")

LOOKS_RIGHT = re.compile(r"sk-[A-Za-z0-9_-]{16,200}")
MIN_SECRET_BYTES = 32
NONCE_BYTES = 12


@dataclass(frozen=True)
class SavedKey:
    # Not in the printed form, so it can't end up in a log by accident
    key: str = field(repr=False)
    end: str
    company: str
    model: str


def _get_cipher() -> AESGCM | None:
    secret = settings.R2_SECRET_ACCESS_KEY.encode()
    if len(secret) < MIN_SECRET_BYTES:
        logger.error("R2_SECRET_ACCESS_KEY is shorter than %s characters, so AI is off", MIN_SECRET_BYTES)
        return None
    # Its own label, so this key is good for nothing else that this secret protects
    return AESGCM(HKDF(SHA256(), length=32, salt=None, info=b"everspass-ai-keys").derive(secret))


def is_available() -> bool:
    return _get_cipher() is not None


def _owner(account_id: str, company: str) -> bytes:
    """Goes into the encryption, so a row that is copied to another account can't be read there."""
    return f"everspass-ai-key:{company}:{account_id}".encode()


async def save(db: AsyncSession, account_id: str, key: str, company: str, model: str) -> SavedKey:
    """A new key replaces the old one."""
    cipher = _get_cipher()
    if cipher is None:
        raise RuntimeError("AI is not available")
    nonce = os.urandom(NONCE_BYTES)
    values = {
        "encrypted_key": nonce + cipher.encrypt(nonce, key.encode(), _owner(account_id, company)),
        "key_end": key[-4:],
        "company": company,
        "model": model,
        "updated_at": utcnow(),
    }
    row = insert(AiKey).values(account_id=account_id, **values)
    await db.execute(row.on_conflict_do_update(index_elements=[AiKey.account_id], set_=values))
    await db.commit()
    return SavedKey(key, values["key_end"], company, model)


async def load(db: AsyncSession, account_id: str) -> SavedKey | None:
    """None without a key, and for one that was saved with another secret: pasting it again repairs that."""
    cipher = _get_cipher()
    row = await db.get(AiKey, account_id)
    if cipher is None or row is None:
        return None
    nonce, encrypted = row.encrypted_key[:NONCE_BYTES], row.encrypted_key[NONCE_BYTES:]
    try:
        key = cipher.decrypt(nonce, encrypted, _owner(account_id, row.company)).decode()
    except (InvalidTag, ValueError):
        logger.error("A saved AI key can't be read with the current R2_SECRET_ACCESS_KEY")
        return None
    return SavedKey(key, row.key_end, row.company, row.model)


async def remove(db: AsyncSession, account_id: str) -> None:
    await db.execute(delete(AiKey).where(AiKey.account_id == account_id))
    await db.commit()
