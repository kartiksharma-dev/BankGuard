from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
import os
import sys
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
import pytest

from backend.app.api.risk import StrictJsonAPIRoute, ingest_router, router as risk_router
from backend.app.core.config import Settings, reset_settings_cache
from backend.app.main import app
from backend.app.schemas.kafka import (
    KAFKA_SCHEMA_VERSION,
    TransactionIngestRequest,
    TransactionSubmittedEvent,
)
from backend.app.services.kafka_client import (
    ConfluentKafkaAdmin,
    ConfluentKafkaProducer,
    DeliveryMetadata,
    InMemoryKafkaAdmin,
    InMemoryKafkaBroker,
    InMemoryKafkaProducer,
    KafkaClientError,
    KafkaDeliveryError,
)
from backend.app.services.kafka_producer_service import (
    KafkaProducerService,
    KafkaProducerState,
    KafkaProducerStoppedError,
    get_kafka_producer_service,
)


def _sample_transaction_dict(
    *,
    transaction_id: str = "TXINGEST001",
    customer_id: str = "CUST-001",
    amount: float = 250.75,
) -> dict:
    return {
        "transaction_id": transaction_id,
        "customer_id": customer_id,
        "amount": amount,
        "merchant_category": "RETAIL",
        "device_id": "DEV-001",
        "location": "Mumbai",
        "timestamp": "2026-12-01T10:00:00Z",
        "payment_method": "CARD",
        "transaction_type": "PAYMENT",
        "oldbalance_org": 1000.0,
        "newbalance_orig": 749.25,
        "oldbalance_dest": 100.0,
        "newbalance_dest": 350.75,
        "step": 1,
    }


def _sample_ingest_dict(
    *,
    transaction_id: str = "TXINGEST001",
    customer_id: str = "CUST-001",
    amount: float = 250.75,
    correlation_id: str | None = "corr-123",
    behavioral_features: dict | None = None,
) -> dict:
    payload: dict = {
        "transaction": _sample_transaction_dict(
            transaction_id=transaction_id,
            customer_id=customer_id,
            amount=amount,
        )
    }
    if correlation_id is not None:
        payload["correlation_id"] = correlation_id
    if behavioral_features is not None:
        payload["behavioral_features"] = behavioral_features
    return payload


@pytest.fixture(autouse=True)
def _clean_overrides_and_settings():
    reset_settings_cache()
    original_overrides = dict(app.dependency_overrides)
    yield
    app.dependency_overrides = original_overrides
    reset_settings_cache()


def _make_in_memory_service(
    broker: InMemoryKafkaBroker | None = None,
    *,
    kafka_enabled: bool = True,
    produce_timeout: float = 2.0,
    poll_timeout: float = 0.05,
    shutdown_timeout: float = 1.0,
    raw_topic: str = "bankguard.transactions.raw",
) -> tuple[KafkaProducerService, InMemoryKafkaBroker, list[InMemoryKafkaProducer], list[InMemoryKafkaAdmin]]:
    active_broker = broker or InMemoryKafkaBroker(default_partitions=3)
    created_producers: list[InMemoryKafkaProducer] = []
    created_admins: list[InMemoryKafkaAdmin] = []

    settings = Settings(
        _env_file=None,
        kafka_enabled=kafka_enabled,
        kafka_raw_topic=raw_topic,
        kafka_produce_timeout_seconds=produce_timeout,
        kafka_poll_timeout_seconds=poll_timeout,
        kafka_shutdown_timeout_seconds=shutdown_timeout,
    )

    def _make_producer(_cfg: Settings) -> InMemoryKafkaProducer:
        prod = InMemoryKafkaProducer(active_broker)
        created_producers.append(prod)
        return prod

    def _make_admin(_cfg: Settings) -> InMemoryKafkaAdmin:
        adm = InMemoryKafkaAdmin(active_broker)
        created_admins.append(adm)
        return adm

    service = KafkaProducerService(
        settings=settings,
        producer_factory=_make_producer,
        admin_factory=_make_admin,
    )
    return service, active_broker, created_producers, created_admins


