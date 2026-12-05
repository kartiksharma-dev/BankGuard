from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _normalize_required_text(value: str, field_name: str) -> str:
    """Strip and validate a non-empty configuration string."""
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} cannot be empty.")
    return stripped


class Settings(BaseSettings):
    """
    Centralized application and Kafka settings for BankGuard.

    Database connectivity remains managed by backend.app.db.session so existing
    runtime initialization and test fixtures remain unaffected. Kafka integration
    is disabled by default (kafka_enabled=False).
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Core Application Settings
    app_name: str = "BankGuard"
    app_env: str = "development"
    debug: bool = True
    database_url: str | None = None
    mlflow_tracking_uri: str = "http://localhost:5000"

    # Kafka Feature Flag & Broker Connection (disabled by default)
    kafka_enabled: bool = False
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_client_id: str = "bankguard-backend"

    # Topic Configuration
    kafka_raw_topic: str = "bankguard.transactions.raw"
    kafka_dlq_topic: str = "bankguard.transactions.dlq"
    kafka_scored_topic: str = "bankguard.transactions.scored"
    kafka_alerts_topic: str = "bankguard.alerts.created"
    kafka_downstream_events_enabled: bool = False
    kafka_raw_partitions: int = Field(default=3, ge=1, le=64)
    kafka_dlq_partitions: int = Field(default=1, ge=1, le=64)
    kafka_replication_factor: int = Field(default=1, ge=1, le=5)

    # Consumer & Transport Modes
    kafka_consumer_group_id: str = "bankguard-fraud-scoring-group"
    kafka_auto_offset_reset: Literal["earliest", "latest"] = "earliest"
    kafka_simulator_transport: Literal["direct", "kafka"] = "direct"

    # Reliability, Timeout & Backpressure Bounds
    kafka_produce_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    kafka_poll_timeout_seconds: float = Field(default=0.5, gt=0.0, le=10.0)
    kafka_max_retries: int = Field(default=3, ge=0, le=10)
    kafka_retry_backoff_seconds: float = Field(default=0.5, gt=0.0, le=30.0)
    kafka_partition_pause_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    kafka_ws_broadcast_timeout_seconds: float = Field(default=2.0, gt=0.0, le=30.0)
    kafka_max_pending_ws_broadcasts: int = Field(default=1, ge=1, le=32)
    kafka_shutdown_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    kafka_db_statement_timeout_ms: int = Field(default=3000, ge=100, le=60000)

    # Optional Broker Security Configuration
    kafka_security_protocol: str = "PLAINTEXT"
    kafka_sasl_mechanism: str | None = None
    kafka_sasl_username: str | None = None
    kafka_sasl_password: SecretStr | None = None

    @field_validator("kafka_bootstrap_servers")
    @classmethod
    def validate_bootstrap_servers(cls, value: str) -> str:
        servers = [part.strip() for part in value.split(",") if part.strip()]
        if not servers:
            raise ValueError("kafka_bootstrap_servers must contain at least one broker.")
        return ",".join(servers)

    @field_validator(
        "kafka_client_id",
        "kafka_raw_topic",
        "kafka_dlq_topic",
        "kafka_scored_topic",
        "kafka_alerts_topic",
        "kafka_consumer_group_id",
        "kafka_security_protocol",
    )
    @classmethod
    def validate_non_empty_strings(cls, value: str, info) -> str:
        return _normalize_required_text(value, info.field_name)

    @field_validator("kafka_sasl_mechanism", "kafka_sasl_username")
    @classmethod
    def normalize_optional_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @property
    def kafka_bootstrap_servers_list(self) -> list[str]:
        """Return configured bootstrap servers as a cleaned list."""
        return [part.strip() for part in self.kafka_bootstrap_servers.split(",") if part.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings loaded lazily on first access."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached Settings instance (intended for isolated tests)."""
    get_settings.cache_clear()
