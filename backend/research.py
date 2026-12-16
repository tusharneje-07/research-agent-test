import asyncio
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator
from urllib.parse import urlsplit
from uuid import uuid4
from .llm import analyze_query, evaluate_evidence, generate_answer, validate_answer_claims
from .schemas import FinalAnswer, SourceReference, SSEEvent
from .tools.web_search import web_search
from .tools.web_extract import web_extract

log = logging.getLogger(__name__)
LABELS = {"query_research_planning":"Analyzing your question", "web_search":"Searching the web", "web_extract":"Reading websites", "query_evidence_evaluation":"Evaluating sources", "query_citation_validation":"Checking citations", "query_answer":"Generating answer"}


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

    for index, source in enumerate(sources):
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
        if len(content.strip()) < 80:
            continue
        source_budget = max(1, remaining // max(1, len(sources) - index))
        if len(content) > source_budget:
            content = content[:source_budget].rsplit(" ", 1)[0] or content[:source_budget]
        if len(content.strip()) < 80:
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


def _source_evidence(sources) -> str:
    return "\n\n".join(
        f"[{source.source_id}] {source.title}\n"
        f"URL: {source.url}\nAuthor: {source.author or 'unknown'}\n"
        f"Published: {source.published_at or 'unknown'}\n{source.content}"
        for source in sources
    )


def answer_to_markdown(answer: FinalAnswer, metrics: dict | None = None, short_answer_source_ids: list[str] | None = None) -> str:
    source_urls = {source.id: source.url for source in answer.sources}
    short_answer_citations = " ".join(
        f"[{source_id}]({source_urls[source_id]})"
        for source_id in (short_answer_source_ids or []) if source_id in source_urls
    )
    headline = f"# {answer.short_answer} {short_answer_citations}".rstrip()
    lines = [headline, "", f"_Research depth: {answer.research_depth} · Confidence: {answer.confidence.level}_", ""]
    if answer.key_findings:
        lines += ["## Key findings", ""]
        for finding in answer.key_findings:
            citations = " ".join(
                f"[{source_id}]({source_urls[source_id]})" if source_id in source_urls else f"[{source_id}]"
                for source_id in finding.source_ids
            )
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
        lines += ["---", "", f"_Evidence pages analyzed: {metrics.get('sources_used', 0)} · cited sources: {metrics.get('sources_cited', 0)}._", "",
                  f"_{token_label}: {metrics['tokens']['total_tokens']:,} total "
                  f"({metrics['tokens']['input_tokens']:,} input, {metrics['tokens']['output_tokens']:,} output{thinking_text}) "
                  f"across {metrics['tokens']['calls']} calls._", ""]
    return "\n".join(lines).strip() + "\n"


async def run_research(query: str, services, resource_level: str = "high") -> AsyncIterator[str]:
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
                resource_budgets = {"low": 4, "high": 8, "max": 12}
                selected_resource_level = resource_level if resource_level in resource_budgets else "high"
                url_limit = min(resource_budgets[selected_resource_level], services.settings.max_research_urls, 30)
                plan = await analyze_query(services.gemini, query, selected_resource_level, url_limit)
                selected_tools = set(plan.selected_tools)
                emit("query_research_planning", "tool_completed", LABELS["query_research_planning"], {
                    "depth": plan.complexity, "resource_level": selected_resource_level, "url_count": url_limit,
                    "selected_tools": plan.selected_tools,
                    "plan": plan.research_plan, "queries": plan.search_queries,
                })

                source_candidates = []
                discovery_results = []
                excluded_sources = []
                attempted_urls: set[str] = set()
                source_sequence = 0
                max_rounds = min(services.settings.max_research_rounds, 3 if plan.complexity == "deep" else 2)
                evaluation = None
                queries = plan.search_queries
                if "web_search" in selected_tools and not queries:
                    raise ValueError("Research plan requires web search but supplied no search queries")

                if "web_search" in selected_tools:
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
                        if "web_extract" not in selected_tools:
                            selected_set = set(selected)
                            discovery_results.extend(
                                result for result in ranked_results if str(result.url) in selected_set
                            )
                        emit("web_search", "tool_completed" if search.results else "tool_failed", LABELS["web_search"], {
                            "count": len(search.results), "selected": len(selected),
                            "target_urls": remaining_urls,
                            "engine": sorted({r.search_engine for r in search.results}),
                            "errors": search.errors, "round": round_number,
                        })
                        if selected and "web_extract" in selected_tools:
                            emit("web_extract", "tool_started", LABELS["web_extract"], {
                                "count": len(selected), "urls": selected, "round": round_number,
                            })
                            extracted = await web_extract(
                                selected, services.http, services.settings.max_content_chars,
                                services.settings.max_concurrency, getattr(services, "browser", None),
                            )
                            for item in extracted.results:
                                if item.status == "success":
                                    source_sequence += 1
                                    source_candidates.append(item.model_copy(update={
                                        "source_id": f"S{source_sequence}"
                                    }))

                        if "web_extract" not in selected_tools:
                            break

                        sources, filter_metrics = _clean_sources(
                            source_candidates, services.settings.max_evidence_chars,
                        )
                        clean_source_ids = {source.source_id for source in sources}
                        for candidate in source_candidates:
                            if candidate.source_id not in clean_source_ids:
                                excluded_sources.append({
                                    "source_id": candidate.source_id,
                                    "reason": "Extracted content was too short or contained mostly boilerplate or duplicate text.",
                                })
                        source_candidates = [
                            candidate for candidate in source_candidates
                            if candidate.source_id in clean_source_ids
                        ]
                        sources = [source for source in sources if source.source_id in clean_source_ids]
                        if selected and "web_extract" in selected_tools:
                            emit("web_extract", "tool_completed", LABELS["web_extract"], {
                                "successful": sum(item.status == "success" for item in extracted.results),
                                "failed": sum(item.status != "success" for item in extracted.results),
                                "sources_used": len(sources), "round": round_number,
                                "noise_paragraphs_removed": filter_metrics["noise_paragraphs_removed"],
                                "duplicate_paragraphs_removed": filter_metrics["duplicate_paragraphs_removed"],
                                "content_chars_before": filter_metrics["original_content_chars"],
                                "content_chars_after": filter_metrics["evidence_content_chars"],
                            })
                        evidence = _source_evidence(sources)
                        if sources:
                            emit("query_evidence_evaluation", "tool_started", LABELS["query_evidence_evaluation"], {
                                "round": round_number, "sources": len(sources),
                            })
                            evaluation = await evaluate_evidence(services.gemini, query, evidence)
                            supplied_ids = {source.source_id for source in sources}
                            assessments = {
                                item.source_id: item for item in evaluation.source_assessments
                                if item.source_id in supplied_ids
                            }
                            retained_ids = set()
                            assessment_events = []
                            for source in sources:
                                assessment = assessments.get(source.source_id)
                                if assessment is not None and assessment.quality != "weak":
                                    retained_ids.add(source.source_id)
                                    decision = "kept"
                                    reason = assessment.reason
                                else:
                                    decision = "excluded"
                                    reason = assessment.reason if assessment else "No valid source assessment was returned."
                                    excluded_sources.append({"source_id": source.source_id, "reason": reason})
                                assessment_events.append({
                                    "source_id": source.source_id,
                                    "quality": assessment.quality if assessment else "unassessed",
                                    "decision": decision,
                                    "reason": reason[:240],
                                })
                            source_candidates = [
                                source for source in source_candidates if source.source_id in retained_ids
                            ]
                            sources, filter_metrics = _clean_sources(
                                source_candidates, services.settings.max_evidence_chars,
                            )
                            emit("query_evidence_evaluation", "tool_completed", LABELS["query_evidence_evaluation"], {
                                "sufficient": evaluation.sufficient and bool(sources),
                                "summary": evaluation.summary,
                                "missing": evaluation.missing_evidence,
                                "contradictions": evaluation.contradictions,
                                "source_assessments": assessment_events,
                                "sources_kept": len(sources),
                                "sources_excluded": len(assessment_events) - len(retained_ids),
                                "round": round_number,
                            })
                            if evaluation.sufficient and sources:
                                break
                            queries = evaluation.refined_queries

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
                if "web_extract" in selected_tools and not sources:
                    failure = (
                        "All extracted pages were filtered as weak, noisy, duplicate, or unusable."
                        if excluded_sources else "Search or extraction returned no usable sources after bounded retries."
                    )
                    emit("research", "research_failed", "Research could not retrieve usable web evidence", {
                        "error": failure,
                        "excluded_sources": excluded_sources,
                    })
                    return
                if "web_search" in selected_tools and not discovery_results and not sources:
                    emit("research", "research_failed", "Research could not find relevant pages", {
                        "error": "Search returned no usable results.",
                    })
                    return

                citation_registry = [{
                    "id": s.source_id, "title": s.title, "url": str(s.url),
                    "author": s.author, "published_at": s.published_at,
                } for s in sources]
                if "web_search" in selected_tools and "web_extract" not in selected_tools:
                    discovery_registry = [{
                        "id": f"S{index}", "title": result.title, "url": str(result.url),
                        "author": None, "published_at": None,
                    } for index, result in enumerate(discovery_results, start=1)]
                    citation_registry = discovery_registry
                    evidence = (
                        "DISCOVERY-ONLY MODE: The following are unverified search result titles and snippets. "
                        "Use them only to identify likely relevant pages and describe them as leads; do not "
                        "state factual claims about page contents as verified.\n\n" + "\n\n".join(
                            f"[{item['id']}] {result.title}\nURL: {result.url}\nUnverified snippet: {result.snippet}"
                            for item, result in zip(discovery_registry, discovery_results)
                        )
                    )
                else:
                    evidence = _source_evidence(sources)
                emit("query_answer", "tool_started", LABELS["query_answer"])
                source_meta = json.dumps(citation_registry)
                answer = await generate_answer(
                    services.gemini, query, plan.complexity,
                    evidence or "No external evidence was retrieved.", source_meta,
                )
                source_registry = {source["id"]: source for source in citation_registry}
                valid_ids = set(source_registry)
                short_answer_source_ids = []
                audit_assessments = []
                claims_checked = claims_supported = 0
                claims_removed = 0
                is_discovery_only = "web_search" in selected_tools and "web_extract" not in selected_tools
                if sources and not is_discovery_only:
                    claims = [{"claim_id": "answer", "text": answer.short_answer}]
                    claims.extend({"claim_id": f"finding_{index}", "text": finding.content}
                                  for index, finding in enumerate(answer.key_findings, start=1))
                    emit("query_citation_validation", "tool_started", LABELS["query_citation_validation"], {
                        "claims": len(claims), "sources": len(sources),
                    })
                    try:
                        audit = await validate_answer_claims(services.gemini, answer, evidence)
                    except Exception:
                        emit("query_citation_validation", "tool_failed", "Citation checks could not be completed", {
                            "error": "The generated claims could not be verified against the retrieved sources.",
                        })
                        raise
                    assessments = {item.claim_id: item for item in audit.assessments}
                    claims_checked = len(claims)

                    def verified_support(claim_id):
                        assessment = assessments.get(claim_id)
                        if assessment is None or not assessment.supported:
                            return [], assessment.reason if assessment else "No citation audit was returned for this claim."
                        ids = list(dict.fromkeys(assessment.source_ids))
                        if not ids or any(source_id not in valid_ids for source_id in ids):
                            return [], "The claim did not have valid supporting source IDs in the retrieved evidence."
                        return ids, assessment.reason

                    short_answer_source_ids, answer_audit_reason = verified_support("answer")
                    if short_answer_source_ids:
                        claims_supported += 1
                    else:
                        claims_removed += 1
                        answer = answer.model_copy(update={
                            "short_answer": "The retrieved sources do not sufficiently support a reliable answer."
                        })

                    verified_findings = []
                    for index, finding in enumerate(answer.key_findings, start=1):
                        finding_ids, reason = verified_support(f"finding_{index}")
                        if finding_ids:
                            claims_supported += 1
                            verified_findings.append(finding.model_copy(update={"source_ids": finding_ids}))
                        else:
                            claims_removed += 1
                        audit_assessments.append({
                            "claim_id": f"finding_{index}",
                            "supported": bool(finding_ids),
                            "source_ids": finding_ids,
                            "reason": reason[:240],
                        })
                    answer = answer.model_copy(update={"key_findings": verified_findings})
                    audit_assessments.insert(0, {
                        "claim_id": "answer",
                        "supported": bool(short_answer_source_ids),
                        "source_ids": short_answer_source_ids,
                        "reason": answer_audit_reason[:240],
                    })
                    emit("query_citation_validation", "tool_completed", LABELS["query_citation_validation"], {
                        "claims_checked": claims_checked,
                        "claims_supported": claims_supported,
                        "claims_removed": claims_removed,
                        "assessments": audit_assessments,
                    })

                cited_ids = list(dict.fromkeys(
                    short_answer_source_ids + [
                        source_id for finding in answer.key_findings for source_id in finding.source_ids
                    ]
                ))
                limitations = list(answer.limitations)
                if excluded_sources:
                    limitations.append(
                        f"{len(excluded_sources)} source(s) were excluded before synthesis because their extracted content was noisy, duplicated, too limited, or assessed as weak/unassessed."
                    )
                if claims_removed:
                    limitations.append(
                        f"The citation audit removed {claims_removed} draft claim(s) that could not be fully supported by the retrieved sources."
                    )
                confidence = answer.confidence
                if claims_removed:
                    confidence = confidence.model_copy(update={
                        "level": "low" if not short_answer_source_ids else ("medium" if confidence.level == "high" else confidence.level),
                        "reason": confidence.reason + " The citation audit removed unsupported or unverified draft claims.",
                    })
                answer = answer.model_copy(update={
                    "user_question": query,
                    "research_depth": plan.complexity,
                    "sources": [SourceReference.model_validate(source_registry[source_id]) for source_id in cited_ids],
                    "limitations": limitations,
                    "confidence": confidence,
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
                    "sources_discovered": len(attempted_urls),
                    "sources_used": len(sources), "sources_cited": len(answer.sources),
                    "sources_excluded_quality": len(excluded_sources),
                    "citation_claims_checked": claims_checked,
                    "citation_claims_supported": claims_supported,
                    "citation_claims_removed": claims_removed,
                    "research_rounds": round_number if plan.requires_web_search else 0,
                    **filter_metrics,
                }
                log.info("research completed request_id=%s depth=%s urls=%s sources=%s rounds=%s tokens=%s duration_seconds=%.2f",
                         request_id, plan.complexity, len(attempted_urls), len(sources),
                         metrics["research_rounds"], tokens["total_tokens"], metrics["duration_seconds"])
                emit("research", "research_completed", "Research complete", {
                    "answer": answer.model_dump(mode="json"),
                    "markdown": answer_to_markdown(answer, metrics, short_answer_source_ids), "metrics": metrics,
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

