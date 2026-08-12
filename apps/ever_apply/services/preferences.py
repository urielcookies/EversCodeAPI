"""Reading `preferences["work_type"]` — shared by the scheduler and both admin routes.

Lives here because the same two decisions are made in three places, and getting "all"
wrong in any of them silently returns zero matches.
"""
from apps.ever_apply.schemas import WorkType

REMOTE = WorkType.REMOTE.value
HYBRID = WorkType.HYBRID.value
ONSITE = WorkType.ONSITE.value
ALL = WorkType.ALL.value


def _value(v):
    """JSONB gives plain strings, the ORM gives enums — normalize both."""
    return getattr(v, "value", v)


def work_type(prefs: dict) -> str:
    """The user's selected arrangement.

    Falls back to the pre-rename `remote_type` key so a row the data migration hasn't
    touched yet still resolves correctly.
    """
    prefs = prefs or {}
    return _value(prefs.get("work_type") or prefs.get("remote_type"))


def build_search_plans(prefs: dict) -> list:
    """The Indeed searches needed to satisfy this preference.

    "all" is the only one that needs two: remote is location-independent and local work
    is location-bound, so they can't be a single query. Everything else stays one search,
    exactly as before.

    Each plan matches the actor's own input names.
    """
    prefs = prefs or {}
    pref = work_type(prefs)
    location = (prefs.get("preferred_location") or "").strip()
    radius = prefs.get("radius_miles")
    # The actor takes radius as a string enum ("5", "25", ...), not an int
    radius = str(int(radius)) if radius is not None else None

    remote_plan = {"remote": REMOTE, "location": "", "radius": None}
    local_plan = {"remote": None, "location": location, "radius": radius}

    if pref == ALL:
        return [remote_plan, local_plan]
    if pref == REMOTE:
        return [remote_plan]
    if pref in (HYBRID, ONSITE):
        return [local_plan]
    # No preference recorded — one unconstrained search, as before
    return [{"remote": None, "location": "", "radius": None}]


def work_type_allowed(job_remote_type, pref) -> bool:
    """Ingest gate, comparing a JOB's remote_type against the user's work_type. Note
    "all" allows everything — comparing a job's type against the literal "all" would
    reject every job."""
    pref = _value(pref)
    if not pref or pref == ALL:
        return True
    # A job whose type couldn't be determined still passes, as before
    if not job_remote_type:
        return True
    return _value(job_remote_type) == pref


def location_allowed(job_remote_type, job_location: str, prefs: dict) -> bool:
    """City gate for the score-existing path only, where jobs were never constrained by
    an Apify location query. Not used on the fetch path — its local search is already
    radius-bound, and a substring match would drop "Round Rock" for "Austin, TX"."""
    prefs = prefs or {}
    pref = work_type(prefs)
    preferred = (prefs.get("preferred_location") or "").strip()

    if pref not in (HYBRID, ONSITE, ALL) or not preferred or not job_location:
        return True
    # Under "all", a remote job isn't tied to the location — don't filter it out
    if pref == ALL and _value(job_remote_type) == REMOTE:
        return True

    return preferred.split(",")[0].strip().lower() in job_location.lower()
