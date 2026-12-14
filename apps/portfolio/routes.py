"""Portfolio contact form — saves the message, then emails it to the site owner.

Ported from the old Flask backend. The form is submitted by htmx, which swaps the
returned HTML straight into the page, so every response here is HTML rather than JSON.
"""
import html
import logging
import re
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.portfolio.models import ContactSubmission
from core.config import settings
from core.database import get_db

logger = logging.getLogger("portfolio.contact")

router = APIRouter()

RESEND_URL = "https://api.resend.com/emails"
RATE_LIMIT = timedelta(hours=24)
EMAIL_PATTERN = re.compile(r"[^@\s<>,]+@[^@\s<>,]+\.[^@\s<>,]+")


def is_gibberish(text: str) -> bool:
    """Detect gibberish strings by checking vowel ratio and average word length."""
    clean = re.sub(r'[^a-zA-Z\s]', '', text)
    if not clean:
        return True

    words = clean.split()
    if not words:
        return True

    avg_word_length = sum(len(w) for w in words) / len(words)
    if avg_word_length > 12:
        return True

    vowels = sum(1 for c in clean.lower() if c in 'aeiou')
    total_alpha = sum(1 for c in clean if c.isalpha())
    if total_alpha > 0:
        vowel_ratio = vowels / total_alpha
        if vowel_ratio < 0.15:
            return True

    upper_in_middle = sum(
        1 for w in words
        for c in w[1:]
        if c.isupper()
    )
    if total_alpha > 5 and upper_in_middle / total_alpha > 0.3:
        return True

    return False


def is_suspicious_email(email: str) -> bool:
    """Detect suspicious email patterns like excessive dots in local part."""
    local_part = email.split('@')[0]
    dot_count = local_part.count('.')
    clean_local = local_part.replace('.', '')
    if len(clean_local) > 0 and dot_count / len(clean_local) > 0.3:
        return True
    return False


def bad_request(message: str) -> HTMLResponse:
    """The same 400 page the old backend returned."""
    return HTMLResponse(
        "<!doctype html>\n<html lang=en>\n<title>400 Bad Request</title>\n"
        f"<h1>Bad Request</h1>\n<p>{html.escape(message)}</p>\n",
        status_code=400,
    )


@router.post("/contact", response_class=HTMLResponse)
@router.post("/contact/", response_class=HTMLResponse, include_in_schema=False)
async def submit_contact_form(request: Request, db: AsyncSession = Depends(get_db)):
    form = await request.form()

    def field(key: str) -> str:
        value = form.get(key, "")
        # Postgres text can't hold NUL characters
        return value.replace("\x00", "").strip() if isinstance(value, str) else ""

    # Honeypot field (bots fill it, users don't)
    if form.get("website"):
        return HTMLResponse("Bot detected", status_code=400)

    first_name = field("firstName")
    last_name = field("lastName")
    email = field("email").lower()
    phone = field("phone")
    message = field("message")
    ip_address = request.client.host if request.client else "unknown"

    if not all([first_name, last_name, email, phone, message]):
        return bad_request("All fields (first name, last name, email, phone, message) are required.")

    if is_gibberish(first_name) or is_gibberish(last_name) or is_gibberish(message):
        return bad_request("Your submission was flagged as spam.")

    if is_suspicious_email(email):
        return bad_request("Your submission was flagged as spam.")

    name = f"{first_name} {last_name}"

    # One message per IP or email every 24 hours
    recent = await db.execute(
        select(ContactSubmission.id)
        .where(
            or_(ContactSubmission.ip_address == ip_address, ContactSubmission.email == email),
            ContactSubmission.created_at > datetime.utcnow() - RATE_LIMIT,
        )
        .limit(1)
    )
    if recent.first():
        return HTMLResponse(TOO_MANY_REQUESTS_HTML.format(name=html.escape(name)))

    submission = ContactSubmission(
        name=name,
        email=email,
        phone=phone,
        message=message,
        ip_address=ip_address,
    )
    db.add(submission)
    await db.commit()

    # The message is already saved, so a failed email must not show the visitor an error
    try:
        await send_notification(submission)
    except Exception:
        logger.exception(f"Failed to email contact submission {submission.id}")

    return HTMLResponse(THANK_YOU_HTML)


