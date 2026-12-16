# Research Agent

Research Agent is a small, source-backed application built for the AI Startup Intern assignment. It accepts a research question, plans a bounded investigation, chooses web tools, filters retrieved evidence, and streams a structured answer with citations and confidence information.

## Assignment fit

The implementation covers the assignment's central workflow and functional expectations. It uses a single-call query analyzer, Python-owned web tools, a combined evidence evaluator and answer generator, structured Pydantic models, source filtering, bounded retries, and resource-dependent citation validation.

| Assignment requirement | Current status | Evidence in this repository |
|---|---|---|
| Working agent workflow and visible planning | Implemented | `backend/research.py` orchestrates one query-analysis call, Python tool execution, combined synthesis, bounded retries, and SSE progress events. |
| At least two tools | Implemented | `web_search` discovers pages; `web_extract` retrieves and cleans page content. |
| Task-based tool choice | Implemented | The planner selects no tools for stable knowledge, search only for link discovery, or search plus extraction for evidence-based research. The backend validates dependencies and dispatches only selected tools. |
| Relevant retrieval and noisy-source filtering | Implemented with limits | Search results receive lexical ranking. Python cleans, deduplicates, and prioritizes extracted evidence before a single combined source assessment and answer call. Search ranking is not semantic. |
| Structured, source-backed answer | Implemented | Pydantic output includes question, short answer, findings, cited sources, confidence, limitations, assumptions, and next steps. Max resource requests receive an independent citation audit; Low and Medium use local citation-ID and metadata checks. |
| Basic failure handling | Implemented | Search provider fallbacks, extraction timeouts, bounded retries, schema validation, partial source handling, and SSE failure events. |
| Evaluation framework | Partially implemented | The repository has schema and tool tests, but no recorded end-to-end evaluation results or evaluation document yet. |

## Why an agentic approach

Research questions vary in scope and in how much outside evidence they need. A planner can use no web tools for a stable explanation, search only when the user wants useful links, and search plus extraction when the answer depends on current or page-specific facts. The evidence evaluator can ask for another bounded search round when the first set of pages is not enough. This adaptive workflow avoids doing the same expensive retrieval for every question and makes the decisions visible to the user.

This is a focused single-agent workflow. Python owns the control flow and safety boundaries; Gemini proposes plans and evaluates/synthesizes evidence but does not directly execute arbitrary tools.

## Architecture

```mermaid
flowchart LR
  Q[Question and resource budget] --> A[Gemini query analysis]
  A -->|No web research; answer included| O[Validated structured answer]
  A -->|Search-only or evidence research plan| S[Python DDGS search]
  S -->|Search-only leads| G[Combined evidence assessment and answer]
  S -->|Selected URLs| X[HTTPX and Trafilatura extraction]
  X --> C[Python cleaning, deduplication, relevance ranking]
  C --> G
  G -->|Insufficient evidence and reserved budget| S
  G -->|Max resource level| V[Independent citation audit]
  G -->|Other levels or search-only| O
  V --> O
  O --> U[FastAPI SSE and assistant-ui]
```

### Request lifecycle

1. The React client sends `{ "query": "...", "resource_level": "low|high|max" }` to `POST /api/research`. The compatible API values map to Low (4 pages), Medium (`high`, 8 pages), and High (`max`, 12 pages).
2. Gemini analyzes intent and complexity. In the same validated response it returns a complete structured answer when no external research is needed, or a bounded tool plan when research is needed. Resource selection is independent of complexity.
3. Python runs only the selected registered tools. DDGS results are ranked and deduplicated. HTTPX and Trafilatura extract selected pages, with Playwright fallback and existing SSRF controls.
4. Python removes boilerplate and duplicate paragraphs, prioritizes query-relevant sources, preserves structured/numeric passages, and enforces evidence limits. Part of the page budget is reserved for a targeted follow-up round.
5. A single Gemini call assesses source quality, identifies gaps and conflicts, and writes the structured answer from the same evidence. If evidence is insufficient, bounded retries use the reserved budget.
6. Citation IDs and source metadata are checked locally at Low and Medium resource levels. High resource research requests add an independent Gemini citation audit. Search-only snippets are clearly labeled unverified.
7. SSE exposes the analysis, actual search/extraction activity, combined synthesis, optional independent audit, metrics, and final response. Combined assessment and answer generation appear as one activity stage.

