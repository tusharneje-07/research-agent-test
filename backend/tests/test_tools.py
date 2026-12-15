import pytest
import httpx
from backend.tools.web_extract import _safe_url


def test_ssrf_blocks_private_and_unsafe_urls():
    assert not _safe_url("http://127.0.0.1/admin")
    assert not _safe_url("file:///etc/passwd")
    assert not _safe_url("http://metadata.google.internal/")


@pytest.mark.asyncio
async def test_search_empty_queries():
    from backend.tools.web_search import web_search
    result = await web_search([], 3)
    assert result.status == "success"
    assert result.results == []


@pytest.mark.asyncio
async def test_search_returns_deduplicated_valid_urls(monkeypatch):
    from backend.tools import web_search as search_module

    def fake_search(query, max_results):
        return "test-provider", [
            {"title": "One", "href": "https://example.com/article?tracking=1", "body": "a"},
            {"title": "Duplicate", "href": "https://example.com/article?tracking=2", "body": "b"},
            {"title": "Malformed", "href": "not-a-url", "body": "c"},
        ], None

    monkeypatch.setattr(search_module, "_search_one", fake_search)
    result = await search_module.web_search(["test"], 3)
    assert result.status == "success"
    assert len(result.results) == 1
    assert str(result.results[0].url) == "https://example.com/article"


@pytest.mark.asyncio
async def test_extracts_three_returned_urls_with_source_ids():
    from backend.tools import web_extract as extract_module
    from backend.schemas import ExtractedSource

    def fake_extract(url, index, max_chars):
        return ExtractedSource(source_id=f"S{index}", url=url, title=f"Source {index}", content="extracted content", method="httpx", status="success")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(extract_module, "_extract_http", fake_extract)

    urls = ["https://example.com/one", "https://example.com/two", "https://example.com/three"]
    async with httpx.AsyncClient() as client:
        result = await extract_module.web_extract(urls, client, max_chars=2000, concurrency=3)
    monkeypatch.undo()
    assert [item.source_id for item in result.results] == ["S1", "S2", "S3"]
    assert all(item.status == "success" for item in result.results)
    assert all(item.content for item in result.results)

