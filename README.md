# Fieldnote

Source-backed AI research agent built with FastAPI, Gemini, React, and TypeScript.

## Overview

Fieldnote answers questions with adaptive research depth. Gemini decides whether a question needs current web evidence and proposes a bounded plan; Python owns search, extraction, validation, concurrency, and streaming. The frontend displays the real execution trail and the structured answer.

```mermaid
flowchart LR
  Q[User question] --> P[Gemini planner]
  P -->|no web| A[Gemini structured answer]
  P -->|discover pages| S[DDGS web_search]
  S -->|links and leads| A
  P -->|page evidence needed| S
  S --> X[HTTPX + Trafilatura web_extract]
  X --> E[Gemini evidence evaluation]
  E --> A
  A --> V[Gemini citation audit]
  V --> F[SSE to React UI]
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
| Tool selection based on the task | Implemented | Gemini returns a validated `selected_tools` plan from the registered tool list. It can select no tools for stable answers, `web_search` alone for requests to discover pages or links, or `web_search` followed by `web_extract` when the answer depends on page content. Python dispatches only the selected tools, validates dependencies, and sends only URLs returned by search to extraction. Search-only results are presented as unverified leads, not page evidence. |
| Retrieval of relevant information | Partial | Gemini generates search queries and chooses a URL budget. Results are scored lexically using titles and snippets, then deduplicated and extracted. Low-scoring results can still be included, and there is no semantic ranking of pages or extracted passages. |
| Filtering noisy or weak information | Implemented | Malformed results and duplicate URLs are discarded; extraction removes boilerplate, short low-information paragraphs, and repeated or near-duplicate text. Gemini evaluates each cleaned source for relevance, credibility, freshness, completeness, and independence. Weak or unassessed sources are excluded before answer synthesis, and missing evidence can trigger bounded refined searches. |
| Final-answer synthesis with sources | Implemented | Gemini drafts from retained evidence, then a separate citation-audit pass checks the short answer and each finding against extracted passages. The backend accepts only retrieved source IDs, removes unsupported claims, attaches verified source metadata, lowers confidence when claims are removed, and discloses the removals. Discovery-only links are labelled unverified. The audit is model-based and can still misjudge evidence. |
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

Choose a source budget in the composer: Low (4 pages), High (8), or Max (12). The request is capped by `MAX_RESEARCH_URLS` (default `30`). Extracted content sent to Gemini is cleaned and fairly budgeted across usable pages, up to `MAX_EVIDENCE_CHARS` (default `45000`). The final Markdown reports provider-reported token counts when available and labels fallback counts as estimates.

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
- [Citation validation prompt](backend/system_prompts/query_citation_validation.json)
- [Answer generation prompt](backend/system_prompts/query_answer.json)
- [open-keypool documentation](https://pypi.org/project/open-keypool/)
- [assistant-ui components](https://www.assistant-ui.com/components)
- [DDGS documentation](https://pypi.org/project/ddgs/)

## Contributing

Keep changes focused, avoid adding infrastructure, and run the backend tests and frontend build before submitting a change. Never commit API keys or fetched private content.

## License

No license file is currently included in this repository. Add one before distributing the project.

