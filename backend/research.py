import asyncio
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator
from urllib.parse import urlsplit
from uuid import uuid4
from .llm import analyze_query, evaluate_evidence, generate_answer
from .schemas import FinalAnswer, SSEEvent
from .tools.web_search import web_search
from .tools.web_extract import web_extract

log = logging.getLogger(__name__)
LABELS = {"query_research_planning":"Analyzing your question", "web_search":"Searching the web", "web_extract":"Reading websites", "query_evidence_evaluation":"Evaluating sources", "query_answer":"Generating answer"}


_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOP_WORDS = {"about", "after", "also", "and", "are", "because", "best", "between", "building", "can", "for", "from", "how", "into", "its", "more", "most", "other", "should", "that", "the", "their", "these", "this", "those", "through", "using", "what", "when", "which", "with", "would"}
_NOISE_RE = re.compile(r"^(?:accept (?:all )?cookies|we use cookies|cookie (?:settings|preferences)|privacy policy(?:\s|$)|terms of (?:use|service)(?:\s|$)|subscribe to our|sign up for|all rights reserved|skip to (?:content|main)|javascript is (?:disabled|required)|share this (?:article|page)|related articles(?:\s|$))", re.I)


def _terms(text: str) -> set[str]:
    return {word for word in _WORD_RE.findall(text.lower()) if word not in _STOP_WORDS}


def _rank_search_results(results, query: str, queries: list[str]):
    terms = _terms(" ".join([query, *queries]))
    if not terms:
        return results

    def score(item):
        title_terms = _terms(item.title)
        snippet_terms = _terms(item.snippet)
        return (len(title_terms & terms) * 3 + len(snippet_terms & terms), len(title_terms & terms))

    return [item for _, item in sorted(enumerate(results), key=lambda pair: (score(pair[1]), -pair[0]), reverse=True)]


def _clean_sources(sources, max_chars: int) -> tuple[list, dict[str, int]]:
    kept_sources = []
    seen_exact: set[str] = set()
    seen_paragraphs: list[set[str]] = []
    original_chars = sum(len(source.content) for source in sources)
    noise_removed = duplicates_removed = 0
    remaining = max_chars

    for source in sources:
        paragraphs = re.split(r"\n\s*\n|\n", source.content)
        cleaned = []
        local_seen: set[str] = set()
        for raw in paragraphs:
            paragraph = re.sub(r"\s+", " ", raw).strip()
            normalized = re.sub(r"[^a-z0-9]+", " ", paragraph.lower()).strip()
            words = _WORD_RE.findall(normalized)
            if not paragraph or _NOISE_RE.search(paragraph) or len(paragraph) < 40 or len(words) < 7:
                if paragraph:
                    noise_removed += 1
                continue
            if normalized in local_seen or normalized in seen_exact:
                duplicates_removed += 1
                continue
            shingles = {" ".join(words[i:i + 5]) for i in range(max(1, len(words) - 4))}
            if len(words) >= 12 and any(
                len(shingles & prior) / max(1, len(shingles | prior)) >= 0.82
                for prior in seen_paragraphs
            ):
                duplicates_removed += 1
                continue
            local_seen.add(normalized)
            seen_exact.add(normalized)
            seen_paragraphs.append(shingles)
            cleaned.append(paragraph)
        content = "\n\n".join(cleaned)
        if not content or remaining <= 0:
            continue
        if len(content) > remaining:
            content = content[:remaining].rsplit(" ", 1)[0] or content[:remaining]
        if len(content.strip()) < 120:
            continue
        kept_sources.append(source.model_copy(update={"content": content}))
        remaining -= len(content)

    filtered_chars = sum(len(source.content) for source in kept_sources)
    return kept_sources, {
        "original_content_chars": original_chars,
        "evidence_content_chars": filtered_chars,
        "noise_paragraphs_removed": noise_removed,
        "duplicate_paragraphs_removed": duplicates_removed,
        "sources_removed_by_filter": len(sources) - len(kept_sources),
    }


