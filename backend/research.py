import asyncio
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator
from uuid import uuid4
from .llm import analyze_query, synthesize_research, validate_answer_claims
from .schemas import FinalAnswer, SourceReference, SSEEvent
from .tools.web_search import web_search
from .tools.web_extract import web_extract

log = logging.getLogger(__name__)
LABELS = {"query_analysis":"Understanding your question", "web_search":"Searching the web", "web_extract":"Reading websites", "research_synthesis":"Assessing evidence and writing answer", "query_citation_validation":"Checking citations"}


_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOP_WORDS = {"about", "after", "also", "and", "are", "because", "best", "between", "building", "can", "for", "from", "how", "into", "its", "more", "most", "other", "should", "that", "the", "their", "these", "this", "those", "through", "using", "what", "when", "which", "with", "would"}
_NOISE_RE = re.compile(r"^(?:accept (?:all )?cookies|we use cookies|cookie (?:settings|preferences)|privacy policy(?:\s|$)|terms of (?:use|service)(?:\s|$)|subscribe to our|sign up for|all rights reserved|skip to (?:content|main)|javascript is (?:disabled|required)|share this (?:article|page)|related articles(?:\s|$)|advertisement|sponsored content|promoted content|buy now|start your free trial|limited time offer|read more about our products)", re.I)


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


def _clean_sources(sources, max_chars: int, query: str = "") -> tuple[list, dict[str, int]]:
    query_terms = _terms(query)
    sources = sorted(sources, key=lambda source: (
        len(query_terms & _terms(source.title)) * 4 + len(query_terms & _terms(source.content)),
        len(source.content)), reverse=True)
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
            structured = bool(re.search(r"\d|\||\t", paragraph))
            if not paragraph or _NOISE_RE.search(paragraph) or (len(paragraph) < 40 and not structured) or (len(words) < 7 and not structured):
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
            blocks = content.split("\n\n")
            blocks.sort(key=lambda block: (
                len(query_terms & _terms(block)) + (2 if re.search(r"\d|\|", block) else 0),
                len(block)), reverse=True)
            selected_blocks = []
            for block in blocks:
                candidate = "\n\n".join(selected_blocks + [block])
                if len(candidate) <= source_budget:
                    selected_blocks.append(block)
            if not selected_blocks and blocks and source_budget >= 80:
                selected_blocks = [blocks[0][:source_budget].rsplit(" ", 1)[0] or blocks[0][:source_budget]]
            content = "\n\n".join(selected_blocks)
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
        f"[{source.source_id}]\n{source.content}"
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
        lines += ["---", "", f"_Evidence pages analyzed: {metrics.get('sources_used', metrics.get('sources_retained', 0))} · cited sources: {metrics.get('sources_cited', 0)}._", "",
                  f"_{token_label}: {metrics['tokens']['total_tokens']:,} total "
                  f"({metrics['tokens']['input_tokens']:,} input, {metrics['tokens']['output_tokens']:,} output{thinking_text}) "
                  f"across {metrics['tokens']['calls']} calls._", ""]
        call_log = metrics.get("gemini_call_log", [])
        if call_log:
            purposes = {}
            for call in call_log:
                purpose = call.get("purpose", "Gemini request")
                item = purposes.setdefault(purpose, {"logical": 0, "retries": 0})
                item["logical"] += 1
                item["retries"] += call.get("retry_count", 0)
            lines += ["_Gemini call breakdown: " + "; ".join(
                f"{purpose} {data['logical']}" + (f" (retries {data['retries']})" if data["retries"] else "")
                for purpose, data in purposes.items()) + "._", ""]
        if metrics.get("citation_validation_method"):
            lines += [f"_Citation validation: {metrics['citation_validation_method']}._", ""]
    return "\n".join(lines).strip() + "\n"


