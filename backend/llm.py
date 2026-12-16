import json
import logging
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

import httpx
from open_keypool import AsyncKeyPool, AllKeysExhaustedError
from pydantic import ValidationError

from .schemas import CitationAudit, QueryPlan, ResearchSynthesis

log = logging.getLogger(__name__)
_research_usage: ContextVar[dict | None] = ContextVar("research_usage", default=None)
_request_id: ContextVar[str | None] = ContextVar("research_request_id", default=None)


class GeminiClient:
    def __init__(self, settings, http_client: httpx.AsyncClient):
        self.settings = settings
        self.http = http_client
        self.pool = AsyncKeyPool(keys=settings.google_gemini_api_keys, provider="gemini", strategy="round_robin") if settings.google_gemini_api_keys else None
        self.prompts = {}
        for path in (Path(__file__).parent / "system_prompts").glob("*.json"):
            data = json.loads(path.read_text())
            if not all(data.get(key) for key in ("name", "version", "system_prompt")):
                raise ValueError(f"Invalid system prompt: {path.name}")
            self.prompts[data["name"]] = data["system_prompt"]
        required = {"query_analysis", "research_synthesis", "query_citation_validation"}
        if set(self.prompts) != required:
            raise ValueError("System prompt set is incomplete or contains unknown prompts")
        self.calls = 0

    @contextmanager
    def track_research_usage(self, request_id: str | None = None):
        usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "thoughts_tokens": 0,
                 "total_tokens": 0, "estimated_input_tokens": 0, "estimated_output_tokens": 0,
                 "estimated_total_tokens": 0, "calls_with_usage": 0, "calls_without_usage": 0,
                 "call_log": []}
        usage_token = _research_usage.set(usage)
        request_token = _request_id.set(request_id)
        try:
            yield usage
        finally:
            _research_usage.reset(usage_token)
            _request_id.reset(request_token)

    async def generate_json(self, prompt_name: str, user_text: str, model_type, purpose: str | None = None):
        if not self.pool:
            raise RuntimeError("No Gemini API keys configured")
        purpose = purpose or prompt_name
        schema = json.dumps(model_type.model_json_schema(), separators=(",", ":"))
        instruction = f"{user_text}\n\nReturn ONLY valid JSON matching this schema exactly. Do not omit required fields:\n{schema}"
        for attempt in range(2):
            call_started = time.perf_counter()
            body = {"systemInstruction": {"parts": [{"text": self.prompts[prompt_name]}]},
                    "contents": [{"role": "user", "parts": [{"text": instruction}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}}

            async def request(key):
                call_record["provider_attempts"] += 1
                scoped_usage = _research_usage.get()
                if scoped_usage is not None:
                    scoped_usage["calls"] += 1
                response = await self.http.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:generateContent",
                    headers={"x-goog-api-key": key}, json=body)
                response.raise_for_status()
                return response

            self.calls += 1
            call_record = {"request_id": _request_id.get(), "purpose": purpose, "model": self.settings.gemini_model,
                           "attempt": attempt + 1, "retry_count": attempt, "provider_attempts": 0,
                           "started_at": datetime.now(timezone.utc).isoformat(), "tokens": None}
            try:
                try:
                    response = await self.pool.call(request)
                except AllKeysExhaustedError as exc:
                    raise RuntimeError("Gemini rejected all configured API keys. Check GOOGLE_GEMINI_API_KEYS in backend/.env.") from exc
                payload = response.json()
                usage = payload.get("usageMetadata", {})
                scoped_usage = _research_usage.get()
                has_usage = any(key in usage for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount"))
                if scoped_usage is not None:
                    prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
                    output_tokens = int(usage.get("candidatesTokenCount", 0) or 0)
                    thoughts_tokens = int(usage.get("thoughtsTokenCount", 0) or 0)
                    total_tokens = int(usage.get("totalTokenCount", 0) or (prompt_tokens + output_tokens + thoughts_tokens))
                    call_record["tokens"] = {"input": prompt_tokens, "output": output_tokens,
                                              "thoughts": thoughts_tokens, "total": total_tokens,
                                              "source": "provider" if has_usage else "estimated"}
                    if has_usage:
                        scoped_usage["calls_with_usage"] += 1
                        scoped_usage["input_tokens"] += prompt_tokens
                        scoped_usage["output_tokens"] += output_tokens
                        scoped_usage["thoughts_tokens"] += thoughts_tokens
                        scoped_usage["total_tokens"] += total_tokens
                    else:
                        scoped_usage["calls_without_usage"] += 1
                text = payload["candidates"][0]["content"]["parts"][0]["text"].strip()
                if scoped_usage is not None and not has_usage:
                    estimated_input = math.ceil((len(self.prompts[prompt_name]) + len(instruction)) / 4)
                    estimated_output = math.ceil(len(text) / 4)
                    scoped_usage["estimated_input_tokens"] += estimated_input
                    scoped_usage["estimated_output_tokens"] += estimated_output
                    scoped_usage["estimated_total_tokens"] += estimated_input + estimated_output
                    call_record["tokens"] = {"input": estimated_input, "output": estimated_output,
                                              "thoughts": 0, "total": estimated_input + estimated_output,
                                              "source": "estimated"}
                if text.startswith("```"):
                    text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
                try:
                    result = model_type.model_validate(json.loads(text))
                except (json.JSONDecodeError, ValidationError):
                    if attempt == 1:
                        raise
                    instruction = f"Your previous JSON did not validate. Correct it and return ONLY the complete JSON object.\n{user_text}\nSchema:\n{schema}"
                    continue
                return result
            except Exception as exc:
                call_record["error"] = type(exc).__name__
                raise
            finally:
                call_record["retry_count"] = max(attempt, call_record["provider_attempts"] - 1)
                call_record["duration_seconds"] = round(time.perf_counter() - call_started, 3)
                call_record["finished_at"] = datetime.now(timezone.utc).isoformat()
                usage_context = _research_usage.get()
                if usage_context is not None:
                    usage_context["call_log"].append(call_record)
                log.info("gemini call request_id=%s purpose=%s model=%s retry_count=%s tokens=%s duration_seconds=%.3f error=%s",
                         call_record["request_id"], purpose, self.settings.gemini_model, attempt,
                         call_record.get("tokens"), call_record["duration_seconds"], call_record.get("error"))


async def analyze_query(client: GeminiClient, query: str, resource_level: str, url_budget: int) -> QueryPlan:
    budget_note = f"\nUser-selected resource budget: {resource_level} ({url_budget} maximum pages). Resource selection is independent of query complexity. Reserve part of this page budget for an additional search round if evidence is insufficient."
    return await client.generate_json("query_analysis", f"User question:\n{query}{budget_note}", QueryPlan, "query_analysis")


async def synthesize_research(client: GeminiClient, query: str, depth: str, evidence: str,
                              sources: str, require_sufficiency: bool = True) -> ResearchSynthesis:
    text = (f"Question:\n{query}\nComplexity: {depth}\nEvidence sufficient to stop research only if core requirements are supported: {require_sufficiency}\n"
            f"Source registry (IDs and metadata):\n{sources}\nRetrieved evidence:\n{evidence[:60000]}")
    return await client.generate_json("research_synthesis", text, ResearchSynthesis, "evidence_evaluation_and_answer")


async def validate_answer_claims(client: GeminiClient, answer, evidence: str) -> CitationAudit:
    claims = [{"claim_id": "answer", "text": answer.short_answer}]
    claims.extend({"claim_id": f"finding_{index}", "text": finding.content}
                   for index, finding in enumerate(answer.key_findings, start=1))
    return await client.generate_json(
        "query_citation_validation",
        f"Draft claims to audit:\n{json.dumps(claims, ensure_ascii=False)}\n\nExtracted evidence:\n{evidence}",
        CitationAudit, "independent_citation_validation",
    )
