import json
import boto3
import fitz
from io import BytesIO
from urllib.parse import urlparse
from fastapi import HTTPException
from openai import AsyncOpenAI
from core.config import settings
from apps.ever_apply.schemas import ParsedData
from apps.ever_apply.services.scoring import DEEPSEEK_MODEL

# DeepSeek client — identical to OpenAI client, only base_url differs
deepseek = AsyncOpenAI(api_key=settings.DEEPSEEK_API_KEY, base_url=settings.DEEPSEEK_BASE_URL)


# R2 client (S3-compatible — only the endpoint_url changes vs real S3)
def get_r2_client():
    return boto3.client(
        "s3",
        endpoint_url=f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        region_name="auto",  # Required by Cloudflare R2
    )


# 1a. Delete existing resume from R2 by its public URL
async def delete_resume(resume_url: str) -> None:
    key = urlparse(resume_url).path.lstrip("/")
    client = get_r2_client()
    client.delete_object(Bucket=settings.R2_BUCKET_NAME, Key=key)


# 1b. Upload PDF to R2, return public URL
async def upload_resume(file_bytes: bytes, filename: str, clerk_user_id: str) -> str:
    client = get_r2_client()
    prefix = "development/resumes" if settings.ENV == "development" else "resumes"
    key = f"{prefix}/{clerk_user_id}/{filename}"
    client.put_object(
        Bucket=settings.R2_BUCKET_NAME,
        Key=key,
        Body=file_bytes,
        ContentType="application/pdf",
    )
    return f"{settings.R2_PUBLIC_URL}/{key}"


# 2. Extract text from PDF bytes (no temp file needed)
def extract_text(file_bytes: bytes) -> str:
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    return "\n".join(page.get_text() for page in doc)


# 3. Parse with DeepSeek → structured JSON validated against ParsedData schema
async def parse_resume(text: str) -> dict:
    response = await deepseek.chat.completions.create(
        model=DEEPSEEK_MODEL,
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": """Extract resume info as JSON with these exact keys:
- name: full name of the candidate as a string
- skills: list of strings
- titles: list of strings
- seniority: must be exactly one of: junior, mid, senior (map entry/associate to junior, map lead/staff/principal to senior)
- years_exp: integer
- summary: one sentence string
- related_titles: """ + RELATED_TITLES_INSTRUCTION + """
Return only valid JSON, no extra text.""",
            },
            {"role": "user", "content": text},
        ],
    )
    parsed = ParsedData(**json.loads(response.choices[0].message.content))
    # Validate parsed output looks like a real resume
    if not parsed.name.strip() or not parsed.skills:
        raise HTTPException(status_code=400, detail="Could not parse resume. Please upload your actual resume.")
    return {**parsed.model_dump(), "related_titles_version": RELATED_TITLES_VERSION}


# Shared by the parse prompt and the backfill below so both pick titles the same way.
# Measured on Indeed (Albuquerque, 7 days): "Software Engineer" found 26 jobs, 15 of
# them new, while niche titles like "Frontend Engineer" (1) and "React Developer" (3)
# found nothing the broad ones missed — so the picks favor high-volume phrasings and
# leave fit to the match score.
RELATED_TITLES_INSTRUCTION = (
    "list of 3 short job search queries (2-3 words each) for roles this person fits, "
    "most commonly posted first. Use the generic phrasing job postings use most, e.g. "
    "\"Software Engineer\", \"Software Developer\", \"Full Stack Developer\". Include the "
    "broad umbrella title for their field, and a shorter generic form of their main title "
    "if it's wordy (\"Full Stack Web Developer\" -> \"Full Stack Developer\"). No "
    "seniority words, no niche or single-technology titles like \"React Developer\""
)
# Bump when the instruction changes — generated related titles older than this are
# regenerated on the next fetch, unless the user edited them in Settings
RELATED_TITLES_VERSION = 2


# 4. Pick related titles for a resume parsed before they existed, or with an older
# instruction. Returns the user's parsed_data with them filled in; the caller saves it
# so this runs once per user per version.
async def ensure_related_titles(parsed_data: dict) -> dict:
    current = parsed_data.get("related_titles_version", 1 if parsed_data.get("related_titles") else 0)
    if parsed_data.get("related_titles_edited") or (parsed_data.get("related_titles") and current >= RELATED_TITLES_VERSION):
        return parsed_data

    response = await deepseek.chat.completions.create(
        model=DEEPSEEK_MODEL,
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": "Respond with JSON: {\"related_titles\": <" + RELATED_TITLES_INSTRUCTION + ">}.",
            },
            {
                "role": "user",
                "content": f"Titles: {parsed_data.get('titles', [])}\nSkills: {parsed_data.get('skills', [])}\nSummary: {parsed_data.get('summary', '')}",
            },
        ],
    )
    related = json.loads(response.choices[0].message.content).get("related_titles") or []
    return {
        **parsed_data,
        "related_titles": [t for t in related if isinstance(t, str) and t.strip()],
        "related_titles_version": RELATED_TITLES_VERSION,
    }
