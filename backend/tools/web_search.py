import asyncio
from urllib.parse import urlsplit, urlunsplit
from pydantic import ValidationError
from ddgs import DDGS
from ..schemas import SearchResponse, SearchResult


def _normalize_url(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return None
        return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", "", ""))
    except ValueError:
        return None


def _search_one(query: str, max_results: int) -> tuple[str, list[dict], str | None]:
    # DDGS backend names vary by release and region. `auto` uses the installed
    # provider set and performs its own fallback without pretending which
    # provider won when DDGS does not expose that detail.
    errors = []
    # `auto` is attempted first; explicit providers are bounded fallbacks for
    # DDGS releases/regions where the auto provider has no results.
    for backend in ("auto", "yahoo", "brave", "startpage", "mojeek", "duckduckgo"):
        try:
            rows = DDGS().text(query, backend=backend, max_results=max_results)
            rows = list(rows or [])
            if rows:
                return backend, rows, None
        except Exception as exc:
            errors.append(f"{backend}: {type(exc).__name__}")
    return "none", [], "; ".join(errors) or "No search results returned"


async def web_search(queries: list[str], max_results: int) -> SearchResponse:
    queries = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
    if not queries:
        return SearchResponse(status="success")
    outcomes = await asyncio.gather(*(asyncio.to_thread(_search_one, q, max_results) for q in queries))
    results, errors, seen = [], [], set()
    for engine, rows, error in outcomes:
        if error:
            errors.append(error)
        for row in rows:
            url = _normalize_url(str(row.get("href") or row.get("url") or ""))
            if not url or url in seen:
                continue
            try:
                results.append(SearchResult(title=str(row.get("title") or url)[:300], url=url,
                    snippet=str(row.get("body") or row.get("snippet") or "")[:700], search_engine=engine))
                seen.add(url)
            except ValidationError:
                continue
    status = "success" if results else "failed"
    if results and errors:
        status = "partial"
    return SearchResponse(status=status, results=results, errors=errors)

