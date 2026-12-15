import asyncio
import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
import trafilatura

from ..schemas import ExtractResponse, ExtractedSource


def _safe_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return False
        host = parts.hostname.lower()
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            return False
        addresses = socket.getaddrinfo(host, None)
        return all(not any((ipaddress.ip_address(item[4][0]).is_private,
                            ipaddress.ip_address(item[4][0]).is_loopback,
                            ipaddress.ip_address(item[4][0]).is_link_local,
                            ipaddress.ip_address(item[4][0]).is_reserved)) for item in addresses)
    except (ValueError, OSError):
        return False


def _extract_http(url: str, index: int, max_chars: int) -> ExtractedSource:
    """Blocking HTTP extraction executed by one dedicated worker thread."""
    source_id = f"S{index}"
    if not _safe_url(url):
        return ExtractedSource(source_id=source_id, url=url, title=url, status="failed", error="URL blocked by SSRF protection")
    try:
        with httpx.Client(timeout=30, follow_redirects=False, headers={"User-Agent": "ResearchAgent/1.0"}) as client:
            response = client.get(url)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location", "")
                target = str(httpx.URL(url).join(location)) if location else ""
                if not target or not _safe_url(target):
                    raise ValueError("unsafe redirect blocked")
                response = client.get(target)
            response.raise_for_status()
        html = response.text[:2_000_000]
        content = trafilatura.extract(html, include_comments=False, include_tables=True, output_format="txt") or ""
        metadata = trafilatura.extract_metadata(html)
        title = (metadata.title if metadata else None) or url
        if len(content.strip()) < 160:
            return ExtractedSource(source_id=source_id, url=url, title=title, status="failed", error="No meaningful article content extracted")
        return ExtractedSource(source_id=source_id, url=url, title=title,
            author=metadata.author if metadata else None, published_at=metadata.date if metadata else None,
            content=content[:max_chars], method="httpx", status="success")
    except Exception as exc:
        return ExtractedSource(source_id=source_id, url=url, title=url, status="failed", error=f"{type(exc).__name__}")


async def _extract_with_browser(client: httpx.AsyncClient, item: ExtractedSource, browser) -> ExtractedSource:
    if item.status == "success":
        return item
    page = await browser.new_page()
    try:
        async def guard(route):
            if _safe_url(route.request.url):
                await route.continue_()
            else:
                await route.abort()
        await page.route("**/*", guard)
        await page.goto(str(item.url), wait_until="domcontentloaded", timeout=20000)
        rendered = await page.content()
        content = trafilatura.extract(rendered, include_comments=False, include_tables=True, output_format="txt") or ""
        metadata = trafilatura.extract_metadata(rendered)
        if len(content.strip()) < 160:
            return item
        return item.model_copy(update={"title": (metadata.title if metadata else None) or item.title,
            "author": metadata.author if metadata else None, "published_at": metadata.date if metadata else None,
            "content": content[:12000], "method": "playwright", "status": "success", "error": None})
    except Exception:
        return item
    finally:
        await page.close()


async def web_extract(urls: list[str], client: httpx.AsyncClient, max_chars: int = 12000,
                      concurrency: int = 4, browser=None) -> ExtractResponse:
    """Scrape pages in parallel using exactly up to `concurrency` worker threads."""
    unique_urls = list(dict.fromkeys(urls))
    worker_count = max(1, min(concurrency, len(unique_urls) or 1))
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="web-extract") as pool:
        futures = [loop.run_in_executor(pool, _extract_http, url, index, max_chars)
                   for index, url in enumerate(unique_urls, 1)]
        results = list(await asyncio.gather(*futures))
    if browser:
        results = list(await asyncio.gather(*(_extract_with_browser(client, item, browser) for item in results)))
    return ExtractResponse(results=results)
