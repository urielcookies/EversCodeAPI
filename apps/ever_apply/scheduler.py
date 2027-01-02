import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from core.config import settings

logger = logging.getLogger("ever_apply.scheduler")

scheduler = AsyncIOScheduler()

CLEARANCE_KEYWORDS = ["clearance", "ts/sci", "top secret", "dod clearance", "secret clearance", "security clearance"]


def _requires_clearance(description: str) -> bool:
    desc = description.lower()
    return any(kw in desc for kw in CLEARANCE_KEYWORDS)


# Titles that are never software roles — skipped before scoring so they don't use a
# DeepSeek call or a dashboard slot
TITLE_EXCLUDE_KEYWORDS = [
    "analyst", "technician", "cnc", "machinist", "process engineer",
    "program manager", "project manager", "product manager",
]


def _excluded_title(title: str) -> bool:
    title = (title or "").lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", title) for kw in TITLE_EXCLUDE_KEYWORDS)


def _is_eligible(user) -> bool:
    """Returns True if this user should receive an Apify fetch run."""
    if user.is_whitelisted or user.is_paid:
        return True
    trial_cutoff = datetime.utcnow() - timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)
    return user.created_at >= trial_cutoff


# How long a job stays in Saved, and how long an applied job keeps its resume, contacts and scraped copy
DECIDED_KEPT_FOR = timedelta(days=30)

# What Job's properties read from raw_json, so an old applied job still shows its details
RAW_KEYS_KEPT = ["companyEmployeesCount", "companyNumEmployees", "applicantsCount", "companyWebsite", "companyLinks"]


