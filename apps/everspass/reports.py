"""EversPass problem reports — saves the report, then emails it to the owner.

Anyone can send one, also without an account, so most of this keeps spam out:
a hidden field and a minimum time for bots, limits per person, and a daily cap on emails for everything else.
"""

import hashlib
import hmac
import html
import logging
import re
from datetime import timedelta
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from apps.everspass.models import ProblemReport, utcnow
from apps.portfolio.routes import EMAIL_PATTERN, RESEND_URL, is_suspicious_email
from apps.rg_construction.routes import looks_like_gibberish
from core.config import settings
from core.database import AsyncSessionLocal, get_db

logger = logging.getLogger("everspass.reports")

router = APIRouter()

WINDOW = timedelta(hours=24)
REPORTS_PER_PERSON = 3
# Everyone together. Past the first one reports are still saved, and past the second one they are refused
EMAILS_PER_DAY = 20
REPORTS_PER_DAY = 300
# Nobody answers the questions faster than this
MIN_SECONDS = 6
MIN_MESSAGE_LENGTH = 20
MAX_LINKS = 1
# Long enough to fix a problem
KEPT_FOR = timedelta(days=90)
LINK_PATTERN = re.compile(r"https?://|www\.|\[url|<a\s", re.IGNORECASE)

AREAS = {"albums": "Albums", "photo": "Photo editor", "video": "Video editor", "other": "Somewhere else"}

KINDS = {
    "add": "A clip or song can't be added",
    "play": "The video doesn't play well",
    "export": "Exporting didn't work",
    "color": "The colors look wrong",
    "sound": "The sound is wrong",
    "closed": "The page closed or froze",
    "load": "An album won't open",
    "upload": "Photos won't upload",
    "link": "A shared link doesn't work",
    "save": "Photos or edits weren't saved",
    "open": "A photo can't be opened",
    "slow": "It's slow",
    "login": "Logging in doesn't work",
    "look": "Something looks wrong",
    "other": "Something else",
}
OFTEN = {"once": "Once", "sometimes": "Sometimes", "always": "Every time"}


class ReportIn(BaseModel):
    # The app sent no area when only the video editor had this form
    area: Literal["albums", "photo", "video", "other"] = "video"
    kind: Literal[
        "add", "play", "export", "color", "sound", "closed", "load", "upload", "link", "save", "open", "slow", "login", "look", "other"
    ]
    often: Literal["once", "sometimes", "always"]
    message: str = Field(min_length=MIN_MESSAGE_LENGTH, max_length=2000)
    email: str = Field("", max_length=254)
    # Version, page, last steps, error and device. People see it before they send it
    device: str = Field("", max_length=5000)
    # How long the form was open
    seconds: float = Field(ge=0)
    # Hidden from people, and bots fill it in
    website: str = Field("", max_length=500)

    @field_validator("message", "email", "device", mode="before")
    @classmethod
    def clean(cls, value: object) -> object:
        # Postgres text can't hold NUL characters
        return value.replace("\x00", "").strip() if isinstance(value, str) else value


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _hide(value: str) -> str:
    """Enough to count reports from the same person, without keeping their address."""
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def is_spam(body: ReportIn) -> bool:
    if len(LINK_PATTERN.findall(body.message)) > MAX_LINKS or looks_like_gibberish(body.message):
        return True
    return bool(body.email) and (not EMAIL_PATTERN.fullmatch(body.email) or is_suspicious_email(body.email))


