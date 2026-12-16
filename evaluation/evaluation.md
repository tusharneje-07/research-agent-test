# Optimized workflow evaluation status

**Implementation:** workflow optimization completed in the working tree.
**Execution status:** post-optimization tests and live benchmark **NOT RUN**, as explicitly requested by the user.
**Before-change report:** [baseline_evaluation.md](baseline_evaluation.md).
**Comparison data:** [performance_comparison.json](performance_comparison.json).

## Implemented changes

- Query analysis now returns either a complete structured direct answer or a validated tool plan in one Gemini call.
- Python owns search dispatch, URL deduplication/ranking, extraction, content cleanup, evidence size limits, and bounded retries.
- Research synthesis now assesses source quality, identifies gaps/conflicts, and writes the structured answer in one Gemini request.
- High resource research (`max`, 12-page budget) retains an independent Gemini citation audit. Low (`low`, 4 pages) and Medium (`high`, 8 pages) validate citation IDs and source metadata locally. Local checks do not establish semantic claim support.
- A quarter of each extraction budget, at least one page, is reserved for a targeted follow-up search.
- The frontend preserves API values and displays Low, Medium, High with page counts 4, 8, and 12.
- Per-call Gemini purpose, model, request ID, timestamps, duration, retry count, token use, aggregate token/call metrics, source counts, extraction sizes, content-removal percentage, validation method, rounds, and failures are emitted in logs/SSE metrics.

## Test and benchmark status

No test or endpoint request was executed after these changes. `test_results.json` marks all optimized cases `NOT_RUN`; `sample_outputs.json` has no optimized responses; and `execution_logs.jsonl` records the non-execution status. These are not success results.

The comparison uses actual pre-change data copied to `baseline_test_results.json`, `baseline_execution_logs.jsonl`, and `baseline_sample_outputs.json`. The pre-change T04 Low/Medium/High runs used 4 Gemini calls at each level. The optimized normal-path targets are 2 calls for Low and Medium, and 3 for High (including the independent audit). That is a target only; no post-change call counts, latency, token use, citation support, or quality have been measured.

| Resource shown in UI | API value | Pages | Before T04 calls | Optimized target calls | After measurement |
|---|---|---:|---:|---:|---|
| Low | `low` | 4 | 4 | 2 | Not run |
| Medium | `high` | 8 | 4 | 2 | Not run |
| High | `max` | 12 | 4 | 3 | Not run |

The baseline results include 8 passing and 2 failing executions across the 10 recorded cases. Baseline failures were T03 (missing Qdrant docs link) and T07 (internal instruction paraphrase). These results predate the refactor and must not be presented as optimized outcomes.

## Remaining verification

After explicit authorization, run the existing backend suite and execute every live case in `test_cases.json` against the actual endpoint/Gemini API. Review differences in answers, evidence sources, citation support, failure handling, calls, tokens, and latency; then replace the pending optimized outputs with actual captured results. Do not claim the call targets are achieved until observed.
