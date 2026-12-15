import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from uuid import uuid4
from .llm import analyze_query, evaluate_evidence, generate_answer
from .schemas import FinalAnswer, SSEEvent
from .tools.web_search import web_search
from .tools.web_extract import web_extract

log = logging.getLogger(__name__)
LABELS = {"query_research_planning":"Analyzing your question", "web_search":"Searching the web", "web_extract":"Reading websites", "query_evidence_evaluation":"Evaluating sources", "query_answer":"Generating answer"}


def answer_to_markdown(answer: FinalAnswer) -> str:
    lines = [f"# {answer.short_answer}", "", f"_Research depth: {answer.research_depth} · Confidence: {answer.confidence.level}_", ""]
    if answer.key_findings:
        lines += ["## Key findings", ""]
        for finding in answer.key_findings:
            citations = " ".join(f"[{source_id}]" for source_id in finding.source_ids)
            lines += [f"### {finding.title}", f"{finding.content} {citations}".strip(), ""]
    lines += ["## Confidence", answer.confidence.reason, ""]
    if answer.sources:
        lines += ["## Sources", ""]
        for source in answer.sources:
            lines.append(f"- [{source.id}] [{source.title}]({source.url})")
        lines.append("")
    notes = answer.limitations + answer.assumptions
    if notes:
        lines += ["## Notes", ""] + [f"- {note}" for note in notes] + [""]
    if answer.suggested_next_steps:
        lines += ["## Suggested next steps", ""] + [f"- {step}" for step in answer.suggested_next_steps] + [""]
    return "\n".join(lines).strip() + "\n"


async def run_research(query: str, services) -> AsyncIterator[str]:
    request_id, sequence, started = str(uuid4()), 0, time.perf_counter()
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    disconnected = False
    def emit(tool_name, status, message, data=None):
        nonlocal sequence
        sequence += 1
        event = SSEEvent(request_id=request_id, sequence=sequence, tool_name=tool_name, status=status, message=message, data=data or {})
        queue.put_nowait(f"event: {status}\ndata: {event.model_dump_json()}\n\n")
    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            emit("research", "heartbeat", "Research is still running")
    async def workflow():
        try:
            emit("research", "research_started", "Research started")
            emit("query_research_planning", "tool_started", LABELS["query_research_planning"])
            plan = await analyze_query(services.gemini, query)
            emit("query_research_planning", "tool_completed", LABELS["query_research_planning"], {"depth": plan.complexity, "plan": plan.research_plan, "queries": plan.search_queries})
            sources = []
            if plan.requires_web_search and plan.search_queries:
                queries = plan.search_queries
                max_rounds = min(services.settings.max_research_rounds, 3 if plan.complexity == "deep" else 2)
                for round_number in range(1, max_rounds + 1):
                    emit("web_search", "tool_started", LABELS["web_search"], {"queries": queries, "round": round_number})
                    search = await web_search(queries, 5 if plan.complexity == "deep" else 3)
                    emit("web_search", "tool_completed" if search.results else "tool_failed", LABELS["web_search"], {"count": len(search.results), "engine": sorted({r.search_engine for r in search.results}), "errors": search.errors, "round": round_number})
                    urls = [str(item.url) for item in search.results]
                    if urls:
                        selected_urls = urls[:12 if plan.complexity == "deep" else 5]
                        emit("web_extract", "tool_started", LABELS["web_extract"], {"count": len(selected_urls), "urls": selected_urls, "round": round_number})
                        extracted = await web_extract(selected_urls, services.http, services.settings.max_content_chars, services.settings.max_concurrency, getattr(services, "browser", None))
                        sources = [item for item in extracted.results if item.status == "success"]
                        emit("web_extract", "tool_completed", LABELS["web_extract"], {"successful": len(sources), "failed": len(extracted.results) - len(sources), "round": round_number})
                    if sources:
                        break
                    if round_number < max_rounds:
                        emit("research", "research_depth_changed", "Retrying the search with refined queries", {"round": round_number + 1, "reason": "No usable source content was retrieved"})
                        queries = list(dict.fromkeys([f"{query} official documentation" for query in queries]))[:5]
            if plan.requires_web_search and not sources:
                emit("research", "research_failed", "Research could not retrieve usable web evidence", {"error": "Search or extraction returned no usable sources after bounded retries."})
                return
            evidence = "\n\n".join(f"[{s.source_id}] {s.title}\n{s.content}" for s in sources)
            if plan.complexity != "basic" and sources:
                emit("query_evidence_evaluation", "tool_started", LABELS["query_evidence_evaluation"])
                evaluation = await evaluate_evidence(services.gemini, query, evidence)
                emit("query_evidence_evaluation", "tool_completed", LABELS["query_evidence_evaluation"], {"sufficient": evaluation.sufficient, "missing": evaluation.missing_evidence, "contradictions": evaluation.contradictions})
            emit("query_answer", "tool_started", LABELS["query_answer"])
            source_meta = json.dumps([{"id": s.source_id, "title": s.title, "url": str(s.url), "author": s.author, "published_at": s.published_at} for s in sources])
            answer = await generate_answer(services.gemini, query, plan.complexity, evidence or "No external evidence was retrieved.", source_meta)
            answer = answer.model_copy(update={"user_question": query, "research_depth": plan.complexity, "sources": [s for s in answer.sources if any(s.id == source.source_id for source in sources)]})
            emit("query_answer", "tool_completed", LABELS["query_answer"])
            emit("research", "research_completed", "Research complete", {"answer": answer.model_dump(mode="json"), "markdown": answer_to_markdown(answer), "metrics": {"duration_seconds": round(time.perf_counter() - started, 2), "gemini_calls": services.gemini.calls, "sources": len(sources)}})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("research failed request_id=%s", request_id)
            emit("research", "research_failed", "Research could not be completed", {"error": "The research service was unavailable or returned invalid data."})
        finally:
            queue.put_nowait(None)
    task = asyncio.create_task(workflow())
    beat = asyncio.create_task(heartbeat())
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item
    except asyncio.CancelledError:
        disconnected = True
        task.cancel()
        raise
    finally:
        beat.cancel()
        if not task.done():
            task.cancel()
        log.info("research finished request_id=%s cancelled=%s", request_id, disconnected)