def test_ingest_disabled_returns_503_and_preserves_lazy_confluent_import(monkeypatch):
    """Default disabled Kafka returns 503 without eagerly importing confluent_kafka."""
    monkeypatch.setenv("KAFKA_ENABLED", "false")
    reset_settings_cache()

    existed_before = "confluent_kafka" in sys.modules
    service = KafkaProducerService()
    app.dependency_overrides[get_kafka_producer_service] = lambda: service

    client = TestClient(app)
    resp = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict())

    assert resp.status_code == 503
    assert "disabled" in resp.json()["detail"].lower()
    if not existed_before:
        assert "confluent_kafka" not in sys.modules


def test_ingest_happy_path_202_payload_headers_and_bytes_key():
    """POST /api/v1/risk/ingest returns 202 after ACK with UTF-8 customer key and canonical event JSON."""
    service, broker, _producers, admins = _make_in_memory_service()
    app.dependency_overrides[get_kafka_producer_service] = lambda: service

    client = TestClient(app)
    resp = client.post(
        "/api/v1/risk/ingest",
        json=_sample_ingest_dict(
            transaction_id="  TX-HAPPY-1  ",
            customer_id="  CUST-HAPPY  ",
            behavioral_features={"new_device": 1, "unusual_location": 0, "high_velocity": 1},
            correlation_id="  trace-abc  ",
        ),
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "queued"
    assert UUID(body["event_id"])
    assert body["transaction_id"] == "TX-HAPPY-1"
    assert body["customer_id"] == "CUST-HAPPY"
    assert body["topic"] == "bankguard.transactions.raw"
    assert body["partition"] >= 0
    assert body["offset"] == 0

    # Admin must have been closed immediately after ensuring topics.
    assert len(admins) == 1
    assert admins[0]._closed is True

    record = broker.read_at("bankguard.transactions.raw", body["partition"], body["offset"])
    assert record is not None
    assert record.key == b"CUST-HAPPY"
    assert isinstance(record.key, bytes)

    event = TransactionSubmittedEvent.model_validate_json(record.value)
    assert event.schema_version == KAFKA_SCHEMA_VERSION
    assert event.source == "api_ingest"
    assert event.event_id == body["event_id"]
    assert event.correlation_id == "trace-abc"
    assert event.transaction.transaction_id == "TX-HAPPY-1"
    assert event.behavioral_features is not None
    assert event.behavioral_features.to_dict() == {
        "new_device": 1,
        "unusual_location": 0,
        "high_velocity": 1,
    }
    assert record.headers["event_id"] == body["event_id"].encode("utf-8")
    assert record.headers["source"] == b"api_ingest"
    assert record.headers["correlation_id"] == b"trace-abc"


def test_ingest_customer_partition_affinity_with_utf8_bytes():
    """Repeated events with identical customer_id UTF-8 bytes key route consistently to the same partition."""
    service, broker, _producers, _admins = _make_in_memory_service()
    app.dependency_overrides[get_kafka_producer_service] = lambda: service
    client = TestClient(app)

    utf8_customer = "CUST-UTF8-\u00e9"
    responses = [
        client.post(
            "/api/v1/risk/ingest",
            json=_sample_ingest_dict(
                transaction_id=f"TX-AFF-{idx}",
                customer_id=utf8_customer,
            ),
        )
        for idx in range(5)
    ]

    assert all(r.status_code == 202 for r in responses)
    partitions = {r.json()["partition"] for r in responses}
    offsets = [r.json()["offset"] for r in responses]
    assert len(partitions) == 1
    assert offsets == [0, 1, 2, 3, 4]

    expected_key = utf8_customer.encode("utf-8")
    for rec in broker.topic_records("bankguard.transactions.raw"):
        assert rec.key == expected_key


def test_strict_json_route_isolation_single_body_read_openapi_and_422_rejection():
    """Verify StrictJsonAPIRoute applies only to /ingest, preserves OpenAPI, reads ASGI once, and rejects NaN/Inf."""
    score_routes = [r for r in risk_router.routes if isinstance(r, APIRoute) and r.path.endswith("/score")]
    ingest_routes = [r for r in ingest_router.routes if isinstance(r, APIRoute) and r.path.endswith("/ingest")]
    assert len(score_routes) == 1 and type(score_routes[0]) is APIRoute
    assert len(ingest_routes) == 1 and type(ingest_routes[0]) is StrictJsonAPIRoute

    openapi = app.openapi()
    post_op = openapi["paths"]["/api/v1/risk/ingest"]["post"]
    assert post_op["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/TransactionIngestRequest"
    )
    assert post_op["responses"]["202"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/TransactionIngestResponse"
    )

    service, broker, _producers, _admins = _make_in_memory_service()
    app.dependency_overrides[get_kafka_producer_service] = lambda: service
    client = TestClient(app, raise_server_exceptions=False)

    # Non-finite JSON constants and overflow literals on amount & balances must return 422 before Kafka
    base = _sample_ingest_dict(amount=10.0)
    raw_base = json.dumps(base)
    for token in ["NaN", "Infinity", "-Infinity", "1e500", "-1e500"]:
        bad_amount = raw_base.replace('"amount": 10.0', f'"amount": {token}')
        bad_balance = raw_base.replace('"oldbalance_org": 1000.0', f'"oldbalance_org": {token}')
        r1 = client.post("/api/v1/risk/ingest", content=bad_amount, headers={"Content-Type": "application/json"})
        r2 = client.post("/api/v1/risk/ingest", content=bad_balance, headers={"Content-Type": "application/json"})
        assert r1.status_code == 422
        assert r2.status_code == 422

    # Malformed JSON, invalid UTF-8, empty body, extra fields, blank ID -> 422
    assert client.post("/api/v1/risk/ingest", content=b'{"transaction": ', headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/v1/risk/ingest", content=b"\xff\xfe", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/v1/risk/ingest", content=b"", headers={"Content-Type": "application/json"}).status_code == 422

    extra_payload = _sample_ingest_dict()
    extra_payload["unexpected"] = "nope"
    assert client.post("/api/v1/risk/ingest", json=extra_payload).status_code == 422
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="   ")).status_code == 422

    # Direct Python call bypassing HTTP still rejects non-finite numbers before Kafka serialization
    inf_req = TransactionIngestRequest.model_validate(_sample_ingest_dict(amount=float("inf")))
    with pytest.raises(ValueError, match="finite"):
        service.publish_transaction(inf_req)

    # Zero messages ever reached Kafka
    assert broker.topic_records("bankguard.transactions.raw") == []

    # Verify ASGI receive() stream is consumed only once
    valid_bytes = json.dumps(_sample_ingest_dict(transaction_id="TX-ASGI-ONCE")).encode("utf-8")

    async def _run_single_asgi_request():
        chunks = [{"type": "http.request", "body": valid_bytes, "more_body": False}]
        receive_calls = 0
        sent = []

        async def _receive():
            nonlocal receive_calls
            receive_calls += 1
            if chunks:
                return chunks.pop(0)
            return {"type": "http.disconnect"}

        async def _send(msg):
            sent.append(msg)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "path": "/api/v1/risk/ingest",
            "raw_path": b"/api/v1/risk/ingest",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(valid_bytes)).encode("ascii")),
            ],
            "scheme": "http",
            "server": ("testserver", 80),
        }
        await app(scope, _receive, _send)
        return receive_calls, sent[0]["status"]

    calls, status_code = asyncio.run(_run_single_asgi_request())
    assert calls == 1
    assert status_code == 202


