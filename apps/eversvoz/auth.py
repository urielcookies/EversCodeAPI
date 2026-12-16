"""Login check for EversVoz, against its own Clerk application (separate from EverApply's)."""
import logging
import time

import httpx
from fastapi import Depends
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt

from core.config import settings

logger = logging.getLogger("eversvoz.auth")

security = HTTPBearer(auto_error=False)

JWKS_TTL = 3600
# A token with an unknown key refetches the keys, but not more often than this
JWKS_MIN_REFRESH = 60

_keys: dict[str, dict] = {}
_keys_fetched_at = 0.0


class ApiError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message


class EversVozRoute(APIRoute):
    """Sends errors as {"error": ...}, which the app reads, instead of FastAPI's {"detail": ...}."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except ApiError as error:
                return JSONResponse({"error": error.message}, status_code=error.status_code)
            except RequestValidationError:
                return JSONResponse({"error": "Solicitud no válida"}, status_code=400)

        return handle


async def find_key(kid: str | None) -> dict | None:
    global _keys, _keys_fetched_at

    age = time.monotonic() - _keys_fetched_at
    if not _keys or age > JWKS_TTL or (kid not in _keys and age > JWKS_MIN_REFRESH):
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(settings.EVERSVOZ_CLERK_JWKS_URL)
            response.raise_for_status()
        _keys = {key["kid"]: key for key in response.json()["keys"]}
        _keys_fetched_at = time.monotonic()

    return _keys.get(kid)


async def get_current_user(
    token: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict:
    """The verified Clerk token payload; "sub" is the Clerk user ID."""
    if not settings.EVERSVOZ_CLERK_JWKS_URL or token is None:
        raise ApiError(401, "Unauthorized")

    try:
        key = await find_key(jwt.get_unverified_header(token.credentials).get("kid"))
        if key is None:
            raise ApiError(401, "Unauthorized")
        payload = jwt.decode(token.credentials, key, algorithms=["RS256"])
    except JWTError:
        raise ApiError(401, "Unauthorized")
    except httpx.HTTPError:
        logger.exception("Could not fetch Clerk keys")
        raise ApiError(503, "Servicio no disponible. Intenta más tarde.")

    if not payload.get("sub"):
        raise ApiError(401, "Unauthorized")
    return payload


async def get_current_email(user: dict = Depends(get_current_user)) -> str:
    """The email in the Clerk token. Never taken from the request, or anyone could claim another user's credits."""
    email = (user.get("email") or "").strip().lower()
    if not email:
        logger.error("The Clerk session token has no email claim")
        raise ApiError(401, "Unauthorized")
    return email
