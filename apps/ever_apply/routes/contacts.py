from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from apps.ever_apply.models import ContactLookup, Job, JobMatch, User
from apps.ever_apply.services import company_contacts as contacts
from apps.ever_apply.services.blocked_companies import company_key
from apps.ever_apply.services.clerk import get_current_clerk_user
from apps.ever_apply.services.usage_limits import (
    check_ai_limit, contacts_usage, count_ai_use, give_back_contact_lookup, take_contact_lookup,
)
from core.database import get_db

router = APIRouter()


class CompanyChoice(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    website: str = Field(min_length=1, max_length=500)


class JobText(BaseModel):
    job_description: str

    @field_validator("job_description")
    @classmethod
    def truncate(cls, v: str) -> str:
        return v[:contacts.MAX_DESCRIPTION_CHARS]


class ApplyKitLookup(CompanyChoice):
    job_description: str = ""

    @field_validator("job_description")
    @classmethod
    def truncate(cls, v: str) -> str:
        return v[:contacts.MAX_DESCRIPTION_CHARS]


class Person(BaseModel):
    name: str = Field(max_length=300)
    title: str | None = Field(default=None, max_length=500)
    location: str | None = Field(default=None, max_length=300)
    linkedin: str | None = Field(default=None, max_length=500, pattern=r"^https://")
    email: str | None = Field(default=None, max_length=300)
    email_label: str | None = Field(default=None, max_length=50)
    phone: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=200)


class ContactsResult(BaseModel):
    company: str = Field(max_length=200)
    website: str = Field(max_length=500, pattern=r"^https://")
    linkedin: str | None = Field(default=None, max_length=500, pattern=r"^https://")
    emails: list[str] = Field(max_length=5)
    phones: list[str] = Field(max_length=5)
    people: list[Person] = Field(max_length=10)
    looked_up_at: datetime


async def _get_user(db: AsyncSession, clerk_user: dict) -> User:
    result = await db.execute(select(User).where(User.clerk_user_id == clerk_user["sub"]))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    return user


async def _get_active_user(db: AsyncSession, clerk_user: dict) -> User:
    user = await _get_user(db, clerk_user)
    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")
    return user


async def _get_match(db: AsyncSession, match_id: UUID, user: User) -> JobMatch:
    result = await db.execute(
        select(JobMatch)
        .where(JobMatch.id == match_id, JobMatch.user_id == user.id)
        .options(selectinload(JobMatch.job))
    )
    match = result.scalar_one_or_none()
    if not match:
        raise HTTPException(status_code=404, detail="Match not found.")
    return match


def _read(lookup: ContactLookup, choices: list[dict] | None = None) -> dict:
    return {
        "id": lookup.id,
        "status": lookup.status,
        "message": lookup.message,
        "choices": choices or [],
        "result": lookup.result,
        # What found nobody, so the app can ask for something different
        "searched": (lookup.job_details or {}).get("searched") if lookup.status == "none" else None,
    }


def _choices(job: Job, details: dict) -> list[dict]:
    return contacts.company_choices(job.company, job.company_website, details)


def _named_people(job: Job | None, details: dict) -> list[dict]:
    """People the job itself names: LinkedIn's "posted by", and anyone in the description."""
    blank = {"title": None, "location": None, "linkedin": None, "email": None, "email_label": None, "phone": None}
    raw = (job.raw_json or {}) if job else {}
    people = []
    if raw.get("jobPosterName"):
        people.append({
            **blank,
            "name": raw["jobPosterName"],
            "title": raw.get("jobPosterTitle"),
            "linkedin": contacts.profile_url(raw.get("jobPosterProfileUrl")),
            "note": "Posted this job",
        })
    for person in details["people"]:
        people.append({
            **blank, **person,
            "email_label": "Seen online" if person["email"] else None,
            "note": "Named in the job post",
        })
    return people


def _pdf(result: dict) -> Response:
    # Header values must be plain ASCII
    company = "".join(c for c in result["company"] if c.isascii() and (c.isalnum() or c in " -&.")).strip() or "Company"
    return Response(
        contacts.build_contacts_pdf(result),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{company} - Contacts.pdf"'},
    )


# GET /contacts/usage
# Returns the user's contact lookups today
@router.get("/usage")
async def get_contacts_usage(db: AsyncSession = Depends(get_db), clerk_user: dict = Depends(get_current_clerk_user)):
    return contacts_usage(await _get_user(db, clerk_user))


