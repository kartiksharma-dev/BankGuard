import base64
import binascii
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from simulator.schemas import Transaction

KAFKA_SCHEMA_VERSION = "1.0"

TOPIC_TRANSACTIONS_RAW = "bankguard.transactions.raw"
TOPIC_TRANSACTIONS_DLQ = "bankguard.transactions.dlq"
TOPIC_TRANSACTIONS_SCORED = "bankguard.transactions.scored"
TOPIC_ALERTS_CREATED = "bankguard.alerts.created"

DLQ_MAX_ERROR_MESSAGE_LENGTH = 2000
DLQ_MAX_RAW_PAYLOAD_CHARS = 65536
DLQ_MAX_ORIGINAL_KEY_LENGTH = 255
_DLQ_MAX_B64_INPUT_BYTES = (DLQ_MAX_RAW_PAYLOAD_CHARS // 4) * 3

EventSource = Literal["api_ingest", "simulator_stream", "simulator_cli", "external"]
BinaryFlag = Literal[0, 1]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]
RecommendedAction = Literal["ALLOW", "REVIEW"]
PayloadEncoding = Literal["utf-8", "base64"]


def _normalize_required_identifier(value: str, field_name: str, max_length: int = 100) -> str:
    """Trim and enforce non-empty, length-bounded identifier strings."""
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} cannot be empty or whitespace-only.")
    if len(stripped) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return stripped


def _normalize_optional_correlation_id(value: str | None) -> str | None:
    """Trim an optional correlation_id and collapse blank strings to None."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_nested_transaction(tx: Transaction) -> Transaction:
    """Normalize and validate transaction_id/customer_id inside a nested Transaction."""
    normalized_tx_id = _normalize_required_identifier(
        tx.transaction_id,
        "transaction.transaction_id",
        max_length=100,
    )
    normalized_cust_id = _normalize_required_identifier(
        tx.customer_id,
        "transaction.customer_id",
        max_length=100,
    )
    if normalized_tx_id != tx.transaction_id or normalized_cust_id != tx.customer_id:
        return tx.model_copy(
            update={
                "transaction_id": normalized_tx_id,
                "customer_id": normalized_cust_id,
            }
        )
    return tx


def _truncate_text(value: str, max_length: int) -> str:
    """Truncate text cleanly to fit within max_length characters."""
    if len(value) <= max_length:
        return value
    if max_length <= 3:
        return value[:max_length]
    return f"{value[: max_length - 3]}..."


class BehavioralFeaturesPayload(BaseModel):
    """Binary behavioral risk indicators aligned with risk_decision_engine weights."""

    model_config = ConfigDict(extra="forbid")

    new_device: BinaryFlag = 0
    unusual_location: BinaryFlag = 0
    high_velocity: BinaryFlag = 0

    def to_dict(self) -> dict[str, int]:
        """Convert validated flags to plain dict expected by score_submitted_transaction."""
        return {
            "new_device": int(self.new_device),
            "unusual_location": int(self.unusual_location),
            "high_velocity": int(self.high_velocity),
        }


class TransactionSubmittedEvent(BaseModel):
    """Canonical Kafka event schema for incoming transactions on bankguard.transactions.raw."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=KAFKA_SCHEMA_VERSION, min_length=1, max_length=20)
    event_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    event_type: Literal["TRANSACTION_SUBMITTED"] = "TRANSACTION_SUBMITTED"
    source: EventSource = "external"
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str | None = Field(default=None, max_length=100)
    transaction: Transaction
    behavioral_features: BehavioralFeaturesPayload | None = None

    @field_validator("correlation_id")
    @classmethod
    def validate_correlation_id(cls, value: str | None) -> str | None:
        return _normalize_optional_correlation_id(value)

    @model_validator(mode="after")
    def normalize_transaction_identifiers(self) -> "TransactionSubmittedEvent":
        self.transaction = _normalize_nested_transaction(self.transaction)
        return self

    @property
    def partition_key(self) -> str:
        """Return Kafka partition key guaranteeing per-customer FIFO ordering within a partition."""
        return self.transaction.customer_id


class TransactionIngestRequest(BaseModel):
    """HTTP request schema for asynchronous Kafka transaction ingestion."""

    model_config = ConfigDict(extra="forbid")

    transaction: Transaction
    behavioral_features: BehavioralFeaturesPayload | None = None
    correlation_id: str | None = Field(default=None, max_length=100)

    @field_validator("correlation_id")
    @classmethod
    def validate_correlation_id(cls, value: str | None) -> str | None:
        return _normalize_optional_correlation_id(value)

    @model_validator(mode="after")
    def normalize_transaction_identifiers(self) -> "TransactionIngestRequest":
        self.transaction = _normalize_nested_transaction(self.transaction)
        return self