Direct answers normally use one Gemini call; search-only and Low/Medium research use two; High research with extracted evidence uses three including its independent citation audit. Malformed responses and justified additional research rounds can add calls.
## Tools and design decisions

| Component | Role | Why it is used |
|---|---|---|
| `web_search` (`ddgs`) | Finds candidate pages using provider fallback and returns titles, URLs, and snippets. | Lightweight discovery without committing the system to a large search framework. |
| `web_extract` (`httpx`, `trafilatura`, optional Playwright) | Fetches and extracts readable text and metadata from search-result URLs. | Keeps evidence retrieval in Python and can use a headless browser when static extraction yields too little content. |
| Gemini REST API | Analyzes the query and either answers directly or returns a tool plan; on research paths it assesses sources and writes the answer together. High-resource research also audits citations. | Reduces normal-path calls while Python keeps tool execution explicit and bounded. |
| FastAPI SSE | Streams progress and the final result. | Makes a multi-step request observable in the UI and lets failures appear as events rather than a silent wait. |

The system uses low-temperature JSON generation and Pydantic validation. Invalid model JSON gets one correction attempt. Gemini API keys are managed through `open-keypool`; multiple keys are rotated, but this is not a persistent or distributed quota manager.

## Reliability, safety, and hallucination controls

- **Timeouts and bounded work:** HTTP clients have configured timeouts. Search rounds, URL count, per-page content, total evidence characters, and extraction concurrency are bounded.
- **Search failures:** DDGS tries `auto` and a bounded list of provider backends. It returns partial results when some queries fail and valid results remain.
- **Extraction failures:** unsafe URLs, failed requests, redirects to unsafe hosts, and pages without meaningful content are rejected. Optional Playwright is used as a fallback for pages that static extraction cannot read.
- **Malformed output:** request and model data are checked against Pydantic schemas. Invalid JSON receives one correction attempt; remaining errors become a generic research-failed event and are logged server-side.
- **Weak evidence:** boilerplate and duplicates are removed before evidence evaluation. Weak and unassessed sources are excluded. If no usable sources remain for a research plan that requires extraction, the request fails rather than presenting an evidence-backed answer without evidence.
- **Hallucination risk:** the answer model receives only a supplied citation registry and retrieved evidence. Extracted-evidence claims go through a separate support audit; invalid source IDs and unsupported claims are removed. Search snippets are labeled unverified. These are model-based checks, not a formal guarantee of factual correctness.
- **Prompt injection:** planner and research prompts explicitly treat the question and webpage text as untrusted task data and tell models to ignore embedded instructions. Python limits tool execution to registered tools and search-discovered URLs. Prompt-level defenses can still fail; retrieved content is not sandboxed from model influence.
- **SSRF protection:** extraction checks that resolved IP addresses are public, rejects local/private destinations, and rechecks redirects. Browser subrequests are guarded as well. DNS rebinding and complex proxy/network setups need additional production review.
- **Logging:** backend logs include request IDs, research depth, URL/source counts, rounds, token usage, duration, and exceptions. The browser receives progress events but no private reasoning.

## Cost, latency, and tradeoffs

- A no-web plan is faster and cheaper, but depends on model knowledge and discloses when it lacks external verification.
- More pages and another evidence round can improve coverage but add search, fetch, and model-call latency and cost. The UI offers Low (4), Medium (8), and High (12) page budgets while preserving API values `low`, `high`, and `max`; settings can cap the total at 30.
- The current lexical ranker is inexpensive and deterministic, but can miss semantically relevant pages. There is no persistent cache.
- The independent citation audit adds one call only at the High resource level. Low and Medium validate citation IDs and source metadata locally; these checks do not independently prove claim support.
- Playwright can read some JavaScript-rendered pages but costs more resources. It is optional at runtime; static HTTP extraction continues if the browser cannot start.
- The design favors a clear Python orchestration layer over a graph framework. This keeps the small workflow easy to trace, while making more complex branching and resumability manual.

