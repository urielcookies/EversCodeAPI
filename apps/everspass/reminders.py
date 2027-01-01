"""Emails an account when one of its albums is about to be deleted, so they can keep it longer."""

import html
import logging
from datetime import timedelta

import httpx
from sqlalchemy import or_, select, update

from apps.everspass.auth import ACCOUNT_PREFIX
from apps.everspass.models import PhotoSession, utcnow
from apps.portfolio.routes import RESEND_URL
from core.config import settings
from core.database import AsyncSessionLocal

logger = logging.getLogger("everspass.reminders")

REMIND_BEFORE = timedelta(minutes=30)

TEXTS = {
    "en": {
        "subject": "{name} is about to be deleted",
        "title": "{name} will be deleted in less than 30 minutes",
        "body": "After that, all of its photos and videos are gone for good. If you still need them, open the album and reset it to 24 hours.",
        "button": "Open the album",
        "why": "You get this email because the album is in your EversPass account.",
    },
    "es": {
        "subject": "{name} está por borrarse",
        "title": "{name} se borrará en menos de 30 minutos",
        "body": "Después, todas sus fotos y videos se borran para siempre. Si todavía los necesitas, abre el álbum y reinícialo a 24 horas.",
        "button": "Abrir el álbum",
        "why": "Recibes este correo porque el álbum está en tu cuenta de EversPass.",
    },
}


def can_send() -> bool:
    return bool(settings.RESEND_API_KEY)


def build_email(session: PhotoSession) -> dict[str, str]:
    language = session.language if session.language in TEXTS else "en"
    texts = TEXTS[language]
    # People choose the name themselves, so it's escaped
    name = html.escape(session.name)
    # Opening the album changes nothing. Mail apps open links by themselves
    link = f"{settings.EVERSPASS_SITE_URL.rstrip('/')}/app/albums/photos/{session.id}"
    return {
        # A line break would end the subject early
        "subject": texts["subject"].format(name=" ".join(session.name.split())),
        "html": f"""<!DOCTYPE html>
<html lang="{language}">
<head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1" /></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f4f5f3;color:#1c211d;margin:0;padding:20px">
<div style="background:#fff;max-width:560px;margin:auto;border-radius:8px;border-top:6px solid #2f6b46;padding:28px;line-height:1.5">
<h1 style="font-size:21px;margin:0 0 12px">{texts["title"].format(name=name)}</h1>
<p style="margin:0 0 24px">{texts["body"]}</p>
<p style="margin:0 0 24px"><a href="{link}" style="background:#2f6b46;color:#fff;text-decoration:none;font-weight:600;padding:12px 20px;border-radius:6px;display:inline-block">{texts["button"]}</a></p>
<p style="font-size:12px;color:#7a837c;margin:0">{texts["why"]}</p>
</div>
</body>
</html>""",
    }


async def send_reminder(client: httpx.AsyncClient, session: PhotoSession) -> None:
    response = await client.post(
        RESEND_URL,
        headers={
            "Authorization": f"Bearer {settings.RESEND_API_KEY}",
            # When an answer gets lost and this is tried again, Resend doesn't send it twice
            "Idempotency-Key": f"everspass-{session.id}-{int(session.expires_at.timestamp())}",
        },
        json={"from": settings.EVERSPASS_ALBUM_EMAIL_FROM, "to": [session.owner_email], **build_email(session)},
    )
    response.raise_for_status()


async def remind_owners() -> None:
    if not can_send():
        return
    async with AsyncSessionLocal() as db, httpx.AsyncClient(timeout=15) as client:
        now = utcnow()
        ending = (
            PhotoSession.device_id.startswith(ACCOUNT_PREFIX, autoescape=True),
            PhotoSession.owner_email.is_not(None),
            PhotoSession.expires_at > now,
            PhotoSession.expires_at <= now + REMIND_BEFORE,
            # An album that was kept longer ends at another time, and gets a new email then
            or_(PhotoSession.reminded_for.is_(None), PhotoSession.reminded_for != PhotoSession.expires_at),
        )
        for session_id in (await db.scalars(select(PhotoSession.id).where(*ending))).all():
            # Written down before sending, so a restart in between never sends a second one
            session = await db.scalar(
                update(PhotoSession).where(PhotoSession.id == session_id, *ending)
                .values(reminded_for=PhotoSession.expires_at, updated_at=PhotoSession.updated_at)
                .returning(PhotoSession)
            )
            await db.commit()
            if session is None:
                continue
            try:
                await send_reminder(client, session)
            except Exception:
                logger.exception("Could not email the owner of album %s", session_id)
                await db.execute(
                    update(PhotoSession).where(PhotoSession.id == session_id)
                    .values(reminded_for=None, updated_at=PhotoSession.updated_at)
                )
                await db.commit()
