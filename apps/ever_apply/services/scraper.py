import re
import asyncio
import logging
import httpx
from datetime import datetime, timedelta
from urllib.parse import urlencode
from apify_client import ApifyClient
from core.config import settings

logger = logging.getLogger("ever_apply.scraper")


def _parse_age(age_str: str) -> datetime:
    """Parse Indeed's 'age' field (e.g. '16 hours ago', '2 days ago') into a datetime."""
    now = datetime.utcnow()
    if not age_str:
        return now
    age_str = age_str.lower().strip()
    match = re.search(r"(\d+)\s+(minute|hour|day|week|month)", age_str)
    if not match:
        return now
    value, unit = int(match.group(1)), match.group(2)
    delta = {
        "minute": timedelta(minutes=value),
        "hour": timedelta(hours=value),
        "day": timedelta(days=value),
        "week": timedelta(weeks=value),
        "month": timedelta(days=value * 30),
    }.get(unit, timedelta())
    return now - delta

# Initialize Apify client
apify = ApifyClient(settings.APIFY_API_TOKEN)


async def _run_actor(actor_id: str, run_input: dict) -> list[dict]:
    """Run an Apify actor and return its items. The Apify client blocks, so it runs in a
    thread — called directly it froze the server for the whole fetch, the health check
    stopped answering, and Railway restarted the container mid-run."""
    def run() -> list[dict]:
        actor_run = apify.actor(actor_id).call(run_input=run_input)
        return list(apify.dataset(actor_run["defaultDatasetId"]).iterate_items())

    return await asyncio.to_thread(run)


def _normalize_job(raw: dict, source: str) -> dict:
    """Normalize a raw job dict from any source into the Job model shape."""
    posted_at = raw.get("posted_at") or raw.get("postedAt") or raw.get("date")
    if isinstance(posted_at, str):
        try:
            posted_at = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
        except ValueError:
            posted_at = _parse_age(raw.get("age", ""))
    elif not posted_at:
        posted_at = _parse_age(raw.get("age", ""))

    location = raw.get("location") or raw.get("jobLocation", "")
    if isinstance(location, dict):
        location = location.get("formattedAddressShort") or location.get("formattedAddressLong") or ""

    # Company — borderline returns employer as an object with a name field
    company = (
        raw.get("company")
        or raw.get("companyName")
        or (raw.get("employer") or {}).get("name")
        or raw.get("sourceEmployerName")
        # Some Indeed listings only name the employer in `source`, which is otherwise "Indeed"
        or (raw.get("source") if raw.get("source") not in (None, "", "Indeed") else None)
        or ""
    )

    # Remote type — check attributes array first (more specific), fall back to isRemote boolean,
    # then fall back to scanning title and description for remote keywords
    attributes = [a.lower() for a in (raw.get("attributes") or [])]
    if "remote" in attributes:
        remote_type = "remote"
    elif "hybrid" in attributes:
        remote_type = "hybrid"
    elif "on-site" in attributes or "onsite" in attributes:
        remote_type = "onsite"
    elif raw.get("isRemote") is True:
        remote_type = "remote"
    else:
        remote_type = raw.get("remote_type") or raw.get("workType") or None

    if not remote_type:
        title = (raw.get("title") or raw.get("jobTitle") or "").lower()
        description = (raw.get("description") or raw.get("jobDescription") or raw.get("descriptionText") or raw.get("descriptionHtml") or "").lower()
        text = f"{title} {description}"
        if "remote-first" in text or "fully remote" in text or "100% remote" in text or "work from anywhere" in text or "work from home" in text:
            remote_type = "remote"
        elif "remote" in title:
            remote_type = "remote"
        elif "hybrid" in text:
            remote_type = "hybrid"

    return {
        "title": raw.get("title") or raw.get("jobTitle", ""),
        "company": company,
        "description": raw.get("description") or raw.get("jobDescription") or raw.get("descriptionText") or raw.get("descriptionHtml", ""),
        "location": location,
        "remote_type": remote_type,
        "salary_min": raw.get("salary_min") or raw.get("salaryMin") or (raw.get("salary") or {}).get("salaryMin"),
        "salary_max": raw.get("salary_max") or raw.get("salaryMax") or (raw.get("salary") or {}).get("salaryMax"),
        "posted_at": posted_at,
        "expires_at": posted_at + timedelta(hours=24),
        "source": source,
        "source_url": raw.get("url") or raw.get("jobUrl") or raw.get("applyUrl", ""),
        "raw_json": raw,
    }


