import json
from pathlib import Path
import httpx
from pydantic import ValidationError
from open_keypool import AsyncKeyPool, AllKeysExhaustedError
from .schemas import QueryPlan, EvidenceEvaluation, FinalAnswer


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
        required = {"query_research_planning", "query_evidence_evaluation", "query_answer"}
        if set(self.prompts) != required:
            raise ValueError("System prompt set is incomplete or contains unknown prompts")
        self.calls = 0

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
            text = payload["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            try:
                return model_type.model_validate(json.loads(text))
            except (json.JSONDecodeError, ValidationError):
                if attempt == 1:
                    raise
                instruction = f"Your previous JSON did not validate. Correct it and return ONLY the complete JSON object.\n{user_text}\nSchema:\n{schema}"


async def analyze_query(client: GeminiClient, query: str) -> QueryPlan:
    return await client.generate_json("query_research_planning", f"User question:\n{query}", QueryPlan)


async def evaluate_evidence(client: GeminiClient, query: str, evidence: str) -> EvidenceEvaluation:
    return await client.generate_json("query_evidence_evaluation", f"Question:\n{query}\nEvidence:\n{evidence[:50000]}", EvidenceEvaluation)


async def generate_answer(client: GeminiClient, query: str, depth: str, evidence: str, sources: str) -> FinalAnswer:
    return await client.generate_json("query_answer", f"Question:\n{query}\nDepth: {depth}\nSources (use only these IDs):\n{sources}\nEvidence:\n{evidence[:60000]}", FinalAnswer)

