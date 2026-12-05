import base64
from datetime import datetime, timezone
import sys

import pytest
from pydantic import ValidationError

from backend.app.core.config import (
    Settings,
    get_settings,
    reset_settings_cache,
)
from backend.app.schemas.kafka import (
    AlertCreatedEvent,
    BehavioralFeaturesPayload,
    DLQ_MAX_ERROR_MESSAGE_LENGTH,
    DLQ_MAX_RAW_PAYLOAD_CHARS,
    DeadLetterEvent,
    KAFKA_SCHEMA_VERSION,
    KafkaAlertPayload,
    KafkaRecordSourceMetadata,
    RiskAssessmentPayload,
    ScoredTransactionPayload,
    TOPIC_ALERTS_CREATED,
    TOPIC_TRANSACTIONS_DLQ,
    TOPIC_TRANSACTIONS_RAW,
    TOPIC_TRANSACTIONS_SCORED,
    TransactionIngestRequest,
    TransactionIngestResponse,
    TransactionScoredEvent,
    TransactionSubmittedEvent,
)
from simulator.schemas import Transaction


def make_transaction(
    *,
    transaction_id: str = "TX-KAFKA-001",
    customer_id: str = "C-KAFKA-001",
    amount: float = 2500.0,
) -> Transaction:
    """Construct a valid simulator Transaction for Kafka schema tests."""
    return Transaction(
        transaction_id=transaction_id,
        customer_id=customer_id,
        amount=amount,
        merchant_category="ELECTRONICS",
        device_id="DEV-101",
        location="Mumbai",
        timestamp=datetime(2026, 11, 30, 1, 0, 0, tzinfo=timezone.utc),
        payment_method="CARD",
        transaction_type="PAYMENT",
        oldbalance_org=25000.0,
        newbalance_orig=22500.0,
        oldbalance_dest=10000.0,
        newbalance_dest=12500.0,
        step=2,
    )


def test_settings_defaults_without_env_file_or_database_url(monkeypatch):
    """Settings must instantiate cleanly with Kafka disabled and optional DATABASE_URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("KAFKA_ENABLED", raising=False)

    settings = Settings(_env_file=None)

    assert settings.database_url is None
    assert settings.kafka_enabled is False
    assert settings.kafka_bootstrap_servers == "localhost:9092"
    assert settings.kafka_bootstrap_servers_list == ["localhost:9092"]
    assert settings.kafka_raw_topic == TOPIC_TRANSACTIONS_RAW
    assert settings.kafka_dlq_topic == TOPIC_TRANSACTIONS_DLQ
    assert settings.kafka_scored_topic == TOPIC_TRANSACTIONS_SCORED
    assert settings.kafka_alerts_topic == TOPIC_ALERTS_CREATED
    assert settings.kafka_downstream_events_enabled is False
    assert settings.kafka_simulator_transport == "direct"
    assert settings.kafka_consumer_group_id == "bankguard-fraud-scoring-group"
    assert settings.kafka_auto_offset_reset == "earliest"
    assert settings.kafka_security_protocol == "PLAINTEXT"


def test_settings_env_overrides_and_secret_masking(monkeypatch):
    """Verify env overrides, multi-broker parsing, cache reset, and SecretStr masking."""
    reset_settings_cache()
    try:
        monkeypatch.setenv("KAFKA_ENABLED", "true")
        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", " broker-1:9092 , broker-2:9092 ")
        monkeypatch.setenv("KAFKA_SIMULATOR_TRANSPORT", "kafka")
        monkeypatch.setenv("KAFKA_SASL_PASSWORD", "super-secret-value")

        settings = get_settings()

        assert settings.kafka_enabled is True
        assert settings.kafka_bootstrap_servers == "broker-1:9092,broker-2:9092"
        assert settings.kafka_bootstrap_servers_list == ["broker-1:9092", "broker-2:9092"]
        assert settings.kafka_simulator_transport == "kafka"
        assert settings.kafka_sasl_password is not None
        assert settings.kafka_sasl_password.get_secret_value() == "super-secret-value"
        assert "super-secret-value" not in repr(settings.kafka_sasl_password)
    finally:
        reset_settings_cache()


def test_settings_rejects_invalid_kafka_bounds():
    """Verify Settings validates numeric limits and non-empty broker strings."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, kafka_bootstrap_servers="  ,  ")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, kafka_raw_topic="   ")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, kafka_max_retries=11)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, kafka_ws_broadcast_timeout_seconds=0)


