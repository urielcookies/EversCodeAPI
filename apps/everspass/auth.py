"""
Who is asking, and what they may do with an album.

- Accounts prove who they are with their Clerk login.
- Guests prove it with a private key kept in their browser. Only its hash is stored, as the album's device_id.
- Shared links carry a key to one album. Without one, knowing an album's ID only allows viewing it.
"""

import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from enum import IntEnum

import httpx
from fastapi import Header, HTTPException
from jose import JWTError, jwt

from apps.everspass.models import PhotoSession
from core.config import settings

logger = logging.getLogger("everspass.auth")

# Albums made before the keys existed can still be used by anyone who knows an ID, so old links keep working.
# Albums last 24 hours, so this can be turned off a day after the website starts sending keys.
ACCEPT_OLD_ACCESS = False

# Accounts are identified by their Clerk user ID, guests by the hash of their key
ACCOUNT_PREFIX = "user_"
GUEST_PREFIX = "guest_"
MIN_GUEST_KEY_LENGTH = 32

JWKS_TTL = 3600
# A token with an unknown key refetches the keys, but not more often than this
JWKS_MIN_REFRESH = 60
# Login tokens last a minute, so clocks a little apart would refuse good ones
CLOCK_LEEWAY = 10

_keys: dict[str, dict] = {}
_keys_fetched_at = 0.0


class Access(IntEnum):
    VIEWER = 1
    EDITOR = 2
    # From an owner link: everything except deleting the album
    OWNER = 3
    # The account or browser that the album belongs to
    SELF = 4


def is_old(session: PhotoSession) -> bool:
    """Whether knowing the album's ID is still enough to do anything with it."""
    return ACCEPT_OLD_ACCESS and not session.is_protected


def get_guest_id(key: str) -> str:
    return GUEST_PREFIX + hashlib.sha256(key.encode()).hexdigest()


def _same(given: str | None, expected: str | None) -> bool:
    return bool(given and expected) and secrets.compare_digest(given.encode(), expected.encode())


@dataclass(frozen=True)
class Caller:
    account_id: str | None = None
    guest_id: str | None = None
    album_key: str | None = None
    # Only an address that the account has confirmed
    email: str | None = None

    @property
    def owner_id(self) -> str | None:
        """Whose albums to list, and who gets a new one."""
        return self.account_id or self.guest_id

    def proven_access(self, session: PhotoSession) -> Access:
        if session.device_id in (self.account_id, self.guest_id):
            return Access.SELF
        if _same(self.album_key, session.owner_key):
            return Access.OWNER
        if _same(self.album_key, session.editor_key):
            return Access.EDITOR
        return Access.VIEWER

    def can(self, access: Access, session: PhotoSession) -> bool:
        return is_old(session) or self.proven_access(session) >= access


async def _find_key(kid: str | None) -> dict | None:
    global _keys, _keys_fetched_at

    age = time.monotonic() - _keys_fetched_at
    if not _keys or age > JWKS_TTL or (kid not in _keys and age > JWKS_MIN_REFRESH):
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(settings.EVERSPASS_CLERK_JWKS_URL)
            response.raise_for_status()
        _keys = {key["kid"]: key for key in response.json()["keys"]}
        _keys_fetched_at = time.monotonic()

    return _keys.get(kid)


async def _get_account(token: str) -> tuple[str, str | None]:
    """The account's ID, and its address when the login carries one (Clerk → Sessions → Customize session token)."""
    if not settings.EVERSPASS_CLERK_JWKS_URL:
        logger.error("EVERSPASS_CLERK_JWKS_URL is not set, so logins cannot be checked")
        raise HTTPException(503, "Logins cannot be checked right now.")
    try:
        key = await _find_key(jwt.get_unverified_header(token).get("kid"))
        if key is None:
            raise HTTPException(401, "Unauthorized")
        payload = jwt.decode(
            token, key, algorithms=["RS256"], options={"leeway": CLOCK_LEEWAY, "require_exp": True, "require_sub": True}
        )
    except JWTError:
        raise HTTPException(401, "Unauthorized")
    except httpx.HTTPError:
        logger.exception("Could not fetch Clerk keys")
        raise HTTPException(503, "Logins cannot be checked right now.")

    account_id = payload["sub"]
    if not account_id.startswith(ACCOUNT_PREFIX):
        raise HTTPException(401, "Unauthorized")
    email = payload.get("email")
    is_confirmed = payload.get("email_verified") in (True, "true")
    return account_id, email if is_confirmed and isinstance(email, str) and "@" in email else None


async def get_caller(
    authorization: str | None = Header(default=None),
    x_guest_key: str | None = Header(default=None),
    x_album_key: str | None = Header(default=None),
) -> Caller:
    """A login or key that is sent but wrong is refused, never treated as nobody."""
    account_id = email = None
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Unauthorized")
        account_id, email = await _get_account(token.strip())

    guest_id = None
    if x_guest_key is not None:
        if len(x_guest_key) < MIN_GUEST_KEY_LENGTH:
            raise HTTPException(401, "Unauthorized")
        guest_id = get_guest_id(x_guest_key)

    return Caller(account_id, guest_id, x_album_key, email)