async def send_notification(submission: ContactSubmission) -> None:
    if not settings.RESEND_API_KEY or not settings.PORTFOLIO_CONTACT_EMAIL:
        logger.warning("Contact email skipped: RESEND_API_KEY or PORTFOLIO_CONTACT_EMAIL is not set")
        return

    payload = {
        "from": settings.PORTFOLIO_EMAIL_FROM,
        "to": [settings.PORTFOLIO_CONTACT_EMAIL],
        "subject": "New Contact Form Submission",
        "html": build_email_html(submission),
    }
    # Reply goes to the visitor. Skipped for a malformed address, which would make
    # Resend reject the whole email.
    if EMAIL_PATTERN.fullmatch(submission.email):
        payload["reply_to"] = submission.email

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            RESEND_URL,
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
            json=payload,
        )
        response.raise_for_status()


TOO_MANY_REQUESTS_HTML = """
            <section class="error-section">
                <div style="max-width: 600px; margin: auto; padding: 30px; background: #2a2a2a; border: 1px solid #ff4d4d; border-radius: 8px; text-align: center;">
                    <h2 style="color: #ff6b6b;">Too Many Requests</h2>
                    <p style="color: #cccccc;">You <strong>{name}</strong> have submitted the form already so take a break. Please wait 24 hours before trying again.</p>
                </div>
            </section>
            """

THANK_YOU_HTML = """
        <section id="contact" class="section contact-section">
            <div class="container text-center">
                <h2 class="contact-title mb-8 text-teal-400">Thank You!</h2>
                <p class="text-lg">Your message has been successfully submitted.</p>
            </div>
        </section>
"""


def build_email_html(submission: ContactSubmission) -> str:
    """Everything here was typed by a visitor, so it is all escaped."""
    name = html.escape(submission.name)
    email = html.escape(submission.email)
    phone = html.escape(submission.phone)
    message = html.escape(submission.message)
    ip_address = html.escape(submission.ip_address)
    submitted_at = submission.created_at.strftime("%B %d, %Y at %-I:%M %p UTC")
    return f"""
    <!DOCTYPE html>
    <html lang="en" >
    <head>
        <meta charset="UTF-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            background-color: #f5f8fa;
            color: #333;
            margin: 0;
            padding: 20px;
        }}
        .container {{
            background: #fff;
            max-width: 600px;
            margin: auto;
            border-radius: 8px;
            box-shadow: 0 4px 10px rgba(0,0,0,0.1);
            padding: 30px;
        }}
        h1 {{
            color: #0077cc;
            font-size: 24px;
            margin-bottom: 20px;
            border-bottom: 2px solid #0077cc;
            padding-bottom: 8px;
        }}
        p {{
            font-size: 16px;
            line-height: 1.5;
            margin: 12px 0;
        }}
        strong {{
            color: #004466;
        }}
        .footer {{
            font-size: 12px;
            color: #999;
            margin-top: 30px;
            text-align: center;
        }}
        </style>
    </head>
    <body>
        <div class="container">
        <h1>New Contact Form Submission</h1>

        <p><strong>Name:</strong> {name}</p>
        <p><strong>Email:</strong> {email}</p>
        <p><strong>Phone:</strong> {phone}</p>
        <p><strong>Message:</strong></p>
        <p style="background:#f0f4f8; padding:15px; border-radius:5px; white-space: pre-line;">{message}</p>
        <p><strong>IP Address:</strong> {ip_address}</p>
        <p><strong>Submitted At:</strong> {submitted_at}</p>

        <div class="footer">
            This message was sent from everscode.com contact form.
        </div>
        </div>
    </body>
    </html>
    """
