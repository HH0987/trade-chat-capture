"""All configuration in one validated place. Read from environment variables (prefix TRADECHAT_).

Validation runs at startup, so a misconfigured deployment fails immediately with a clear
message instead of on the first request. `settings()` re-reads the environment each call
(it's cheap), which keeps tests and per-process overrides simple.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_JWT_SECRET_CHARS = 32  # 256 bits, the HS256 key size


class Settings(BaseSettings):
    """All configuration, read from TRADECHAT_* environment variables and checked at start-up."""

    model_config = SettingsConfigDict(env_prefix="TRADECHAT_", extra="ignore", env_ignore_empty=True)

    env: Literal["dev", "test", "prod"] = "dev"
    log: str = "INFO"
    log_format: Literal["text", "json"] = "text"

    # Database
    db_url: str = "sqlite:///data/book.db"

    # Model
    model: str = "google_genai:gemini-3.5-flash-lite"
    rpm: float = 0  # requests per minute to the model provider; 0 = unlimited
    timeout: float = 90  # seconds per model call
    max_retries: int = 4  # provider-client retries per call
    max_steps: int = 40  # agent graph step cap (each model call and tool round is a step)
    item_timeout: float = 300  # seconds for one whole extraction
    concurrency: int = 2
    retry_wait: float = 20  # base backoff (s) after a rate-limit error
    thinking_budget: int | None = None  # Gemini thinking tokens; None = provider default

    # Redis, shared by all workers: one model-call rate limit and one runner per job.
    # Unset = single process (in-memory limiter, no job lock).
    redis_url: str | None = None

    # Document search: "google_genai:gemini-embedding-001", or "hash" (offline, word matching only)
    embed_model: str = "google_genai:gemini-embedding-001"
    # Topic tagging of physical threads on arrival: "llm" (the model above) or "keywords" (offline)
    tag_engine: Literal["llm", "keywords"] = "llm"

    # API auth: hs256 = shared signing secret (dev/test), jwks = your identity provider (prod)
    auth_mode: Literal["hs256", "jwks", "none"] = "hs256"
    jwt_secret: str = ""
    jwks_url: str = ""
    jwt_audience: str = "trade-chat-capture"
    jwt_issuer: str = ""

    # Jobs: inline = run in the API process (local/dev); sqs = enqueue for the worker Lambda
    job_mode: Literal["inline", "sqs"] = "inline"
    sqs_queue_url: str = ""
    job_max_attempts: int = 3

    # Business policy
    auto_confirm_two_source: bool = False  # auto-confirm physical deals that pass the two-source check

    # Input limits
    max_messages: int = Field(default=500, ge=1)
    max_message_chars: int = Field(default=4000, ge=100)
    max_payload_chars: int = Field(default=200_000, ge=1000)

    refdata_dir: str = ""  # override directory for reference data files

    @model_validator(mode="after")
    def _prod_rules(self) -> Settings:
        if self.env == "prod":
            if self.auth_mode == "none":
                raise ValueError("auth_mode=none is not allowed in prod")
            if self.auth_mode == "hs256" and len(self.jwt_secret) < MIN_JWT_SECRET_CHARS:
                raise ValueError("prod with hs256 needs TRADECHAT_JWT_SECRET of at least 32 characters")
            if self.auth_mode == "jwks" and not (self.jwks_url and self.jwt_issuer):
                raise ValueError("auth_mode=jwks needs TRADECHAT_JWKS_URL and TRADECHAT_JWT_ISSUER")
            if self.db_url.startswith("sqlite"):
                raise ValueError("prod needs a Postgres TRADECHAT_DB_URL, not SQLite")
        if self.job_mode == "sqs" and not self.sqs_queue_url:
            raise ValueError("job_mode=sqs needs TRADECHAT_SQS_QUEUE_URL")
        return self


def settings() -> Settings:
    """Return the settings, loaded once per process."""
    return Settings()
