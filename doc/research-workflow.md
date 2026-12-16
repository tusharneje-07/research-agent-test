# Optimized research workflow

`POST /api/research` keeps its existing request and SSE contract. The public resource values remain `low`, `high`, and `max`; the interface labels them Low, Medium, and High, with page budgets 4, 8, and 12.

```mermaid
flowchart TD
    Q[User query and resource level] --> A[Gemini query analysis]
    A -->|No external research| D[Structured answer from Call 1]
    A -->|Search-only| S[DDGS search in Python]
    A -->|Evidence research| S
    S -->|Only links required| Y[Combined assessment and answer Call 2]
    S -->|Page content required| X[HTTPX and Trafilatura; Playwright fallback]
    X --> C[Python cleanup, deduplication, relevance ordering, size limit]
    C --> Y
    Y -->|Insufficient and reserved pages remain| S
    Y -->|High resource research| V[Independent citation audit Call 3]
    Y -->|Other paths| O[Local citation ID and metadata validation]
    V --> F[Validated structured answer and SSE]
    O --> F
    D --> F
```

## Call responsibilities

1. **Query analysis:** one structured Gemini request determines intent and complexity. It returns the complete `FinalAnswer` when no tools are needed, or a plan with selected tools and search queries. Resource level comes from the request and does not follow complexity.
2. **Evidence synthesis:** after Python executes tools, one Gemini request assesses source quality and relevance, reports missing or conflicting evidence, and creates the structured answer from the same context. Insufficient evidence can consume reserved page capacity and justify another synthesis call.
3. **Citation audit:** extracted-source research at `max` receives a separate claim audit. At `low` and `high`, Python verifies all citation IDs against the source registry and drops references without valid metadata. Local validation does not assert semantic support.

Normal-path API call targets are one for direct answers, two for search-only and Low/Medium research, and three for High research with extracted evidence. JSON correction retries and bounded evidence retries are additional calls and are logged with purpose and retry count.

## Tool and evidence boundaries

Python dispatches only validated registered tools. Search URLs are deduplicated and ranked before extraction. Existing HTTP timeouts, concurrency bounds, Playwright fallback, and SSRF protections remain in place. Search-only snippets are explicitly marked unverified. Extracted content is cleaned in Python: boilerplate and exact/near duplicates are removed; relevant sources are prioritized; short structured/numeric passages are retained; and the configured aggregate evidence limit is enforced. Some page capacity is reserved for a possible evidence retry.

If extraction produces no usable evidence, the request fails without synthesizing a research answer. The synthesis response includes one source assessment per source ID, the answer, confidence, assumptions, limitations, missing evidence, and contradictions. Unsupported local citation IDs are filtered before the response is rendered.

## Observability

Each Gemini request logs request ID, purpose, model, start/end time, duration, retry count, token use, and error type. Final metrics include total calls and tokens, raw/cleaned text sizes, removed-content percentage, discovered/retained/rejected/cited source counts, validation method, research rounds, extraction failures, and total duration. SSE shows tool execution and one combined synthesis activity rather than separate evidence-evaluation and answer-generation stages.

## Evaluation status

`evaluation/test_results.json`, `evaluation/execution_logs.jsonl`, and `evaluation/sample_outputs.json` are the completed pre-optimization live baseline. The user requested that tests not be run until explicitly authorized, so post-optimization measurements and quality comparisons must remain marked pending; no result should be inferred from the target call counts alone.
