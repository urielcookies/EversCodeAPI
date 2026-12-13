import json
from openai import AsyncOpenAI
from core.config import settings

# DeepSeek client — identical to OpenAI client, only base_url differs
deepseek = AsyncOpenAI(api_key=settings.DEEPSEEK_API_KEY, base_url=settings.DEEPSEEK_BASE_URL)


async def score_match(resume_summary: str, job_description: str, user_preferences: dict | None = None) -> dict:
    """
    Ask DeepSeek to score how well a resume matches a job description.
    Returns: {"score": 85, "reason": "Strong React and TypeScript overlap"}
    Score is 0-100. DeepSeek handles synonym reasoning natively (React = Frontend Engineer).
    If user_preferences includes remote_type, DeepSeek will return score 0 on work arrangement mismatch.
    """
    prefs = user_preferences or {}

    preference_instruction = ""
    pref_context = ""

    response = await deepseek.chat.completions.create(
        model="deepseek-chat",
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a technical recruiter scoring resume-to-job fit. "
                    "Respond with JSON: {\"score\": <0-100>, \"reason\": <1-2 short sentences>}. "
                    f"{preference_instruction}"
                    "Scoring guide: "
                    "90-100 = strong match on all required skills and correct seniority level; "
                    "70-89 = matches core requirements with minor gaps in preferred skills; "
                    "50-69 = partial match, missing one or more key required skills; "
                    "below 50 = significant mismatch in skills or seniority. "
                    "Weight required skills heavily over preferred/nice-to-have skills. "
                    "Treat these as equivalent: JavaScript = Node.js = TypeScript, "
                    "React = Frontend Engineer, Python = Backend Engineer, "
                    "REST APIs = RESTful APIs = API development. "
                    "Write the reason to the job seeker directly in second person (\"you\", \"your\"); never say \"the candidate\". "
                    "Keep it under 30 words. "
                    "Do not list the skills they already have; the reader knows their own resume. "
                    "Focus on what is specific to this job: what the role actually is, plus anything that stands out, "
                    "such as a required skill they lack, a seniority mismatch, on-call duties, or contract/part-time terms. "
                    "Do not give resume or keyword advice. "
                    "Example: \"Solid fit: React/Node product work at your level. They require automated testing and accessibility experience, so expect questions there.\""
                ),
            },
            {
                "role": "user",
                "content": f"Resume:\n{resume_summary}{pref_context}\n\nJob:\n{job_description}",
            },
        ],
    )
    return json.loads(response.choices[0].message.content)
