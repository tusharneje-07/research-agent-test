import logging
import sys
from pathlib import Path
import httpx
from contextlib import suppress
from playwright.async_api import async_playwright
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
if __package__ in {None, ""}:
    # Also support `cd backend && uvicorn main:app` for local development.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.config import Settings
    from backend.llm import GeminiClient
    from backend.research import run_research
    from backend.schemas import ResearchRequest
else:
    from .config import Settings
    from .llm import GeminiClient
    from .research import run_research
    from .schemas import ResearchRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


class Services:
    def __init__(self, settings, http, gemini):
        self.settings, self.http, self.gemini = settings, http, gemini


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    timeout = httpx.Timeout(settings.request_timeout_seconds)
    playwright = browser = None
    try:
        playwright = await async_playwright().start()
        browser = await playwright.chromium.launch(headless=True)
    except Exception:
        logging.getLogger(__name__).warning("Playwright unavailable; HTTP extraction remains enabled")
    async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": "ResearchAgent/1.0"}) as http:
        app.state.services = Services(settings, http, GeminiClient(settings, http))
        app.state.services.browser = browser
        yield
    if browser:
        await browser.close()
    if playwright:
        await playwright.stop()


settings_for_middleware = Settings()
app = FastAPI(title="AI Research Agent", lifespan=lifespan)
@app.middleware("http")
async def limit_body(request, call_next):
    if request.headers.get("content-length") and int(request.headers["content-length"]) > 20_000:
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":"Request too large"}, status_code=413)
    return await call_next(request)

app.add_middleware(CORSMiddleware, allow_origins=settings_for_middleware.origins, allow_methods=["POST"], allow_headers=["*"])

@app.post("/api/research")
async def research(request: ResearchRequest):
    return StreamingResponse(run_research(request.query, app.state.services, request.resource_level), media_type="text/event-stream", headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})