def answer_to_markdown(answer: FinalAnswer, metrics: dict | None = None) -> str:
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
    if metrics and metrics.get("tokens"):
        token_source = metrics["tokens"]["source"]
        token_label = "estimated Gemini tokens" if token_source == "estimated" else "Gemini tokens"
        thinking = metrics["tokens"]["thoughts_tokens"]
        thinking_text = f", {thinking:,} thinking" if thinking else ""
        lines += ["---", "", f"_{token_label}: {metrics['tokens']['total_tokens']:,} total "
                  f"({metrics['tokens']['input_tokens']:,} input, {metrics['tokens']['output_tokens']:,} output{thinking_text}) "
                  f"across {metrics['tokens']['calls']} calls._", ""]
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
        with services.gemini.track_research_usage() as usage:
            try:
                emit("research", "research_started", "Research started")
                emit("query_research_planning", "tool_started", LABELS["query_research_planning"])
                plan = await analyze_query(services.gemini, query)
                url_limit = min(plan.url_count, services.settings.max_research_urls, 30)
                emit("query_research_planning", "tool_completed", LABELS["query_research_planning"], {
                    "depth": plan.complexity, "url_count": url_limit,
                    "plan": plan.research_plan, "queries": plan.search_queries,
                })

                source_candidates = []
                attempted_urls: set[str] = set()
                max_rounds = min(services.settings.max_research_rounds, 3 if plan.complexity == "deep" else 2)
                evaluation = None
                queries = plan.search_queries
                if plan.requires_web_search and not queries:
                    raise ValueError("Research plan requires web search but supplied no search queries")

                if plan.requires_web_search:
                    for round_number in range(1, max_rounds + 1):
                        remaining_urls = url_limit - len(attempted_urls)
                        if remaining_urls <= 0:
                            break
                        per_query = min(remaining_urls, max(3, math.ceil(remaining_urls * 1.5 / max(1, len(queries)))))
                        emit("web_search", "tool_started", LABELS["web_search"], {
                            "queries": queries, "round": round_number,
                            "target_urls": remaining_urls,
                        })
                        search = await web_search(queries, per_query)
                        ranked_results = _rank_search_results(search.results, query, queries)
                        selected = []
                        for result in ranked_results:
                            canonical_url = str(result.url).rstrip("/").lower()
                            if canonical_url in attempted_urls:
                                continue
                            attempted_urls.add(canonical_url)
                            selected.append(str(result.url))
                            if len(selected) >= remaining_urls:
                                break
                        emit("web_search", "tool_completed" if search.results else "tool_failed", LABELS["web_search"], {
                            "count": len(search.results), "selected": len(selected),
                            "target_urls": remaining_urls,
                            "engine": sorted({r.search_engine for r in search.results}),
                            "errors": search.errors, "round": round_number,
                        })
                        if selected:
                            emit("web_extract", "tool_started", LABELS["web_extract"], {
                                "count": len(selected), "urls": selected, "round": round_number,
                            })
                            extracted = await web_extract(
                                selected, services.http, services.settings.max_content_chars,
                                services.settings.max_concurrency, getattr(services, "browser", None),
                            )
                            for item in extracted.results:
                                if item.status == "success":
                                    source_candidates.append(item.model_copy(update={
                                        "source_id": f"S{len(source_candidates) + 1}"
                                    }))

                        sources, filter_metrics = _clean_sources(
                            source_candidates, services.settings.max_evidence_chars,
                        )
                        emit("web_extract", "tool_completed", LABELS["web_extract"], {
                            "successful": sum(item.status == "success" for item in extracted.results) if selected else 0,
                            "failed": sum(item.status != "success" for item in extracted.results) if selected else 0,
                            "sources_used": len(sources), "round": round_number,
                            "noise_paragraphs_removed": filter_metrics["noise_paragraphs_removed"],
                            "duplicate_paragraphs_removed": filter_metrics["duplicate_paragraphs_removed"],
                            "content_chars_before": filter_metrics["original_content_chars"],
                            "content_chars_after": filter_metrics["evidence_content_chars"],
                        })
                        evidence = "\n\n".join(
                            f"[{source.source_id}] {source.title}\n{source.content}" for source in sources
                        )
                        if plan.complexity != "basic" and sources:
                            emit("query_evidence_evaluation", "tool_started", LABELS["query_evidence_evaluation"], {
                                "round": round_number, "sources": len(sources),
                            })
                            evaluation = await evaluate_evidence(services.gemini, query, evidence)
                            emit("query_evidence_evaluation", "tool_completed", LABELS["query_evidence_evaluation"], {
                                "sufficient": evaluation.sufficient, "summary": evaluation.summary,
                                "missing": evaluation.missing_evidence,
                                "contradictions": evaluation.contradictions,
                                "round": round_number,
                            })
                            if evaluation.sufficient:
                                break
                            queries = evaluation.refined_queries
                        elif sources:
                            break

                        if round_number >= max_rounds or len(attempted_urls) >= url_limit:
                            break
                        if not queries:
                            queries = [f"{query} official documentation"]
                        emit("research", "research_depth_changed", "Searching for additional independent evidence", {
                            "round": round_number + 1,
                            "reason": evaluation.summary if evaluation else "No usable page content was retrieved",
                        })

                sources, filter_metrics = _clean_sources(
                    source_candidates, services.settings.max_evidence_chars,
                )
                if plan.requires_web_search and not sources:
                    emit("research", "research_failed", "Research could not retrieve usable web evidence", {
                        "error": "Search or extraction returned no usable sources after bounded retries.",
                    })
                    return

                evidence = "\n\n".join(f"[{s.source_id}] {s.title}\n{s.content}" for s in sources)
                emit("query_answer", "tool_started", LABELS["query_answer"])
                source_meta = json.dumps([{
                    "id": s.source_id, "title": s.title, "url": str(s.url),
                    "author": s.author, "published_at": s.published_at,
                } for s in sources])
                answer = await generate_answer(
                    services.gemini, query, plan.complexity,
                    evidence or "No external evidence was retrieved.", source_meta,
                )
                source_ids = {source.source_id for source in sources}
                valid_ids = {source.id for source in answer.sources if source.id in source_ids}
                answer = answer.model_copy(update={
                    "user_question": query,
                    "research_depth": plan.complexity,
                    "key_findings": [finding.model_copy(update={
                        "source_ids": [source_id for source_id in finding.source_ids if source_id in valid_ids]
                    }) for finding in answer.key_findings],
                    "sources": [source for source in answer.sources if source.id in valid_ids],
                })
                emit("query_answer", "tool_completed", LABELS["query_answer"])
                token_source = "estimated" if usage["calls_without_usage"] else "provider"
                tokens = {
                    "source": token_source,
                    "calls": usage["calls"],
                    "input_tokens": usage["input_tokens"] + usage["estimated_input_tokens"],
                    "output_tokens": usage["output_tokens"] + usage["estimated_output_tokens"],
                    "thoughts_tokens": usage["thoughts_tokens"],
                    "total_tokens": usage["total_tokens"] + usage["estimated_total_tokens"],
                }
                metrics = {
                    "duration_seconds": round(time.perf_counter() - started, 2),
                    "gemini_calls": usage["calls"], "tokens": tokens,
                    "urls_requested": url_limit if plan.requires_web_search else 0,
                    "urls_attempted": len(attempted_urls),
                    "sources_discovered": len(source_candidates), "sources_used": len(sources),
                    "research_rounds": round_number if plan.requires_web_search else 0,
                    **filter_metrics,
                }
                log.info("research completed request_id=%s depth=%s urls=%s sources=%s rounds=%s tokens=%s duration_seconds=%.2f",
                         request_id, plan.complexity, len(attempted_urls), len(sources),
                         metrics["research_rounds"], tokens["total_tokens"], metrics["duration_seconds"])
                emit("research", "research_completed", "Research complete", {
                    "answer": answer.model_dump(mode="json"),
                    "markdown": answer_to_markdown(answer, metrics), "metrics": metrics,
                })
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("research failed request_id=%s", request_id)
                emit("research", "research_failed", "Research could not be completed", {
                    "error": "The research service was unavailable or returned invalid data.",
                })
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