@router.post("/report-problem")
async def report_problem(
    body: ReportIn,
    request: Request,
    x_guest_key: str | None = Header(default=None, max_length=200),
    db: AsyncSession = Depends(get_db),
):
    # Bots get a normal-looking success, so they don't learn what gave them away
    if body.website or body.seconds < MIN_SECONDS:
        return {"success": True}
    if is_spam(body):
        return _error("spam", 400)

    address = _hide(request.client.host if request.client else "unknown")
    browser = _hide(x_guest_key) if x_guest_key else None
    since = utcnow() - WINDOW

    is_same_person = or_(ProblemReport.address_hash == address, ProblemReport.browser_hash == browser) if browser else ProblemReport.address_hash == address
    from_person = await db.scalar(select(func.count(ProblemReport.id)).where(is_same_person, ProblemReport.created_at > since))
    if (from_person or 0) >= REPORTS_PER_PERSON:
        return _error("limit", 429)

    today = await db.scalar(select(func.count(ProblemReport.id)).where(ProblemReport.created_at > since)) or 0
    if today >= REPORTS_PER_DAY:
        logger.warning("Refused a problem report: %s came in today", today)
        return _error("limit", 429)

    report = ProblemReport(
        area=body.area,
        kind=body.kind,
        often=body.often,
        message=body.message,
        email=body.email.lower(),
        device=body.device,
        address_hash=address,
        browser_hash=browser,
    )
    db.add(report)
    await db.commit()

    # The report is already saved, so a failed email must not show the visitor an error
    try:
        if today < EMAILS_PER_DAY:
            await send_report(report, is_last=today == EMAILS_PER_DAY - 1)
    except Exception:
        logger.exception("Failed to email problem report %s", report.id)

    return {"success": True}


async def send_report(report: ProblemReport, is_last: bool = False) -> None:
    if not settings.RESEND_API_KEY or not settings.EVERSPASS_REPORT_EMAIL:
        logger.warning("Report email skipped: RESEND_API_KEY or EVERSPASS_REPORT_EMAIL is not set")
        return

    payload = {
        "from": settings.EVERSPASS_EMAIL_FROM,
        "to": [settings.EVERSPASS_REPORT_EMAIL],
        "subject": f"EversPass problem in {AREAS[report.area]}: {KINDS[report.kind]}",
        "html": build_email_html(report, is_last),
    }
    if report.email:
        payload["reply_to"] = report.email

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(RESEND_URL, headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"}, json=payload)
        response.raise_for_status()


def build_email_html(report: ProblemReport, is_last: bool) -> str:
    """Everything here was typed by a visitor, so it is all escaped."""
    message = html.escape(report.message)
    device = html.escape(report.device) or "Not shared"
    email = html.escape(report.email)
    reply = f'<a href="mailto:{email}" style="color:#2f6b46">{email}</a>' if email else "No email, so there's no way to reply"
    sent_at = report.created_at.strftime("%B %d, %Y at %-I:%M %p UTC")
    last = (
        f"<p style='background:#fdf3d7;padding:12px;border-radius:6px'>This is report number {EMAILS_PER_DAY} today. "
        "The next ones are only saved in the admin, so your inbox doesn't fill up.</p>"
        if is_last
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1" /></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f4f5f3;color:#1c211d;margin:0;padding:20px">
<div style="background:#fff;max-width:600px;margin:auto;border-radius:8px;border-top:6px solid #2f6b46;padding:28px;line-height:1.5">
<h1 style="font-size:21px;margin:0 0 4px">{KINDS[report.kind]}</h1>
<p style="margin:0 0 20px;color:#5c665e">{AREAS[report.area]}. Happens: {OFTEN[report.often].lower()}</p>
{last}
<p style="white-space:pre-wrap;margin:0 0 20px">{message}</p>
<p style="margin:0 0 20px"><strong>Reply to:</strong> {reply}</p>
<p style="margin:0 0 6px"><strong>Details</strong></p>
<pre style="white-space:pre-wrap;background:#f4f5f3;padding:12px;border-radius:6px;font-size:13px;margin:0">{device}</pre>
<p style="font-size:12px;color:#7a837c;margin:20px 0 0">Sent {sent_at}</p>
</div>
</body>
</html>"""


async def clean_reports() -> None:
    """Deletes old reports. Who sent one only matters while the daily limits count it, so that goes after a day."""
    async with AsyncSessionLocal() as db:
        await db.execute(delete(ProblemReport).where(ProblemReport.created_at < utcnow() - KEPT_FOR))
        await db.execute(
            update(ProblemReport)
            .where(ProblemReport.created_at < utcnow() - WINDOW, ProblemReport.address_hash.is_not(None))
            .values(address_hash=None, browser_hash=None)
        )
        await db.commit()