async def clear_old_matches(db) -> tuple[int, int, list[str]]:
    """Delete matches saved over 30 days ago, and trim ones applied to that long ago down to
    the job itself. Returns how many of each, and the ATS resume files left to delete."""
    from sqlalchemy import Text, and_, case, cast, delete, exists, func, select, update
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from apps.ever_apply.models import ContactLookup, Job, JobMatch

    cutoff = datetime.utcnow() - DECIDED_KEPT_FOR

    saved = (await db.execute(
        delete(JobMatch)
        .where(JobMatch.status == "saved", JobMatch.status_changed_at < cutoff)
        .returning(JobMatch.ats_resume_url)
        .execution_options(synchronize_session=False)
    )).scalars().all()

    old_applied = and_(JobMatch.status == "applied", JobMatch.status_changed_at < cutoff)
    # A resume or search made later gets its own 30 days
    resumes = (await db.execute(
        select(JobMatch.id, JobMatch.ats_resume_url).where(
            old_applied,
            JobMatch.ats_resume_url.isnot(None),
            func.coalesce(JobMatch.ats_resume_generated_at, JobMatch.status_changed_at) < cutoff,
        )
    )).all()
    await db.execute(
        update(JobMatch)
        .where(JobMatch.id.in_([match_id for match_id, _ in resumes]))
        .values(ats_resume_url=None, ats_resume_generated_at=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        delete(ContactLookup)
        .where(
            ContactLookup.match_id.in_(select(JobMatch.id).where(old_applied)),
            func.coalesce(ContactLookup.started_at, ContactLookup.created_at) < cutoff,
        )
        .execution_options(synchronize_session=False)
    )

    # Jobs are shared, so the scraped copy only goes once nobody has a newer match with it
    jobs = (await db.execute(
        select(Job).where(
            exists().where(JobMatch.job_id == Job.id, old_applied),
            ~exists().where(JobMatch.job_id == Job.id, ~old_applied),
            # Only ones with something left to trim. Postgres can't subtract keys from a non-object
            case(
                (func.jsonb_typeof(Job.raw_json) == "object", Job.raw_json.op("-")(cast(RAW_KEYS_KEPT, ARRAY(Text)))),
                else_=cast({}, JSONB),
            ) != cast({}, JSONB),
        )
    )).scalars().all()
    for job in jobs:
        job.raw_json = {key: job.raw_json[key] for key in RAW_KEYS_KEPT if key in job.raw_json}

    await db.commit()
    return len(saved), len(jobs), [url for url in saved if url] + [url for _, url in resumes]


async def cleanup_job():
    """Delete expired jobs that haven't been saved or applied, and clean up any ATS resume files from R2."""
    from core.database import AsyncSessionLocal
    from sqlalchemy import select, delete
    from datetime import datetime
    from apps.ever_apply.models import Job, JobMatch
    from apps.ever_apply.services.ats_resume import delete_ats_resume

    # First, so a job that just left Saved is deleted below in the same run
    try:
        async with AsyncSessionLocal() as db:
            old_saved, trimmed, old_urls = await clear_old_matches(db)
        for url in old_urls:
            try:
                await delete_ats_resume(url)
            except Exception:
                logger.warning(f"cleanup_job: failed to delete ATS resume from R2: {url}")
        logger.info(f"cleanup_job: removed {old_saved} old saved matches, trimmed {trimmed} old applied jobs")
    except Exception:
        logger.exception("cleanup_job: clearing old saved and applied matches failed")

    try:
        async with AsyncSessionLocal() as db:
            protected = await db.execute(
                select(JobMatch.job_id).where(
                    JobMatch.status.in_(["saved", "applied"])
                )
            )
            protected_ids = {row[0] for row in protected.fetchall()}

            expired = await db.execute(
                select(Job.id).where(
                    Job.expires_at < datetime.utcnow(),
                    Job.id.not_in(protected_ids),
                )
            )
            expired_ids = [row[0] for row in expired.fetchall()]

            if expired_ids:
                # Collect ATS resume URLs to delete from R2 after DB cleanup
                ats_result = await db.execute(
                    select(JobMatch.ats_resume_url).where(
                        JobMatch.job_id.in_(expired_ids),
                        JobMatch.ats_resume_url.isnot(None),
                    )
                )
                ats_urls = [row[0] for row in ats_result.fetchall()]

                await db.execute(delete(JobMatch).where(JobMatch.job_id.in_(expired_ids)))
                result = await db.execute(delete(Job).where(Job.id.in_(expired_ids)))
                await db.commit()

                for url in ats_urls:
                    try:
                        await delete_ats_resume(url)
                    except Exception:
                        logger.warning(f"cleanup_job: failed to delete ATS resume from R2: {url}")

                logger.info(f"cleanup_job: deleted {result.rowcount} expired jobs, {len(ats_urls)} ATS resumes")
            else:
                logger.info("cleanup_job: nothing to delete")
    except Exception:
        logger.exception("cleanup_job failed")

    # On its own, so a problem above doesn't keep the posting history growing
    from apps.ever_apply.services.ghost_jobs import delete_old_postings
    try:
        async with AsyncSessionLocal() as db:
            logger.info(f"cleanup_job: deleted {await delete_old_postings(db)} old postings")
    except Exception:
        logger.exception("cleanup_job: deleting old postings failed")

    # Dashboard contacts go with their match; these are Apply Kit ones a browser never collected
    from apps.ever_apply.services.company_contacts import delete_uncollected_lookups
    try:
        async with AsyncSessionLocal() as db:
            logger.info(f"cleanup_job: deleted {await delete_uncollected_lookups(db)} uncollected contact lookups")
    except Exception:
        logger.exception("cleanup_job: deleting uncollected contact lookups failed")


async def usage_report_job():
    """Email the spend/balance report — a no-op until EVER_APPLY_REPORT_EMAIL is set."""
    from core.database import AsyncSessionLocal
    from apps.ever_apply.services.usage_report import send_usage_report

    try:
        async with AsyncSessionLocal() as db:
            await send_usage_report(db)
    except Exception:
        logger.exception("usage_report_job failed")


def _fetch_window() -> tuple[int, bool]:
    """How far back this run looks, in seconds, and whether it searches Indeed.

    Each run looks back to the previous scheduled fetch, so jobs are only paid for once —
    6am reaches back to 6pm the night before, and Monday 6am to Friday 6pm. The buffer
    covers postings that land while the previous run is still going.

    Indeed only filters by whole days, so its later runs re-bought the same jobs; it runs
    once, on the first fetch of the day.
    """
    now = datetime.now(ZoneInfo(MT))
    previous = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    while previous.weekday() >= 5 or previous.hour not in FETCH_HOURS:
        previous -= timedelta(hours=1)
    window = now - previous + FETCH_WINDOW_BUFFER
    return int(window.total_seconds()), now.hour == FETCH_HOURS[0]


async def fetch_and_score():
    """Fetch new jobs from Indeed and score them — one Apify call per eligible user."""
    from core.database import AsyncSessionLocal
    from sqlalchemy import select, and_
    from sqlalchemy.dialects.postgresql import insert
    from apps.ever_apply.models import Job, JobMatch, User
    from apps.ever_apply.services.blocked_companies import blocked_keys, company_key
    from apps.ever_apply.services.ghost_jobs import check_job, record_posting
    from apps.ever_apply.services.scraper import fetch_all_jobs
    from apps.ever_apply.services.scoring import build_resume_context, detected_work_type, score_match
    from apps.ever_apply.services.preferences import allows, build_search_plans, plan_max_rows, search_terms
    from apps.ever_apply.services.resume import ensure_related_titles

    posted_within_seconds, include_indeed = _fetch_window()
    logger.info(f"fetch_and_score: starting — window={posted_within_seconds // 60}m, indeed={include_indeed}")
    try:
        async with AsyncSessionLocal() as db:
            users_result = await db.execute(
                select(User).where(User.parsed_data.isnot(None))
            )
            users = users_result.scalars().all()
            if not users:
                logger.info("fetch_and_score: no users with resumes, skipping Apify call")
                return

            total_jobs = 0
            matched = 0
            for user in users:
                if not user.scraping_enabled:
                    logger.info(f"fetch_and_score: skipping user {user.id} — scraping disabled")
                    continue
                if not _is_eligible(user):
                    logger.info(f"fetch_and_score: skipping user {user.id} — trial expired")
                    continue

                prefs = user.preferences or {}

                # Resumes parsed before related titles existed get them once, here —
                # a failure just means this run searches the resume titles alone
                try:
                    user.parsed_data = await ensure_related_titles(user.parsed_data)
                except Exception:
                    logger.exception(f"fetch_and_score: related titles failed for user {user.id}")

                # User-specific search terms from their parsed titles, one query each
                terms = search_terms(user.parsed_data, prefs)

                # One search per location plus remote anywhere — split the budget between
                # them by weight rather than multiplying Apify spend
                plans = build_search_plans(prefs)

                # Each job keeps the arrangements allowed by the search that found it
                jobs = []
                for plan in plans:
                    max_rows = plan_max_rows(plan, plans, settings.EVER_APPLY_INDEED_MAX_JOBS, len(terms))
                    linkedin_rows = plan_max_rows(plan, plans, settings.EVER_APPLY_LINKEDIN_MAX_JOBS, len(terms))
                    for term in terms:
                        logger.info(f"fetch_and_score: fetching for user {user.id} — term={term!r}, plan={plan}, max_rows={max_rows}, linkedin_rows={linkedin_rows}")
                        # Indeed + LinkedIn for this search
                        fetched = await fetch_all_jobs(
                            term,
                            plan,
                            max_rows,
                            linkedin_rows,
                            posted_within_seconds=posted_within_seconds,
                            include_indeed=include_indeed,
                        )
                        jobs += [(job_data, plan["allowed"]) for job_data in fetched]
                total_jobs += len(jobs)

                # The actors can't leave a company out, so blocked ones are paid for and
                # dropped here. The count shows whether that cost is worth chasing
                blocked = blocked_keys(prefs)
                if blocked:
                    kept = [item for item in jobs if company_key(item[0].get("company")) not in blocked]
                    logger.info(f"fetch_and_score: dropped {len(jobs) - len(kept)} of {len(jobs)} jobs from blocked companies for user {user.id}")
                    jobs = kept

                for job_data, allowed in jobs:
                    if not job_data.get("source_url"):
                        continue

                    await record_posting(db, job_data)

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

                    # Clearance filter
                    if prefs.get("exclude_clearance") and _requires_clearance(description):
                        continue

                    if _excluded_title(job_data["title"]):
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
                    # Another run may have matched this job meanwhile, and that one stands
                    added = await db.execute(
                        insert(JobMatch)
                        .values(user_id=user.id, job_id=job.id, score=score, reason=reason)
                        .on_conflict_do_nothing(constraint="uq_everapply_jobmatches_user_job")
                    )
                    matched += added.rowcount

            await db.commit()
            logger.info(f"fetch_and_score: done — {total_jobs} jobs fetched, {matched} new matches created")

            # One digest per user with alerts on. A failed send never fails the run —
            # those matches stay unemailed and go out with the next one.
            from apps.ever_apply.services.email_alerts import send_match_alerts
            for user in users:
                try:
                    await send_match_alerts(db, user)
                except Exception:
                    logger.exception(f"fetch_and_score: email alert failed for user {user.id}")
    except Exception:
        logger.exception("fetch_and_score failed")


MT = "America/Denver"
FETCH_HOURS = (6, 10, 14, 18)
FETCH_WINDOW_BUFFER = timedelta(minutes=30)

# Jobs expire 24h after posting, so the metric that matters is how fast a new posting
# reaches the user — not how many we pull. More frequent, smaller runs beat fewer, larger
# ones: same daily job count and the same Apify spend, but a much shorter worst-case wait.
#
# Runs are clustered across US business hours rather than spread evenly around the clock,
# since almost nothing is posted overnight. Times are Mountain:
#   6am MT  = 8am  ET   — overnight + early East Coast
#   10am MT = 12pm ET
#   2pm MT  = 4pm  ET / 1pm PT
#   6pm MT  = 8pm  ET / 5pm PT — West Coast end of day
# Worst case during the posting window is ~4h, down from ~21h on the old 9am/12pm pair.
scheduler.add_job(cleanup_job, CronTrigger(day_of_week="mon-fri", hour=5, minute=55, timezone=MT))
for _hour in FETCH_HOURS:
    scheduler.add_job(fetch_and_score, CronTrigger(day_of_week="mon-fri", hour=_hour, minute=0, timezone=MT))

# No weekend fetch — barely anything is posted, so those runs cost Apify credits for
# almost no new jobs. Cleanup still runs, or Friday's matches would sit around until
# Monday well past the 24h window they're meant to live in.
scheduler.add_job(cleanup_job, CronTrigger(day_of_week="sat,sun", hour=5, minute=55, timezone=MT))

# Usage report on EVER_APPLY_REPORT_DAYS (Fridays by default) — after the last weekday
# fetch (6pm) has finished
scheduler.add_job(usage_report_job, CronTrigger(day_of_week=settings.EVER_APPLY_REPORT_DAYS, hour=21, minute=0, timezone=MT))