def test_producer_lifecycle_repeated_startup_shutdown_and_no_auto_restart():
    """Verify explicit startup/shutdown cycles and that post-shutdown publish never auto-restarts."""
    service, broker, producers, admins = _make_in_memory_service()
    req = TransactionIngestRequest.model_validate(_sample_ingest_dict(transaction_id="TX-LIFE-1"))

    assert service.state == KafkaProducerState.UNINITIALIZED

    # Cycle 1
    assert service.startup() is True
    assert service.state == KafkaProducerState.RUNNING
    res1 = service.publish_transaction(req)
    assert res1.offset == 0
    assert service.shutdown() is True
    assert service.state == KafkaProducerState.STOPPED
    assert len(producers) == 1 and producers[0]._closed is True

    # Calling publish while STOPPED must NOT accidentally restart a new producer
    with pytest.raises(KafkaProducerStoppedError):
        service.publish_transaction(req)
    assert len(producers) == 1
    assert service.state == KafkaProducerState.STOPPED

    # Explicit second startup cleanly creates a new producer for Cycle 2
    assert service.startup() is True
    assert service.state == KafkaProducerState.RUNNING
    assert len(producers) == 2 and producers[1]._closed is False
    res2 = service.publish_transaction(
        TransactionIngestRequest.model_validate(_sample_ingest_dict(transaction_id="TX-LIFE-2"))
    )
    assert res2.offset == 1
    assert service.shutdown() is True
    assert service.shutdown() is True  # idempotent
    assert producers[1]._closed is True
    assert all(adm._closed for adm in admins)
    assert len(broker.topic_records("bankguard.transactions.raw")) == 2


