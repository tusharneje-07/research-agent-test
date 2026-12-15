# Fieldnote

Source-backed AI research agent built with FastAPI, Gemini, React, and TypeScript.

## Overview

Fieldnote answers questions with adaptive research depth. Gemini decides whether a question needs current web evidence and proposes a bounded plan; Python owns search, extraction, validation, concurrency, and streaming. The frontend displays the real execution trail and the structured answer.

```mermaid
flowchart LR
  Q[User question] --> P[Gemini planner]
  P --> S[DDGS web_search]
  S --> X[HTTPX + Trafilatura web_extract]
  X --> E[Gemini evidence evaluation]
  E --> A[Gemini structured answer]
  A --> F[SSE to React UI]
```

## Features

- Basic, moderate, and deep research plans selected by Gemini.
- DDGS search with provider fallbacks, relevance ranking, and URL deduplication.
- HTTPX + Trafilatura extraction with SSRF protection and bounded concurrency.
- Key rotation through `open-keypool` and direct Gemini REST calls.
- One `POST /api/research` endpoint with SSE progress events.
- Structured answers with confidence, limitations, and clickable source references.

### Functional Expectations

| Expectation | Status | What the application currently does |
|---|---|---|
| Tool selection based on the task | Partial | Gemini decides whether web research is needed. When it is, the backend runs the fixed `web_search` and `web_extract` flow. |
| Retrieval of relevant information | Implemented | Gemini generates search queries and chooses a URL budget. Search results are relevance-ranked using titles and snippets, then distinct pages are extracted. The ranking is lexical rather than semantic. |
| Filtering noisy or weak information | Partial | Malformed results, duplicate URLs, boilerplate, and repeated or near-duplicate paragraphs are removed. Evidence evaluation can trigger bounded refined searches, but does not exclude individual weak sources automatically. |
| Final-answer synthesis with sources | Partial | Gemini synthesizes extracted evidence. The backend restricts citations to retrieved source IDs, while checking whether each claim is supported remains dependent on Gemini's evaluation. |
| Clear output formatting | Implemented | The backend validates a structured answer; the frontend renders Markdown, including tables and fenced code blocks. |

## Quick Start

Prerequisites: Python 3.11+, Node.js 20+, and Gemini API keys.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
# edit backend/.env and add GOOGLE_GEMINI_API_KEYS
cd frontend && npm install
```

Install the optional browser fallback when needed:

```bash
python -m playwright install chromium
```

## Usage

Run the backend from the repository root:

```bash
uvicorn backend.main:app --reload --port 8000
```

In another terminal:

```bash
cd frontend && npm run dev
```

Open http://localhost:5173 and ask a question. The Vite development server proxies `/api` to the backend when configured for a local deployment, or set the frontend fetch base URL to your deployed API.

The API accepts `{ "query": "..." }` and returns `text/event-stream`. Each event contains `request_id`, `sequence`, `tool_name`, `status`, `message`, and `data`.

The planner selects a total URL budget for each query, capped by `MAX_RESEARCH_URLS` (default `30`). Extracted content sent to Gemini is cleaned and capped by `MAX_EVIDENCE_CHARS` (default `45000`). The final Markdown reports provider-reported token counts when available and labels fallback counts as estimates.

## Project Structure

```text
backend/main.py                 FastAPI app and single public route
backend/research.py             SSE research orchestration
backend/llm.py                  Gemini REST client and prompt calls
backend/tools/web_search.py     DDGS search tool
backend/tools/web_extract.py    HTTPX/Trafilatura extraction tool
backend/system_prompts/         Validated JSON prompts
backend/tests/                  Schema and security tests
frontend/src/main.tsx           React research UI and SSE parser
```

## Development and Testing

```bash
pytest -q
cd frontend && npm run build
```

Run the server with one process. `open-keypool` is in-memory, so multiple workers do not share key state and are not the default deployment mode.

## Documentation

- [Research planning prompt](backend/system_prompts/query_research_planning.json)
- [Evidence evaluation prompt](backend/system_prompts/query_evidence_evaluation.json)
- [Answer generation prompt](backend/system_prompts/query_answer.json)
- [open-keypool documentation](https://pypi.org/project/open-keypool/)
- [assistant-ui components](https://www.assistant-ui.com/components)
- [DDGS documentation](https://pypi.org/project/ddgs/)

## Contributing

Keep changes focused, avoid adding infrastructure, and run the backend tests and frontend build before submitting a change. Never commit API keys or fetched private content.

## License

No license file is currently included in this repository. Add one before distributing the project.

