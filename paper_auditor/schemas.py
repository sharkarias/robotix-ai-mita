from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, field_validator


Verdict = Literal["Verified", "Contradicted", "Cannot be assessed"]
Recommendation = Literal["Accept", "Minor revision", "Major revision", "Reject"]
Confidence = Literal["High", "Medium", "Low"]


class Citation(BaseModel):
    paper_id: str = Field(..., description="Paper folder identifier")
    file_path: str = Field(..., description="Relative file path inside the paper folder")
    location: str = Field(..., description="Exact page, sheet, row, table/figure, or script location")
    excerpt: str = Field(default="", description="Exact snippet or key-value summary from the source")


class ClaimEvidence(BaseModel):
    claim_number: int = Field(..., ge=1)
    claim_text: str
    verdict: Verdict
    rationale: str
    citations: list[Citation] = Field(default_factory=list)


class DataAndCodeCheck(BaseModel):
    verified: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    could_not_run: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class ReportingGaps(BaseModel):
    documented_problems: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class AuthorQuestion(BaseModel):
    question: str
    related_claim_or_gap: str
    citations: list[Citation] = Field(default_factory=list)


class PaperDossier(BaseModel):
    paper_id: str
    title: str
    summary: str = Field(..., description="What the paper claims, in 150 words or fewer")
    main_claims: list[str] = Field(..., min_length=1)
    evidence_check: list[ClaimEvidence] = Field(..., min_length=1)
    data_and_code_check: DataAndCodeCheck
    reporting_gaps: ReportingGaps
    questions_for_authors: list[AuthorQuestion] = Field(default_factory=list)
    recommendation: Recommendation
    confidence: Confidence
    recommendation_rationale: str
    excluded_assessment_sources: list[str] = Field(default_factory=list)
    execution_time_seconds: float | None = Field(default=None, ge=0)
    estimated_api_cost_usd: float | None = Field(default=None, ge=0)

    @field_validator("summary")
    @classmethod
    def enforce_summary_word_limit(cls, value: str) -> str:
        """Reject dossier summaries that exceed the competition's 150-word limit."""
        words = value.strip().split()
        if len(words) > 150:
            raise ValueError(f"Summary exceeds 150 words ({len(words)} words).")
        return value.strip()


class CrossPaperConflict(BaseModel):
    topic: str
    papers_involved: list[str]
    description: str
    citations: list[Citation] = Field(default_factory=list)


class SharedDatasetGroup(BaseModel):
    dataset_or_cohort: str
    papers_involved: list[str]
    evidence_and_notes: str
    citations: list[Citation] = Field(default_factory=list)


class CollectionSummary(BaseModel):
    conflicting_findings: list[CrossPaperConflict] = Field(default_factory=list)
    shared_data_studies: list[SharedDatasetGroup] = Field(default_factory=list)
    further_evidence_needed: list[str] = Field(default_factory=list)