async def fetch_indeed_jobs(
    keywords: list[str],
    location: str = "",
    remote: str | None = None,
    radius: str | None = None,
    max_rows: int | None = None,
    from_days: str = "1",
) -> list[dict]:
    """Scrape Indeed jobs via Apify actor borderline/indeed-scraper (PPR).

    `remote` is the actor's own filter and accepts only "remote" or "hybrid" — there is
    no on-site value, so pass None to leave the search unfiltered. `radius` is the
    actor's string enum: "0", "5", "10", "15", "25", "35", "50", "100".
    """
    run_input = {
        "country": "us",
        "query": " ".join(keywords),
        "location": location or "",
        "maxRows": max_rows or settings.EVER_APPLY_INDEED_MAX_JOBS,
        "fromDays": from_days,
        # Newest first, not most relevant. Jobs expire after 24h, so surfacing a posting
        # quickly matters more than ranking it — relevance is the scorer's job, not
        # Indeed's. Without this the actor returns its top matches by relevance and a
        # job posted minutes ago can miss the cut entirely.
        "sort": "date",
        "enableUniqueJobs": True,
    }

    # Only send the optional filters when set — the actor's enums reject empty strings
    if remote:
        run_input["remote"] = remote
    if radius:
        run_input["radius"] = radius

    items = await _run_actor("borderline/indeed-scraper", run_input)
    jobs = [_normalize_job(item, "indeed") for item in items]

    # Deduplicate by source_url OR (title, company)
    seen_urls = set()
    seen_title_company = set()
    unique_jobs = []
    for job in jobs:
        url = job["source_url"]
        title_company = (job["title"].lower().strip(), job["company"].lower().strip())

        if (url and url in seen_urls) or title_company in seen_title_company:
            continue

        if url:
            seen_urls.add(url)
        seen_title_company.add(title_company)
        unique_jobs.append(job)

    return unique_jobs


async def fetch_greenhouse_jobs(company_slug: str) -> list[dict]:
    """Fetch jobs directly from Greenhouse public API — no Apify needed."""
    url = f"https://boards.greenhouse.io/{company_slug}/jobs.json"
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        response.raise_for_status()
        jobs = response.json().get("jobs", [])
    return [_normalize_job(job, "greenhouse") for job in jobs]


async def fetch_lever_jobs(company_slug: str) -> list[dict]:
    """Fetch jobs directly from Lever public API — no Apify needed."""
    url = f"https://api.lever.co/v0/postings/{company_slug}?mode=json"
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        response.raise_for_status()
        jobs = response.json()
    return [_normalize_job(job, "lever") for job in jobs]


def _parse_linkedin_salary(salary: str) -> tuple[float | None, float | None]:
    """LinkedIn gives salary as text ("$120,000.00/yr - $150,000.00/yr"). Only yearly
    ranges are kept — hourly figures would read as absurdly low annual salaries."""
    if not salary or "/yr" not in salary:
        return None, None
    amounts = [float(a.replace(",", "")) for a in re.findall(r"\$([\d,]+(?:\.\d+)?)", salary)]
    if not amounts:
        return None, None
    return min(amounts), max(amounts)


def _normalize_linkedin_job(raw: dict) -> dict:
    """Map a curious_coder item into the shape _normalize_job reads, so LinkedIn jobs
    get the same remote/hybrid detection and expiry as Indeed.

    `postedAt` is a bare date, which would read as midnight and expire the job early —
    the relative age ("8 hours ago") is passed instead, via the same `age` field Indeed uses.
    """
    salary_min, salary_max = _parse_linkedin_salary(raw.get("salary") or "")
    job = _normalize_job(
        {
            "title": raw.get("title", ""),
            "company": raw.get("companyName", ""),
            "description": raw.get("descriptionText", ""),
            "location": raw.get("location", ""),
            # The link carries per-search tracking params (refId, trackingId), so the same
            # job would look new in every search — keep the stable /jobs/view/<id> form
            "url": f"https://www.linkedin.com/jobs/view/{raw['id']}" if raw.get("id") else raw.get("link", ""),
            "salary_min": salary_min,
            "salary_max": salary_max,
            "age": raw.get("postedAtRelative", ""),
        },
        "linkedin",
    )
    job["raw_json"] = raw
    return job


