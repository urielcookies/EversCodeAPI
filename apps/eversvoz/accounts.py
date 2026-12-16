"""EversVoz accounts and credits, ported from the Supabase calls in the app.

The app decides when credits reset and how many a user gets, because only it knows the
subscription status (Adapty). These routes store the result.
"""
import logging

import httpx
from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from apps.eversvoz.auth import ApiError, EversVozRoute, get_current_email, get_current_user
from apps.eversvoz.models import EversVozArchivedUser, EversVozUsage, utcnow
from core.config import settings
from core.database import get_db

logger = logging.getLogger("eversvoz.accounts")

router = APIRouter(route_class=EversVozRoute)

CLERK_API_URL = "https://api.clerk.com/v1"
ARCHIVED_FIELDS = (
    "tier_type",
    "monthly_request_count",
    "total_request_count",
    "reset_monthly_requests_date",
)


class UsageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    email: str
    tier_type: str
    monthly_request_count: int
    total_request_count: int
    reset_monthly_requests_date: AwareDatetime | None


class CountIn(BaseModel):
    """`reset_monthly_requests_date` is sent only when the month has ended: this use is then the first of the new one."""

    reset_monthly_requests_date: AwareDatetime | None = None


class ResetIn(BaseModel):
    reset_monthly_requests_date: AwareDatetime | None


async def update_usage(db: AsyncSession, clerk_user_id: str, values: dict) -> EversVozUsage:
    usage = await db.scalar(
        update(EversVozUsage)
        .where(EversVozUsage.clerk_user_id == clerk_user_id)
        .values(**values, updated_at=utcnow())
        .returning(EversVozUsage)
    )
    if usage is None:
        raise ApiError(404, "Usuario no encontrado")
    await db.commit()
    return usage


async def delete_clerk_user(clerk_user_id: str) -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.delete(
            f"{CLERK_API_URL}/users/{clerk_user_id}",
            headers={"Authorization": f"Bearer {settings.EVERSVOZ_CLERK_SECRET_KEY}"},
        )
    # 404: already deleted, for example when an earlier attempt failed halfway
    if response.status_code != 404:
        response.raise_for_status()


@router.get("/me", response_model=UsageRead)
async def get_usage(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    usage = await db.scalar(select(EversVozUsage).where(EversVozUsage.clerk_user_id == user["sub"]))
    if usage is None:
        raise ApiError(404, "Usuario no encontrado")
    return usage


@router.post("/me", response_model=UsageRead)
async def finish_signup(
    user: dict = Depends(get_current_user),
    email: str = Depends(get_current_email),
    db: AsyncSession = Depends(get_db),
):
    """Create the credits row, or restore the credits of an account deleted earlier. Safe to call again."""
    archived = await db.scalar(
        delete(EversVozArchivedUser)
        .where(EversVozArchivedUser.email == email)
        .returning(EversVozArchivedUser)
    )
    restored = {field: getattr(archived, field) for field in ARCHIVED_FIELDS} if archived else {}

    # The email can already have a row under an older Clerk ID, and then keeps its credits
    await db.execute(
        insert(EversVozUsage)
        .values(clerk_user_id=user["sub"], email=email, **restored)
        .on_conflict_do_nothing()
    )
    usage = await db.scalar(
        select(EversVozUsage)
        .where(or_(EversVozUsage.email == email, EversVozUsage.clerk_user_id == user["sub"]))
        .order_by((EversVozUsage.clerk_user_id == user["sub"]).desc())
        .limit(1)
    )
    usage.clerk_user_id = user["sub"]
    await db.commit()
    return usage


@router.post("/me/count", response_model=UsageRead)
async def count_request(
    body: CountIn,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    values = {
        "monthly_request_count": EversVozUsage.monthly_request_count + 1,
        "total_request_count": EversVozUsage.total_request_count + 1,
    }
    if body.reset_monthly_requests_date:
        values["monthly_request_count"] = 1
        values["reset_monthly_requests_date"] = body.reset_monthly_requests_date
    return await update_usage(db, user["sub"], values)


@router.post("/me/reset", response_model=UsageRead)
async def reset_credits(
    body: ResetIn,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    values: dict = {"monthly_request_count": 0}
    if body.reset_monthly_requests_date:
        values["reset_monthly_requests_date"] = body.reset_monthly_requests_date
    return await update_usage(db, user["sub"], values)


@router.delete("/me", status_code=204)
async def delete_account(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    usage = await db.scalar(
        delete(EversVozUsage).where(EversVozUsage.clerk_user_id == user["sub"]).returning(EversVozUsage)
    )
    if usage:
        values = {field: getattr(usage, field) for field in ARCHIVED_FIELDS}
        await db.execute(
            insert(EversVozArchivedUser)
            .values(email=usage.email, **values)
            .on_conflict_do_update(index_elements=["email"], set_={**values, "created_at": utcnow()})
        )

    # Saved only once the login is gone, so a failure here leaves the account as it was
    try:
        await delete_clerk_user(user["sub"])
    except httpx.HTTPError:
        logger.exception("Could not delete the Clerk user")
        await db.rollback()
        raise ApiError(503, "Servicio no disponible. Intenta más tarde.")

    await db.commit()
    return Response(status_code=204)
