"""RG Construction quote form — saves the request, then emails it to the business.

Called from the rg_construction Astro site's React form, so it takes and returns JSON.
"""
import html
import logging
import re
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.portfolio.routes import EMAIL_PATTERN, RESEND_URL, is_suspicious_email
from apps.rg_construction.models import QuoteRequest
from apps.rg_construction.schemas import QuoteRequestIn
from core.config import settings
from core.database import get_db

logger = logging.getLogger("rg_construction.quote")

router = APIRouter()

RATE_LIMIT_WINDOW = timedelta(hours=24)
# Looser than the portfolio's one-a-day: a contractor may send a few job quotes in one day
RATE_LIMIT_COUNT = 3
# Shorter messages ("Fix EIFS", "Parapet leak") don't have enough letters to judge, so they always pass
GIBBERISH_MIN_LETTERS = 25


def looks_like_gibberish(text: str) -> bool:
    """Keyboard-mash check for the message only.

    Looser than the portfolio's is_gibberish, which rejects real names ("Lynn", "Ng") and trade
    acronyms (EIFS): names aren't checked at all, and capital letters don't count against a message.
    """
    letters = re.sub(r"[^a-zA-Z]", "", text)
    if len(letters) < GIBBERISH_MIN_LETTERS:
        return False
    words = re.sub(r"[^a-zA-Z\s]", " ", text).split()
    if sum(len(word) for word in words) / len(words) > 15:
        return True
    vowels = sum(1 for char in letters.lower() if char in "aeiouy")
    return vowels / len(letters) < 0.15


@router.post("/quote")
async def submit_quote_request(body: QuoteRequestIn, request: Request, db: AsyncSession = Depends(get_db)):
    # Bots get a normal-looking success, so they don't learn to skip the honeypot
    if body.botcheck:
        return {"success": True}

    if looks_like_gibberish(body.message):
        raise HTTPException(status_code=400, detail="Your request was flagged as spam.")

    if body.email and (not EMAIL_PATTERN.fullmatch(body.email) or is_suspicious_email(body.email)):
        raise HTTPException(status_code=400, detail="Your request was flagged as spam.")

    ip_address = request.client.host if request.client else "unknown"

    recent_count = await db.scalar(
        select(func.count(QuoteRequest.id)).where(
            QuoteRequest.ip_address == ip_address,
            QuoteRequest.created_at > datetime.utcnow() - RATE_LIMIT_WINDOW,
        )
    )
    if recent_count and recent_count >= RATE_LIMIT_COUNT:
        raise HTTPException(status_code=429, detail="Too many requests. Please call or try again tomorrow.")

    quote = QuoteRequest(
        name=body.name,
        phone=body.phone,
        email=body.email.lower(),
        city=body.city,
        service=body.service,
        message=body.message,
        ip_address=ip_address,
    )
    db.add(quote)
    await db.commit()

    # The request is already saved, so a failed email must not show the visitor an error
    try:
        await send_notification(quote)
    except Exception:
        logger.exception(f"Failed to email quote request {quote.id}")

    return {"success": True}


async def send_notification(quote: QuoteRequest) -> None:
    if not settings.RESEND_API_KEY or not settings.RG_CONTACT_EMAIL:
        logger.warning("Quote email skipped: RESEND_API_KEY or RG_CONTACT_EMAIL is not set")
        return

    payload = {
        "from": settings.RG_EMAIL_FROM,
        "to": [settings.RG_CONTACT_EMAIL],
        "subject": f"New quote request from {quote.name}",
        "html": build_email_html(quote),
    }
    if quote.email:
        payload["reply_to"] = quote.email

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            RESEND_URL,
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
            json=payload,
        )
        response.raise_for_status()


def build_email_html(quote: QuoteRequest) -> str:
    """Everything here was typed by a visitor, so it is all escaped."""
    name = html.escape(quote.name)
    phone = html.escape(quote.phone)
    email = html.escape(quote.email)
    city = html.escape(quote.city) or "—"
    service = html.escape(quote.service) or "—"
    message = html.escape(quote.message)
    submitted_at = quote.created_at.strftime("%B %d, %Y at %-I:%M %p UTC")

    # Tap-to-call / tap-to-email when the visitor gave one
    phone_row = f'<p><strong>Phone:</strong> <a href="tel:{phone}">{phone}</a></p>' if phone else ""
    email_row = f'<p><strong>Email:</strong> <a href="mailto:{email}">{email}</a></p>' if email else ""

    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            background-color: #f4f5f7;
            color: #1f2328;
            margin: 0;
            padding: 20px;
        }}
        .container {{
            background: #fff;
            max-width: 600px;
            margin: auto;
            border-radius: 8px;
            border-top: 6px solid #c9a24a;
            box-shadow: 0 4px 10px rgba(0,0,0,0.08);
            padding: 30px;
        }}
        h1 {{
            color: #0f1b33;
            font-size: 22px;
            margin: 0 0 20px;
        }}
        p {{
            font-size: 16px;
            line-height: 1.5;
            margin: 10px 0;
        }}
        strong {{
            color: #0f1b33;
        }}
        a {{
            color: #0f1b33;
        }}
        .footer {{
            font-size: 12px;
            color: #888;
            margin-top: 30px;
            text-align: center;
        }}
        </style>
    </head>
    <body>
        <div class="container">
        <h1>New Quote Request</h1>

        <p><strong>Name:</strong> {name}</p>
        {phone_row}
        {email_row}
        <p><strong>City:</strong> {city}</p>
        <p><strong>Type of work:</strong> {service}</p>
        <p><strong>Message:</strong></p>
        <p style="background:#f4f5f7; padding:15px; border-radius:5px; white-space: pre-line;">{message}</p>
        <p><strong>Submitted At:</strong> {submitted_at}</p>

        <div class="footer">
            Sent from the RG Construction website quote form.
        </div>
        </div>
    </body>
    </html>
    """