async def fetch_linkedin_jobs(
    keyword: str,
    location: str = "",
    remote: str | None = None,
    radius: str | None = None,
    max_rows: int | None = None,
    posted_within_seconds: int | None = None,
) -> list[dict]:
    """Scrape LinkedIn jobs via Apify actor curious_coder/linkedin-jobs-scraper.

    LinkedIn's public search ignores its own remote filter, so a remote search adds
    "remote" to the keywords and searches the whole US, then keeps only jobs whose text
    says remote or that are listed country-wide. Takes the same plan values as
    fetch_indeed_jobs so both sources run from one search plan.
    """
    params = {
        "keywords": f"{keyword} remote" if remote == "remote" else keyword,
        "location": "United States" if remote == "remote" else (location or "United States"),
        # Only jobs posted since the last run, newest first. The actor's own datePosted
        # option stops at 24h and returns by relevance, so every run re-bought the same
        # half-day-old jobs — a search URL takes any window, in seconds
        "f_TPR": f"r{posted_within_seconds or 86400}",
        "sortBy": "DD",
    }
    if radius and remote != "remote":
        params["distance"] = radius

    run_input = {
        "urls": [f"https://www.linkedin.com/jobs/search/?{urlencode(params)}"],
        "limitPerSource": max_rows or settings.EVER_APPLY_LINKEDIN_MAX_JOBS,
        # AI search broadens the query on its own (it returned control-systems and
        # aerospace roles for "software engineer") — keep the literal search
        "autoConvertToAiSearch": False,
        # Company details carry the headcount the dashboard sizes companies by. Same price
        # per job, but each one costs an extra page load, so runs take longer
        "scrapeCompany": True,
    }

    items = await _run_actor("curious_coder/linkedin-jobs-scraper", run_input)
    jobs = [_normalize_linkedin_job(item) for item in items if item.get("link")]

    if remote == "remote":
        kept = []
        for job in jobs:
            if job["remote_type"] == "remote":
                kept.append(job)
            elif job["location"].strip().lower() == "united states":
                # Country-wide listings are remote in practice — mark them so the gate keeps them
                kept.append({**job, "remote_type": "remote"})
        jobs = kept
    elif remote == "hybrid":
        jobs = [job for job in jobs if job["remote_type"] == "hybrid"]

    # Deduplicate by source_url OR (title, company), as fetch_indeed_jobs does
    seen_urls = set()
    seen_title_company = set()
    unique_jobs = []
    for job in jobs:
        url = job["source_url"]
        title_company = (job["title"].lower().strip(), job["company"].lower().strip())
        if (url and url in seen_urls) or title_company in seen_title_company:
            continue
        if url:
            seen_urls.add(url)
        seen_title_company.add(title_company)
        unique_jobs.append(job)

    return unique_jobs


async def fetch_all_jobs(
    term: str,
    plan: dict,
    indeed_rows: int,
    linkedin_rows: int,
    posted_within_seconds: int | None = None,
    include_indeed: bool = True,
) -> list[dict]:
    """Run one search (a term within a search plan) on every enabled source and return
    the combined jobs. A job on both sources is scored once — the matching loop skips
    a repeat title + company.

    LinkedIn is best-effort: if it fails, Indeed's results still come back.

    Indeed only filters by whole days, so its window is rounded up to the actor's
    1 or 3 day options.
    """
    all_jobs = []
    if include_indeed:
        within_days = (posted_within_seconds or 86400) / 86400
        all_jobs += await fetch_indeed_jobs(
            [term],
            location=plan["location"],
            remote=plan["remote"],
            radius=plan["radius"],
            max_rows=indeed_rows,
            from_days="1" if within_days <= 1 else "3",
        )

    if settings.EVER_APPLY_LINKEDIN_ENABLED:
        try:
            all_jobs += await fetch_linkedin_jobs(
                term,
                location=plan["location"],
                remote=plan["remote"],
                radius=plan["radius"],
                max_rows=linkedin_rows,
                posted_within_seconds=posted_within_seconds,
            )
        except Exception:
            logger.exception(f"fetch_all_jobs: LinkedIn failed for term={term!r}, plan={plan}")

    return all_jobs
