from datetime import datetime, date, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from core.config import settings
from core.database import get_db
from apps.ever_apply.models import User
from apps.ever_apply.services.clerk import get_current_clerk_user
from apps.ever_apply.services.ats_resume import download_resume_text, generate_ats_content, generate_ideal_content, generate_realistic_content, build_pdf
from apps.ever_apply.services.answers import MAX_PAGE_CHARS, answer_application_questions
from apps.ever_apply.services.job_feedback import give_job_feedback

router = APIRouter()

MT = ZoneInfo("America/Denver")
MAX_JOB_DESCRIPTION_CHARS = 15_000
# Shared by /answers and /feedback — each call is cheap, but without a cap one user
# could script thousands of DeepSeek calls and resume downloads
AI_TOOLS_DAILY_LIMIT = 20


class TargetedResumeRequest(BaseModel):
    job_description: str

    @field_validator("job_description")
    @classmethod
    def truncate(cls, v: str) -> str:
        return v[:MAX_JOB_DESCRIPTION_CHARS]


class AnswersRequest(BaseModel):
    page_text: str

    @field_validator("page_text")
    @classmethod
    def truncate(cls, v: str) -> str:
        return v[:MAX_PAGE_CHARS]


def _get_targeted_limit(user: User) -> int:
    if user.is_whitelisted:
        return settings.ATS_TARGETED_LIMIT_WHITELISTED
    if user.is_paid:
        return settings.ATS_TARGETED_LIMIT_PAID
    return settings.ATS_TARGETED_LIMIT_DEFAULT


def _reset_if_needed(user: User) -> None:
    """Reset custom_ats_count if last reset was before today MT."""
    today_mt = datetime.now(MT).date()
    last_reset = user.custom_ats_last_reset
    if last_reset is None:
        user.custom_ats_count = 0
        user.custom_ats_last_reset = datetime.utcnow()
        return
    # Convert stored naive UTC to MT for date comparison
    last_reset_mt = last_reset.replace(tzinfo=timezone.utc).astimezone(MT).date()
    if last_reset_mt < today_mt:
        user.custom_ats_count = 0
        user.custom_ats_last_reset = datetime.utcnow()


def _check_ai_tools_limit(user: User) -> None:
    """Reset the Playground AI tools count on a new MT day, then refuse once it's used up.
    The caller adds 1 after the DeepSeek call."""
    last_reset = user.ai_tools_last_reset
    if last_reset is None or last_reset.replace(tzinfo=timezone.utc).astimezone(MT).date() < datetime.now(MT).date():
        user.ai_tools_count = 0
        user.ai_tools_last_reset = datetime.utcnow()
    if user.ai_tools_count >= AI_TOOLS_DAILY_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit of {AI_TOOLS_DAILY_LIMIT} answers and feedback reached. Resets at midnight MT.",
        )


# POST /resumes/targeted
# Generate an ATS-optimized resume from a pasted job description — no match required
@router.post("/targeted")
async def generate_targeted_resume(
    body: TargetedResumeRequest,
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
        raise HTTPException(status_code=400, detail="Upload a resume before generating a targeted resume.")

    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")

    # Reset daily counter if needed
    _reset_if_needed(user)

    daily_limit = _get_targeted_limit(user)
    if user.custom_ats_count >= daily_limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily targeted resume limit of {daily_limit} reached. Resets at midnight MT.",
        )

    resume_text = await download_resume_text(user.resume_url)
    ats_data = await generate_ats_content(resume_text, body.job_description)
    pdf_bytes = build_pdf(ats_data)

    # Increment counter and lifetime total
    user.custom_ats_count += 1
    user.total_ats_resumes_generated = (user.total_ats_resumes_generated or 0) + 1
    await db.commit()

    name = ats_data.get("name", "Resume")
    filename = f"{name} - Resume.pdf"

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\""},
    )


