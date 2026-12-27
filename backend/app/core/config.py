import ipaddress
from functools import lru_cache
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, Field, SecretStr, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_RELATIVE_NAME_WEIGHT = 1e-9
_MIN_JWT_SECRET_BYTES = 32
_FORBIDDEN_JWT_SECRETS = frozenset(
    {
        "replace-with-secure-random-key-at-least-32-chars",
        "change-me-in-production-min-32-chars",
    }
)


def _format_url_host(host: str) -> str:
    stripped = host.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped
    try:
        ipaddress.IPv6Address(stripped)
    except ValueError:
        return stripped
    return f"[{stripped}]"


class AppSettings(BaseModel):
    name: str = "Prosopography Analytics Platform"
    version: str = "0.1.0"
    env: Literal["development", "test", "production"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["console", "json"] = "console"


class ServerSettings(BaseModel):
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    api_v1_prefix: str = "/api/v1"
    docs_enabled: bool = True
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://localhost:3000"]
    )
    cors_allow_credentials: bool = True
    cors_allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    cors_allow_headers: list[str] = Field(default_factory=lambda: ["*"])


class DatabaseSettings(BaseModel):
    user: str = "prosopo"
    password: SecretStr = SecretStr("prosopo_dev_password")
    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = "prosopography"
    pool_size: int = Field(default=10, ge=1, le=100)
    max_overflow: int = Field(default=20, ge=0, le=100)
    pool_timeout_seconds: float = Field(default=30.0, gt=0.0)
    pool_recycle_seconds: int = Field(default=1800, ge=30)
    echo: bool = False
    healthcheck_timeout_seconds: float = Field(default=2.0, gt=0.0)

    @model_validator(mode="after")
    def validate_credentials(self) -> "DatabaseSettings":
        if not self.password.get_secret_value():
            raise ValueError("DB__PASSWORD must not be empty")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        user = quote(self.user, safe="")
        password = quote(self.password.get_secret_value(), safe="")
        host = _format_url_host(self.host)
        name = quote(self.name, safe="")
        return f"postgresql+asyncpg://{user}:{password}@{host}:{self.port}/{name}"


class RedisSettings(BaseModel):
    host: str = "localhost"
    port: int = Field(default=6379, ge=1, le=65535)
    db: int = Field(default=0, ge=0, le=15)
    password: SecretStr = SecretStr("")
    socket_timeout_seconds: float = Field(default=5.0, gt=0.0)
    socket_connect_timeout_seconds: float = Field(default=5.0, gt=0.0)
    healthcheck_timeout_seconds: float = Field(default=2.0, gt=0.0)

    def build_url(self, *, db: int | None = None) -> str:
        raw_pw = self.password.get_secret_value()
        auth = f":{quote(raw_pw, safe='')}@" if raw_pw else ""
        host = _format_url_host(self.host)
        target_db = self.db if db is None else db
        return f"redis://{auth}{host}:{self.port}/{target_db}"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        return self.build_url()


class SecuritySettings(BaseModel):
    jwt_secret_key: SecretStr = SecretStr("")
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "prosopography-api"
    jwt_audience: str = "prosopography-clients"
    access_token_expire_minutes: int = Field(default=60, ge=1)
    refresh_token_expire_minutes: int = Field(default=10080, ge=1)
    password_min_length: int = Field(default=10, ge=8, le=128)
    argon2_time_cost: int = Field(default=3, ge=1)
    argon2_memory_cost_kib: int = Field(default=65536, ge=8192)
    argon2_parallelism: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def validate_secret_strength(self) -> "SecuritySettings":
        raw_secret = self.jwt_secret_key.get_secret_value().strip()
        if not raw_secret:
            raise ValueError("SECURITY__JWT_SECRET_KEY must be explicitly configured")
        if raw_secret in _FORBIDDEN_JWT_SECRETS:
            raise ValueError("SECURITY__JWT_SECRET_KEY must not use a shipped placeholder value")
        if len(raw_secret.encode("utf-8")) < _MIN_JWT_SECRET_BYTES:
            raise ValueError(
                f"SECURITY__JWT_SECRET_KEY must be at least {_MIN_JWT_SECRET_BYTES} UTF-8 bytes"
            )
        return self


class QuotaSettings(BaseModel):
    free_max_workspaces: int = Field(default=3, ge=1)
    free_max_persons_per_workspace: int = Field(default=500, ge=1)
    pro_max_workspaces: int = Field(default=0, ge=0)
    pro_max_persons_per_workspace: int = Field(default=100000, ge=0)


class CppCoreSettings(BaseModel):
    max_workers: int = Field(default=4, ge=1, le=64)
    max_chunk_chars: int = Field(default=4000, ge=100)
    max_quote_chars: int = Field(default=1000, ge=1)
    max_quotes_per_batch: int = Field(default=128, ge=1)
    default_quote_error_ratio: float = Field(default=0.25, ge=0.0, le=1.0)
    max_er_batch_size: int = Field(default=50000, ge=2)
    max_affiliations_per_build: int = Field(default=200000, ge=1)


