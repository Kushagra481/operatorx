"""Process configuration. Every field maps to an ``OPERATORX_*`` environment variable."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]
ProviderName = Literal["rules", "openai", "anthropic", "gemini", "openai_compatible"]
VoiceName = Literal["browser", "openai_realtime", "modular", "fake"]
NetworkGuard = Literal["documents", "strict"]


class Settings(BaseSettings):
    """Validated settings; defaults run locally with no credentials or services."""

    model_config = SettingsConfigDict(env_prefix="OPERATORX_", env_file=".env", extra="ignore")

    # Service
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    api_token: SecretStr | None = None
    #: Accept connections without a token on a non-loopback address. Meant for containers whose
    #: port is published on loopback only.
    allow_unauthenticated: bool = False
    allowed_hosts: CsvList = ["localhost", "127.0.0.1"]
    allowed_origins: CsvList = ["http://localhost:3000", "http://127.0.0.1:3000"]
    #: Address people open when this runs behind a proxy, such as https://agent.example.com. Its
    #: host and origin are accepted in addition to the lists above.
    public_url: str = ""
    #: An exported dashboard to serve at "/", so that one process is enough.
    web_dir: Path | None = None
    data_dir: Path = Path("data")
    database_url: str = "sqlite+aiosqlite:///data/operatorx.db"
    redis_url: str | None = None
    encryption_key: SecretStr | None = None
    otel_enabled: bool = False
    auto_migrate: bool = True

    # Models. "provider:model" per role; blank roles inherit the default.
    model_default: str = "rules:deterministic"
    model_fast: str = ""
    model_planner: str = ""
    model_grounding: str = ""
    model_vision: str = ""
    model_verifier: str = ""
    model_timeout_s: float = 90.0
    model_prices: str = ""
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    openai_compatible_base_url: str = "http://localhost:11434/v1"
    openai_compatible_api_key: SecretStr = SecretStr("local")
    #: Sent as ``reasoning_effort`` when set. "none" stops local models from thinking at length.
    openai_compatible_reasoning_effort: str = ""

    # Voice
    voice_provider: VoiceName = "browser"
    realtime_model: str = ""
    realtime_transcription_model: str = ""
    realtime_base_url: str = ""
    realtime_voice: str = "marin"
    speech_base_url: str = "http://localhost:8880/v1"
    speech_api_key: SecretStr = SecretStr("local")
    stt_model: str = ""
    tts_model: str = ""
    tts_voice: str = ""

    # Browser and network policy
    headless: bool = True
    browser_sandbox: bool = True
    allowed_domains: CsvList = []
    blocked_domains: CsvList = []
    private_hosts: CsvList = []
    network_guard: NetworkGuard = "documents"
    max_download_mb: int = 50
    action_timeout_s: float = 8.0
    navigation_timeout_s: float = 30.0

    # Budgets
    max_task_seconds: int = 900
    max_model_calls: int = 120
    max_actions: int = 100
    max_step_retries: int = 4
    max_replans: int = 6
    approval_ttl_s: int = 900
    rate_limit_per_minute: int = 120

    @field_validator(
        "allowed_origins",
        "allowed_hosts",
        "allowed_domains",
        "blocked_domains",
        "private_hosts",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @model_validator(mode="after")
    def _accept_public_url(self) -> Self:
        if self.public_url:
            url = urlsplit(self.public_url)
            if url.scheme not in ("http", "https") or not url.hostname:
                raise ValueError("public_url must be a full address such as https://example.com")
            self.allowed_origins = [*self.allowed_origins, f"{url.scheme}://{url.netloc}"]
            self.allowed_hosts = [*self.allowed_hosts, url.hostname]
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def secret_values(self) -> list[str]:
        """Configured credentials, for registration with the redactor."""
        secrets = (
            self.api_token,
            self.encryption_key,
            self.openai_api_key,
            self.anthropic_api_key,
            self.gemini_api_key,
            self.openai_compatible_api_key,
            self.speech_api_key,
        )
        return [s.get_secret_value() for s in secrets if s and s.get_secret_value() != "local"]


class Budgets(BaseModel):
    """Hard per-task limits, copied from :class:`Settings` so tests can override them."""

    max_task_seconds: int = Field(default=900, gt=0)
    max_model_calls: int = Field(default=120, gt=0)
    max_actions: int = Field(default=100, gt=0)
    max_step_retries: int = Field(default=4, gt=0)
    max_replans: int = Field(default=6, ge=0)
    approval_ttl_s: int = Field(default=900, gt=0)

    @classmethod
    def from_settings(cls, settings: Settings) -> Budgets:
        return cls(**{name: getattr(settings, name) for name in cls.model_fields})
