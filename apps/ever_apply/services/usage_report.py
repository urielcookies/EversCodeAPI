"""Usage report — what EverApply spent since the last report, what's left, and what it did.

Sent to EVER_APPLY_REPORT_EMAIL on the days in EVER_APPLY_REPORT_DAYS (Fridays by
default) so a provider running dry never comes as a surprise. Apify reports spend only
per UTC day and DeepSeek only a balance, so each report saves a snapshot and the spend
shown is the change since the previous one — right for any schedule.
"""
import html
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from apps.ever_apply.models import Job, JobMatch, UsageSnapshot, User
from apps.ever_apply.services.email_alerts import _send

logger = logging.getLogger("ever_apply.usage_report")

MT = ZoneInfo("America/Denver")
WARN_AT = 0.8  # warn once 80% of the Apify limit is used
LOW_RUNWAY_DAYS = 14
# EVER_APPLY_DEEPSEEK_COST was estimated for 6000 scored jobs per user/month
DEEPSEEK_COST_PER_JOB = settings.EVER_APPLY_DEEPSEEK_COST / 6000


async def _apify_usage() -> dict:
    """Spend so far this billing cycle against the usage limit."""
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            "https://api.apify.com/v2/users/me/limits",
            params={"token": settings.APIFY_API_TOKEN},
        )
        response.raise_for_status()
    data = response.json()["data"]
    cycle = data["monthlyUsageCycle"]
    return {
        "used": data["current"]["monthlyUsageUsd"],
        "limit": data["limits"]["maxMonthlyUsageUsd"],
        "cycle_start": datetime.fromisoformat(cycle["startAt"].replace("Z", "+00:00")),
        "cycle_end": datetime.fromisoformat(cycle["endAt"].replace("Z", "+00:00")),
    }


async def _deepseek_balance() -> float:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"},
        )
        response.raise_for_status()
    infos = response.json().get("balance_infos") or []
    usd = next((i for i in infos if i.get("currency") == "USD"), infos[0] if infos else {})
    return float(usd.get("total_balance") or 0)


def _start_of_today_utc() -> datetime:
    """Midnight Mountain time today, as the naive UTC the database stores."""
    now_mt = datetime.now(MT)
    midnight_mt = now_mt.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight_mt.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


async def _activity_since(db: AsyncSession, since: datetime) -> dict:
    jobs_by_source = dict(
        (await db.execute(
            select(Job.source, func.count()).where(Job.created_at >= since).group_by(Job.source)
        )).all()
    )
    matches, top_score = (await db.execute(
        select(func.count(), func.max(JobMatch.score)).where(JobMatch.created_at >= since)
    )).one()
    week_matches = (await db.execute(
        select(func.count()).select_from(JobMatch).where(JobMatch.created_at >= datetime.utcnow() - timedelta(days=7))
    )).scalar()
    return {
        "jobs_by_source": jobs_by_source,
        "matches": matches,
        "top_score": top_score,
        "week_matches": week_matches,
    }


async def _users(db: AsyncSession) -> dict:
    users = (await db.execute(select(User))).scalars().all()
    trial_cutoff = datetime.utcnow() - timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)
    return {
        "total": len(users),
        "free": sum(u.is_whitelisted for u in users),
        "paying": sum(u.is_paid and not u.is_whitelisted for u in users),
        "trial": sum(not u.is_whitelisted and not u.is_paid and u.created_at >= trial_cutoff for u in users),
        "alerts_on": sum(u.email_alerts_enabled for u in users),
    }


async def build_report(db: AsyncSession) -> dict:
    """Gather the numbers and save today's snapshot. A provider that can't be reached
    shows as unavailable instead of failing the whole report."""
    previous = (await db.execute(
        select(UsageSnapshot).order_by(UsageSnapshot.created_at.desc()).limit(1)
    )).scalar_one_or_none()

    try:
        apify = await _apify_usage()
    except Exception:
        logger.exception("usage report: Apify usage unavailable")
        apify = None
    try:
        deepseek = await _deepseek_balance()
    except Exception:
        logger.exception("usage report: DeepSeek balance unavailable")
        deepseek = None

    # Everything covers the time since the last report, so the numbers stay right whether
    # it's sent daily or weekly. The first report ever covers today.
    since = previous.created_at if previous else _start_of_today_utc()
    activity = await _activity_since(db, since)
    report = {
        "apify": apify, "deepseek": deepseek, "activity": activity, "users": await _users(db),
        "since": since.replace(tzinfo=ZoneInfo("UTC")).astimezone(MT),
    }

    # Apify spent since the last report — a new billing cycle starts back at zero, so a
    # drop means a reset
    if apify and previous and previous.apify_cycle_usage_usd is not None:
        delta = apify["used"] - previous.apify_cycle_usage_usd
        report["apify_today"] = delta if delta >= 0 else apify["used"]
    else:
        report["apify_today"] = None

    # DeepSeek spent since the last report — a rising balance means a top-up, so fall
    # back to the estimate
    estimate = activity["matches"] * DEEPSEEK_COST_PER_JOB
    if deepseek is not None and previous and previous.deepseek_balance_usd is not None \
            and deepseek <= previous.deepseek_balance_usd:
        report["deepseek_today"] = previous.deepseek_balance_usd - deepseek
        report["deepseek_today_estimated"] = False
    else:
        report["deepseek_today"] = estimate
        report["deepseek_today_estimated"] = True

    # DeepSeek runway from the last 7 days of scoring, not one day that might be a weekend
    daily_burn = activity["week_matches"] * DEEPSEEK_COST_PER_JOB / 7
    report["deepseek_runway_days"] = int(deepseek / daily_burn) if deepseek is not None and daily_burn > 0 else None

    if apify:
        now = datetime.now(ZoneInfo("UTC"))
        elapsed = max((now - apify["cycle_start"]).total_seconds() / 86400, 1)
        length = (apify["cycle_end"] - apify["cycle_start"]).total_seconds() / 86400
        report["apify_projected"] = apify["used"] / elapsed * length
        report["apify_days_left"] = max((apify["cycle_end"] - now).days, 0)

    db.add(UsageSnapshot(
        apify_cycle_usage_usd=apify["used"] if apify else None,
        deepseek_balance_usd=deepseek,
    ))
    await db.commit()
    return report