# GET /contacts/match/{match_id}
# How a job's lookup is going, with its result once done
@router.get("/match/{match_id}")
async def get_match_lookup(
    match_id: UUID,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    match = await _get_match(db, match_id, await _get_user(db, clerk_user))
    lookup = match.contact_lookup
    if not lookup:
        raise HTTPException(status_code=404, detail="No contact lookup for this job.")
    await contacts.fail_if_stale(db, lookup)
    return _read(lookup, _choices(match.job, lookup.job_details or {}))


# POST /contacts/match/{match_id}
# Look up a job's company. Without a body it starts right away when there's one company with
# a website, and otherwise answers "choose" with the options. A finished lookup is returned as it is.
@router.post("/match/{match_id}")
async def start_match_lookup(
    match_id: UUID,
    body: CompanyChoice | None = None,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    user = await _get_active_user(db, clerk_user)
    match = await _get_match(db, match_id, user)
    job, lookup = match.job, match.contact_lookup
    first_time = lookup is None

    if lookup:
        await contacts.fail_if_stale(db, lookup)
        if lookup.status in ("running", "done"):
            return _read(lookup)
    else:
        if not contacts_usage(user)["remaining"]:
            await take_contact_lookup(db, user)  # Raises the limit message
        details = await contacts.read_job(job.description or job.title, job.company, job.company_size)
        lookup = ContactLookup(user_id=user.id, match_id=match.id, status="choose", job_details=details)
        db.add(lookup)
        try:
            await db.commit()
        except IntegrityError:
            raise HTTPException(status_code=409, detail="A lookup for this job just started.")

    details = lookup.job_details
    choices = _choices(job, details)
    if body is None:
        # Only the first press starts by itself: after a failure the website may need fixing
        if not first_time or len(choices) != 1 or not choices[0]["website"]:
            return _read(lookup, choices)
        body = CompanyChoice(**choices[0])

    domain = contacts.site_domain(body.website)
    if not domain:
        raise HTTPException(status_code=400, detail="Enter the company's own website, like acme.com.")

    # "none" means the search worked and found nobody, so the same one would only cost a lookup
    searched = details.get("searched") or {}
    if (
        lookup.status == "none"
        and searched.get("website") == domain
        and company_key(searched.get("company")) == company_key(body.company)
    ):
        raise HTTPException(status_code=400, detail="That search found nobody. Try a different website or company.")
    details = {**details, "searched": {"company": body.company.strip(), "website": domain}}

    await take_contact_lookup(db, user)
    started = await db.execute(
        update(ContactLookup)
        .where(ContactLookup.id == lookup.id, ContactLookup.status.in_(["choose", "failed", "none"]))
        .values(status="running", message="Starting", started_at=datetime.utcnow(), job_details=details)
        .execution_options(synchronize_session=False)
    )
    if not started.rowcount:
        await give_back_contact_lookup(db, user.id)
    await db.commit()
    await db.refresh(lookup)
    if started.rowcount:
        # The scraped page and size are the poster's, so they don't apply to an end client
        same = company_key(body.company) == company_key(job.company)
        contacts.start_lookup(
            lookup.id, user.id, company=body.company.strip(), domain=domain, details=details,
            linkedin_page=(job.raw_json or {}).get("companyLinkedinUrl") if same else None,
            named=_named_people(job, details),
            nothing_found="none",
        )
    return _read(lookup)


# GET /contacts/match/{match_id}/pdf
@router.get("/match/{match_id}/pdf")
async def get_match_pdf(
    match_id: UUID,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    match = await _get_match(db, match_id, await _get_user(db, clerk_user))
    if not match.contact_lookup or not match.contact_lookup.result:
        raise HTTPException(status_code=404, detail="No contacts for this job yet.")
    return _pdf(match.contact_lookup.result)


# POST /contacts/company
# Reads the company and its website out of a pasted job description. Counts as one AI use
@router.post("/company")
async def read_company(
    body: JobText,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    user = await _get_active_user(db, clerk_user)
    if not body.job_description.strip():
        raise HTTPException(status_code=400, detail="Paste a job description first.")
    await check_ai_limit(db, user)
    details = await contacts.read_job(body.job_description)
    count_ai_use(user)
    await db.commit()
    return {"choices": contacts.company_choices(details["company"], details["website"], details)}


# POST /contacts/pdf
# Turns a result kept in the browser back into a PDF. Nothing is stored
@router.post("/pdf")
async def make_pdf(body: ContactsResult, clerk_user: dict = Depends(get_current_clerk_user)):
    return _pdf(body.model_dump(mode="json"))


# POST /contacts
# Apply Kit lookup, for a company that isn't on the dashboard
@router.post("")
async def start_lookup(
    body: ApplyKitLookup,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    user = await _get_active_user(db, clerk_user)
    domain = contacts.site_domain(body.website)
    if not domain:
        raise HTTPException(status_code=400, detail="Enter the company's own website, like acme.com.")

    user_id = user.id  # Unreadable after a rollback
    await take_contact_lookup(db, user)
    try:
        if body.job_description.strip():
            details = await contacts.read_job(body.job_description, body.company)
        else:
            details = contacts.clean_details({}, "")
        lookup = ContactLookup(user_id=user.id, status="running", message="Starting", started_at=datetime.utcnow())
        db.add(lookup)
        await db.commit()
    except Exception:
        await db.rollback()
        await give_back_contact_lookup(db, user_id)
        await db.commit()
        raise
    contacts.start_lookup(
        lookup.id, user.id, company=body.company.strip(), domain=domain, details=details,
        linkedin_page=None, named=_named_people(None, details),
    )
    return _read(lookup)


async def _get_apply_kit_lookup(db: AsyncSession, lookup_id: UUID, user: User) -> ContactLookup:
    result = await db.execute(select(ContactLookup).where(
        ContactLookup.id == lookup_id, ContactLookup.user_id == user.id, ContactLookup.match_id.is_(None),
    ))
    lookup = result.scalar_one_or_none()
    if not lookup:
        raise HTTPException(status_code=404, detail="Lookup not found.")
    return lookup


# GET /contacts/{lookup_id}
@router.get("/{lookup_id}")
async def get_lookup(
    lookup_id: UUID,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    lookup = await _get_apply_kit_lookup(db, lookup_id, await _get_user(db, clerk_user))
    await contacts.fail_if_stale(db, lookup)
    return _read(lookup)


# DELETE /contacts/{lookup_id}
# The browser has the result, so the server's copy goes
@router.delete("/{lookup_id}", status_code=204)
async def delete_lookup(
    lookup_id: UUID,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    await db.delete(await _get_apply_kit_lookup(db, lookup_id, await _get_user(db, clerk_user)))
    await db.commit()
