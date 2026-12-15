from backend.config import Settings
from backend.schemas import QueryPlan, ResearchRequest


def test_request_rejects_empty_query():
    import pytest
    with pytest.raises(Exception):
        ResearchRequest(query=" ")


def test_settings_deduplicates_keys():
    settings = Settings(GOOGLE_GEMINI_API_KEYS='["a", "", "a", "b"]')
    assert settings.google_gemini_api_keys == ["a", "b"]


def test_plan_bounds_queries():
    plan = QueryPlan(complexity="moderate", requires_web_search=True, research_objective="x", search_queries=[str(i) for i in range(10)])
    assert len(plan.search_queries) == 5