class TransactionIngestResponse(BaseModel):
    """HTTP 202 response contract returned only after broker delivery confirmation."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["queued"] = "queued"
    event_id: str = Field(min_length=1, max_length=100)
    transaction_id: str = Field(min_length=1, max_length=100)
    customer_id: str = Field(min_length=1, max_length=100)
    topic: str = Field(min_length=1, max_length=255)
    partition: int = Field(ge=0)
    offset: int = Field(ge=0)


class KafkaRecordSourceMetadata(BaseModel):
    """Kafka source coordinates tracing a consumed record back to its origin offset."""

    model_config = ConfigDict(extra="forbid")

    source_event_id: str = Field(min_length=1, max_length=100)
    topic: str = Field(min_length=1, max_length=255)
    partition: int = Field(ge=0)
    offset: int = Field(ge=0)


class RiskAssessmentPayload(BaseModel):
    """Exact risk assessment contract matching assess_transaction_risk() output."""

    model_config = ConfigDict(extra="forbid")

    model_prediction: BinaryFlag
    behavioral_risk_score: int = Field(ge=0, le=100)
    risk_level: RiskLevel
    recommended_action: RecommendedAction


class KafkaAlertPayload(BaseModel):
    """Exact alert payload matching backend.app.schemas.alert.AlertResponse and risk_service alert dicts."""

    model_config = ConfigDict(extra="forbid")

    alert_id: int = Field(ge=1)
    transaction_id: str = Field(min_length=1, max_length=100)
    alert_type: str = Field(min_length=1, max_length=100)
    status: str = Field(min_length=1, max_length=30)
    created_at: datetime | None = None

    @field_validator("transaction_id", "alert_type", "status")
    @classmethod
    def validate_alert_strings(cls, value: str, info) -> str:
        max_len = 30 if info.field_name == "status" else 100
        return _normalize_required_identifier(value, info.field_name, max_length=max_len)


class ScoredTransactionPayload(BaseModel):
    """Exact scored transaction payload matching risk_service.broadcast_transaction_events tx_data."""

    model_config = ConfigDict(extra="forbid")

    transaction_id: str = Field(min_length=1, max_length=100)
    customer_id: str = Field(min_length=1, max_length=100)
    amount: float = Field(gt=0)
    fraud_prediction: BinaryFlag
    merchant_category: str = Field(min_length=1, max_length=100)
    device_id: str = Field(min_length=1, max_length=255)
    location: str = Field(min_length=1, max_length=255)
    timestamp: datetime
    payment_method: str = Field(min_length=1, max_length=100)
    transaction_type: str = Field(min_length=1, max_length=100)
    oldbalance_org: float = Field(ge=0)
    newbalance_orig: float = Field(ge=0)
    oldbalance_dest: float = Field(ge=0)
    newbalance_dest: float = Field(ge=0)
    step: int = Field(ge=0)

    @field_validator("transaction_id", "customer_id")
    @classmethod
    def validate_identifiers(cls, value: str, info) -> str:
        return _normalize_required_identifier(value, info.field_name, max_length=100)


class TransactionScoredEvent(BaseModel):
    """Typed telemetry event contract for optional downstream scored-transaction notifications."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=KAFKA_SCHEMA_VERSION, min_length=1, max_length=20)
    event_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    event_type: Literal["TRANSACTION_SCORED"] = "TRANSACTION_SCORED"
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_metadata: KafkaRecordSourceMetadata | None = None
    transaction: ScoredTransactionPayload
    risk_assessment: RiskAssessmentPayload
    alert: KafkaAlertPayload | None = None
    alerts: list[KafkaAlertPayload] = Field(default_factory=list)


