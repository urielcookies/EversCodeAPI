"""Email alerts — one digest of a user's new matches after each fetch run.

A match is emailed at most once (JobMatch.emailed_at), and only if it would show on the
dashboard: status "new", above the min match score, inside the salary filter. Titles,
companies and reasons come from scraped postings, so everything rendered into the HTML
is escaped.
"""
import html
import logging
from datetime import datetime
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import settings
from apps.ever_apply.models import JobMatch, MatchStatus, User
from apps.ever_apply.services.blocked_companies import blocked_keys, company_key

logger = logging.getLogger("ever_apply.email_alerts")

RESEND_URL = "https://api.resend.com/emails"
MAX_JOBS_PER_EMAIL = 20
# Mirrors the dashboard's salary slider ceiling — a max at the ceiling means "no max"
SALARY_MAX = 300000

WORK_TYPE_LABELS = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}
COMPANY_SIZE_LABELS = {"small": "Small company", "mid": "Mid-size company", "large": "Large company"}


def _passes_dashboard_filters(match: JobMatch, prefs: dict) -> bool:
    """The same score and salary filters the dashboard applies, so the email never
    shows a job the dashboard would hide."""
    if match.score < (prefs.get("min_match_score") or 0):
        return False

    salary_min = prefs.get("salary_min") or 0
    salary_max = prefs.get("salary_max") or SALARY_MAX
    if prefs.get("salary_enabled") and (salary_min > 0 or salary_max < SALARY_MAX):
        # The job's whole range has to fit inside the filter, as on the dashboard
        if match.job.salary_min is not None and match.job.salary_min < salary_min:
            return False
        if match.job.salary_max is not None and match.job.salary_max > salary_max:
            return False
    return True


def _safe_url(url: str) -> str | None:
    """Only http(s) links make it into the email — a scraped javascript: or data: URL
    would otherwise become a clickable link."""
    return url if urlparse(url or "").scheme in ("http", "https") else None


def _location_line(match: JobMatch) -> str:
    work_type = getattr(match.job.remote_type, "value", match.job.remote_type)
    parts = [match.job.location, WORK_TYPE_LABELS.get(work_type)]
    return " · ".join(p for p in parts if p)


def _applicants_label(applicants: int | None) -> str | None:
    if applicants is None:
        return None
    # 25 is LinkedIn's floor — it means 25 or fewer
    return "Under 25 applicants" if applicants <= 25 else f"{applicants} applicants"


def _company_line(match: JobMatch) -> str:
    parts = [match.job.company, COMPANY_SIZE_LABELS.get(match.job.company_size), _applicants_label(match.job.applicants)]
    return " · ".join(p for p in parts if p)


def _subject(count: int) -> str:
    return f"{count} new job match{'' if count == 1 else 'es'} · EverApply"


def _render_text(matches: list[JobMatch], total: int) -> str:
    lines = [_subject(total), ""]
    for m in matches:
        lines.append(f"{round(m.score)}  {m.job.title} — {_company_line(m)}")
        if _location_line(m):
            lines.append(f"    {_location_line(m)}")
        if m.reason:
            lines.append(f"    {m.reason}")
        if _safe_url(m.job.source_url):
            lines.append(f"    {m.job.source_url}")
        lines.append("")
    if total > len(matches):
        lines.append(f"+{total - len(matches)} more on your dashboard")
    lines.append(f"Dashboard: {settings.EVER_APPLY_APP_URL}/dashboard")
    lines.append(f"Turn off alerts: {settings.EVER_APPLY_APP_URL}/settings")
    return "\n".join(lines)


def _render_html(matches: list[JobMatch], total: int) -> str:
    e = html.escape
    rows = []
    for m in matches:
        url = _safe_url(m.job.source_url)
        link = f'<a href="{e(url)}" style="color:#3a8c42;font-weight:600;">Open posting</a>' if url else ""
        rows.append(
            '<tr><td style="padding:16px 0;border-bottom:1px solid #e3e8e0;">'
            '<table role="presentation" cellpadding="0" cellspacing="0"><tr>'
            f'<td valign="top" style="font-family:monospace;font-size:18px;font-weight:700;color:#3a8c42;padding-right:14px;">{round(m.score)}</td>'
            '<td valign="top">'
            f'<div style="font-size:15px;font-weight:600;color:#14201a;">{e(m.job.title)}</div>'
            f'<div style="font-size:13px;color:#56635b;">{e(_company_line(m))}</div>'
            f'<div style="font-size:12px;color:#56635b;margin-top:2px;">{e(_location_line(m))}</div>'
            f'<div style="font-size:13px;color:#14201a;margin:8px 0;">{e(m.reason or "")}</div>'
            f'{link}'
            '</td></tr></table></td></tr>'
        )

    more = (
        f'<p style="font-size:13px;color:#56635b;">+{total - len(matches)} more on your dashboard</p>'
        if total > len(matches) else ""
    )
    app = e(settings.EVER_APPLY_APP_URL)
    return (
        '<div style="background:#f4f7f2;padding:24px 12px;font-family:Arial,Helvetica,sans-serif;">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:12px;padding:24px;">'
        f'<h1 style="font-size:20px;color:#14201a;margin:0 0 4px;">{e(_subject(total))}</h1>'
        '<p style="font-size:13px;color:#56635b;margin:0 0 8px;">Fresh matches from your latest search, best first.</p>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}</table>'
        f'{more}'
        f'<p style="font-size:13px;margin-top:20px;"><a href="{app}/dashboard" style="color:#3a8c42;">View all on your dashboard</a>'
        f' · <a href="{app}/settings" style="color:#56635b;">Turn off alerts</a></p>'
        '</div></div>'
    )


async def _send(to: str, subject: str, text: str, html_body: str) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            RESEND_URL,
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
            json={
                "from": settings.EVER_APPLY_EMAIL_FROM,
                "to": [to],
                "subject": subject,
                "text": text,
                "html": html_body,
            },
        )
        response.raise_for_status()


async def send_match_alerts(db: AsyncSession, user: User) -> int:
    """Email this user their new, not-yet-emailed matches as one digest. Returns how
    many matches the email covered (0 = nothing sent).

    Matches are marked emailed only after Resend accepts the message, so a failed send
    is retried on the next run instead of being silently dropped.
    """
    if not settings.RESEND_API_KEY or not user.email_alerts_enabled:
        return 0

    result = await db.execute(
        select(JobMatch)
        .options(selectinload(JobMatch.job))
        .where(
            JobMatch.user_id == user.id,
            JobMatch.status == MatchStatus.NEW,
            JobMatch.emailed_at.is_(None),
        )
        .order_by(JobMatch.score.desc())
    )
    prefs = user.preferences or {}
    blocked = blocked_keys(prefs)
    matches = [
        m for m in result.scalars().all()
        if _passes_dashboard_filters(m, prefs)
        and company_key(m.job.company) not in blocked
        and (m.not_ghost or not m.job.ghost_reasons)
    ]
    if not matches:
        return 0

    shown = matches[:MAX_JOBS_PER_EMAIL]
    await _send(user.email, _subject(len(matches)), _render_text(shown, len(matches)), _render_html(shown, len(matches)))

    # Everything counted in the email is marked — the extras were announced as
    # "+N more on your dashboard", so they shouldn't come back in the next one
    now = datetime.utcnow()
    for m in matches:
        m.emailed_at = now
    await db.commit()
    logger.info(f"send_match_alerts: emailed user {user.id} {len(matches)} matches")
    return len(matches)
