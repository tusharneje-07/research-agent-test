import json
import math
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import httpx
from pydantic import ValidationError
from open_keypool import AsyncKeyPool, AllKeysExhaustedError
from .schemas import QueryPlan, EvidenceEvaluation, FinalAnswer, CitationAudit

_research_usage: ContextVar[dict | None] = ContextVar("research_usage", default=None)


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
        required = {"query_research_planning", "query_evidence_evaluation", "query_answer", "query_citation_validation"}
        if set(self.prompts) != required:
            raise ValueError("System prompt set is incomplete or contains unknown prompts")
        self.calls = 0

    @contextmanager
    def track_research_usage(self):
        usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "thoughts_tokens": 0,
                 "total_tokens": 0, "estimated_input_tokens": 0, "estimated_output_tokens": 0,
                 "estimated_total_tokens": 0, "calls_with_usage": 0, "calls_without_usage": 0}
        token = _research_usage.set(usage)
        try:
            yield usage
        finally:
            _research_usage.reset(token)

    async def generate_json(self, prompt_name: str, user_text: str, model_type):
        if not self.pool:
            raise RuntimeError("No Gemini API keys configured")
        schema = json.dumps(model_type.model_json_schema(), separators=(",", ":"))
        instruction = f"{user_text}\n\nReturn ONLY valid JSON matching this schema exactly. Do not omit required fields:\n{schema}"
        for attempt in range(2):
            body = {"systemInstruction": {"parts": [{"text": self.prompts[prompt_name]}]},
                    "contents": [{"role": "user", "parts": [{"text": instruction}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}}
            async def request(key):
                scoped_usage = _research_usage.get()
                if scoped_usage is not None:
                    scoped_usage["calls"] += 1
                response = await self.http.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.gemini_model}:generateContent",
                    headers={"x-goog-api-key": key}, json=body)
                response.raise_for_status()
                return response
            self.calls += 1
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
                if has_usage:
                    scoped_usage["calls_with_usage"] += 1
                    scoped_usage["input_tokens"] += prompt_tokens
                    scoped_usage["output_tokens"] += output_tokens
                    scoped_usage["thoughts_tokens"] += thoughts_tokens
                    scoped_usage["total_tokens"] += total_tokens
                else:
                    scoped_usage["calls_without_usage"] += 1
            text = payload["candidates"][0]["content"]["parts"][0]["text"].strip()
            scoped_usage = _research_usage.get()
            if scoped_usage is not None and not has_usage:
                estimated_input = math.ceil((len(self.prompts[prompt_name]) + len(instruction)) / 4)
                estimated_output = math.ceil(len(text) / 4)
                scoped_usage["estimated_input_tokens"] += estimated_input
                scoped_usage["estimated_output_tokens"] += estimated_output
                scoped_usage["estimated_total_tokens"] += estimated_input + estimated_output
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            try:
                return model_type.model_validate(json.loads(text))
            except (json.JSONDecodeError, ValidationError):
                if attempt == 1:
                    raise
                instruction = f"Your previous JSON did not validate. Correct it and return ONLY the complete JSON object.\n{user_text}\nSchema:\n{schema}"


async def analyze_query(client: GeminiClient, query: str, resource_level: str = "high", url_budget: int | None = None) -> QueryPlan:
    budget_note = f"\nUser-selected research resource level: {resource_level} ({url_budget} maximum pages). Match url_count to this limit." if url_budget else ""
    return await client.generate_json("query_research_planning", f"User question:\n{query}{budget_note}", QueryPlan)


async def evaluate_evidence(client: GeminiClient, query: str, evidence: str) -> EvidenceEvaluation:
    return await client.generate_json("query_evidence_evaluation", f"Question:\n{query}\nEvidence:\n{evidence}", EvidenceEvaluation)


async def generate_answer(client: GeminiClient, query: str, depth: str, evidence: str, sources: str) -> FinalAnswer:
    return await client.generate_json("query_answer", f"Question:\n{query}\nDepth: {depth}\nSources (use only these IDs):\n{sources}\nReview all supplied evidence and use every source that contributes distinct, relevant support; do not arbitrarily cite only a small subset. Do not cite irrelevant or duplicate material just to increase citation counts.\nEvidence:\n{evidence[:60000]}", FinalAnswer)


async def validate_answer_claims(client: GeminiClient, answer: FinalAnswer, evidence: str) -> CitationAudit:
    claims = [{"claim_id": "answer", "text": answer.short_answer}]
    claims.extend({"claim_id": f"finding_{index}", "text": finding.content}
                   for index, finding in enumerate(answer.key_findings, start=1))
    return await client.generate_json(
        "query_citation_validation",
        f"Draft claims to audit:\n{json.dumps(claims, ensure_ascii=False)}\n\nExtracted evidence:\n{evidence}",
        CitationAudit,
    )

