"""Removes expired sessions. Separate from EverApply's scheduler, so its on/off switch does not affect this."""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from apps.everspass.models import PhotoSession, utcnow
from apps.everspass.reminders import remind_owners
from apps.everspass.reports import clean_reports
from apps.everspass.services import remove_session
from core.database import AsyncSessionLocal

logger = logging.getLogger("everspass.cleanup")


async def remove_expired_sessions() -> None:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(PhotoSession.id, PhotoSession.device_id).where(PhotoSession.expires_at < utcnow())
        )
        for session_id, device_id in rows.all():
            try:
                # Locked until it's gone, so nobody can keep an album that is already losing its files
                is_expired = await db.scalar(
                    select(PhotoSession.id)
                    .where(PhotoSession.id == session_id, PhotoSession.expires_at < utcnow())
                    .with_for_update()
                )
                if not is_expired:
                    await db.rollback()
                    continue
                await remove_session(db, session_id, device_id)
            except Exception:
                await db.rollback()
                logger.exception("Could not remove expired session %s", session_id)


scheduler = AsyncIOScheduler()
scheduler.add_job(remove_expired_sessions, "interval", minutes=5, id="everspass_cleanup")
scheduler.add_job(remind_owners, "interval", minutes=5, id="everspass_reminders")
scheduler.add_job(clean_reports, "interval", hours=1, id="everspass_clean_reports")