def test_lifespan_repeated_cycles_and_fail_open_startup(monkeypatch):
    """Verify repeated TestClient(app) lifespan cycles start/stop producer and fail-open when broker fails."""
    service, _broker, producers, _admins = _make_in_memory_service()
    app.dependency_overrides[get_kafka_producer_service] = lambda: service
    monkeypatch.setenv("KAFKA_ENABLED", "true")
    reset_settings_cache()

    for idx in range(2):
        with TestClient(app) as client:
            assert service.state == KafkaProducerState.RUNNING
            resp = client.post(
                "/api/v1/risk/ingest",
                json=_sample_ingest_dict(transaction_id=f"TX-LSPAN-{idx}"),
            )
            assert resp.status_code == 202
        assert service.state == KafkaProducerState.STOPPED
        assert len(producers) == idx + 1 and producers[idx]._closed is True

    # Fail-open startup: topic ensure failure at startup must not crash FastAPI app boot
    class _FailingAdmin:
        def __init__(self) -> None:
            self.closed = False

        def ensure_topics(self, topics, timeout=5.0):
            raise KafkaClientError("Broker down during startup")

        def check_health(self, timeout=2.0):
            return {"reachable": False}

        def close(self):
            self.closed = True

    fail_admin = _FailingAdmin()
    failing_service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True, kafka_produce_timeout_seconds=0.1),
        producer_factory=lambda _cfg: InMemoryKafkaProducer(InMemoryKafkaBroker()),
        admin_factory=lambda _cfg: fail_admin,
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: failing_service

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert fail_admin.closed is True
        assert failing_service.state == KafkaProducerState.UNINITIALIZED
        assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503
    assert failing_service.state == KafkaProducerState.STOPPED


def test_partial_initialization_failure_cleans_up_and_allows_retry():
    """Failed topic ensure or producer creation leaks no handles, caches no state, and retries cleanly."""
    broker = InMemoryKafkaBroker(default_partitions=3)
    state_flags = {"fail_admin": True, "fail_producer": True}
    admins: list[InMemoryKafkaAdmin] = []
    producers: list[InMemoryKafkaProducer] = []

    class _FlakyAdmin(InMemoryKafkaAdmin):
        def ensure_topics(self, topics, timeout=5.0):
            if state_flags["fail_admin"]:
                raise KafkaClientError("Temporary metadata timeout")
            super().ensure_topics(topics, timeout=timeout)

    def _admin_factory(_cfg: Settings):
        adm = _FlakyAdmin(broker)
        admins.append(adm)
        return adm

    def _producer_factory(_cfg: Settings):
        if state_flags["fail_producer"]:
            raise RuntimeError("Producer construction failed")
        prod = InMemoryKafkaProducer(broker)
        producers.append(prod)
        return prod

    service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True),
        producer_factory=_producer_factory,
        admin_factory=_admin_factory,
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: service
    client = TestClient(app)

    # Attempt 1: admin fails -> cleaned up, UNINITIALIZED, 503
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503
    assert len(admins) == 1 and admins[0]._closed is True
    assert len(producers) == 0
    assert service.state == KafkaProducerState.UNINITIALIZED

    # Attempt 2: admin succeeds, producer factory fails -> new admin cleaned up, UNINITIALIZED, 503
    state_flags["fail_admin"] = False
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503
    assert len(admins) == 2 and admins[1]._closed is True
    assert len(producers) == 0
    assert service.state == KafkaProducerState.UNINITIALIZED

    # Attempt 3: both succeed -> 202
    state_flags["fail_producer"] = False
    r3 = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict())
    assert r3.status_code == 202
    assert service.state == KafkaProducerState.RUNNING
    assert len(admins) == 3 and admins[2]._closed is True
    assert len(producers) == 1


