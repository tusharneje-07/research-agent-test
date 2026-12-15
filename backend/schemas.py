from typing import Literal
from pydantic import BaseModel, Field, HttpUrl, field_validator

Depth = Literal["basic", "moderate", "deep"]


class ResearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=2000)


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
    requires_clarification: bool = False
    research_objective: str
    url_count: int = Field(default=5, ge=1, le=30)
    research_plan: list[str] = []
    search_queries: list[str] = []

    @field_validator("complexity", mode="before")
    @classmethod
    def normalize_complexity(cls, value):
        return "moderate" if value == "medium" else value

    @field_validator("search_queries")
    @classmethod
    def trim_queries(cls, values):
        return list(dict.fromkeys(q.strip() for q in values if q.strip()))[:5]


class EvidenceEvaluation(BaseModel):
    sufficient: bool
    summary: str
    missing_evidence: list[str] = []
    refined_queries: list[str] = []
    contradictions: list[str] = []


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
    key_findings: list[Finding] = []
    sources: list[SourceReference] = []
    confidence: Confidence
    limitations: list[str] = []
    assumptions: list[str] = []
    suggested_next_steps: list[str] = []


class SSEEvent(BaseModel):
    request_id: str
    sequence: int
    tool_name: str
    status: str
    message: str
    data: dict = {}

