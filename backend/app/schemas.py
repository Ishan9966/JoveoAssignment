from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class HiringRequest(BaseModel):
    role: str = Field(min_length=2, max_length=120)
    location: str = Field(min_length=2, max_length=120)
    seniority: str | None = Field(default=None, max_length=80)
    work_mode: Literal["any", "remote", "hybrid", "on_site"] = "any"
    currency: str = Field(default="INR", min_length=3, max_length=3)
    details: str | None = Field(default=None, max_length=1000)

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str) -> str:
        normalized = value.upper()
        if normalized != "INR":
            raise ValueError("This first release analyses India postings and reports salaries in INR.")
        return normalized


class ClarityAssessment(BaseModel):
    is_clear: bool
    questions: list[str] = Field(default_factory=list, max_length=3)


class SearchPlan(BaseModel):
    title_variants: list[str] = Field(min_length=1, max_length=8)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    location: str
    country: str = "in"
    date_range_days: int = Field(default=30, ge=1, le=365)
    target_count: int = Field(default=100, ge=20, le=500)
    filters: list[str] = Field(default_factory=list)


class SkillMention(BaseModel):
    skill: str
    posting_ids: list[str] = Field(default_factory=list)


class BatchAnalysis(BaseModel):
    skill_mentions: list[SkillMention] = Field(default_factory=list)
    notable_patterns: list[str] = Field(default_factory=list, max_length=8)


class Insight(BaseModel):
    finding: str
    confidence: Literal["High", "Medium", "Low"]
    supporting_postings: int = Field(ge=0)


class Recommendations(BaseModel):
    suggested_job_title: str
    salary_band_low: float | None = None
    salary_band_high: float | None = None
    salary_currency: str
    top_skills: list[str] = Field(default_factory=list)


class HiringOutlook(BaseModel):
    label: Literal["Favourable", "Competitive", "Hard to fill"]
    reason: str


class RunNotes(BaseModel):
    questions_asked: list[str] = Field(default_factory=list)
    answers: list[str] = Field(default_factory=list)
    postings_analysed: int = 0
    assumptions: list[str] = Field(default_factory=list)


class MarketBrief(BaseModel):
    role: str
    location: str
    summary: str
    insights: list[Insight]
    recommendations: Recommendations
    hiring_outlook: HiringOutlook
    run_notes: RunNotes
    metrics: dict[str, object] = Field(default_factory=dict)


class ResearchStart(BaseModel):
    request: HiringRequest


class ResearchResume(BaseModel):
    response: dict[str, object]