def test_shutdown_timeout_with_in_flight_publication_defers_close(caplog):
    """Timeout during shutdown never closes an active producer; defers close cleanly to final caller."""
    entered_produce = threading.Event()
    release_produce = threading.Event()

    class _BlockingProducer:
        def __init__(self) -> None:
            self.closed = False
            self.close_calls = 0
            self.produce_calls = 0

        def produce(self, topic, value, key=None, on_delivery=None, headers=None):
            self.produce_calls += 1
            entered_produce.set()
            assert release_produce.wait(timeout=3.0)
            on_delivery(None, DeliveryMetadata(topic=topic, partition=0, offset=11, key=key))

        def poll(self, timeout=0.0):
            return 0

        def flush(self, timeout=5.0):
            return 0

        def close(self, timeout=5.0):
            self.close_calls += 1
            self.closed = True

    blocking_producer = _BlockingProducer()
    broker = InMemoryKafkaBroker(default_partitions=3)
    service = KafkaProducerService(
        settings=Settings(
            _env_file=None,
            kafka_enabled=True,
            kafka_produce_timeout_seconds=2.0,
            kafka_shutdown_timeout_seconds=0.05,
        ),
        producer_factory=lambda _cfg: blocking_producer,
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(broker),
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: service

    req = TransactionIngestRequest.model_validate(_sample_ingest_dict(transaction_id="TX-INFLIGHT-1"))
    results: list[object] = []

    def _worker():
        try:
            results.append(service.publish_transaction(req))
        except Exception as exc:
            results.append(exc)

    thread = threading.Thread(target=_worker)
    thread.start()
    assert entered_produce.wait(timeout=2.0)

    with caplog.at_level(logging.WARNING):
        start_t = time.monotonic()
        clean_stop = service.shutdown(timeout=0.05)
        shutdown_elapsed = time.monotonic() - start_t

    assert clean_stop is False
    assert shutdown_elapsed < 0.5
    assert "incomplete kafka producer shutdown" in caplog.text.lower()
    # Critical invariant: producer MUST remain open while Thread 1 is using it
    assert blocking_producer.close_calls == 0
    assert blocking_producer.closed is False
    assert service.state == KafkaProducerState.SHUTTING_DOWN

    # New publish requests during SHUTTING_DOWN must reject immediately with 503
    client = TestClient(app)
    r_rejected = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-NEW-REJECT"))
    assert r_rejected.status_code == 503
    assert blocking_producer.produce_calls == 1

    # Unblock Thread 1 -> completes publish AND triggers deferred single close
    release_produce.set()
    thread.join(timeout=2.0)

    assert len(results) == 1
    assert getattr(results[0], "offset", None) == 11
    assert blocking_producer.close_calls == 1
    assert blocking_producer.closed is True
    assert service.state == KafkaProducerState.STOPPED

    # Post-shutdown publish must stay rejected without restarting producer
    r_after = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-AFTER-STOP"))
    assert r_after.status_code == 503


def test_delivery_errors_buffer_error_and_kafka_exception_return_503(monkeypatch):
    """Callback delivery failures, BufferError, KafkaException, and flush-only callbacks behave cleanly."""
    # 1. Callback error via InMemoryKafkaBroker fault hook -> 503
    broker = InMemoryKafkaBroker(default_partitions=3)
    broker.fail_produce_with = KafkaDeliveryError("Broker rejected batch")
    service, _, _, _ = _make_in_memory_service(broker)
    app.dependency_overrides[get_kafka_producer_service] = lambda: service
    client = TestClient(app)
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503

    # 2. Synchronous BufferError inside produce() -> normalized to 503
    class _BufferErrorProducer:
        def produce(self, *args, **kwargs):
            raise BufferError("Local producer queue full")

        def poll(self, timeout=0.0):
            return 0

        def flush(self, timeout=5.0):
            return 0

        def close(self, timeout=5.0):
            pass

    buf_service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True),
        producer_factory=lambda _cfg: _BufferErrorProducer(),
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(InMemoryKafkaBroker()),
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: buf_service
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503

    # 3. ConfluentKafkaProducer normalizes BufferError/KafkaException on init/poll/flush too
    class _FakeKafkaException(Exception):
        pass

    class _RawThrowingCKProducer:
        def produce(self, *args, **kwargs):
            raise BufferError("Local queue full")

        def poll(self, timeout=0.0):
            raise _FakeKafkaException("Poll failed")

        def flush(self, timeout=5.0):
            raise _FakeKafkaException("Flush failed")

    fake_ck = SimpleNamespace(
        KafkaException=_FakeKafkaException,
        Producer=lambda _cfg: (_ for _ in ()).throw(_FakeKafkaException("Init failed")),
        admin=SimpleNamespace(AdminClient=lambda _cfg: (_ for _ in ()).throw(_FakeKafkaException("Admin init failed"))),
    )
    monkeypatch.setitem(sys.modules, "confluent_kafka", fake_ck)
    monkeypatch.setitem(sys.modules, "confluent_kafka.admin", fake_ck.admin)

    with pytest.raises(KafkaClientError):
        ConfluentKafkaProducer(Settings(_env_file=None))
    with pytest.raises(KafkaClientError):
        ConfluentKafkaAdmin(Settings(_env_file=None))

    wrapped = ConfluentKafkaProducer(Settings(_env_file=None), _producer=_RawThrowingCKProducer())
    with pytest.raises(KafkaDeliveryError):
        wrapped.produce("bankguard.transactions.raw", b"{}")
    with pytest.raises(KafkaDeliveryError):
        wrapped.poll()
    with pytest.raises(KafkaDeliveryError):
        wrapped.flush()

    # 4. Poll raises KafkaException inside KafkaProducerService -> 503
    class _PollErrorProducer:
        def produce(self, *args, **kwargs):
            pass

        def poll(self, timeout=0.0):
            raise _FakeKafkaException("Poll C failure")

        def flush(self, timeout=5.0):
            return 0

        def close(self, timeout=5.0):
            pass

    poll_err_service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True),
        producer_factory=lambda _cfg: _PollErrorProducer(),
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(InMemoryKafkaBroker()),
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: poll_err_service
    assert client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503

    # 5. Flush-only callback producer (poll returns 0, flush(0.0) delivers) -> 202
    class _FlushOnlyProducer:
        def __init__(self) -> None:
            self._cbs = []

        def produce(self, topic, value, key=None, on_delivery=None, headers=None):
            self._cbs.append((on_delivery, topic, key))

        def poll(self, timeout=0.0):
            return 0

        def flush(self, timeout=5.0):
            for idx, (cb, topic, key) in enumerate(self._cbs):
                cb(None, DeliveryMetadata(topic=topic, partition=0, offset=idx, key=key))
            self._cbs.clear()
            return 0

        def close(self, timeout=5.0):
            pass

    flush_only_service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True),
        producer_factory=lambda _cfg: _FlushOnlyProducer(),
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(InMemoryKafkaBroker()),
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: flush_only_service
    r_flush = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-FLUSH-CB"))
    assert r_flush.status_code == 202


