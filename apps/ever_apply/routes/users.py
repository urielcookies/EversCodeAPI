from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from urllib.parse import urlparse
from datetime import datetime

from core.config import settings
from core.database import get_db
from apps.ever_apply.models import JobMatch, User
from apps.ever_apply.schemas import BlockCompanyRequest, BlockedCompaniesRead, UserRead, UserPreferenceRead, UserPreferencesUpdate, ParsedDataUpdate, UserUpdate, WorkType
from apps.ever_apply.services.blocked_companies import company_key
from apps.ever_apply.services.clerk import get_current_clerk_user
from apps.ever_apply.services.resume import upload_resume, delete_resume, extract_text, parse_resume
from apps.ever_apply.services.ats_resume import _r2_client

router = APIRouter()


# POST /users/me
# Creates user on first login, returns existing user on subsequent logins
@router.post("/me", response_model=UserRead)
async def get_or_create_user(
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    # Try to fetch existing user by Clerk ID
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()

    # First login — create the record
    if not user:
        user = User(
            clerk_user_id=clerk_user["sub"],
            email=clerk_user.get("email", ""),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)

    return user


# GET /users/preferences
@router.get("/preferences", response_model=UserPreferenceRead)
async def get_preferences(
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user or not user.preferences:
        raise HTTPException(status_code=404, detail="Preferences not set")
    return UserPreferenceRead(**user.preferences)


# PUT /users/preferences
@router.put("/preferences", response_model=UserPreferenceRead)
async def update_preferences(
    body: UserPreferencesUpdate,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Merge new values into existing preferences
    current = user.preferences or {}
    updates = body.model_dump(exclude_unset=True, mode="json")
    merged = {**current, **updates}

    # The pre-rename key is dropped on write — work_type is authoritative from here on
    merged.pop("remote_type", None)

    # "all" searches remote anywhere PLUS local within radius, so it needs somewhere to
    # search from. Checked against the merged result, not the body — the dashboard saves
    # single keys like {"min_match_score": 70} that say nothing about work_type.
    # Only applies to the legacy shape; `locations` supersedes it once saved.
    if merged.get("locations") is None and merged.get("work_type") == WorkType.ALL.value and not (
        merged.get("preferred_location") or ""
    ).strip():
        raise HTTPException(
            status_code=422,
            detail="preferred_location is required when work_type is 'all'",
        )

    # The current shape needs at least one thing to search: a location, or remote anywhere.
    if merged.get("locations") is not None and not merged["locations"] and not merged.get("remote_anywhere"):
        raise HTTPException(
            status_code=422,
            detail="Add at least one location or turn on remote anywhere",
        )

    user.preferences = merged

    await db.commit()
    await db.refresh(user)
    return UserPreferenceRead(**user.preferences)


async def _user_for_update(db: AsyncSession, clerk_user: dict) -> User:
    """The user's row, locked so two quick blocks can't overwrite each other."""
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"]).with_for_update()
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# POST /users/blocked-companies
# Block one company — its jobs leave New and are dropped from future fetches
@router.post("/blocked-companies", response_model=BlockedCompaniesRead)
async def block_company(
    body: BlockCompanyRequest,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    key = company_key(body.company)
    if not key:
        raise HTTPException(status_code=422, detail="Enter a company name")

    user = await _user_for_update(db, clerk_user)
    prefs = user.preferences or {}
    blocked = prefs.get("blocked_companies") or []
    if key not in {company_key(name) for name in blocked}:
        blocked = [*blocked, body.company.strip()]
        user.preferences = {**prefs, "blocked_companies": blocked}
    await db.commit()
    return {"blocked_companies": blocked}


# DELETE /users/blocked-companies?company=Acme
@router.delete("/blocked-companies", response_model=BlockedCompaniesRead)
async def unblock_company(
    company: str,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    user = await _user_for_update(db, clerk_user)
    prefs = user.preferences or {}
    key = company_key(company)
    blocked = [name for name in prefs.get("blocked_companies") or [] if company_key(name) != key]
    user.preferences = {**prefs, "blocked_companies": blocked}
    await db.commit()
    return {"blocked_companies": blocked}


# PATCH /users/me
@router.patch("/me", response_model=UserRead)
async def update_user(
    body: UserUpdate,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    updates = body.model_dump(exclude_unset=True)
    if updates:
        # Read before the update — the ORM update syncs the in-session user, so
        # checking afterwards would always see the new value
        alerts_were_enabled = user.email_alerts_enabled
        await db.execute(update(User).where(User.clerk_user_id == clerk_user["sub"]).values(**updates))
        # Turning alerts on starts from now — matches found while they were off are
        # already on the dashboard and shouldn't arrive as one big backlog email
        if updates.get("email_alerts_enabled") and not alerts_were_enabled:
            await db.execute(
                update(JobMatch)
                .where(JobMatch.user_id == user.id, JobMatch.emailed_at.is_(None))
                .values(emailed_at=datetime.utcnow())
            )
        await db.commit()
        await db.refresh(user)

    return user


# PATCH /users/me/parsed-data
# Update skills and/or seniority on the user's parsed resume data
@router.patch("/me/parsed-data", response_model=UserRead)
async def update_parsed_data(
    body: ParsedDataUpdate,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.parsed_data:
        raise HTTPException(status_code=404, detail="No parsed resume data found")

    updates = body.model_dump(exclude_unset=True)
    # Serialize seniority enum to its string value for JSONB storage
    if "seniority" in updates and updates["seniority"] is not None:
        updates["seniority"] = updates["seniority"].value
    # Related titles the user edited are theirs — never regenerate over them
    if "related_titles" in updates and updates["related_titles"] != user.parsed_data.get("related_titles"):
        updates["related_titles_edited"] = True
    user.parsed_data = {**user.parsed_data, **updates}

    await db.commit()
    await db.refresh(user)
    return user


# GET /users/me/resume
# Proxy the user's resume PDF from R2 — avoids CORS issues with direct R2 URLs
@router.get("/me/resume")
async def get_user_resume(
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    if not user.resume_url:
        raise HTTPException(status_code=404, detail="No resume uploaded yet.")

    key = urlparse(user.resume_url).path.lstrip("/")
    response = _r2_client().get_object(Bucket=settings.R2_BUCKET_NAME, Key=key)
    pdf_bytes = response["Body"].read()

    name = (user.parsed_data or {}).get("name", "Resume")
    filename = f"{name} - Resume.pdf"

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"inline; filename=\"{filename}\""},
    )


# POST /users/resume
# Upload resume PDF → store in R2 → extract text → parse with DeepSeek → save to DB
@router.post("/resume", response_model=UserRead)
async def upload_user_resume(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    # Fetch user
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found. Call /users/me first.")

    # Read file bytes once — reuse for both upload and text extraction
    file_bytes = await file.read()

    # 1. Extract and validate text before touching R2
    text = extract_text(file_bytes)
    if len(text.strip()) < 50:
        raise HTTPException(status_code=400, detail="Could not extract text from PDF. Make sure it's a text-based resume, not a scanned image.")

    # 2. Delete old resume from R2 if one exists
    if user.resume_url:
        await delete_resume(user.resume_url)

    # 3. Upload to R2
    resume_url = await upload_resume(file_bytes, file.filename, clerk_user["sub"])

    # 4. Parse with DeepSeek
    parsed_data = await parse_resume(text)

    # 5. Save to DB
    user.resume_url = resume_url
    user.parsed_data = parsed_data
    await db.commit()
    await db.refresh(user)

    return user