def test_step_11_1_does_not_import_confluent_kafka():
    """Step 11.1 modules must not require or import confluent_kafka."""
    assert "confluent_kafka" not in sys.modules


def test_transaction_submitted_event_round_trip_and_partition_key():
    """TransactionSubmittedEvent embeds Transaction, sets customer_id partition key, and serializes."""
    event = TransactionSubmittedEvent(
        source="simulator_stream",
        correlation_id="  corr-123  ",
        transaction=make_transaction(
            transaction_id="  TX-TRIM-1  ",
            customer_id="  C-TRIM-9  ",
        ),
        behavioral_features=BehavioralFeaturesPayload(
            new_device=1,
            unusual_location=0,
            high_velocity=1,
        ),
    )

    assert event.schema_version == KAFKA_SCHEMA_VERSION
    assert event.event_type == "TRANSACTION_SUBMITTED"
    assert event.correlation_id == "corr-123"
    assert event.transaction.transaction_id == "TX-TRIM-1"
    assert event.transaction.customer_id == "C-TRIM-9"
    assert event.partition_key == "C-TRIM-9"
    assert event.behavioral_features is not None
    assert event.behavioral_features.to_dict() == {
        "new_device": 1,
        "unusual_location": 0,
        "high_velocity": 1,
    }

    restored = TransactionSubmittedEvent.model_validate_json(event.model_dump_json())
    assert restored == event


@pytest.mark.parametrize(
    ("tx_id", "cust_id"),
    [
        ("", "C100"),
        ("   ", "C100"),
        ("TX100", ""),
        ("TX100", "   "),
        ("X" * 101, "C100"),
        ("TX100", "C" * 101),
    ],
)
def test_transaction_identifier_normalization_rejects_blank_or_oversized(tx_id, cust_id):
    """Both TransactionSubmittedEvent and TransactionIngestRequest reject empty/oversized IDs."""
    tx = make_transaction(transaction_id=tx_id, customer_id=cust_id)

    with pytest.raises(ValidationError):
        TransactionSubmittedEvent(transaction=tx)

    with pytest.raises(ValidationError):
        TransactionIngestRequest(transaction=tx)


def test_transaction_ingest_request_and_response_contracts():
    """Verify TransactionIngestRequest identifier normalization and TransactionIngestResponse validation."""
    req = TransactionIngestRequest(
        transaction=make_transaction(
            transaction_id="  TX-INGEST-1 ",
            customer_id=" C-INGEST-1 ",
        ),
        correlation_id="   ",
    )
    assert req.transaction.transaction_id == "TX-INGEST-1"
    assert req.transaction.customer_id == "C-INGEST-1"
    assert req.correlation_id is None

    resp = TransactionIngestResponse(
        event_id="evt-123",
        transaction_id=req.transaction.transaction_id,
        customer_id=req.transaction.customer_id,
        topic=TOPIC_TRANSACTIONS_RAW,
        partition=2,
        offset=15,
    )
    assert resp.status == "queued"
    assert resp.partition == 2
    assert resp.offset == 15


def test_strict_extra_forbid_and_behavioral_flag_validation():
    """Unexpected fields and non-binary behavioral indicators must be rejected explicitly."""
    with pytest.raises(ValidationError):
        BehavioralFeaturesPayload(new_device=2)

    with pytest.raises(ValidationError):
        TransactionSubmittedEvent(
            transaction=make_transaction(),
            unexpected_field="should-fail",
        )