def test_suppressed_ack_timeout_returns_503_without_busy_spin():
    """Suppressed delivery ACKs must time out cleanly at HTTP 503 without tight CPU spinning."""
    broker = InMemoryKafkaBroker(default_partitions=3)
    broker.suppress_delivery_acks = True
    poll_counts = {"calls": 0}

    class _CountingProducer(InMemoryKafkaProducer):
        def poll(self, timeout: float = 0.0) -> int:
            poll_counts["calls"] += 1
            return super().poll(timeout)

    service = KafkaProducerService(
        settings=Settings(
            _env_file=None,
            kafka_enabled=True,
            kafka_produce_timeout_seconds=0.12,
            kafka_poll_timeout_seconds=0.02,
        ),
        producer_factory=lambda _cfg: _CountingProducer(broker),
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(broker),
    )
    app.dependency_overrides[get_kafka_producer_service] = lambda: service

    client = TestClient(app)
    start = time.monotonic()
    resp = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-TIMEOUT-1"))
    elapsed = time.monotonic() - start

    assert resp.status_code == 503
    assert "ambiguous" in resp.json()["detail"].lower()
    assert 0.08 <= elapsed < 1.0
    # 10ms backoff slice on ~120ms deadline keeps polls tightly bounded (~10-20 calls, never thousands)
    assert poll_counts["calls"] <= 30


