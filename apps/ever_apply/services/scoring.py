import json
from openai import AsyncOpenAI
from core.config import settings
from apps.ever_apply.models import RemoteType

# DeepSeek client — identical to OpenAI client, only base_url differs
deepseek = AsyncOpenAI(api_key=settings.DEEPSEEK_API_KEY, base_url=settings.DEEPSEEK_BASE_URL)

# "deepseek-chat" was retired as a model name on 2026-07-24 and only still answers as an
# alias for deepseek-flash, so every EverApply call names the real model directly
DEEPSEEK_MODEL = "deepseek-flash"


def build_resume_context(parsed_data: dict) -> str:
    """What the scorer sees of the resume. Titles and years let it judge level against
    what the job asks for — the parsed seniority label is left out because it's often
    wrong (8 years parsed as "mid") and would mark senior roles as a reach."""
    parsed_data = parsed_data or {}
    return (
        f"Titles held: {', '.join(parsed_data.get('titles', []))}\n"
        f"Years of experience: {parsed_data.get('years_exp')}\n"
        f"Summary: {parsed_data.get('summary', '')}\n"
        f"Skills: {', '.join(parsed_data.get('skills', []))}"
    )


async def score_match(resume_summary: str, job_description: str, user_preferences: dict | None = None) -> dict:
    """
    Ask DeepSeek to score how well a resume matches a job description.
    Returns: {"score": 85, "reason": "Strong React and TypeScript overlap"}
    Score is 0-100. `resume_summary` is build_resume_context's output.

    Temperature 0: at the default, the same job scored ~11 points apart between runs
    (one went 40 -> 78), which made the min-score filter and email alerts a coin flip.
    At 0, 22 of 25 test jobs scored identically twice.
    """
    prefs = user_preferences or {}

    preference_instruction = ""
    pref_context = ""

    # Remote roles often hire only in certain states — the scorer checks those against the
    # places this person can work from
    locations = [loc.get("name") for loc in prefs.get("locations") or [] if loc.get("name")]
    if locations:
        pref_context = f"\nLocations they can work from: {'; '.join(locations)}"

    response = await deepseek.chat.completions.create(
        model=DEEPSEEK_MODEL,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a technical recruiter deciding whether this person should apply to this job today. "
                    "Respond with JSON: {\"score\": <0-100>, \"reason\": <1-2 short sentences>, \"work_type\": <\"remote\", \"hybrid\", \"onsite\", or \"unknown\">}. "
                    "work_type is what the job description says about where the work happens: remote = fully remote; "
                    "hybrid = any mix of office and remote days (e.g. onsite 4 days a week); onsite = in an office every day, including \"100% onsite\" or \"Day 1 onsite\"; unknown = it doesn't say. "
                    f"{preference_instruction}"
                    "Use the full range and any integer — not just multiples of 5. "
                    "Judge level from the person's years of experience and past titles, against the years and level the job asks for. "
                    "Level only counts against them when they have less experience than the job asks for. "
                    "More experience than asked is never a gap: a junior or mid-level role scores on skills alone, as if the level fits. "
                    "If the role is entry-level, new grad, or an internship, say so in the reason. "
                    "Scoring guide: "
                    "90-100 = meets every required skill and the level fits — apply today; "
                    "80-89 = meets the core requirements and the level fits, minor gaps in preferred skills; "
                    "65-79 = reasonable fit with one notable gap (a required skill, or the level is one step off); "
                    "40-64 = several required skills missing, or the level is clearly off; "
                    "below 40 = wrong field or far off. "
                    "Hard caps: if a REQUIRED core skill or language is missing (e.g. the role is Java/Spring and they don't list it), score at most 69. "
                    "If the role is two or more levels above them (e.g. Director, Principal, or Staff needing 10+ years for someone with fewer), score at most 59. "
                    "If a remote role only hires in certain states or regions, name them in the reason; "
                    "if none of the locations they can work from is in one of them, score at most 59. "
                    "Only count a skill if the resume shows it or a direct equivalent (TypeScript counts for JavaScript; Node.js does not count for Python). "
                    "Write the reason to the job seeker directly in second person (\"you\", \"your\"); never say \"the candidate\". "
                    "Keep it under 30 words. "
                    "Start with what the role actually is (the product, team, or domain), never with the person. "
                    "Never mention their years, title, or the skills they already have; the reader knows their own resume. "
                    "Don't say how well they fit or what they cover (\"fits well\", \"you cover the core stack\"); the score already says that. "
                    "Sentence 2 starts directly with the gap or note itself, e.g. \"Golang is required and not on your resume; there's an on-call rotation.\" "
                    "After that, only what stands out: a required skill they lack, a seniority mismatch, on-call duties, travel, "
                    "onsite requirements, or contract/part-time terms. "
                    "Never mention scores, caps, or these rules. "
                    "Do not give resume or keyword advice. "
                    "Example: \"Building checkout and payments features for a fintech app. They require automated testing and accessibility experience, so expect questions there.\""
                ),
            },
            {
                "role": "user",
                "content": f"Resume:\n{resume_summary}{pref_context}\n\nJob:\n{job_description}",
            },
        ],
    )
    return json.loads(response.choices[0].message.content)


def detected_work_type(result: dict) -> RemoteType | None:
    """The work type the scorer read from the description, or None when it couldn't
    tell. LinkedIn items carry no work type at all, and many Indeed ones don't either."""
    try:
        return RemoteType(result.get("work_type"))
    except ValueError:
        return None
