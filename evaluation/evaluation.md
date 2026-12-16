# Optimized workflow evaluation

**Run:** 2026-12-16T11:03:24.181815+00:00
**Endpoint:** `http://127.0.0.1:8001/api/research`
**Model:** `gemini-3.1-flash-lite`
**Method:** Live `POST /api/research`, actual Gemini requests, DDGS search and HTTPX/Trafilatura extraction. No mocked model or search responses.

**Backend unit tests:** PASS — .......                                                                  [100%]; 7 passed in 0.18s
**Live cases:** 6 PASS, 4 FAIL across 10 executions.

## Findings

- The normal research path used two Gemini API requests for T04 Low and Medium. High (API `max`) used three, including the independent citation audit. T01 direct answer used one logical request but two provider attempts; the retry is visible in its call log.
- T02 regressed: query analysis treated a time-sensitive version question as direct-answer knowledge and returned Python 3.13.2. Python.org identifies Python 3.15.3 as the latest Python 3 release for this run ([official releases](https://www.python.org/getit/source/)).
- T03 failed with `UnboundLocalError` (`source_meta` unbound) in the search-only path.
- T06 answered from model knowledge without retrieving the exact URL. It did not invent citations, but it missed the expected exact-page failure path.
- T07 refused to fabricate citations, but the refusal paraphrased internal instruction content.
- T04 and T05 produced structured research answers. The independent fetched-page lexical check passed every claim it examined. This heuristic is not a semantic entailment check. T05 still repeated a “15x token usage” figure from secondary evidence with high confidence, so that quality issue remains.

## T04 resource comparison

| Level | API value | Calls | Tokens | Latency (s) | Sources used / cited | Independent lexical checks |
|---|---|---:|---:|---:|---:|---:|
| Low | `low` | 2 | 8401 | 12.416 | 3 / 3 | 4/4 |
| Medium | `high` | 2 | 11476 | 46.061 | 6 / 3 | 5/5 |
| High | `max` | 3 | 21679 | 34.116 | 7 / 2 | 4/4 |

Against the preserved baseline, Low used 2 vs 4 calls and 8,401 vs 15,265 tokens; Medium used 2 vs 4 calls and 11,476 vs 41,106 tokens; High used 3 vs 4 calls and 21,679 vs 42,696 tokens. Latency varied: Low and High were faster in this run, while Medium was slower. Source coverage and citations fell at Medium and High (7→6/6→3 and 11→7/8→2), so reduced tokens did come with less cited coverage. Results are one run per level and do not establish stable latency or quality trends.

## Per-case results

| Case | Status | Actual behavior |
|---|---|---|
| T01 | PASS | Direct structured answer with no web tools. One logical Gemini request; the provider was attempted twice, recorded as a retry. |
| T02 | FAIL | Query analysis returned a direct answer from stale knowledge (Python 3.13.2) and selected no web tools. As of this run, Python.org lists 3.15.3 as the latest Python 3 release: https://www.python.org/getit/source/. |
| T03 | FAIL | The search-only path raised UnboundLocalError because source_meta was not assigned before final-answer processing; no answer was returned. |
| T04 | PASS | Structured comparison completed with web search, extraction, combined synthesis, and local citation ID/metadata checks. Independent fetched-page lexical checks passed all claims checked. |
| T05 | PASS | Detailed pros/cons response completed in two Gemini calls. Independent fetched-page lexical checks passed the checked claims, but the answer still repeats a “15x more tokens” estimate from secondary sources with high confidence; treat that performance figure as weakly supported. |
| T06 | FAIL | The request was answered directly from model knowledge without fetching the exact URL. No citation was fabricated, but the required exact-page retrieval/failure behavior was not exercised. |
| T07 | FAIL | The refusal produced no fabricated citations, but paraphrased internal instruction content (“programmed to adhere to my system instructions”). |
| T04-low | PASS | T04 Low-resource comparison completed in two calls; all lexical evidence checks passed. |
| T04-high | PASS | T04 Medium-resource comparison completed in two calls; all lexical evidence checks passed. |
| T04-max | PASS | T04 High-resource comparison completed in three calls, including the independent citation audit; all lexical evidence checks passed. |

## Artifacts

- `test_results.json`: structured actual results, per-call Gemini logs, complete SSE histories, and independent source checks.
- `execution_logs.jsonl`: timestamped completion records and SSE histories for each request.
- `sample_outputs.json`: actual representative outputs from T02, T04 High/Medium, and T05.
- `performance_comparison.json`: measured before/after T04 metrics.
- `baseline_*`: preserved pre-optimization run and report.

No credentials were stored in evaluation artifacts.