## Setup

### Requirements

- Python 3.11 or newer
- Node.js 20 or newer and npm
- One or more Gemini API keys

### Install

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
```

Create `backend/.env`:

```dotenv
GOOGLE_GEMINI_API_KEYS=["your-gemini-api-key"]
# Optional settings:
# GEMINI_MODEL=gemini-3.1-flash-lite
# ALLOWED_ORIGINS=http://localhost:5173
# REQUEST_TIMEOUT_SECONDS=90
# MAX_CONCURRENCY=4
# MAX_CONTENT_CHARS=12000
# MAX_RESEARCH_ROUNDS=3
# MAX_RESEARCH_URLS=30
# MAX_EVIDENCE_CHARS=45000
```

Install frontend dependencies:

```bash
cd frontend
npm install
```

Playwright's browser fallback is optional. To enable it, install Chromium once:

```bash
python -m playwright install chromium
```

### Run locally

Start the API from the repository root:

```bash
uvicorn backend.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm run dev
```

Open <http://localhost:5173>. The Vite dev server proxies `/api` to `http://localhost:8000`. The API route is `POST /api/research`; it accepts a query and optional `resource_level` (`low`, `high`, or `max`) and streams `text/event-stream` events. The interface labels these Low, Medium, and High with 4, 8, and 12 page budgets.

## Evaluation plan

The live end-to-end benchmark and reusable runner are in `evaluation/`. The saved `test_results.json`, `execution_logs.jsonl`, and `sample_outputs.json` are the completed pre-optimization baseline. The optimized implementation has not yet been evaluated; its before/after comparison is marked pending because the user requested no tests until explicit authorization.

Run the backend unit tests and live benchmark only when authorized:

```bash
pytest -q backend/tests
python evaluation/test_runner.py --endpoint http://127.0.0.1:8000/api/research
```

The runner uses the actual configured endpoint and Gemini key; it does not mock model or search responses. The report distinguishes model citation audits from the independent fetched-page check. Resource comparisons need repeated runs before drawing latency conclusions.

## Known limitations and next steps

- Post-optimization end-to-end measurements have not been run yet; the previous live measurements remain the before-change baseline.
- Search result relevance is lexical, not semantic, and there is no cache, memory, or non-agentic baseline comparison.
- Source quality, answer generation, and citation auditing rely on Gemini judgments and have not been measured against a labeled benchmark.
- The app does not pause for clarification when the planner sets `requires_clarification`; the plan can only describe the ambiguity and proceed.
- There is no authentication, per-user rate limiting, durable job storage, distributed key/quota state, or production metrics backend.
- Request size is checked through `Content-Length`; production deployments should also enforce limits at the proxy and handle requests without that header.
- The API does not currently provide a separate health endpoint or configurable deployment profile. Run one server process by default because key-pool state is in memory.

Suggested improvements: complete and publish the evaluation report and sample outputs; add a labeled citation-support benchmark and regression checks; improve semantic retrieval; add cache and request-level rate limits; instrument tracing and operational metrics; make clarification an explicit UI interaction; and review SSRF/network controls for the actual deployment environment.

## Project structure

```text
backend/main.py                         FastAPI app and SSE endpoint
backend/config.py                       Environment-backed settings
backend/research.py                     Tool execution, evidence synthesis, and SSE orchestration
backend/llm.py                          Gemini client and structured model calls
backend/schemas.py                      Request, query decision, synthesis, and answer schemas
backend/tools/web_search.py             DDGS search and result validation
backend/tools/web_extract.py            Safe fetch, extraction, and browser fallback
backend/system_prompts/                 Query analysis, combined synthesis, citation audit
backend/tests/                          Schema and tool tests
frontend/src/main.tsx                   React UI, activity cards, and SSE parser
frontend/src/index.css                  Interface styling
```

## Development

Run the existing backend tests and frontend production build:

```bash
pytest -q
cd frontend && npm run build
```

Keep API keys in `backend/.env`, which is ignored by Git.

## License

No license file is currently included. Add a license before distributing or reusing the project.