def test_concurrent_requests_isolate_callbacks_and_retry_idempotency():
    """Concurrent /ingest calls isolate per-request delivery results and support same-transaction_id retries."""
    class _OutOfOrderProducer:
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self._queue: list[tuple] = []
            self._offsets: dict[int, int] = {0: 0, 1: 0, 2: 0}

        def produce(self, topic, value, key=None, on_delivery=None, headers=None):
            payload = json.loads(value.decode("utf-8"))
            tx_id = payload["transaction"]["transaction_id"]
            part = int(tx_id.rsplit("-", 1)[-1]) % 3
            with self._lock:
                offset = self._offsets[part]
                self._offsets[part] += 1
                # Insert at front to deliver in reverse order on poll
                self._queue.insert(0, (on_delivery, topic, part, offset, key, tx_id))

        def poll(self, timeout=0.0):
            with self._lock:
                batch = list(self._queue)
                self._queue.clear()
            for cb, topic, part, offset, key, tx_id in batch:
                if tx_id.endswith("-5"):
                    cb(KafkaDeliveryError("Simulated partition failure"), None)
                else:
                    cb(None, DeliveryMetadata(topic=topic, partition=part, offset=offset, key=key))
            return len(batch)

        def flush(self, timeout=5.0):
            return 0

        def close(self, timeout=5.0):
            pass

    service = KafkaProducerService(
        settings=Settings(_env_file=None, kafka_enabled=True, kafka_produce_timeout_seconds=2.0),
        producer_factory=lambda _cfg: _OutOfOrderProducer(),
        admin_factory=lambda _cfg: InMemoryKafkaAdmin(InMemoryKafkaBroker()),
    )

    def _send(idx: int):
        req = TransactionIngestRequest.model_validate(
            _sample_ingest_dict(transaction_id=f"TX-CONC-{idx}", customer_id=f"CUST-{idx}")
        )
        try:
            res = service.publish_transaction(req)
            return ("ok", idx, res)
        except KafkaDeliveryError as exc:
            return ("err", idx, str(exc))

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_send, range(12)))

    for status_tag, idx, payload in outcomes:
        if idx == 5:
            assert status_tag == "err"
        else:
            assert status_tag == "ok"
            assert payload.transaction_id == f"TX-CONC-{idx}"
            assert payload.customer_id == f"CUST-{idx}"
            assert payload.partition == idx % 3

    # Client retry using same transaction_id against in-memory broker emits distinct event_id on same partition
    mem_service, mem_broker, _, _ = _make_in_memory_service()
    app.dependency_overrides[get_kafka_producer_service] = lambda: mem_service
    client = TestClient(app)
    r1 = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-RETRY-99", customer_id="CUST-RETRY"))
    r2 = client.post("/api/v1/risk/ingest", json=_sample_ingest_dict(transaction_id="TX-RETRY-99", customer_id="CUST-RETRY"))
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["event_id"] != r2.json()["event_id"]
    assert r1.json()["partition"] == r2.json()["partition"]
    assert r2.json()["offset"] == r1.json()["offset"] + 1
    assert len(mem_broker.topic_records("bankguard.transactions.raw")) == 2


