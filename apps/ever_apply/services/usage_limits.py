"""The two daily limits, the same for every user and reset at midnight MT.

AI_DAILY_LIMIT covers everything a user presses that calls DeepSeek. APIFY_DAILY_LIMIT
covers company contact lookups. Scheduled scraping and scoring count toward neither, so
running out never stops new jobs from coming in.
"""
from datetime import datetime, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from apps.ever_apply.models import User
from core.config import settings

MT = ZoneInfo("America/Denver")


def _is_new_day(last_reset: datetime | None) -> bool:
    if last_reset is None:
        return True
    # Stored as naive UTC
    return last_reset.replace(tzinfo=timezone.utc).astimezone(MT).date() < datetime.now(MT).date()


def _usage(used: int, limit: int) -> dict:
    return {"used": used, "limit": limit, "remaining": max(0, limit - used)}


def ai_usage(user: User) -> dict:
    used = 0 if _is_new_day(user.ai_tools_last_reset) else user.ai_tools_count
    return _usage(used, settings.AI_DAILY_LIMIT)


def contacts_usage(user: User) -> dict:
    used = 0 if _is_new_day(user.contact_lookups_last_reset) else user.contact_lookups_count
    return _usage(used, settings.APIFY_DAILY_LIMIT)


async def check_ai_limit(db: AsyncSession, user: User) -> None:
    """Refuse once today's AI uses are gone. Call count_ai_use after the DeepSeek call."""
    if _is_new_day(user.ai_tools_last_reset):
        user.ai_tools_count = 0
        user.ai_tools_last_reset = datetime.utcnow()
        await db.commit()
    if user.ai_tools_count >= settings.AI_DAILY_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit of {settings.AI_DAILY_LIMIT} AI uses reached. Resets at midnight MT.",
        )


def count_ai_use(user: User) -> None:
    """Add one AI use; the caller commits."""
    # Added in the database, so two calls finishing together both count
    user.ai_tools_count = User.ai_tools_count + 1


async def take_contact_lookup(db: AsyncSession, user: User) -> None:
    """Use up one contact lookup, or refuse. Taken before the lookup starts, since it runs
    for a minute or more and several could otherwise slip past the limit at once."""
    if _is_new_day(user.contact_lookups_last_reset):
        user.contact_lookups_count = 0
        user.contact_lookups_last_reset = datetime.utcnow()
        await db.commit()
    taken = await db.execute(
        update(User)
        .where(User.id == user.id, User.contact_lookups_count < settings.APIFY_DAILY_LIMIT)
        .values(contact_lookups_count=User.contact_lookups_count + 1)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if not taken.rowcount:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit of {settings.APIFY_DAILY_LIMIT} contact lookups reached. Resets at midnight MT.",
        )


async def give_back_contact_lookup(db: AsyncSession, user_id: UUID) -> None:
    """Undo take_contact_lookup when the lookup broke; the caller commits."""
    await db.execute(
        update(User)
        .where(User.id == user_id, User.contact_lookups_count > 0)
        .values(contact_lookups_count=User.contact_lookups_count - 1)
        .execution_options(synchronize_session=False)
    )