def _warnings(r: dict) -> list[str]:
    warnings = []
    apify = r["apify"]
    if apify is None:
        warnings.append("Apify usage couldn't be checked — see the server logs.")
    elif apify["limit"]:
        if apify["used"] >= apify["limit"] * WARN_AT:
            warnings.append(f"Apify is at {apify['used'] / apify['limit']:.0%} of its ${apify['limit']:.0f} limit — searches stop at 100%.")
        elif r["apify_projected"] > apify["limit"]:
            warnings.append(f"At this pace Apify reaches ~${r['apify_projected']:.2f} this cycle, over the ${apify['limit']:.0f} limit.")
    if r["deepseek"] is None:
        warnings.append("DeepSeek balance couldn't be checked — see the server logs.")
    elif r["deepseek_runway_days"] is not None and r["deepseek_runway_days"] < LOW_RUNWAY_DAYS:
        warnings.append(f"DeepSeek has ~{r['deepseek_runway_days']} days left — scoring stops when it hits $0.")
    return warnings


def _lines(r: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """The report as (section, [(label, value)]) — rendered as both text and HTML."""
    money = lambda v: "n/a" if v is None else f"${v:.2f}"
    apify, a = r["apify"], r["activity"]
    sections = []

    if apify:
        sections.append(("Apify", [
            ("Spent since last report", money(r["apify_today"])),
            ("This cycle", f"{money(apify['used'])} of {money(apify['limit'])}"),
            ("Left", money(apify["limit"] - apify["used"])),
            ("Projected this cycle", money(r["apify_projected"])),
            ("Resets in", f"{r['apify_days_left']} days ({apify['cycle_end'].astimezone(MT):%b %d})"),
        ]))
    else:
        sections.append(("Apify", [("Status", "unavailable")]))

    deepseek_today = money(r["deepseek_today"]) + (" (est.)" if r["deepseek_today_estimated"] else "")
    runway = r["deepseek_runway_days"]
    sections.append(("DeepSeek", [
        ("Spent since last report", deepseek_today),
        ("Balance", money(r["deepseek"])),
        ("Runway", "n/a" if runway is None else f"~{runway} days"),
    ]))

    by_source = a["jobs_by_source"]
    sections.append((f"Activity since {r['since']:%a %b %d, %-I:%M %p} MT", [
        ("Jobs fetched", f"{sum(by_source.values())}" + (
            " (" + ", ".join(f"{k.capitalize()} {v}" for k, v in sorted(by_source.items())) + ")" if by_source else "")),
        ("New matches", str(a["matches"])),
        ("Top score", "—" if a["top_score"] is None else f"{round(a['top_score'])}"),
    ]))

    u = r["users"]
    sections.append(("Users", [
        ("Total", str(u["total"])),
        ("Free / paying / trial", f"{u['free']} / {u['paying']} / {u['trial']}"),
        ("Email alerts on", str(u["alerts_on"])),
    ]))
    return sections


def _subject(r: dict) -> str:
    flag = "⚠️ " if _warnings(r) else ""
    return f"{flag}EverApply usage · {datetime.now(MT):%b %d}"


def render_text(r: dict) -> str:
    out = [_subject(r), ""]
    for w in _warnings(r):
        out.append(f"! {w}")
    for title, rows in _lines(r):
        out.append("")
        out.append(title)
        out += [f"  {label}: {value}" for label, value in rows]
    return "\n".join(out)


def render_html(r: dict) -> str:
    e = html.escape
    warnings = "".join(
        f'<p style="background:#fff4e5;border-left:3px solid #e8a33d;padding:8px 12px;font-size:13px;color:#14201a;margin:0 0 8px;">{e(w)}</p>'
        for w in _warnings(r)
    )
    sections = ""
    for title, rows in _lines(r):
        cells = "".join(
            f'<tr><td style="padding:4px 0;font-size:13px;color:#56635b;">{e(label)}</td>'
            f'<td style="padding:4px 0;font-size:13px;color:#14201a;text-align:right;font-family:monospace;">{e(value)}</td></tr>'
            for label, value in rows
        )
        sections += (
            f'<h2 style="font-size:14px;color:#3a8c42;margin:18px 0 4px;">{e(title)}</h2>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{cells}</table>'
        )
    return (
        '<div style="background:#f4f7f2;padding:24px 12px;font-family:Arial,Helvetica,sans-serif;">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border-radius:12px;padding:24px;">'
        f'<h1 style="font-size:18px;color:#14201a;margin:0 0 12px;">{e(_subject(r))}</h1>'
        f'{warnings}{sections}'
        '</div></div>'
    )


async def send_usage_report(db: AsyncSession) -> bool:
    """Build and email the usage report. Returns False when it's not configured."""
    if not settings.EVER_APPLY_REPORT_EMAIL or not settings.RESEND_API_KEY:
        return False
    report = await build_report(db)
    await _send(settings.EVER_APPLY_REPORT_EMAIL, _subject(report), render_text(report), render_html(report))
    logger.info("send_usage_report: sent")
    return True
