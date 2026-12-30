from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, and_
from datetime import datetime, timedelta

CLEARANCE_KEYWORDS = ["clearance", "ts/sci", "top secret", "dod clearance", "secret clearance", "security clearance"]

def requires_clearance(description: str) -> bool:
    desc = description.lower()
    return any(kw in desc for kw in CLEARANCE_KEYWORDS)

from core.config import settings
from core.database import get_db
from apps.ever_apply.models import Job, JobMatch, User


def _is_eligible(user) -> bool:
    """Returns True if this user should receive an Apify fetch run."""
    if user.is_whitelisted or user.is_paid:
        return True
    trial_cutoff = datetime.utcnow() - timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)
    return user.created_at >= trial_cutoff


router = APIRouter()

# Admin routes are protected by a static API key, not Clerk JWT
api_key_header = APIKeyHeader(name="X-Admin-Key")


def verify_admin_key(key: str = Depends(api_key_header)):
    if key != settings.EVER_APPLY_ADMIN_KEY:
        raise HTTPException(status_code=403, detail="Invalid admin key")


# POST /admin/cleanup-jobs
# Deletes expired jobs that have not been saved or applied
@router.post("/cleanup-jobs", dependencies=[Depends(verify_admin_key)])
async def cleanup_jobs(db: AsyncSession = Depends(get_db)):
    # Find job IDs that are saved or applied — never delete these
    protected = await db.execute(
        select(JobMatch.job_id).where(
            JobMatch.status.in_(["saved", "applied"])
        )
    )
    protected_ids = {row[0] for row in protected.fetchall()}

    # Find expired job IDs that are safe to delete
    expired = await db.execute(
        select(Job.id).where(
            Job.expires_at < datetime.utcnow(),
            Job.id.not_in(protected_ids),
        )
    )
    expired_ids = [row[0] for row in expired.fetchall()]

    if not expired_ids:
        return {"deleted": 0}

    # Delete their matches first to satisfy the FK constraint
    await db.execute(delete(JobMatch).where(JobMatch.job_id.in_(expired_ids)))

    # Now delete the jobs
    result = await db.execute(delete(Job).where(Job.id.in_(expired_ids)))
    await db.commit()
    return {"deleted": result.rowcount}


# POST /admin/fetch-jobs
# Manually trigger a scrape + score run for all eligible users (per-user Apify call)
@router.post("/fetch-jobs", dependencies=[Depends(verify_admin_key)])
async def trigger_fetch(db: AsyncSession = Depends(get_db)):
    from apps.ever_apply.services.ghost_jobs import check_job, record_posting
    from apps.ever_apply.services.scraper import fetch_all_jobs
    from apps.ever_apply.services.scoring import build_resume_context, detected_work_type, score_match
    from apps.ever_apply.services.preferences import allows, build_search_plans, plan_max_rows, search_terms
    from apps.ever_apply.services.resume import ensure_related_titles

    # Fetch all users who have a parsed resume
    users_result = await db.execute(
        select(User).where(User.parsed_data.isnot(None))
    )
    users = users_result.scalars().all()
    if not users:
        return {"jobs_fetched": 0, "matches_created": 0, "reason": "no users with resumes"}

    total_jobs = 0
    matched = 0
    for user in users:
        if not user.scraping_enabled:
            continue
        if not _is_eligible(user):
            continue

        prefs = user.preferences or {}

        # Resumes parsed before related titles existed get them once, here — a failure
        # just means this run searches the resume titles alone
        try:
            user.parsed_data = await ensure_related_titles(user.parsed_data)
        except Exception:
            pass

        # User-specific search terms from their parsed titles, one query each
        terms = search_terms(user.parsed_data, prefs)

        # One search per location plus remote anywhere — split the budget between them
        # by weight rather than multiplying Apify spend
        plans = build_search_plans(prefs)

        # Each job keeps the arrangements allowed by the search that found it
        jobs = []
        for plan in plans:
            max_rows = plan_max_rows(plan, plans, settings.EVER_APPLY_INDEED_MAX_JOBS, len(terms))
            linkedin_rows = plan_max_rows(plan, plans, settings.EVER_APPLY_LINKEDIN_MAX_JOBS, len(terms))
            for term in terms:
                # Indeed + LinkedIn for this search
                fetched = await fetch_all_jobs(term, plan, max_rows, linkedin_rows)
                jobs += [(job_data, plan["allowed"]) for job_data in fetched]
        total_jobs += len(jobs)

        for job_data, allowed in jobs:
            if not job_data.get("source_url"):
                continue

            await record_posting(db, job_data)

            # Upsert job — skip if source_url already exists
            existing = await db.execute(
                select(Job).where(Job.source_url == job_data["source_url"])
            )
            job = existing.scalar_one_or_none()
            if not job:
                job = Job(**{k: v for k, v in job_data.items() if k != "raw_json"}, raw_json=job_data.get("raw_json"))
                db.add(job)
                await db.flush()

            summary = user.parsed_data.get("summary", "")
            resume_context = build_resume_context(user.parsed_data)
            description = job_data.get("description", "")
            if not summary or not description:
                continue

            # Remote type filter — only the arrangements this job's search keeps
            if not allows(job.remote_type, allowed):
                continue

            if prefs.get("exclude_clearance") and requires_clearance(description):
                continue

            # Skip if already matched by job ID
            existing_match = await db.execute(
                select(JobMatch).where(
                    and_(JobMatch.user_id == user.id, JobMatch.job_id == job.id)
                )
            )
            if existing_match.scalar_one_or_none() is not None:
                continue

            # Skip if already matched a job with same title + company (different URL)
            existing_title_match = await db.execute(
                select(JobMatch)
                .join(Job)
                .where(
                    and_(
                        JobMatch.user_id == user.id,
                        Job.title == job_data["title"],
                        Job.company == job_data["company"],
                    )
                )
            )
            if existing_title_match.scalar_one_or_none() is not None:
                continue

            result = await score_match(resume_context, description, user_preferences=prefs)
            score = result.get("score", 0)
            reason = result.get("reason", "")

            # No work type from the job board — take the one the scorer read from the
            # description, and drop the match if this job's search doesn't keep it
            if not job.remote_type and (detected := detected_work_type(result)):
                job.remote_type = detected
                if not allows(job.remote_type, allowed):
                    continue

            await check_job(db, job)
            db.add(JobMatch(user_id=user.id, job_id=job.id, score=score, reason=reason))
            matched += 1

    await db.commit()

    # One digest per user with alerts on — a failed send doesn't fail the fetch
    from apps.ever_apply.services.email_alerts import send_match_alerts
    emails_sent = 0
    for user in users:
        try:
            if await send_match_alerts(db, user):
                emails_sent += 1
        except Exception:
            pass

    return {"jobs_fetched": total_jobs, "matches_created": matched, "emails_sent": emails_sent}