class EntityResolutionSettings(BaseModel):
    auto_merge_threshold: float = Field(default=0.90, ge=0.0, le=1.0)
    hitl_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    chrono_window_years: int = Field(default=15, ge=0)
    weight_name: float = Field(default=0.55, gt=0.0)
    weight_date: float = Field(default=0.25, ge=0.0)
    weight_context: float = Field(default=0.20, ge=0.0)
    min_surname_jw: float = Field(default=0.80, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_invariants(self) -> "EntityResolutionSettings":
        if self.hitl_threshold > self.auto_merge_threshold:
            raise ValueError("hitl_threshold cannot exceed auto_merge_threshold")
        max_w = max(self.weight_name, self.weight_date, self.weight_context)
        if (self.weight_name / max_w) < _MIN_RELATIVE_NAME_WEIGHT:
            raise ValueError("weight_name is too small relative to other ER weights")
        return self


class GraphAnalyticsSettings(BaseModel):
    projection_weight: float = Field(default=0.5, ge=0.0)
    normalize_projection_by_size: bool = True
    overlap_tolerance_years: int = Field(default=0, ge=0)
    max_institution_members: int = Field(default=500, ge=0)
    pagerank_damping: float = Field(default=0.85, gt=0.0, lt=1.0)
    pagerank_tolerance: float = Field(default=1e-6, gt=0.0)
    pagerank_max_iterations: int = Field(default=100, ge=1)
    betweenness_normalized: bool = True
    louvain_min_modularity_gain: float = Field(default=1e-6, ge=0.0)
    louvain_max_levels: int = Field(default=20, ge=1)
    louvain_max_local_passes: int = Field(default=50, ge=1)


class IngestionSettings(BaseModel):
    chunk_size_chars: int = Field(default=1800, ge=100)
    chunk_overlap_chars: int = Field(default=200, ge=0)
    max_upload_size_mb: int = Field(default=25, ge=1)
    max_tabular_rows: int = Field(default=10000, ge=1)
    max_tabular_cells: int = Field(default=250000, ge=1)
    max_archive_uncompressed_mb: int = Field(default=100, ge=1)
    max_archive_entry_mb: int = Field(default=50, ge=1)
    default_chunking_strategy: Literal["auto", "paragraph", "sliding_window"] = "auto"
    auto_min_paragraphs: int = Field(default=3, ge=1)
    auto_max_median_paragraph_chars: int = Field(default=1200, ge=100)
    auto_entry_header_min_ratio: float = Field(default=0.35, ge=0.0, le=1.0)
    allowed_mime_types: list[str] = Field(
        default_factory=lambda: [
            "text/plain",
            "text/markdown",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "text/csv",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/json",
        ]
    )

    @model_validator(mode="after")
    def validate_chunking(self) -> "IngestionSettings":
        if self.chunk_overlap_chars >= self.chunk_size_chars:
            raise ValueError("chunk_overlap_chars must be strictly less than chunk_size_chars")
        return self


class LLMSettings(BaseModel):
    provider_type: Literal["openai_compatible", "ollama_native"] = "openai_compatible"
    guided_decoding_mode: Literal[
        "json_schema",
        "vllm_guided_json",
        "ollama_format",
        "json_object",
    ] = "json_schema"
    base_url: str = "http://localhost:8001/v1"
    api_key: SecretStr = SecretStr("")
    model: str = "Qwen/Qwen2.5-7B-Instruct"
    timeout_seconds: float = Field(default=60.0, gt=0.0)
    max_retries: int = Field(default=3, ge=0)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, ge=64)
    concurrency_limit: int = Field(default=2, ge=1)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)


class CelerySettings(BaseModel):
    broker_db: int = Field(default=1, ge=0, le=15)
    result_backend_db: int = Field(default=2, ge=0, le=15)
    priority_queue: str = "ai_priority"
    standard_queue: str = "ai_standard"
    worker_concurrency: int = Field(default=2, ge=1, le=32)
    worker_prefetch_multiplier: int = Field(default=1, ge=1, le=16)
    task_soft_time_limit_seconds: int = Field(default=900, ge=30)
    task_time_limit_seconds: int = Field(default=1200, ge=60)
    inspect_timeout_seconds: float = Field(default=2.0, gt=0.0)

    @model_validator(mode="after")
    def validate_limits(self) -> "CelerySettings":
        if self.task_soft_time_limit_seconds >= self.task_time_limit_seconds:
            raise ValueError(
                "task_soft_time_limit_seconds must be strictly less than task_time_limit_seconds"
            )
        if not self.priority_queue.strip() or not self.standard_queue.strip():
            raise ValueError("Celery queue names must not be empty")
        if self.priority_queue.strip() == self.standard_queue.strip():
            raise ValueError("priority_queue and standard_queue must be distinct")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    app: AppSettings = Field(default_factory=AppSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    quota: QuotaSettings = Field(default_factory=QuotaSettings)
    cpp: CppCoreSettings = Field(default_factory=CppCoreSettings)
    er: EntityResolutionSettings = Field(default_factory=EntityResolutionSettings)
    graph: GraphAnalyticsSettings = Field(default_factory=GraphAnalyticsSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    celery: CelerySettings = Field(default_factory=CelerySettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