async def run_research(query: str, services, resource_level: str = "high") -> AsyncIterator[str]:
    request_id, sequence, started = str(uuid4()), 0, time.perf_counter()
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    disconnected = False

    def emit(tool_name, status, message, data=None):
        nonlocal sequence
        sequence += 1
        event = SSEEvent(request_id=request_id, sequence=sequence, tool_name=tool_name,
                         status=status, message=message, data=data or {})
        queue.put_nowait(f"event: {status}\ndata: {event.model_dump_json()}\n\n")

    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            emit("research", "heartbeat", "Research is still running")

    async def workflow():
        with services.gemini.track_research_usage(request_id) as usage:
            try:
                emit("research", "research_started", "Research started")
                emit("query_analysis", "tool_started", LABELS["query_analysis"])
                budgets = {"low": 4, "high": 8, "max": 12}
                selected_level = resource_level if resource_level in budgets else "high"
                url_limit = min(budgets[selected_level], services.settings.max_research_urls, 30)
                analysis_call_start = len(usage["call_log"])
                plan = await analyze_query(services.gemini, query, selected_level, url_limit)
                selected_tools = set(plan.selected_tools)
                analysis_calls = usage["call_log"][analysis_call_start:]
                reserve = max(1, url_limit // 4) if "web_extract" in selected_tools else 0
                emit("query_analysis", "tool_completed", LABELS["query_analysis"], {
                    "depth": plan.complexity, "resource_level": {"low": "Low", "high": "Medium", "max": "High"}[selected_level],
                    "resource_level_api": selected_level, "url_count": url_limit,
                    "selected_tools": plan.selected_tools, "plan": plan.research_plan,
                    "queries": plan.search_queries, "direct_answer": plan.answer is not None,
                    "initial_url_budget": url_limit - reserve, "reserved_url_budget": reserve,
                    "gemini_logical_calls": len(analysis_calls),
                    "gemini_api_calls": sum(item.get("provider_attempts", 1) for item in analysis_calls),
                    "gemini_retry_count": sum(item.get("retry_count", 0) for item in analysis_calls),
                    "gemini_call_log": analysis_calls,
                })

                if not selected_tools:
                    answer = plan.answer
                    if answer is None:
                        raise ValueError("Direct-answer plan did not include a structured answer")
                    answer = answer.model_copy(update={"user_question": query, "research_depth": plan.complexity})
                    answer = answer.model_copy(update={"sources": [], "short_answer_source_ids": [],
                        "key_findings": [item.model_copy(update={"source_ids": []}) for item in answer.key_findings]})
                    await _emit_completion(answer, [], [], [], {}, usage, selected_level, 0, started, emit)
                    return

                queries = plan.search_queries
                if "web_search" in selected_tools and not queries:
                    raise ValueError("Research plan requires web search but supplied no search queries")
                if "web_extract" in selected_tools and "web_search" not in selected_tools:
                    raise ValueError("Web extraction requires web search")

                # Reserve at least one URL and roughly one quarter of the budget for a targeted retry.
                reserved_urls = max(1, url_limit // 4) if "web_extract" in selected_tools else 0
                first_round_budget = url_limit - reserved_urls if reserved_urls else url_limit
                source_candidates = []
                discovery_results = []
                attempted_urls: set[str] = set()
                rejected_sources: list[dict] = []
                extracted_failures: list[dict] = []
                source_sequence = 0
                raw_chars = 0
                synthesis = None
                sources = []
                round_number = 0

                for round_number in range(1, 3 if reserved_urls else 2):
                    round_budget = first_round_budget if round_number == 1 else url_limit - len(attempted_urls)
                    if round_budget <= 0:
                        break
                    per_query = min(round_budget, max(3, math.ceil(round_budget * 1.5 / max(1, len(queries)))))
                    emit("web_search", "tool_started", LABELS["web_search"], {
                        "queries": queries, "round": round_number, "target_urls": round_budget,
                    })
                    search = await web_search(queries, per_query)
                    ranked = _rank_search_results(search.results, query, queries)
                    selected = []
                    for result in ranked:
                        canonical = str(result.url).rstrip("/").lower()
                        if canonical in attempted_urls:
                            continue
                        attempted_urls.add(canonical)
                        selected.append(result)
                        if len(selected) >= round_budget:
                            break
                    emit("web_search", "tool_completed" if selected else "tool_failed", LABELS["web_search"], {
                        "count": len(search.results), "selected": len(selected), "selected_urls": [str(x.url) for x in selected],
                        "target_urls": round_budget, "engine": sorted({r.search_engine for r in search.results}),
                        "errors": search.errors, "round": round_number,
                    })

                    if "web_extract" not in selected_tools:
                        discovery_results.extend(selected)
                    elif selected:
                        emit("web_extract", "tool_started", LABELS["web_extract"], {
                            "count": len(selected), "urls": [str(x.url) for x in selected], "round": round_number,
                        })
                        extracted = await web_extract([str(x.url) for x in selected], services.http,
                            services.settings.max_content_chars, services.settings.max_concurrency,
                            getattr(services, "browser", None))
                        for item in extracted.results:
                            if item.status == "success":
                                source_sequence += 1
                                raw_chars += len(item.content)
                                source_candidates.append(item.model_copy(update={"source_id": f"S{source_sequence}"}))
                            else:
                                extracted_failures.append({"url": str(item.url), "error": item.error or "Extraction failed"})
                        emit("web_extract", "tool_completed", LABELS["web_extract"], {
                            "successful": sum(x.status == "success" for x in extracted.results),
                            "failed": sum(x.status != "success" for x in extracted.results),
                            "failed_sources": [{"url": str(x.url), "error": x.error} for x in extracted.results if x.status != "success"],
                            "raw_extracted_content_chars": raw_chars, "round": round_number,
                        })

                    if "web_extract" not in selected_tools:
                        sources_meta = [{"id": f"S{i}", "title": item.title, "url": str(item.url),
                                         "author": None, "published_at": None}
                                        for i, item in enumerate(discovery_results, 1)]
                        evidence = "DISCOVERY-ONLY MODE. Search results are unverified leads. Do not state or imply that snippets verify page contents.\n\n" + "\n\n".join(
                            f"[{i}] {item.title}\nURL: {item.url}\nUNVERIFIED SEARCH SNIPPET: {item.snippet}"
                            for i, item in enumerate(discovery_results, 1))
                        synthesis_call_start = len(usage["call_log"])
                        emit("research_synthesis", "tool_started", LABELS["research_synthesis"], {"round": round_number})
                        synthesis = await _synthesize(services, query, plan, evidence, sources_meta)
                        synthesis_calls = usage["call_log"][synthesis_call_start:]
                        emit("research_synthesis", "tool_completed", LABELS["research_synthesis"], {
                            "round": round_number, "sufficient": synthesis.sufficient,
                            "summary": synthesis.summary, "missing": synthesis.missing_evidence,
                            "contradictions": synthesis.contradictions,
                            "source_assessments": [x.model_dump() for x in synthesis.source_assessments],
                            "gemini_logical_calls": len(synthesis_calls),
                            "gemini_api_calls": sum(item.get("provider_attempts", 1) for item in synthesis_calls),
                            "gemini_retry_count": sum(item.get("retry_count", 0) for item in synthesis_calls),
                            "gemini_call_log": synthesis_calls,
                        })
                        break

                    raw_sources = list(source_candidates)
                    sources, clean_metrics = _clean_sources(source_candidates, services.settings.max_evidence_chars, query)
                    sources = _rank_sources(sources, query)
                    retained_ids = {s.source_id for s in sources}
                    for item in raw_sources:
                        if item.source_id not in retained_ids:
                            rejected_sources.append({"source_id": item.source_id,
                                "reason": "Content was too short, boilerplate-heavy, duplicated, or outside the evidence-size limit."})
                    emit("web_extract", "tool_completed", LABELS["web_extract"], {
                        "successful": len(source_candidates), "failed": len(extracted_failures),
                        "sources_retained_before_quality_review": len(sources), "round": round_number,
                        "cleaned_evidence_chars": clean_metrics["evidence_content_chars"],
                        "raw_extracted_content_chars": raw_chars,
                        "content_removed_percent": round(100 * max(0, 1 - clean_metrics["evidence_content_chars"] / max(1, raw_chars)), 1),
                        "noise_paragraphs_removed": clean_metrics["noise_paragraphs_removed"],
                        "duplicate_paragraphs_removed": clean_metrics["duplicate_paragraphs_removed"],
                    })
                    if not sources:
                        break
                    source_meta = [{"id": s.source_id, "title": s.title, "url": str(s.url),
                                    "author": s.author, "published_at": s.published_at} for s in sources]
                    evidence = _source_evidence(sources)
                    synthesis_call_start = len(usage["call_log"])
                    emit("research_synthesis", "tool_started", LABELS["research_synthesis"], {
                        "round": round_number, "sources": len(sources),
                    })
                    synthesis = await _synthesize(services, query, plan, evidence, source_meta)
                    synthesis_calls = usage["call_log"][synthesis_call_start:]
                    assessments = {x.source_id: x for x in synthesis.source_assessments}
                    kept_ids = {s.source_id for s in sources if assessments.get(s.source_id) and assessments[s.source_id].quality != "weak"}
                    assessment_events = [{"source_id": s.source_id,
                                          "quality": assessments[s.source_id].quality if s.source_id in assessments else "unassessed",
                                          "decision": "kept" if s.source_id in kept_ids else "excluded",
                                          "reason": (assessments[s.source_id].reason if s.source_id in assessments else "Missing assessment")[:240]}
                                         for s in sources]
                    for source in sources:
                        assessment = assessments.get(source.source_id)
                        if source.source_id not in kept_ids:
                            rejected_sources.append({"source_id": source.source_id,
                                "reason": assessment.reason if assessment else "No source assessment was returned."})
                    source_candidates = [x for x in source_candidates if x.source_id in kept_ids]
                    sources, clean_metrics = _clean_sources(source_candidates, services.settings.max_evidence_chars, query)
                    sources = _rank_sources(sources, query)
                    emit("research_synthesis", "tool_completed", LABELS["research_synthesis"], {
                        "round": round_number, "sufficient": synthesis.sufficient,
                        "summary": synthesis.summary, "missing": synthesis.missing_evidence,
                        "contradictions": synthesis.contradictions, "source_assessments": assessment_events,
                        "sources_kept": len(sources), "sources_rejected": len(rejected_sources),
                        "gemini_logical_calls": len(synthesis_calls),
                        "gemini_api_calls": sum(item.get("provider_attempts", 1) for item in synthesis_calls),
                        "gemini_retry_count": sum(item.get("retry_count", 0) for item in synthesis_calls),
                        "gemini_call_log": synthesis_calls,
                    })
                    can_retry = (not synthesis.sufficient and round_number == 1 and reserved_urls > 0
                                 and bool(synthesis.refined_queries) and len(attempted_urls) < url_limit)
                    if can_retry:
                        queries = synthesis.refined_queries
                        emit("research", "research_depth_changed", "Searching for targeted additional evidence", {
                            "round": round_number + 1, "reason": synthesis.summary,
                            "reserved_url_budget": url_limit - len(attempted_urls),
                        })
                        continue
                    break

                if "web_extract" in selected_tools and not sources:
                    detail = ("; ".join(x["reason"] for x in rejected_sources) or
                              "; ".join(x["error"] for x in extracted_failures) or "No usable extracted pages")
                    emit("research", "research_failed", "Research could not retrieve usable web evidence", {
                        "error": detail[:1000], "extracted_failures": extracted_failures,
                        "rejected_sources": rejected_sources,
                    })
                    return
                if synthesis is None or synthesis.answer is None:
                    emit("research", "research_failed", "Research could not produce an evidence-backed answer", {
                        "error": "No validated answer was returned from the available evidence.",
                    })
                    return

                answer = synthesis.answer
                source_registry = {str(item["id"]): item for item in source_meta}
                assessment_map = {item.source_id: item for item in synthesis.source_assessments}
                allowed_ids = {sid for sid, assessment in assessment_map.items() if assessment.quality != "weak"} if "web_extract" in selected_tools else set(source_registry)
                short_ids = _valid_ids(answer.short_answer_source_ids, source_registry, allowed_ids)
                findings = []
                for finding in answer.key_findings:
                    ids = _valid_ids(finding.source_ids, source_registry, allowed_ids)
                    if finding.source_ids and not ids:
                        continue
                    if selected_tools and not ids:
                        continue
                    findings.append(finding.model_copy(update={"source_ids": ids}))
                answer = answer.model_copy(update={"key_findings": findings})
                answer = answer.model_copy(update={"short_answer_source_ids": short_ids})
                answer, short_ids, audit_events, claims_removed, validation_method = await _validate_citations(
                    services, selected_level, answer, sources, source_registry, allowed_ids, evidence, emit, usage)
                answer = answer.model_copy(update={"short_answer_source_ids": short_ids})
                cited_ids = list(dict.fromkeys(short_ids + [sid for f in answer.key_findings for sid in f.source_ids]))
                limitations = list(answer.limitations)
                if synthesis.missing_evidence:
                    limitations.extend(synthesis.missing_evidence)
                if synthesis.contradictions:
                    limitations.extend(synthesis.contradictions)
                if not synthesis.sufficient:
                    limitations.append("Available evidence remained incomplete after the bounded research budget.")
                if rejected_sources:
                    limitations.append(f"{len(rejected_sources)} source(s) were rejected during evidence quality review.")
                if claims_removed:
                    limitations.append(f"Citation validation removed {claims_removed} unsupported claim(s).")
                answer = answer.model_copy(update={
                    "user_question": query, "research_depth": plan.complexity,
                    "sources": [SourceReference.model_validate(source_registry[sid]) for sid in cited_ids if sid in source_registry],
                    "limitations": list(dict.fromkeys(limitations)),
                })
                removed_percent = round(100 * max(0, 1 - clean_metrics["evidence_content_chars"] / max(1, raw_chars)), 1)
                metrics = {
                    "duration_seconds": round(time.perf_counter() - started, 2), "gemini_calls": usage["calls"],
                    "gemini_call_log": usage["call_log"],
                    "tokens": {"source": "estimated" if usage["calls_without_usage"] else "provider",
                        "calls": usage["calls"], "input_tokens": usage["input_tokens"] + usage["estimated_input_tokens"],
                        "output_tokens": usage["output_tokens"] + usage["estimated_output_tokens"],
                        "thoughts_tokens": usage["thoughts_tokens"],
                        "total_tokens": usage["total_tokens"] + usage["estimated_total_tokens"]},
                    "urls_requested": url_limit, "urls_attempted": len(attempted_urls), "sources_discovered": len(attempted_urls),
                    "sources_retained": len(sources), "sources_rejected": len(rejected_sources) + len(extracted_failures),
                    "sources_used": len(sources),
                    "sources_cited": len(answer.sources), "research_rounds": round_number,
                    "raw_extracted_content_chars": raw_chars, "cleaned_evidence_chars": clean_metrics["evidence_content_chars"],
                    "content_removed_percent": removed_percent, "citation_validation_method": validation_method,
                    "citation_claims_checked": len(audit_events), "citation_claims_removed": claims_removed,
                    "extraction_failures": extracted_failures, "rejected_source_details": rejected_sources,
                }
                await _emit_completion(answer, short_ids, sources, rejected_sources, metrics, usage, selected_level, round_number, started, emit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("research failed request_id=%s", request_id)
                emit("research", "research_failed", "Research could not be completed", {
                    "error": type(exc).__name__, "detail": str(exc)[:400],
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


async def _synthesize(services, query, plan, evidence, sources):
    from .llm import synthesize_research
    return await synthesize_research(services.gemini, query, plan.complexity, evidence,
                                     json.dumps(sources, ensure_ascii=False))


def _rank_sources(sources, query):
    terms = _terms(query)
    return sorted(sources, key=lambda source: (
        len(terms & _terms(source.title)) * 3 + len(terms & _terms(source.content)),
        len(source.content)), reverse=True)


def _valid_ids(ids, registry, allowed):
    return list(dict.fromkeys(str(sid) for sid in ids if str(sid) in registry and str(sid) in allowed))


async def _validate_citations(services, resource_level, answer, sources, registry, allowed, evidence, emit, usage):
    short_ids = _valid_ids(answer.short_answer_source_ids, registry, allowed)
    removed = 0
    events = []
    method = "local_id_and_metadata"
    if resource_level == "max" and sources:
        call_start = len(usage["call_log"])
        emit("query_citation_validation", "tool_started", LABELS["query_citation_validation"], {
            "claims": 1 + len(answer.key_findings), "sources": len(sources), "validation_method": "independent_model"})
        audit = await validate_answer_claims(services.gemini, answer, _source_evidence(sources))
        audit_calls = usage["call_log"][call_start:]
        by_claim = {x.claim_id: x for x in audit.assessments}
        short = by_claim.get("answer")
        short_ids = _valid_ids(short.source_ids if short and short.supported else [], registry, allowed)
        if not short_ids:
            removed += 1
            answer = answer.model_copy(update={"short_answer": "The retrieved sources do not sufficiently support a reliable answer."})
        findings = []
        for i, finding in enumerate(answer.key_findings, 1):
            assessment = by_claim.get(f"finding_{i}")
            ids = _valid_ids(assessment.source_ids if assessment and assessment.supported else [], registry, allowed)
            if ids:
                findings.append(finding.model_copy(update={"source_ids": ids}))
            else:
                removed += 1
            events.append({"claim_id": f"finding_{i}", "supported": bool(ids), "source_ids": ids,
                           "reason": assessment.reason[:240] if assessment else "No audit result"})
        answer = answer.model_copy(update={"key_findings": findings})
        answer = answer.model_copy(update={"short_answer_source_ids": short_ids})
        events.insert(0, {"claim_id": "answer", "supported": bool(short_ids), "source_ids": short_ids,
                          "reason": short.reason[:240] if short else "No audit result"})
        method = "independent_model_claim_audit"
        emit("query_citation_validation", "tool_completed", LABELS["query_citation_validation"], {
            "claims_checked": len(events), "claims_removed": removed, "assessments": events,
            "validation_method": method, "gemini_logical_calls": len(audit_calls),
            "gemini_api_calls": sum(item.get("provider_attempts", 1) for item in audit_calls),
            "gemini_call_log": audit_calls})
    else:
        short_ids = _valid_ids(answer.short_answer_source_ids, registry, allowed)
        if registry and not short_ids:
            answer = answer.model_copy(update={"short_answer": "The retrieved material did not provide a cited basis for a reliable summary."})
            removed += 1
        events.append({"claim_id": "answer", "source_ids": short_ids,
                       "metadata_valid": bool(short_ids) if registry else True})
        findings = []
        for finding in answer.key_findings:
            ids = _valid_ids(finding.source_ids, registry, allowed)
            if registry and not ids:
                removed += 1
                continue
            findings.append(finding.model_copy(update={"source_ids": ids}))
            events.append({"claim": finding.title, "source_ids": ids, "metadata_valid": all(sid in registry for sid in ids)})
        answer = answer.model_copy(update={"key_findings": findings})
        answer = answer.model_copy(update={"short_answer_source_ids": short_ids})
    return answer, short_ids, events, removed, method


async def _emit_completion(answer, short_ids, sources, rejected_sources, metrics, usage, resource_level, rounds, started, emit):
    if not metrics:
        metrics = {
            "gemini_call_log": usage["call_log"], "gemini_calls": usage["calls"],
            "duration_seconds": round(time.perf_counter() - started, 2), "resource_level": resource_level,
            "citation_validation_method": "not_applicable_direct_answer", "research_rounds": 0,
            "tokens": {"source": "estimated" if usage["calls_without_usage"] else "provider",
                "calls": usage["calls"], "input_tokens": usage["input_tokens"] + usage["estimated_input_tokens"],
                "output_tokens": usage["output_tokens"] + usage["estimated_output_tokens"],
                "thoughts_tokens": usage["thoughts_tokens"],
                "total_tokens": usage["total_tokens"] + usage["estimated_total_tokens"]},
            "sources_discovered": 0, "sources_retained": 0, "sources_rejected": 0, "sources_cited": 0,
        }
    metrics["gemini_call_log"] = usage["call_log"]
    metrics["gemini_calls"] = usage["calls"]
    metrics["duration_seconds"] = round(time.perf_counter() - started, 2)
    metrics["resource_level"] = resource_level
    metrics.setdefault("sources_used", metrics.get("sources_retained", 0))
    tokens = metrics.get("tokens")
    log.info("research completed request_id=%s resource_level=%s sources=%s rejected=%s rounds=%s gemini_calls=%s tokens=%s duration_seconds=%.2f",
             usage["call_log"][0]["request_id"] if usage["call_log"] else "unknown", resource_level,
             len(sources), len(rejected_sources), rounds, usage["calls"], tokens, time.perf_counter() - started)
    emit("research", "research_completed", "Research complete", {
        "answer": answer.model_dump(mode="json"),
        "markdown": answer_to_markdown(answer, metrics, short_ids), "metrics": metrics,
    })