def test_transaction_scored_and_alert_created_event_typed_contracts():
    """Verify TransactionScoredEvent and AlertCreatedEvent enforce exact backend types."""
    tx = make_transaction()
    scored_tx = ScoredTransactionPayload(
        **tx.model_dump(),
        fraud_prediction=1,
    )
    risk = RiskAssessmentPayload(
        model_prediction=1,
        behavioral_risk_score=60,
        risk_level="HIGH",
        recommended_action="REVIEW",
    )
    alert = KafkaAlertPayload(
        alert_id=7,
        transaction_id=tx.transaction_id,
        alert_type="ML_FRAUD_DETECTED",
        status="OPEN",
        created_at=datetime(2026, 11, 30, 1, 0, 1, tzinfo=timezone.utc),
    )
    meta = KafkaRecordSourceMetadata(
        source_event_id="evt-raw-1",
        topic=TOPIC_TRANSACTIONS_RAW,
        partition=0,
        offset=9,
    )

    scored_event = TransactionScoredEvent(
        source_metadata=meta,
        transaction=scored_tx,
        risk_assessment=risk,
        alert=alert,
        alerts=[alert],
    )
    assert scored_event.event_type == "TRANSACTION_SCORED"
    assert scored_event.risk_assessment.risk_level == "HIGH"

    alert_event = AlertCreatedEvent(
        source_metadata=meta,
        customer_id=tx.customer_id,
        transaction_id=tx.transaction_id,
        alert=alert,
        risk_assessment=risk,
    )
    assert alert_event.event_type == "ALERT_CREATED"

    with pytest.raises(ValidationError):
        TransactionScoredEvent(
            transaction=scored_tx,
            risk_assessment=risk,
            unexpected="reject-extra",
        )

    mismatched_alert = alert.model_copy(update={"transaction_id": "TX-OTHER"})
    with pytest.raises(ValidationError):
        AlertCreatedEvent(
            customer_id=tx.customer_id,
            transaction_id=tx.transaction_id,
            alert=mismatched_alert,
            risk_assessment=risk,
        )


def test_dead_letter_event_utf8_binary_and_truncation_safety():
    """DeadLetterEvent safely encodes UTF-8, arbitrary invalid binary bytes, and oversized inputs."""
    utf8_dlq = DeadLetterEvent.from_raw_bytes(
        raw_payload=b'{"bad": "json"',
        original_topic=TOPIC_TRANSACTIONS_RAW,
        original_partition=1,
        original_offset=42,
        original_key=b"C1005",
        error_type="JSONDecodeError",
        error_message="Expecting ',' delimiter",
        retry_count=0,
    )
    assert utf8_dlq.payload_encoding == "utf-8"
    assert utf8_dlq.raw_payload == '{"bad": "json"'
    assert utf8_dlq.original_key == "C1005"
    assert utf8_dlq.raw_payload_truncated is False

    corrupt_binary = b"\xff\xfe\x00\x81malformed" * 10000
    binary_dlq = DeadLetterEvent.from_raw_bytes(
        raw_payload=corrupt_binary,
        original_topic=TOPIC_TRANSACTIONS_RAW,
        original_partition=0,
        original_offset=99,
        original_key=b"\xff\xfe",
        error_type="UnicodeDecodeError",
        error_message="E" * (DLQ_MAX_ERROR_MESSAGE_LENGTH + 500),
        retry_count=3,
    )
    assert binary_dlq.payload_encoding == "base64"
    assert binary_dlq.raw_payload_truncated is True
    assert len(binary_dlq.raw_payload) <= DLQ_MAX_RAW_PAYLOAD_CHARS
    assert len(binary_dlq.error_message) == DLQ_MAX_ERROR_MESSAGE_LENGTH
    assert binary_dlq.original_byte_length == len(corrupt_binary)
    assert binary_dlq.original_key is not None and binary_dlq.original_key.startswith("b64:")
    # Verify truncated base64 payload remains valid decodable base64
    decoded = base64.b64decode(binary_dlq.raw_payload.encode("ascii"), validate=True)
    assert corrupt_binary.startswith(decoded)

    # Direct construction rejects invalid base64 when payload_encoding == 'base64'
    with pytest.raises(ValidationError):
        DeadLetterEvent(
            original_topic=TOPIC_TRANSACTIONS_RAW,
            original_partition=0,
            original_offset=1,
            error_type="TestError",
            error_message="Bad payload",
            raw_payload="not-valid-base64!!!",
            payload_encoding="base64",
        )
