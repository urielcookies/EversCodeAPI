"""Reading the user's search preferences — shared by the scheduler and both admin routes.

Lives here because the same decisions are made in three places, and getting them
wrong in any of them silently returns zero matches.

Preferences come in two shapes. The current one is a list of `locations`, each with its
own work types, plus a `remote_anywhere` flag. The legacy one is a single `work_type` +
`preferred_location` + `radius_miles`. Everything here reads through `locations()` and
`remote_anywhere()`, which convert the legacy shape, so callers never branch on it.
"""
import re

from apps.ever_apply.schemas import SearchMode, WorkType

REMOTE = WorkType.REMOTE.value
HYBRID = WorkType.HYBRID.value
ONSITE = WorkType.ONSITE.value
ALL = WorkType.ALL.value

# A location search gets this many shares of the row budget for every one the
# nationwide remote search gets — local results are what the user can't find elsewhere
LOCAL_WEIGHT = 3
REMOTE_ANYWHERE_WEIGHT = 1

# Each term is its own Indeed search per plan, so this caps searches at plans × 3
MAX_SEARCH_TERMS = 3
DEFAULT_SEARCH_TERMS = ["software engineer"]


def _value(v):
    """JSONB gives plain strings, the ORM gives enums — normalize both."""
    return getattr(v, "value", v)


def work_type(prefs: dict) -> str:
    """The user's legacy selected arrangement.

    Falls back to the pre-rename `remote_type` key so a row the data migration hasn't
    touched yet still resolves correctly.
    """
    prefs = prefs or {}
    return _value(prefs.get("work_type") or prefs.get("remote_type"))


def locations(prefs: dict) -> list[dict]:
    """The user's search locations as [{"name", "radius_miles", "work_types"}].

    Legacy prefs become a single location: hybrid/onsite keep just that type, and "all"
    keeps every type, since its local search used to let everything through.
    """
    prefs = prefs or {}
    if prefs.get("locations") is not None:
        return [
            {
                "name": (loc.get("name") or "").strip(),
                "radius_miles": loc.get("radius_miles"),
                "work_types": [_value(t) for t in loc.get("work_types") or []],
            }
            for loc in prefs["locations"]
            if (loc.get("name") or "").strip() and loc.get("work_types")
        ]

    pref = work_type(prefs)
    name = (prefs.get("preferred_location") or "").strip()
    if not name or pref not in (HYBRID, ONSITE, ALL):
        return []
    work_types = [REMOTE, HYBRID, ONSITE] if pref == ALL else [pref]
    return [{"name": name, "radius_miles": prefs.get("radius_miles"), "work_types": work_types}]


def remote_anywhere(prefs: dict) -> bool:
    """Whether to also search remote jobs nationwide, unbound by any location."""
    prefs = prefs or {}
    if prefs.get("remote_anywhere") is not None:
        return bool(prefs["remote_anywhere"])
    # Saved in the current shape without the flag — nothing asked for it
    if prefs.get("locations") is not None:
        return False
    return work_type(prefs) in (REMOTE, ALL)


def _actor_remote_filter(work_types: list[str]) -> str | None:
    """The actor's `remote` filter for a location search.

    It accepts only "remote" or "hybrid" — there's no on-site value — so any mix that
    can't be expressed as one of those runs unfiltered and `allows()` drops the rest.
    """
    types = set(work_types)
    if types == {REMOTE}:
        return REMOTE
    if types == {HYBRID}:
        return HYBRID
    return None


def build_search_plans(prefs: dict) -> list:
    """The Indeed searches needed to satisfy this preference.

    One search per location, plus one nationwide remote search when `remote_anywhere`
    is on. Each plan carries the actor's input names, the job arrangements it keeps
    (`allowed`, None = keep everything) and its share of the row budget (`weight`).
    """
    plans = []
    for loc in locations(prefs):
        radius = loc["radius_miles"]
        plans.append({
            "remote": _actor_remote_filter(loc["work_types"]),
            "location": loc["name"],
            # The actor takes radius as a string enum ("5", "25", ...), not an int
            "radius": str(int(_value(radius))) if radius is not None else None,
            "allowed": loc["work_types"],
            "weight": LOCAL_WEIGHT,
        })

    if remote_anywhere(prefs):
        plans.append({
            "remote": REMOTE,
            "location": "",
            "radius": None,
            "allowed": [REMOTE],
            "weight": REMOTE_ANYWHERE_WEIGHT,
        })

    if plans:
        return plans
    # No preference recorded — one unconstrained search, as before
    return [{"remote": None, "location": "", "radius": None, "allowed": None, "weight": 1}]


def search_terms(parsed_data: dict, prefs: dict) -> list[str]:
    """The job titles to search, one Indeed query each.

    Indeed requires every word of a query to match, so gluing titles into one query
    narrows the search instead of widening it — each title runs on its own. Broad mode
    (the default) adds the related titles picked from the resume.
    """
    prefs = prefs or {}
    parsed_data = parsed_data or {}
    terms = list(parsed_data.get("titles") or [])
    if _value(prefs.get("search_mode")) != SearchMode.FOCUSED.value:
        terms += parsed_data.get("related_titles") or []

    # Case-insensitive dedupe — "Software Engineer" and "software engineer" are one search
    seen = set()
    unique = []
    for term in terms:
        key = (term or "").strip().lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(term.strip())

    # Drop a term another one already covers: every Indeed match for "Full Stack Web
    # Developer" also matches "Full Stack Developer", so the narrower search only spends
    # a slot of the cap. Hyphens count as spaces ("Full-Stack" = "Full Stack").
    words = {t: frozenset(re.findall(r"[a-z0-9.+#]+", t.lower().replace("-", " "))) for t in unique}
    unique = [t for t in unique if not any(words[o] < words[t] for o in unique if o != t)]

    return unique[:MAX_SEARCH_TERMS] or DEFAULT_SEARCH_TERMS


def plan_max_rows(plan: dict, plans: list, total: int, term_count: int = 1) -> int:
    """Rows for one term of this plan — the plan's share of the per-user row budget,
    split by weight and then across its terms, rather than multiplying Apify spend by
    the number of searches."""
    total_weight = sum(p["weight"] for p in plans)
    return max(1, total * plan["weight"] // total_weight // term_count)


def allows(job_remote_type, allowed) -> bool:
    """Ingest gate, comparing a JOB's remote_type against the arrangements kept by the
    search that found it. None keeps everything."""
    if not allowed:
        return True
    # A job whose type couldn't be determined still passes, as before
    if not job_remote_type:
        return True
    return _value(job_remote_type) in allowed


def existing_job_allowed(job_remote_type, job_location: str, prefs: dict) -> bool:
    """Gate for the score-existing path only, where jobs were never constrained by an
    Apify location query. Not used on the fetch path — its local searches are already
    radius-bound, and a substring match would drop "Round Rock" for "Austin, TX".

    A job passes if remote-anywhere takes it, or any location both keeps its
    arrangement and matches its city.
    """
    locs = locations(prefs)
    anywhere = remote_anywhere(prefs)
    # No preference recorded — nothing to filter on
    if not locs and not anywhere:
        return True
    if anywhere and allows(job_remote_type, [REMOTE]):
        return True

    for loc in locs:
        if not allows(job_remote_type, loc["work_types"]):
            continue
        city = loc["name"].split(",")[0].strip().lower()
        if not job_location or city in job_location.lower():
            return True
    return False
