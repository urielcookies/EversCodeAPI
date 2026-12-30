import enum
import uuid
from sqlalchemy import Column, String, Float, ForeignKey, DateTime, Text, Enum, Boolean, Integer, Index, false
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from datetime import datetime
from core.database import Base

class MatchStatus(str, enum.Enum):
    NEW = "new"
    SAVED = "saved"
    APPLIED = "applied"
    DISMISSED = "dismissed"
    # Queued for the user's own AI agent to apply to, through a Markdown export
    AUTOMATED = "automated"

class RemoteType(str, enum.Enum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"

class Seniority(str, enum.Enum):
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"

class User(Base):
    __tablename__ = "everapply_users"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clerk_user_id = Column(String, unique=True, nullable=False)
    email = Column(String, unique=True, nullable=False)
    resume_url = Column(String, nullable=True)
    parsed_data = Column(JSONB, nullable=True)
    preferences = Column(JSONB, nullable=True)
    is_whitelisted = Column(Boolean, default=False, nullable=False)
    is_paid = Column(Boolean, default=False, nullable=False)
    scraping_enabled = Column(Boolean, default=True, nullable=False)
    email_alerts_enabled = Column(Boolean, default=False, nullable=False)
    paid_at = Column(DateTime, nullable=True)
    total_ats_resumes_generated = Column(Integer, default=0, nullable=False)
    custom_ats_count = Column(Integer, default=0, nullable=False)
    custom_ats_last_reset = Column(DateTime, nullable=True)
    # Playground answers + feedback calls today, under one shared daily cap
    ai_tools_count = Column(Integer, default=0, server_default="0", nullable=False)
    ai_tools_last_reset = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    matches = relationship("JobMatch", back_populates="user")

    @property
    def search_terms(self) -> list[str]:
        """The job titles the next fetch will actually search, after dedupe, pruning and
        the cap — shown in Settings so a cut-off title isn't a mystery."""
        if not self.parsed_data:
            return []
        from apps.ever_apply.services.preferences import search_terms
        return search_terms(self.parsed_data, self.preferences)

    @property
    def trial_expired(self) -> bool:
        if self.is_whitelisted or self.is_paid:
            return False
        from core.config import settings
        from datetime import timedelta
        trial_cutoff = datetime.utcnow() - timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)
        return self.created_at < trial_cutoff

    @property
    def trial_expires_at(self):
        from datetime import timedelta
        if self.is_whitelisted:
            return None
        if self.is_paid:
            from core.config import settings
            if self.paid_at:
                return self.paid_at + timedelta(days=30)
            return None
        from core.config import settings
        return self.created_at + timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)

class Job(Base):
    __tablename__ = "everapply_jobs"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String, nullable=False)
    company = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    location = Column(String, nullable=True)
    remote_type = Column(Enum(RemoteType), nullable=True)
    salary_min = Column(Float, nullable=True)
    salary_max = Column(Float, nullable=True)
    posted_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    source = Column(String, nullable=False)
    source_url = Column(String, unique=True, nullable=False)
    raw_json = Column(JSONB, nullable=True)
    # Why this looks like a ghost job. None = not checked yet, [] = checked and fine
    ghost_reasons = Column(JSONB(none_as_null=True), nullable=True)
    # The company's postings look bad enough to offer blocking it
    suggest_block = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, default=datetime.utcnow)
    matches = relationship("JobMatch", back_populates="job")

    @property
    def company_size(self) -> str | None:
        """"small" (up to 200 people), "mid" (up to 1,000) or "large", read from the scraped
        item — LinkedIn gives an exact headcount, Indeed a band like "201 to 500", which is
        sorted by its lower end. None when the board didn't say."""
        import re
        raw = self.raw_json or {}
        count = raw.get("companyEmployeesCount") or raw.get("companyNumEmployees")
        digits = re.match(r"[\d,]+", str(count or ""))
        if not digits:
            return None
        employees = int(digits.group().replace(",", "") or 0)
        if employees <= 200:
            return "small"
        return "mid" if employees <= 1000 else "large"

    @property
    def applicants(self) -> int | None:
        """How many people had applied when the job was scraped — LinkedIn only. 25 is its
        floor ("be among the first 25"), so it means 25 or fewer."""
        try:
            return int((self.raw_json or {}).get("applicantsCount"))
        except (TypeError, ValueError):
            return None

    @property
    def company_website(self) -> str | None:
        """The company's own site from the scraped item — LinkedIn's companyWebsite (sometimes
        its careers page) or Indeed's corporateWebsite. Some come without a scheme."""
        raw = self.raw_json or {}
        url = raw.get("companyWebsite") or (raw.get("companyLinks") or {}).get("corporateWebsite")
        if not url:
            return None
        return url if url.startswith(("http://", "https://")) else f"https://{url}"

class JobPosting(Base):
    """Every posting ever scraped, kept for 6 months after its job is deleted so reposts
    can be recognised. No link to Job on purpose: it has to outlive it."""
    __tablename__ = "everapply_job_postings"
    __table_args__ = (Index("ix_everapply_job_postings_company_title", "company_key", "title_key"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_key = Column(String, nullable=False)
    title_key = Column(String, nullable=False)
    source = Column(String, nullable=False)
    source_url = Column(String, unique=True, nullable=False)
    posted_at = Column(DateTime, nullable=False)
    ghost_reasons = Column(JSONB(none_as_null=True), nullable=True)
    # Someone said the flag was wrong, so it no longer counts against the company
    not_ghost = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class JobMatch(Base):
    __tablename__ = "everapply_jobmatches"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("everapply_users.id"), nullable=False)
    job_id = Column(UUID(as_uuid=True), ForeignKey("everapply_jobs.id"), nullable=False)
    score = Column(Float, nullable=False)
    reason = Column(String, nullable=True)
    status = Column(Enum(MatchStatus), default=MatchStatus.NEW, nullable=False)
    ats_resume_url = Column(String, nullable=True)
    ats_resume_generated_at = Column(DateTime, nullable=True)
    # Set once this match goes out in an email alert, so it's never emailed twice
    emailed_at = Column(DateTime, nullable=True)
    # Set when the match is downloaded in an Automated tab export, so the agent's list never
    # repeats a job unless the user chooses to re-export it
    exported_at = Column(DateTime, nullable=True)
    # The user said this flagged job is real, so it shows in New like any other
    not_ghost = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, default=datetime.utcnow)
    user = relationship("User", back_populates="matches")
    job = relationship("Job", back_populates="matches")
