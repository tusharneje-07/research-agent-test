from typing import Literal
from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator

Depth = Literal["basic", "moderate", "deep"]


class ResearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=2000)
    resource_level: Literal["low", "high", "max"] = "high"


class SearchResult(BaseModel):
    title: str
    url: HttpUrl
    snippet: str = ""
    search_engine: str


class SearchResponse(BaseModel):
    status: Literal["success", "partial", "failed"]
    results: list[SearchResult] = []
    errors: list[str] = []


class ExtractedSource(BaseModel):
    source_id: str
    url: HttpUrl
    title: str
    author: str | None = None
    published_at: str | None = None
    content: str = ""
    method: Literal["httpx", "playwright"] = "httpx"
    status: Literal["success", "failed"]
    error: str | None = None


class ExtractResponse(BaseModel):
    results: list[ExtractedSource] = []


class QueryPlan(BaseModel):
    complexity: Depth
    requires_web_search: bool
    selected_tools: list[Literal["web_search", "web_extract"]]
    requires_clarification: bool = False
    research_objective: str
    url_count: int = Field(default=5, ge=1, le=30)
    research_plan: list[str] = []
    search_queries: list[str] = []
    answer: "FinalAnswer | None" = None

    @model_validator(mode="before")
    @classmethod
    def support_legacy_tool_selection(cls, values):
        if isinstance(values, dict) and "selected_tools" not in values:
            values = dict(values)
            values["selected_tools"] = ["web_search", "web_extract"] if values.get("requires_web_search") else []
        return values

    @field_validator("complexity", mode="before")
    @classmethod
    def normalize_complexity(cls, value):
        return "moderate" if value == "medium" else value

    @field_validator("search_queries")
    @classmethod
    def trim_queries(cls, values):
        return list(dict.fromkeys(q.strip() for q in values if q.strip()))[:5]

    @field_validator("selected_tools")
    @classmethod
    def deduplicate_tools(cls, values):
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def validate_tool_selection(self):
        selected = set(self.selected_tools)
        if self.requires_web_search != ("web_search" in selected):
            raise ValueError("requires_web_search must match whether web_search is selected")
        if "web_extract" in selected and "web_search" not in selected:
            raise ValueError("web_extract requires web_search to discover URLs")
        if not selected and self.answer is None:
            raise ValueError("A direct-answer plan must include its structured answer")
        if selected and self.answer is not None:
            raise ValueError("Research plans must not include a premature answer")
        return self


class SourceAssessment(BaseModel):
    source_id: str = Field(pattern=r"^S[1-9][0-9]*$", max_length=16)
    quality: Literal["strong", "usable", "weak"]
    reason: str = Field(min_length=5, max_length=320)


class ClaimSupport(BaseModel):
    claim_id: str = Field(pattern=r"^(answer|finding_[1-9][0-9]*)$", max_length=24)
    supported: bool
    source_ids: list[str] = Field(default_factory=list, max_length=30)
    reason: str = Field(min_length=5, max_length=320)


class CitationAudit(BaseModel):
    assessments: list[ClaimSupport] = Field(min_length=1, max_length=31)

    @model_validator(mode="after")
    def unique_claim_ids(self):
        claim_ids = [assessment.claim_id for assessment in self.assessments]
        if len(claim_ids) != len(set(claim_ids)):
            raise ValueError("Each answer claim may be assessed only once")
        return self


class Finding(BaseModel):
    title: str
    content: str
    source_ids: list[str] = []


class SourceReference(BaseModel):
    id: str
    title: str
    url: HttpUrl
    author: str | None = None
    published_at: str | None = None


class Confidence(BaseModel):
    level: Literal["high", "medium", "low"]
    reason: str


class FinalAnswer(BaseModel):
    user_question: str
    research_depth: Depth
    short_answer: str
    short_answer_source_ids: list[str] = Field(default_factory=list, max_length=30)
    key_findings: list[Finding] = Field(default_factory=list, max_length=30)
    sources: list[SourceReference] = []
    confidence: Confidence
    limitations: list[str] = []
    assumptions: list[str] = []
    suggested_next_steps: list[str] = []


class ResearchSynthesis(BaseModel):
    sufficient: bool
    summary: str = ""
    source_assessments: list[SourceAssessment] = Field(default_factory=list, max_length=30)
    missing_evidence: list[str] = []
    refined_queries: list[str] = Field(default_factory=list, max_length=5)
    contradictions: list[str] = []
    answer: FinalAnswer | None = None

    @field_validator("refined_queries")
    @classmethod
    def normalize_refined_queries(cls, values):
        return list(dict.fromkeys(query.strip()[:300] for query in values if query.strip()))

    @model_validator(mode="after")
    def unique_assessments(self):
        ids = [assessment.source_id for assessment in self.source_assessments]
        if len(ids) != len(set(ids)):
            raise ValueError("Each source may be assessed only once")
        return self


class SSEEvent(BaseModel):
    request_id: str
    sequence: int
    tool_name: str
    status: str
    message: str
    data: dict = {}