# POST /resumes/ideal
# Sandbox: generate a fictional ideal candidate resume for a given job description — no base resume required
@router.post("/ideal")
async def generate_ideal_resume(
    body: TargetedResumeRequest,
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")

    # Shares daily limit with targeted resumes
    _reset_if_needed(user)

    daily_limit = _get_targeted_limit(user)
    if user.custom_ats_count >= daily_limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily resume limit of {daily_limit} reached. Resets at midnight MT.",
        )

    ats_data = await generate_ideal_content(body.job_description)
    pdf_bytes = build_pdf(ats_data)

    user.custom_ats_count += 1
    user.total_ats_resumes_generated = (user.total_ats_resumes_generated or 0) + 1
    await db.commit()

    name = ats_data.get("name", "Ideal Candidate")
    company = (ats_data.get("experience") or [{}])[0].get("company", "Company")
    filename = f"{name} - {company} Resume.pdf"

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\""},
    )


# POST /resumes/ideal-realistic
# Sandbox realistic mode: preserve real resume skeleton, AI-generate bullets/skills/summary
@router.post("/ideal-realistic")
async def generate_ideal_realistic_resume(
    body: TargetedResumeRequest,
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
        raise HTTPException(status_code=400, detail="Upload a resume before using realistic mode.")

    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")

    # Shares daily limit with targeted and ideal resumes
    _reset_if_needed(user)

    daily_limit = _get_targeted_limit(user)
    if user.custom_ats_count >= daily_limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily resume limit of {daily_limit} reached. Resets at midnight MT.",
        )

    resume_text = await download_resume_text(user.resume_url)
    ats_data = await generate_realistic_content(resume_text, body.job_description)
    pdf_bytes = build_pdf(ats_data)

    user.custom_ats_count += 1
    user.total_ats_resumes_generated = (user.total_ats_resumes_generated or 0) + 1
    await db.commit()

    name = ats_data.get("name", "Resume")
    filename = f"{name} - Resume.pdf"

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\""},
    )


# GET /resumes/targeted/usage
# Returns the user's daily targeted resume usage
@router.get("/targeted/usage")
async def get_targeted_usage(
    db: AsyncSession = Depends(get_db),
    clerk_user: dict = Depends(get_current_clerk_user),
):
    result = await db.execute(
        select(User).where(User.clerk_user_id == clerk_user["sub"])
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    _reset_if_needed(user)
    await db.commit()

    daily_limit = _get_targeted_limit(user)
    used = user.custom_ats_count
    return {
        "used": used,
        "limit": daily_limit,
        "remaining": max(0, daily_limit - used),
    }


# POST /resumes/answers
# Answers the free-text questions in a pasted application page from the user's resume.
# Not counted against the daily resume limit — it's one small DeepSeek call, no PDF —
# but shares the AI tools daily cap with /feedback.
@router.post("/answers")
async def generate_application_answers(
    body: AnswersRequest,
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
        raise HTTPException(status_code=400, detail="Upload a resume in Settings before generating answers.")

    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")

    if not body.page_text.strip():
        raise HTTPException(status_code=400, detail="Paste the application page or its questions first.")

    _check_ai_tools_limit(user)

    resume_text = await download_resume_text(user.resume_url)
    answers = await answer_application_questions(resume_text, body.page_text)

    user.ai_tools_count += 1
    await db.commit()
    return {"answers": answers}


# POST /resumes/feedback
# Honest feedback on a pasted job description against the user's resume.
# Not counted against the daily resume limit — like /answers, one small DeepSeek call,
# under the same AI tools daily cap.
@router.post("/feedback")
async def generate_job_feedback(
    body: TargetedResumeRequest,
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
        raise HTTPException(status_code=400, detail="Upload a resume in Settings before getting feedback.")

    if user.trial_expired:
        raise HTTPException(status_code=403, detail="Your trial has expired. Upgrade to continue.")

    if not body.job_description.strip():
        raise HTTPException(status_code=400, detail="Paste a job description first.")

    _check_ai_tools_limit(user)

    resume_text = await download_resume_text(user.resume_url)
    feedback = await give_job_feedback(resume_text, body.job_description)

    # Counted even when the text wasn't a job description — it still cost a call
    user.ai_tools_count += 1
    await db.commit()

    if feedback is None:
        raise HTTPException(
            status_code=400,
            detail="That doesn't look like a job description. Paste the posting's text, including the requirements.",
        )
    return feedback