# POST /admin/usage-report
# Send the daily usage report now, instead of waiting for 9pm MT
@router.post("/usage-report", dependencies=[Depends(verify_admin_key)])
async def trigger_usage_report(db: AsyncSession = Depends(get_db)):
    from apps.ever_apply.services.usage_report import send_usage_report

    sent = await send_usage_report(db)
    if not sent:
        raise HTTPException(status_code=400, detail="Set EVER_APPLY_REPORT_EMAIL and RESEND_API_KEY to send the report")
    return {"sent_to": settings.EVER_APPLY_REPORT_EMAIL}


# POST /admin/score-jobs
# Score existing DB jobs against all users — no Apify call
@router.post("/score-jobs", dependencies=[Depends(verify_admin_key)])
async def trigger_score(db: AsyncSession = Depends(get_db)):
    from apps.ever_apply.services.ghost_jobs import check_job
    from apps.ever_apply.services.scoring import build_resume_context, score_match
    from apps.ever_apply.services.preferences import existing_job_allowed

    users_result = await db.execute(
        select(User).where(User.parsed_data.isnot(None))
    )
    users = users_result.scalars().all()
    if not users:
        return {"jobs_scored": 0, "matches_created": 0, "reason": "no users with resumes"}

    jobs_result = await db.execute(select(Job).where(Job.description != ""))
    jobs = jobs_result.scalars().all()

    matched = 0
    scored = 0
    for user in users:
        if not user.scraping_enabled:
            continue
        if not _is_eligible(user):
            continue

        # Only fetch jobs not already matched for this user — avoids redundant DeepSeek calls
        already_matched = await db.execute(
            select(JobMatch.job_id).where(JobMatch.user_id == user.id)
        )
        matched_job_ids = {row[0] for row in already_matched.fetchall()}

        unscored_jobs = [j for j in jobs if j.id not in matched_job_ids]

        prefs = user.preferences or {}

        for job in unscored_jobs:
            # Skip jobs no search would keep: remote anywhere takes remote jobs, and each
            # location takes its own arrangements in its own city (city/state string match)
            if not existing_job_allowed(job.remote_type, job.location, prefs):
                continue

            summary = user.parsed_data.get("summary", "")
            resume_context = build_resume_context(user.parsed_data)
            if not summary or not job.description:
                continue

            if (user.preferences or {}).get("exclude_clearance") and requires_clearance(job.description):
                continue

            result = await score_match(resume_context, job.description, user_preferences=user.preferences or {})
            score = result.get("score", 0)
            reason = result.get("reason", "")
            scored += 1

            await check_job(db, job)
            db.add(JobMatch(user_id=user.id, job_id=job.id, score=score, reason=reason))
            matched += 1

    await db.commit()
    return {"jobs_scored": scored, "matches_created": matched}
