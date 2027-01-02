from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from core.database import get_db
from apps.ever_apply.models import User
from apps.ever_apply.services.clerk import get_current_clerk_user
from apps.ever_apply.services.ats_resume import download_resume_text, generate_ats_content, generate_ideal_content, generate_realistic_content, build_pdf
from apps.ever_apply.services.answers import MAX_PAGE_CHARS, answer_application_questions
from apps.ever_apply.services.job_feedback import give_job_feedback
from apps.ever_apply.services.usage_limits import ai_usage, check_ai_limit, count_ai_use

router = APIRouter()

MAX_JOB_DESCRIPTION_CHARS = 15_000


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

    await check_ai_limit(db, user)

    resume_text = await download_resume_text(user.resume_url)
    ats_data = await generate_ats_content(resume_text, body.job_description)
    pdf_bytes = build_pdf(ats_data)

    # Count the use and the lifetime total
    count_ai_use(user)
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

    await check_ai_limit(db, user)

    ats_data = await generate_ideal_content(body.job_description)
    pdf_bytes = build_pdf(ats_data)

    count_ai_use(user)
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

    await check_ai_limit(db, user)

    resume_text = await download_resume_text(user.resume_url)
    ats_data = await generate_realistic_content(resume_text, body.job_description)
    pdf_bytes = build_pdf(ats_data)

    count_ai_use(user)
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
# Returns the user's daily AI usage, shared by every DeepSeek feature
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

    return ai_usage(user)


# POST /resumes/answers
# Answers the free-text questions in a pasted application page from the user's resume.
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

    await check_ai_limit(db, user)

    resume_text = await download_resume_text(user.resume_url)
    answers = await answer_application_questions(resume_text, body.page_text)

    count_ai_use(user)
    await db.commit()
    return {"answers": answers}


# POST /resumes/feedback
# Honest feedback on a pasted job description against the user's resume.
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

    await check_ai_limit(db, user)

    resume_text = await download_resume_text(user.resume_url)
    feedback = await give_job_feedback(resume_text, body.job_description)

    # Counted even when the text wasn't a job description — it still cost a call
    count_ai_use(user)
    await db.commit()

    if feedback is None:
        raise HTTPException(
            status_code=400,
            detail="That doesn't look like a job description. Paste the posting's text, including the requirements.",
        )
    return feedback
