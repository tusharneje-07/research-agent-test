import json
from pathlib import Path
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_gemini_api_keys: list[str] = Field(default_factory=list, validation_alias="GOOGLE_GEMINI_API_KEYS")
    gemini_model: str = Field("gemini-3.1-flash-lite", validation_alias="GEMINI_MODEL")
    allowed_origins: str = Field("http://localhost:5173", validation_alias="ALLOWED_ORIGINS")
    request_timeout_seconds: float = Field(90, validation_alias="REQUEST_TIMEOUT_SECONDS")
    max_concurrency: int = Field(4, validation_alias="MAX_CONCURRENCY")
    max_content_chars: int = Field(12000, validation_alias="MAX_CONTENT_CHARS")
    max_research_rounds: int = Field(3, validation_alias="MAX_RESEARCH_ROUNDS")
    max_research_urls: int = Field(30, ge=1, le=30, validation_alias="MAX_RESEARCH_URLS")
    max_evidence_chars: int = Field(45000, ge=1000, validation_alias="MAX_EVIDENCE_CHARS")
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parent / ".env", extra="ignore")

    @field_validator("google_gemini_api_keys", mode="before")
    @classmethod
    def parse_keys(cls, value):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                value = [value]
        return list(dict.fromkeys(k.strip() for k in (value or []) if k and k.strip()))

    @property
    def origins(self) -> list[str]:
        return [item.strip() for item in self.allowed_origins.split(",") if item.strip()]


BASE_DIR = Path(__file__).resolve().parent