class AlertCreatedEvent(BaseModel):
    """Typed telemetry event contract for optional downstream fraud-alert notifications."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=KAFKA_SCHEMA_VERSION, min_length=1, max_length=20)
    event_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    event_type: Literal["ALERT_CREATED"] = "ALERT_CREATED"
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_metadata: KafkaRecordSourceMetadata | None = None
    customer_id: str = Field(min_length=1, max_length=100)
    transaction_id: str = Field(min_length=1, max_length=100)
    alert: KafkaAlertPayload
    risk_assessment: RiskAssessmentPayload

    @field_validator("customer_id", "transaction_id")
    @classmethod
    def validate_identifiers(cls, value: str, info) -> str:
        return _normalize_required_identifier(value, info.field_name, max_length=100)

    @model_validator(mode="after")
    def verify_alert_matches_transaction(self) -> "AlertCreatedEvent":
        if self.alert.transaction_id != self.transaction_id:
            raise ValueError("alert.transaction_id must match event transaction_id.")
        return self


class DeadLetterEvent(BaseModel):
    """Safely bounded Dead-Letter Queue event schema for malformed or unrecoverable records."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default=KAFKA_SCHEMA_VERSION, min_length=1, max_length=20)
    event_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=100)
    event_type: Literal["DEAD_LETTER_TRANSACTION"] = "DEAD_LETTER_TRANSACTION"
    failed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    original_topic: str = Field(min_length=1, max_length=255)
    original_partition: int = Field(ge=0)
    original_offset: int = Field(ge=0)
    original_key: str | None = Field(default=None, max_length=DLQ_MAX_ORIGINAL_KEY_LENGTH)
    error_type: str = Field(min_length=1, max_length=150)
    error_message: str = Field(min_length=1, max_length=DLQ_MAX_ERROR_MESSAGE_LENGTH)
    retry_count: int = Field(default=0, ge=0)
    raw_payload: str = Field(max_length=DLQ_MAX_RAW_PAYLOAD_CHARS)
    payload_encoding: PayloadEncoding = "utf-8"
    raw_payload_truncated: bool = False
    original_byte_length: int = Field(default=0, ge=0)

    @field_validator("original_topic", "error_type", "error_message")
    @classmethod
    def validate_required_text(cls, value: str, info) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{info.field_name} cannot be empty or whitespace-only.")
        return stripped

    @model_validator(mode="after")
    def validate_payload_encoding(self) -> "DeadLetterEvent":
        if self.payload_encoding == "base64":
            try:
                base64.b64decode(self.raw_payload.encode("ascii"), validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(
                    "raw_payload must be valid base64 when payload_encoding is 'base64'."
                ) from exc
        return self

    @classmethod
    def from_raw_bytes(
        cls,
        *,
        raw_payload: bytes | str | None,
        original_topic: str,
        original_partition: int,
        original_offset: int,
        error_type: str,
        error_message: str,
        original_key: bytes | str | None = None,
        retry_count: int = 0,
    ) -> "DeadLetterEvent":
        """
        Safely construct a bounded DeadLetterEvent from arbitrary raw Kafka bytes or text.

        Valid UTF-8 payloads are stored directly with payload_encoding='utf-8'.
        Binary or invalid UTF-8 payloads fall back to base64 with payload_encoding='base64'.
        Oversized payloads and error messages are truncated deterministically within field caps.
        """
        if raw_payload is None:
            raw_bytes = b""
        elif isinstance(raw_payload, str):
            raw_bytes = raw_payload.encode("utf-8", errors="surrogatepass")
        else:
            raw_bytes = bytes(raw_payload)

        original_byte_length = len(raw_bytes)
        payload_encoding: PayloadEncoding = "utf-8"
        truncated = False

        try:
            decoded = raw_bytes.decode("utf-8", errors="strict")
            if len(decoded) > DLQ_MAX_RAW_PAYLOAD_CHARS:
                serialized_payload = decoded[:DLQ_MAX_RAW_PAYLOAD_CHARS]
                truncated = True
            else:
                serialized_payload = decoded
        except UnicodeDecodeError:
            payload_encoding = "base64"
            if len(raw_bytes) > _DLQ_MAX_B64_INPUT_BYTES:
                bounded_bytes = raw_bytes[:_DLQ_MAX_B64_INPUT_BYTES]
                truncated = True
            else:
                bounded_bytes = raw_bytes
            serialized_payload = base64.b64encode(bounded_bytes).decode("ascii")

        normalized_key: str | None = None
        if original_key is not None:
            if isinstance(original_key, bytes):
                try:
                    key_text = original_key.decode("utf-8", errors="strict")
                except UnicodeDecodeError:
                    key_text = f"b64:{base64.b64encode(original_key).decode('ascii')}"
            else:
                key_text = str(original_key)
            normalized_key = _truncate_text(key_text, DLQ_MAX_ORIGINAL_KEY_LENGTH)

        cleaned_error_type = _truncate_text(error_type.strip() or "UnknownError", 150)
        cleaned_error_msg = _truncate_text(
            error_message.strip() or cleaned_error_type,
            DLQ_MAX_ERROR_MESSAGE_LENGTH,
        )

        return cls(
            original_topic=_truncate_text(original_topic.strip() or "unknown", 255),
            original_partition=max(0, int(original_partition)),
            original_offset=max(0, int(original_offset)),
            original_key=normalized_key,
            error_type=cleaned_error_type,
            error_message=cleaned_error_msg,
            retry_count=max(0, int(retry_count)),
            raw_payload=serialized_payload,
            payload_encoding=payload_encoding,
            raw_payload_truncated=truncated,
            original_byte_length=original_byte_length,
        )