def test_sync_score_endpoint_remains_unaffected(monkeypatch):
    """Existing synchronous POST /api/v1/risk/score stays completely unaffected by Step 11.3."""
    def _fake_score(tx):
        return {
            "transaction_id": tx.transaction_id,
            "customer_id": tx.customer_id,
            "amount": tx.amount,
            "fraud_prediction": 0,
            "fraud_probability": 0.05,
        }

    monkeypatch.setattr("backend.app.api.risk.score_submitted_transaction", _fake_score)
    monkeypatch.setenv("KAFKA_ENABLED", "true")
    reset_settings_cache()

    client = TestClient(app)
    resp = client.post("/api/v1/risk/score", json=_sample_transaction_dict(transaction_id="TX-SCORE-STAY"))
    assert resp.status_code == 200
    assert resp.json()["transaction_id"] == "TX-SCORE-STAY"
    assert resp.json()["fraud_prediction"] == 0


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_KAFKA_TESTS") != "1",
    reason="Opt-in live Kafka integration tests require RUN_LIVE_KAFKA_TESTS=1 and running KRaft broker.",
)
def test_live_kafka_ingest_round_trip_and_unreachable_503(monkeypatch):
    """Live KRaft verification: topic auto-creation, 202 ACK, consumer round-trip, affinity, and 503 outage."""
    from confluent_kafka.admin import AdminClient
    from backend.app.services.kafka_client import ConfluentKafkaConsumer

    temp_topic = f"bankguard.transactions.raw.test.{uuid4().hex[:8]}"
    bootstrap = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    monkeypatch.setenv("KAFKA_ENABLED", "true")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", bootstrap)
    monkeypatch.setenv("KAFKA_RAW_TOPIC", temp_topic)
    monkeypatch.setenv("KAFKA_RAW_PARTITIONS", "3")
    monkeypatch.setenv("KAFKA_REPLICATION_FACTOR", "1")
    reset_settings_cache()

    live_service = KafkaProducerService()
    app.dependency_overrides[get_kafka_producer_service] = lambda: live_service

    try:
        with TestClient(app) as client:
            payloads = [
                _sample_ingest_dict(transaction_id=f"TX-LIVE-{i}-{uuid4().hex[:6]}", customer_id="CUST-LIVE-AFFINITY")
                for i in range(3)
            ]
            responses = [client.post("/api/v1/risk/ingest", json=p) for p in payloads]
            assert all(r.status_code == 202 for r in responses)
            partitions = {r.json()["partition"] for r in responses}
            assert len(partitions) == 1

            # Verify records with real ConfluentKafkaConsumer
            live_settings = Settings(_env_file=None, kafka_bootstrap_servers=bootstrap)
            consumer = ConfluentKafkaConsumer(live_settings, group_id=f"bg-verify-{uuid4().hex[:8]}")
            try:
                consumer.subscribe([temp_topic])
                seen_tx_ids: set[str] = set()
                deadline = time.monotonic() + 10.0
                expected_tx_ids = {p["transaction"]["transaction_id"] for p in payloads}
                while time.monotonic() < deadline and len(seen_tx_ids) < 3:
                    rec = consumer.poll(timeout=0.5)
                    if rec is None:
                        continue
                    assert rec.key == b"CUST-LIVE-AFFINITY"
                    evt = TransactionSubmittedEvent.model_validate_json(rec.value)
                    assert evt.source == "api_ingest"
                    seen_tx_ids.add(evt.transaction.transaction_id)
                assert seen_tx_ids == expected_tx_ids
            finally:
                consumer.close()

        assert live_service.state == KafkaProducerState.STOPPED

        # Unreachable bootstrap server returns clean 503 without hanging
        down_service = KafkaProducerService(
            settings=Settings(
                _env_file=None,
                kafka_enabled=True,
                kafka_bootstrap_servers="127.0.0.1:19099",
                kafka_raw_topic=temp_topic,
                kafka_produce_timeout_seconds=0.5,
            )
        )
        app.dependency_overrides[get_kafka_producer_service] = lambda: down_service
        down_client = TestClient(app)
        assert down_client.post("/api/v1/risk/ingest", json=_sample_ingest_dict()).status_code == 503
        down_service.shutdown(timeout=0.5)
    finally:
        live_service.shutdown(timeout=1.0)
        try:
            adm = AdminClient({"bootstrap.servers": bootstrap})
            futs = adm.delete_topics([temp_topic], operation_timeout=5.0)
            for fut in futs.values():
                fut.result(timeout=5.0)
        except Exception:
            pass
