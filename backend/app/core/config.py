"""Environment-driven application configuration with dev/test/prod isolation."""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.models.enums import Environment


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # Retain extra="ignore" so container/Compose/OS variables (e.g. POSTGRES_PASSWORD,
        # NEXT_PUBLIC_API_BASE_URL) in shared .env files do not break backend startup.
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_name: str = "HackFusion Grievance Redressal API"
    app_version: str = "0.1.0"
    environment: Environment = Field(
        default=Environment.DEVELOPMENT,
        validation_alias=AliasChoices("ENVIRONMENT", "APP_ENV"),
    )
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    # Phase 3: Durable PostgreSQL configuration & Supabase Session Pooler-safe pool bounds.
    persistence_backend: Literal["postgres", "memory"] | None = None
    database_url: SecretStr | None = None
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_max_overflow: int = Field(default=5, ge=0, le=50)
    database_connect_timeout: float = Field(default=10.0, gt=0.0, le=120.0)
    database_ssl_mode: (
        Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] | None
    ) = None

    observability_enabled: bool = False

    # Phase 2: Telegram intake configuration (optional at FastAPI startup and in tests).
    telegram_bot_token: SecretStr | None = None
    telegram_webhook_secret: SecretStr | None = None
    telegram_conversation_ttl_seconds: int = Field(default=1800, ge=60, le=86400)

    # Complaint validation bounds & optional temporary category catalogue override.
    complaint_description_min_length: int = Field(default=10, ge=1, le=500)
    complaint_description_max_length: int = Field(default=2000, ge=50, le=10000)
    complaint_location_min_length: int = Field(default=2, ge=1, le=100)
    complaint_location_max_length: int = Field(default=200, ge=10, le=500)
    complaint_categories: list[dict[str, Any]] | None = None

    # Phase 4: Deterministic policy thresholds & CSV master-data import bounds.
    policy_confidence_threshold: float = Field(default=0.75, gt=0.0, le=1.0)
    policy_default_human_review: bool = True
    policy_version: str = Field(default="2026.1.0", min_length=1, max_length=64)
    master_data_import_max_rows: int = Field(default=5000, ge=1, le=100000)
    master_data_import_max_file_size: int = Field(default=2_097_152, ge=1024, le=20_971_520)
    master_data_source_version: str = Field(
        default="unimported-temp-v1",
        min_length=1,
        max_length=64,
    )

    # Phase 5: Provider-independent AI triage configuration (mock default, fail-safe).
    ai_provider: Literal["mock", "disabled", "openai_compatible"] = "mock"
    ai_model: str = Field(default="mock-grievance-model", min_length=1, max_length=128)
    ai_api_key: SecretStr | None = None
    ai_base_url: str | None = Field(default=None, max_length=255)
    ai_request_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    ai_max_clarifications: int = Field(default=2, ge=0, le=5)
    ai_triage_enabled: bool = True

    # Phase 6: Embeddings, pgvector RAG, Duplicate Detection & Incident Grouping.
    embedding_provider: Literal["mock", "disabled", "openai_compatible"] = "mock"
    embedding_model: str = Field(
        default="mock-grievance-embedding",
        min_length=1,
        max_length=128,
    )
    embedding_dimensions: int = Field(default=384, ge=32, le=2000)
    embedding_batch_size: int = Field(default=32, ge=1, le=256)
    embedding_request_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = Field(default=None, max_length=255)
    historical_rag_enabled: bool = True
    historical_rag_top_k: int = Field(default=5, ge=1, le=50)
    historical_rag_min_similarity: float = Field(default=0.35, ge=0.0, le=1.0)
    duplicate_detection_enabled: bool = True
    duplicate_likely_threshold: float = Field(default=0.80, gt=0.0, le=1.0)
    duplicate_related_threshold: float = Field(default=0.60, gt=0.0, le=1.0)
    duplicate_temporal_window_hours: int = Field(default=168, ge=1, le=8760)
    duplicate_weight_semantic: float = Field(default=0.45, ge=0.0, le=1.0)
    duplicate_weight_geographic: float = Field(default=0.30, ge=0.0, le=1.0)
    duplicate_weight_temporal: float = Field(default=0.15, ge=0.0, le=1.0)
    duplicate_weight_category: float = Field(default=0.10, ge=0.0, le=1.0)
    historical_import_max_rows: int = Field(default=5000, ge=1, le=50000)
    historical_import_max_file_size: int = Field(default=5_242_880, ge=1024, le=52_428_800)

    # Phase 7: Predictive SLA Intelligence, Trend Detection & Proactive Recommendations.
    prediction_enabled: bool = True
    sla_risk_moderate_threshold: float = Field(default=0.35, gt=0.0, lt=1.0)
    sla_risk_high_threshold: float = Field(default=0.65, gt=0.0, lt=1.0)
    sla_risk_critical_threshold: float = Field(default=0.85, gt=0.0, le=1.0)
    prediction_min_historical_samples: int = Field(default=5, ge=1, le=1000)
    prediction_min_department_samples: int = Field(default=5, ge=1, le=1000)
    prediction_trend_window_days: int = Field(default=30, ge=1, le=365)
    prediction_approaching_sla_hours: int = Field(default=24, ge=1, le=720)
    prediction_department_backlog_alert_count: int = Field(default=10, ge=1, le=5000)
    prediction_incident_spike_threshold: int = Field(default=3, ge=2, le=500)
    prediction_default_sla_days: int = Field(default=7, ge=1, le=365)
    prediction_model_artifacts_dir: str = Field(
        default="app/prediction/artifacts",
        min_length=1,
        max_length=255,
    )
    prediction_active_model_version: str = Field(
        default="sla-model-1.0.0",
        min_length=1,
        max_length=64,
    )

    # Phase 8: Authentication, WhatsApp Cloud API, Notifications, Rate Limiting & Langfuse.
    auth_signing_secret: SecretStr | None = None
    auth_token_ttl_seconds: int = Field(default=3600, ge=300, le=86400)
    auth_issuer: str = Field(default="hackfusion-api", min_length=1, max_length=64)
    auth_demo_accounts_enabled: bool = False
    auth_demo_password: SecretStr | None = None

    whatsapp_enabled: bool = True
    whatsapp_provider: Literal["mock", "disabled", "cloud_api"] = "mock"
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = Field(default=None, max_length=64)
    whatsapp_business_account_id: str | None = Field(default=None, max_length=64)
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_api_version: str = Field(default="v21.0", min_length=2, max_length=16)
    whatsapp_api_base_url: str = Field(default="https://graph.facebook.com", max_length=255)
    whatsapp_request_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    whatsapp_max_retries: int = Field(default=2, ge=0, le=5)
    whatsapp_conversation_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    whatsapp_webhook_signature_required: bool = True

    notifications_enabled: bool = True
    notification_max_retries: int = Field(default=2, ge=0, le=5)

    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=5, le=10000)
    rate_limit_auth_requests_per_minute: int = Field(default=30, ge=3, le=1000)

    langfuse_enabled: bool = False
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = Field(default=None, max_length=255)

    # Phase 11: Outbound department webhooks, Voice STT, and Sentiment analysis.
    department_webhook_enabled: bool = True
    department_webhook_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    department_webhook_max_retries: int = Field(default=3, ge=1, le=10)
    department_webhook_allow_test_local: bool = False

    stt_provider: Literal["mock", "openai", "disabled"] = "mock"
    stt_api_key: SecretStr | None = None
    stt_base_url: str = Field(default="https://api.openai.com/v1", max_length=255)
    stt_model: str = Field(default="whisper-1", min_length=1, max_length=64)
    stt_max_file_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=25 * 1024 * 1024)
    stt_max_duration_seconds: int = Field(default=180, ge=5, le=600)

    sentiment_enabled: bool = True
    sentiment_provider: Literal["lexicon", "disabled"] = "lexicon"

    # Phase 9: Hardening — proxy trust, citizen verification, webhook caps & model checksum pin.
    trust_proxy_headers: bool = False
    trusted_proxy_ips: list[str] = Field(default_factory=lambda: ["127.0.0.1", "::1"])
    citizen_challenge_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    citizen_challenge_max_attempts: int = Field(default=5, ge=1, le=20)
    telegram_webhook_max_bytes: int = Field(default=262_144, ge=4096, le=2_097_152)
    whatsapp_webhook_max_age_seconds: int = Field(default=300, ge=30, le=3600)
    prediction_pinned_model_checksum: str | None = Field(default=None, max_length=128)

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("log_format", mode="before")
    @classmethod
    def _normalize_log_format(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("environment", mode="before")
    @classmethod
    def _normalize_environment(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("persistence_backend", "database_ssl_mode", mode="before")
    @classmethod
    def _normalize_optional_lower(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip().lower()
            return stripped if stripped else None
        return value

    @field_validator("ai_provider", "embedding_provider", "whatsapp_provider", mode="before")
    @classmethod
    def _normalize_ai_provider(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator(
        "database_url",
        "telegram_bot_token",
        "telegram_webhook_secret",
        "ai_api_key",
        "embedding_api_key",
        "auth_signing_secret",
        "auth_demo_password",
        "whatsapp_access_token",
        "whatsapp_verify_token",
        "whatsapp_app_secret",
        "langfuse_public_key",
        "langfuse_secret_key",
        mode="before",
    )
    @classmethod
    def _normalize_blank_secrets(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ai_base_url", "embedding_base_url", "langfuse_host", mode="before")
    @classmethod
    def _validate_ai_base_url(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("URL setting must be a string.")
        cleaned = value.strip()
        if not cleaned:
            return None
        parsed = urlparse(cleaned)
        if parsed.username or parsed.password:
            raise ValueError("URL setting must not contain embedded credentials.")
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL setting must be a valid http or https URL.")
        return cleaned

    @field_validator("whatsapp_api_base_url")
    @classmethod
    def _validate_whatsapp_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.username or parsed.password:
            raise ValueError("whatsapp_api_base_url must not contain embedded credentials.")
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("whatsapp_api_base_url must be a valid http or https URL.")
        return cleaned

    @field_validator(
        "ai_request_timeout_seconds",
        "embedding_request_timeout_seconds",
        "whatsapp_request_timeout_seconds",
        "historical_rag_min_similarity",
        "duplicate_likely_threshold",
        "duplicate_related_threshold",
        "duplicate_weight_semantic",
        "duplicate_weight_geographic",
        "duplicate_weight_temporal",
        "duplicate_weight_category",
        "sla_risk_moderate_threshold",
        "sla_risk_high_threshold",
        "sla_risk_critical_threshold",
    )
    @classmethod
    def _validate_ai_timeout(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Floating-point timeout/threshold/weight setting must be finite.")
        return value

    @field_validator("ai_model", "embedding_model")
    @classmethod
    def _validate_ai_model(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Model identifier must be non-empty.")
        return stripped

    @field_validator("cors_allowed_origins")
    @classmethod
    def _validate_cors_origins(cls, origins: list[str]) -> list[str]:
        cleaned: list[str] = []
        for origin in origins:
            stripped = origin.strip().rstrip("/")
            if not stripped:
                raise ValueError("CORS origin entries must be non-empty strings.")
            if stripped.lower() == "null":
                raise ValueError("Wildcard/opaque 'null' CORS origin is forbidden.")
            cleaned.append(stripped)
        return cleaned

    @field_validator("api_v1_prefix")
    @classmethod
    def _validate_api_prefix(cls, value: str) -> str:
        stripped = value.strip().rstrip("/")
        if not stripped or not stripped.startswith("/"):
            raise ValueError("api_v1_prefix must be a non-root path starting with '/'.")
        return stripped

    @field_validator("policy_confidence_threshold")
    @classmethod
    def _validate_policy_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("policy_confidence_threshold must be a finite number.")
        return value

    @field_validator(
        "policy_version",
        "master_data_source_version",
        "prediction_model_artifacts_dir",
        "prediction_active_model_version",
    )
    @classmethod
    def _validate_version_strings(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Version string must be non-empty.")
        return stripped

    @model_validator(mode="after")
    def _validate_bounds_and_production_safety(self) -> Settings:
        if self.complaint_description_min_length >= self.complaint_description_max_length:
            raise ValueError(
                "complaint_description_min_length must be less than "
                "complaint_description_max_length."
            )
        if self.complaint_location_min_length >= self.complaint_location_max_length:
            raise ValueError(
                "complaint_location_min_length must be less than complaint_location_max_length."
            )
        if self.duplicate_related_threshold >= self.duplicate_likely_threshold:
            raise ValueError(
                "duplicate_related_threshold must be strictly less than duplicate_likely_threshold."
            )
        total_weight = (
            self.duplicate_weight_semantic
            + self.duplicate_weight_geographic
            + self.duplicate_weight_temporal
            + self.duplicate_weight_category
        )
        if total_weight <= 0.0:
            raise ValueError("Duplicate detection weights must sum to a positive value.")
        if not (
            0.0
            < self.sla_risk_moderate_threshold
            < self.sla_risk_high_threshold
            < self.sla_risk_critical_threshold
            <= 1.0
        ):
            raise ValueError(
                "SLA risk thresholds must satisfy 0 < moderate < high < critical <= 1.0."
            )
        if self.environment == Environment.PRODUCTION:
            if self.debug:
                raise ValueError("DEBUG cannot be enabled in production environment.")
            if "*" in self.cors_allowed_origins:
                raise ValueError("Wildcard CORS origin '*' is forbidden in production.")
            if self.persistence_backend == "memory":
                raise ValueError("In-memory persistence backend is forbidden in production.")
            if not self.policy_default_human_review:
                raise ValueError("POLICY_DEFAULT_HUMAN_REVIEW cannot be disabled in production.")
            if self.auth_demo_accounts_enabled:
                raise ValueError("AUTH_DEMO_ACCOUNTS_ENABLED cannot be enabled in production.")
            if self.department_webhook_allow_test_local:
                raise ValueError(
                    "DEPARTMENT_WEBHOOK_ALLOW_TEST_LOCAL cannot be enabled in production."
                )
            if not self.whatsapp_webhook_signature_required:
                raise ValueError(
                    "WHATSAPP_WEBHOOK_SIGNATURE_REQUIRED cannot be disabled in production."
                )
            if not self.rate_limit_enabled:
                raise ValueError("RATE_LIMIT_ENABLED cannot be disabled in production.")
            if (
                self.auth_signing_secret is not None
                and len(self.auth_signing_secret.get_secret_value().strip()) < 32
            ):
                raise ValueError(
                    "AUTH_SIGNING_SECRET must be at least 32 characters in production."
                )
            if self.trust_proxy_headers and not [
                ip.strip() for ip in self.trusted_proxy_ips if ip.strip()
            ]:
                raise ValueError(
                    "TRUSTED_PROXY_IPS must not be empty when TRUST_PROXY_HEADERS is enabled."
                )
            for origin in self.cors_allowed_origins:
                parsed_origin = urlparse(origin)
                if parsed_origin.scheme.lower() != "https" or not parsed_origin.netloc:
                    raise ValueError(
                        "CORS_ALLOWED_ORIGINS entries in production must use https:// origins."
                    )
            if self.database_ssl_mode is None:
                raise ValueError(
                    "DATABASE_SSL_MODE must be explicitly configured in production "
                    "(require, verify-ca, or verify-full)."
                )
            if self.database_ssl_mode not in {"require", "verify-ca", "verify-full"}:
                raise ValueError(
                    "DATABASE_SSL_MODE must use require, verify-ca, or verify-full in production."
                )
        return self

    def evaluate_production_readiness(self) -> tuple[str, ...]:
        """Return list of production configuration warnings/gaps without mutating state."""
        warnings: list[str] = []
        if not self.is_database_configured:
            warnings.append("DATABASE_URL is not configured.")
        if self.database_ssl_mode not in {"require", "verify-ca", "verify-full"}:
            warnings.append(
                "DATABASE_SSL_MODE must be require, verify-ca, or verify-full in production."
            )
        if (
            self.auth_signing_secret is None
            or not self.auth_signing_secret.get_secret_value().strip()
        ):
            warnings.append("AUTH_SIGNING_SECRET is not configured; HTTP bearer auth fails closed.")
        elif len(self.auth_signing_secret.get_secret_value().strip()) < 32:
            warnings.append("AUTH_SIGNING_SECRET is shorter than 32 characters.")
        if self.auth_demo_accounts_enabled:
            warnings.append("AUTH_DEMO_ACCOUNTS_ENABLED is enabled (development/demo only).")
        if self.whatsapp_provider == "cloud_api" and not self.is_whatsapp_configured:
            warnings.append(
                "WHATSAPP_PROVIDER=cloud_api requires WHATSAPP_ACCESS_TOKEN and "
                "WHATSAPP_PHONE_NUMBER_ID."
            )
        if self.is_telegram_configured and (
            self.telegram_webhook_secret is None
            or not self.telegram_webhook_secret.get_secret_value().strip()
        ):
            warnings.append(
                "TELEGRAM_BOT_TOKEN is configured without TELEGRAM_WEBHOOK_SECRET; "
                "webhook route will fail closed."
            )
        if self.langfuse_enabled and not self.is_langfuse_configured:
            warnings.append(
                "LANGFUSE_ENABLED=true requires LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, "
                "and LANGFUSE_HOST."
            )
        if not (
            self.prediction_pinned_model_checksum and self.prediction_pinned_model_checksum.strip()
        ):
            warnings.append(
                "PREDICTION_PINNED_MODEL_CHECKSUM is unset; "
                "model manifest relies on sibling digest."
            )
        return tuple(warnings)

    @property
    def is_whatsapp_configured(self) -> bool:
        """Return True when WhatsApp Cloud API delivery credentials are configured."""
        return (
            self.whatsapp_access_token is not None
            and bool(self.whatsapp_access_token.get_secret_value().strip())
            and bool(self.whatsapp_phone_number_id and self.whatsapp_phone_number_id.strip())
        )

    @property
    def is_langfuse_configured(self) -> bool:
        """Return True when external Langfuse ingestion credentials and host are set."""
        return (
            self.langfuse_enabled
            and self.langfuse_public_key is not None
            and bool(self.langfuse_public_key.get_secret_value().strip())
            and self.langfuse_secret_key is not None
            and bool(self.langfuse_secret_key.get_secret_value().strip())
            and bool(self.langfuse_host and self.langfuse_host.strip())
        )

    @property
    def is_database_configured(self) -> bool:
        """Return True when a non-empty database URL is provided."""
        return self.database_url is not None and bool(self.database_url.get_secret_value().strip())

    @property
    def resolved_persistence_backend(self) -> Literal["postgres", "memory"]:
        """Determine explicit persistence backend, failing closed to postgres in production."""
        if self.persistence_backend is not None:
            return self.persistence_backend
        if self.environment == Environment.PRODUCTION:
            return "postgres"
        if self.is_database_configured:
            return "postgres"
        return "memory"

    @property
    def is_telegram_configured(self) -> bool:
        """Return True when a non-empty Telegram bot token is configured."""
        return self.telegram_bot_token is not None and bool(
            self.telegram_bot_token.get_secret_value().strip()
        )

    @property
    def is_ai_triage_active(self) -> bool:
        """Return True when AI triage is enabled and provider is not disabled."""
        return self.ai_triage_enabled and self.ai_provider != "disabled"

    @property
    def is_development(self) -> bool:
        """Return True when running in development mode."""
        return self.environment == Environment.DEVELOPMENT

    @property
    def is_testing(self) -> bool:
        """Return True when running in isolated test mode."""
        return self.environment == Environment.TEST

    @property
    def is_production(self) -> bool:
        """Return True when running in production mode."""
        return self.environment == Environment.PRODUCTION

    @classmethod
    def for_development(cls, **overrides: Any) -> Settings:
        """Create a development configuration with explicit overrides."""
        params: dict[str, Any] = {
            "environment": Environment.DEVELOPMENT,
            "debug": True,
            "log_level": "DEBUG",
            "log_format": "console",
        }
        params.update(overrides)
        return cls(**params)

    @classmethod
    def for_testing(cls, **overrides: Any) -> Settings:
        """Create an isolated test configuration ignoring local .env files."""
        params: dict[str, Any] = {
            "_env_file": None,
            "environment": Environment.TEST,
            "debug": False,
            "log_level": "DEBUG",
            "log_format": "json",
            "observability_enabled": False,
            "langfuse_enabled": False,
            "telegram_bot_token": None,
            "telegram_webhook_secret": None,
            "auth_signing_secret": None,
            "auth_demo_accounts_enabled": False,
            "auth_demo_password": None,
            "whatsapp_access_token": None,
            "whatsapp_verify_token": None,
            "whatsapp_app_secret": None,
            "rate_limit_enabled": False,
        }
        params.update(overrides)
        return cls(**params)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance for default runtime wiring."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear cached settings so environment changes take effect cleanly."""
    get_settings.cache_clear()
