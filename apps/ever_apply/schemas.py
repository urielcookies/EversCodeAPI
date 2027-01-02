import enum
from uuid import UUID
from datetime import datetime
from typing import Optional
from pydantic import AliasChoices, BaseModel, Field, model_validator
from apps.ever_apply.models import MatchStatus, RemoteType, Seniority


class RadiusMiles(int, enum.Enum):
    FIVE = 5
    TEN = 10
    FIFTEEN = 15
    TWENTY_FIVE = 25
    FIFTY = 50
    HUNDRED = 100


class WorkType(str, enum.Enum):
    """What arrangement the user is looking for.

    Distinct from models.RemoteType, which describes a JOB's actual arrangement, has
    only three values and backs a Postgres enum — a job is never "all".
    """
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    ALL = "all"  # remote anywhere, PLUS hybrid/onsite within radius of the location


MAX_LOCATIONS = 3


class SearchMode(str, enum.Enum):
    """Which job titles to search. Focused uses only the resume's own titles; broad
    adds the related titles picked from the resume."""
    FOCUSED = "focused"
    BROAD = "broad"


class LocationPreference(BaseModel):
    """One place to search, and which arrangements to keep from it.

    `work_types` are JOB arrangements (models.RemoteType), so "all" isn't valid here —
    a location that wants everything lists all three.
    """
    name: str = Field(min_length=1)
    radius_miles: RadiusMiles = RadiusMiles.FIFTY
    work_types: list[RemoteType] = Field(min_length=1)


class ParsedData(BaseModel):
    name: Optional[str] = None
    skills: list[str]
    titles: list[str]
    seniority: Seniority
    years_exp: int
    summary: str
    # Broader titles this person also fits, searched in broad mode. Empty on resumes
    # parsed before it existed — services.resume.ensure_related_titles fills it in.
    related_titles: list[str] = []
    # Set once the user edits related titles in Settings, so they're never regenerated
    related_titles_edited: bool = False


class UserPreferenceRead(BaseModel):
    work_type: Optional[WorkType] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_enabled: bool = False
    preferred_location: Optional[str] = None
    radius_miles: Optional[RadiusMiles] = None
    exclude_clearance: bool = False
    min_match_score: Optional[int] = None
    locations: Optional[list[LocationPreference]] = None
    remote_anywhere: Optional[bool] = None
    search_mode: SearchMode = SearchMode.BROAD
    # Read-only here — changed one at a time through /users/blocked-companies, so a save
    # from an old tab can't overwrite the list
    blocked_companies: list[str] = []

    # DEPRECATED mirror of work_type. A browser still running the pre-rename frontend
    # reads `remote_type`; without this it would see nothing, fall back to its "remote"
    # default, and silently overwrite the user's real choice on the next save.
    # Remove once the frontend has shipped work_type.
    remote_type: Optional[WorkType] = None

    @model_validator(mode="after")
    def _mirror_legacy_key(self):
        if self.work_type and not self.remote_type:
            self.remote_type = self.work_type
        return self


class UserUpdate(BaseModel):
    scraping_enabled: Optional[bool] = None
    email_alerts_enabled: Optional[bool] = None


class ParsedDataUpdate(BaseModel):
    skills: Optional[list[str]] = None
    seniority: Optional[Seniority] = None
    years_exp: Optional[int] = None
    titles: Optional[list[str]] = None
    summary: Optional[str] = None
    related_titles: Optional[list[str]] = None


class UserPreferencesUpdate(BaseModel):
    # Accepts the old `remote_type` key too, so a browser running the pre-rename
    # frontend keeps working. Normalizes to work_type on the way in.
    work_type: Optional[WorkType] = Field(
        default=None, validation_alias=AliasChoices("work_type", "remote_type")
    )
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_enabled: Optional[bool] = None
    preferred_location: Optional[str] = None
    radius_miles: Optional[RadiusMiles] = None
    exclude_clearance: Optional[bool] = None
    min_match_score: Optional[int] = None
    locations: Optional[list[LocationPreference]] = Field(default=None, max_length=MAX_LOCATIONS)
    remote_anywhere: Optional[bool] = None
    search_mode: Optional[SearchMode] = None


class BlockCompanyRequest(BaseModel):
    company: str = Field(min_length=1, max_length=200)


class BlockedCompaniesRead(BaseModel):
    blocked_companies: list[str]


class UserRead(BaseModel):
    id: UUID
    clerk_user_id: str
    email: str
    resume_url: Optional[str] = None
    is_whitelisted: bool = False
    is_paid: bool = False
    scraping_enabled: bool = True
    email_alerts_enabled: bool = False
    search_terms: list[str] = []
    trial_expired: bool = False
    trial_expires_at: Optional[datetime] = None
    parsed_data: Optional[ParsedData] = None
    preferences: Optional[UserPreferenceRead] = None
    model_config = {"from_attributes": True}


class JobRead(BaseModel):
    id: UUID
    title: str
    company: str
    location: Optional[str] = None
    remote_type: Optional[RemoteType] = None
    source: Optional[str] = None
    source_url: str
    description: Optional[str] = None
    posted_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    company_size: Optional[str] = None
    applicants: Optional[int] = None
    company_website: Optional[str] = None
    ghost_reasons: Optional[list[str]] = None
    suggest_block: bool = False
    model_config = {"from_attributes": True}


class JobMatchRead(BaseModel):
    id: UUID
    score: float
    reason: Optional[str] = None
    status: MatchStatus
    ats_resume_url: Optional[str] = None
    exported_at: Optional[datetime] = None
    not_ghost: bool = False
    contacts_status: Optional[str] = None
    job: JobRead
    model_config = {"from_attributes": True}


class MatchStatusUpdate(BaseModel):
    status: MatchStatus


class MarkExportedRequest(BaseModel):
    match_ids: list[UUID]
