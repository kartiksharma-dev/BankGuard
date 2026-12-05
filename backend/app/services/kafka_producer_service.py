from __future__ import annotations

from collections.abc import Callable
from enum import Enum
import logging
import math
import sys
import threading
import time
from typing import Any

from backend.app.core.config import Settings, get_settings
from backend.app.schemas.kafka import (
    EventSource,
    TransactionIngestRequest,
    TransactionIngestResponse,
    TransactionSubmittedEvent,
)
from backend.app.services.kafka_client import (
    ConfluentKafkaAdmin,
    ConfluentKafkaProducer,
    DeliveryMetadata,
    KafkaAdminProtocol,
    KafkaClientError,
    KafkaDeliveryError,
    KafkaDeliveryTimeoutError,
    KafkaProducerProtocol,
    TopicSpecification,
)
from simulator.schemas import Transaction

logger = logging.getLogger(__name__)

_NUMERIC_TRANSACTION_FIELDS = (
    "amount",
    "oldbalance_org",
    "newbalance_orig",
    "oldbalance_dest",
    "newbalance_dest",
)

_MAX_POLL_SLICE_SECONDS = 0.02
_FAST_RETURN_THRESHOLD_SECONDS = 0.005
_FAST_RETURN_SLEEP_SECONDS = 0.01
_LOCK_YIELD_SLEEP_SECONDS = 0.002


class KafkaProducerState(str, Enum):
    """Explicit lifecycle states for the singleton/managed Kafka producer service."""

    UNINITIALIZED = "UNINITIALIZED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STOPPED = "STOPPED"


class KafkaDisabledError(KafkaClientError):
    """Raised when Kafka ingestion is called while kafka_enabled is False."""


class KafkaProducerStoppedError(KafkaClientError):
    """Raised when publishing is attempted while the producer service is shutting down or stopped."""


def validate_finite_transaction_numbers(transaction: Transaction) -> None:
    """Reject NaN or positive/negative Infinity on numeric transaction fields."""
    for field_name in _NUMERIC_TRANSACTION_FIELDS:
        value = getattr(transaction, field_name)
        if not math.isfinite(float(value)):
            raise ValueError(f"transaction.{field_name} must be a finite number.")


def _normalize_service_kafka_error(
    exc: Exception,
    *,
    context: str,
    delivery: bool = False,
) -> KafkaClientError:
    """Normalize BufferError, confluent_kafka.KafkaException, and transport failures."""
    if isinstance(exc, KafkaClientError):
        return exc

    ck_mod = sys.modules.get("confluent_kafka")
    ck_exc_type = getattr(ck_mod, "KafkaException", None) if ck_mod is not None else None
    is_ck_exc = isinstance(ck_exc_type, type) and isinstance(exc, ck_exc_type)

    if isinstance(exc, BufferError) or is_ck_exc or delivery:
        if delivery:
            return KafkaDeliveryError(f"{context}: {exc}")
        return KafkaClientError(f"{context}: {exc}")
    return KafkaClientError(f"{context}: {exc}")


def _await_delivery_confirmation(
    *,
    producer: KafkaProducerProtocol,
    topic: str,
    payload_bytes: bytes,
    key_bytes: bytes,
    headers: dict[str, str],
    produce_timeout_seconds: float,
    poll_timeout_seconds: float,
    transaction_id: str,
) -> DeliveryMetadata:
    """Produce an encoded record and wait boundedly for its per-request broker ACK."""
    done = threading.Event()
    cb_lock = threading.Lock()
    delivery_state: dict[str, Any] = {
        "received": False,
        "metadata": None,
        "error": None,
    }

    def _on_delivery(err: Exception | None, metadata: DeliveryMetadata | None) -> None:
        with cb_lock:
            if delivery_state["received"]:
                return
            delivery_state["received"] = True
            delivery_state["error"] = err
            delivery_state["metadata"] = metadata
            done.set()

    try:
        producer.produce(
            topic=topic,
            value=payload_bytes,
            key=key_bytes,
            on_delivery=_on_delivery,
            headers=headers,
        )
    except Exception as exc:
        raise _normalize_service_kafka_error(
            exc,
            context=f"Failed to enqueue Kafka message for transaction '{transaction_id}'",
            delivery=True,
        ) from exc

    deadline = time.monotonic() + produce_timeout_seconds
    poll_slice_cap = min(poll_timeout_seconds, _MAX_POLL_SLICE_SECONDS)

    while not done.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            break

        iter_start = time.monotonic()
        try:
            producer.poll(min(poll_slice_cap, remaining))
        except Exception as exc:
            raise _normalize_service_kafka_error(
                exc,
                context=f"Kafka producer poll failed for transaction '{transaction_id}'",
                delivery=True,
            ) from exc

        if not done.is_set():
            try:
                producer.flush(0.0)
            except Exception as exc:
                raise _normalize_service_kafka_error(
                    exc,
                    context=f"Kafka producer flush failed for transaction '{transaction_id}'",
                    delivery=True,
                ) from exc

        if done.is_set():
            break

        after = deadline - time.monotonic()
        if after <= 0.0:
            break

        elapsed_iter = time.monotonic() - iter_start
        wait_slice = (
            min(_FAST_RETURN_SLEEP_SECONDS, after)
            if elapsed_iter < _FAST_RETURN_THRESHOLD_SECONDS
            else min(_LOCK_YIELD_SLEEP_SECONDS, after)
        )
        # Release the wait briefly without holding ConfluentKafkaProducer._lock so other threads can produce
        # and exit immediately if another thread's poll() executes our callback.
        done.wait(timeout=wait_slice)

    if not done.is_set():
        raise KafkaDeliveryTimeoutError(
            f"Timed out after {produce_timeout_seconds:.2f}s waiting for Kafka delivery "
            f"acknowledgement for transaction '{transaction_id}'."
        )

    with cb_lock:
        err = delivery_state["error"]
        metadata = delivery_state["metadata"]

    if err is not None:
        raise _normalize_service_kafka_error(
            err,
            context=f"Kafka delivery failed for transaction '{transaction_id}'",
            delivery=True,
        ) from err

    if (
        metadata is None
        or metadata.topic != topic
        or metadata.partition < 0
        or metadata.offset < 0
    ):
        raise KafkaDeliveryError(
            f"Kafka broker returned incomplete delivery metadata for transaction '{transaction_id}'."
        )

    return metadata


class KafkaProducerService:
    """Thread-safe Kafka transaction ingestion service with bounded deferred shutdown."""

    def __init__(
        self,
        settings: Settings | None = None,
        producer_factory: Callable[[Settings], KafkaProducerProtocol] | None = None,
        admin_factory: Callable[[Settings], KafkaAdminProtocol] | None = None,
    ) -> None:
        self._settings_override = settings
        self._producer_factory = producer_factory or ConfluentKafkaProducer
        self._admin_factory = admin_factory or ConfluentKafkaAdmin
        self._condition = threading.Condition()
        self._state = KafkaProducerState.UNINITIALIZED
        self._producer: KafkaProducerProtocol | None = None
        self._topics_ensured = False
        self._in_flight_publishes = 0
        self._shutdown_requested = False
        self._close_pending = False
        self._closing_in_progress = False
        self._last_init_error: KafkaClientError | None = None

    @property
    def state(self) -> KafkaProducerState:
        """Current observable producer lifecycle state."""
        with self._condition:
            return self._state

    @property
    def in_flight_publishes(self) -> int:
        """Current count of active publish_transaction calls using the producer."""
        with self._condition:
            return self._in_flight_publishes

    def _resolve_settings(self) -> Settings:
        return self._settings_override if self._settings_override is not None else get_settings()

    @staticmethod
    def _close_admin_safely(admin: KafkaAdminProtocol | None) -> None:
        if admin is None:
            return
        close_fn = getattr(admin, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception as exc:
                logger.warning("Failed closing temporary Kafka admin client cleanly: %s", exc)

    @staticmethod
    def _close_producer_safely(producer: KafkaProducerProtocol | None, timeout: float) -> None:
        if producer is None:
            return
        try:
            producer.close(timeout=max(0.0, timeout))
        except Exception as exc:
            logger.warning("Failed closing Kafka producer cleanly: %s", exc)

    def _abort_failed_start(
        self,
        settings: Settings,
        exc: Exception,
        *,
        context: str,
        partial_producer: KafkaProducerProtocol | None = None,
    ) -> KafkaClientError:
        normalized = _normalize_service_kafka_error(exc, context=context, delivery=False)
        if partial_producer is not None:
            self._close_producer_safely(partial_producer, timeout=min(0.5, settings.kafka_shutdown_timeout_seconds))
        with self._condition:
            self._producer = None
            self._topics_ensured = False
            self._close_pending = False
            self._last_init_error = normalized
            self._state = (
                KafkaProducerState.STOPPED
                if self._shutdown_requested
                else KafkaProducerState.UNINITIALIZED
            )
            self._condition.notify_all()
        return normalized

    def _run_initialization(self, settings: Settings) -> None:
        """Ensure target topic, construct producer, and promote to RUNNING unless shutdown interrupted."""
        admin: KafkaAdminProtocol | None = None
        producer: KafkaProducerProtocol | None = None

        try:
            admin = self._admin_factory(settings)
            admin.ensure_topics(
                [
                    TopicSpecification(
                        name=settings.kafka_raw_topic,
                        num_partitions=settings.kafka_raw_partitions,
                        replication_factor=settings.kafka_replication_factor,
                    )
                ],
                timeout=settings.kafka_produce_timeout_seconds,
            )
        except Exception as exc:
            raise self._abort_failed_start(
                settings,
                exc,
                context="Failed to verify or create Kafka raw topic",
            ) from exc
        finally:
            self._close_admin_safely(admin)
            admin = None

        with self._condition:
            if self._shutdown_requested:
                self._producer = None
                self._topics_ensured = False
                self._close_pending = False
                self._state = KafkaProducerState.STOPPED
                self._condition.notify_all()
                raise KafkaProducerStoppedError(
                    "Kafka producer startup aborted because shutdown was requested."
                )

        try:
            producer = self._producer_factory(settings)
        except Exception as exc:
            raise self._abort_failed_start(
                settings,
                exc,
                context="Failed to create Kafka producer",
            ) from exc

        abort_shutdown = False
        with self._condition:
            if self._shutdown_requested:
                abort_shutdown = True
                self._producer = None
                self._topics_ensured = False
                self._close_pending = False
            else:
                self._producer = producer
                self._topics_ensured = True
                self._last_init_error = None
                self._state = KafkaProducerState.RUNNING
                self._condition.notify_all()
                return

        if abort_shutdown:
            self._close_producer_safely(producer, timeout=min(0.5, settings.kafka_shutdown_timeout_seconds))
            with self._condition:
                self._state = KafkaProducerState.STOPPED
                self._condition.notify_all()
            raise KafkaProducerStoppedError(
                "Kafka producer startup aborted because shutdown was requested."
            )

    def startup(self) -> bool:
        """
        Explicitly initialize the Kafka topic and long-lived producer.

        Allowed to restart cleanly from STOPPED on a new application lifespan cycle.
        Returns True when Kafka is enabled and RUNNING, or False when disabled.
        """
        settings = self._resolve_settings()
        deadline = time.monotonic() + settings.kafka_shutdown_timeout_seconds

        while True:
            with self._condition:
                while (
                    self._state == KafkaProducerState.SHUTTING_DOWN
                    or self._closing_in_progress
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise KafkaClientError(
                            "Cannot start Kafka producer while previous shutdown is still draining in-flight publications."
                        )
                    self._condition.wait(timeout=remaining)

                settings = self._resolve_settings()
                if not settings.kafka_enabled:
                    if self._state == KafkaProducerState.STOPPED:
                        self._state = KafkaProducerState.UNINITIALIZED
                        self._shutdown_requested = False
                        self._close_pending = False
                        self._condition.notify_all()
                    return False

                if (
                    self._state == KafkaProducerState.RUNNING
                    and self._producer is not None
                    and self._topics_ensured
                ):
                    return True

                if self._state == KafkaProducerState.STARTING:
                    wait_rem = deadline - time.monotonic()
                    if wait_rem <= 0.0:
                        raise KafkaClientError("Timed out waiting for Kafka producer startup.")
                    self._condition.wait(timeout=wait_rem)
                    if self._state == KafkaProducerState.UNINITIALIZED and self._last_init_error is not None:
                        raise self._last_init_error
                    continue

                # Explicit startup transitions UNINITIALIZED or STOPPED -> STARTING.
                self._shutdown_requested = False
                self._close_pending = False
                self._last_init_error = None
                self._state = KafkaProducerState.STARTING
                self._condition.notify_all()
                break

        self._run_initialization(settings)
        return True

    def _acquire_producer_for_publish(self, settings: Settings) -> KafkaProducerProtocol:
        """Acquire the active producer for an in-flight publish; lazy-init only from UNINITIALIZED."""
        deadline = time.monotonic() + settings.kafka_produce_timeout_seconds

        while True:
            must_initialize = False
            with self._condition:
                if (
                    self._state in (KafkaProducerState.SHUTTING_DOWN, KafkaProducerState.STOPPED)
                    or self._shutdown_requested
                ):
                    raise KafkaProducerStoppedError(
                        "Kafka producer service is shutting down or stopped."
                    )

                if not settings.kafka_enabled:
                    raise KafkaDisabledError("Kafka transaction ingestion is disabled.")

                if (
                    self._state == KafkaProducerState.RUNNING
                    and self._producer is not None
                    and self._topics_ensured
                ):
                    self._in_flight_publishes += 1
                    return self._producer

                if self._state == KafkaProducerState.STARTING:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise KafkaClientError("Timed out waiting for Kafka producer initialization.")
                    self._condition.wait(timeout=remaining)
                    if self._state == KafkaProducerState.UNINITIALIZED and self._last_init_error is not None:
                        raise self._last_init_error
                    continue

                # UNINITIALIZED -> become initializer (STOPPED was already rejected above).
                self._last_init_error = None
                self._close_pending = False
                self._state = KafkaProducerState.STARTING
                self._condition.notify_all()
                must_initialize = True

            if must_initialize:
                self._run_initialization(settings)

    def _release_in_flight_and_maybe_close(self, settings: Settings) -> None:
        """Release in-flight counter and complete deferred producer close if this was the last user."""
        producer_to_close: KafkaProducerProtocol | None = None
        with self._condition:
            self._in_flight_publishes = max(0, self._in_flight_publishes - 1)
            if self._in_flight_publishes == 0:
                self._condition.notify_all()
                if self._close_pending and self._producer is not None:
                    producer_to_close = self._producer
                    self._producer = None
                    self._topics_ensured = False
                    self._close_pending = False
                    self._closing_in_progress = True

        if producer_to_close is not None:
            try:
                self._close_producer_safely(
                    producer_to_close,
                    timeout=min(0.5, settings.kafka_shutdown_timeout_seconds),
                )
            finally:
                with self._condition:
                    self._closing_in_progress = False
                    self._state = KafkaProducerState.STOPPED
                    self._condition.notify_all()
                logger.info("Completed deferred Kafka producer close after final in-flight publication exited.")

    def publish_transaction(
        self,
        request: TransactionIngestRequest,
        *,
        source: EventSource = "api_ingest",
    ) -> TransactionIngestResponse:
        """
        Validate, wrap, serialize, publish, and wait for broker delivery confirmation.

        Raises ValueError on non-finite numeric fields and KafkaClientError subclasses
        on disabled Kafka, stopped/shutting-down service, or broker delivery/timeout errors.
        """
        validate_finite_transaction_numbers(request.transaction)
        settings = self._resolve_settings()
        if not settings.kafka_enabled:
            with self._condition:
                if (
                    self._state in (KafkaProducerState.SHUTTING_DOWN, KafkaProducerState.STOPPED)
                    or self._shutdown_requested
                ):
                    raise KafkaProducerStoppedError(
                        "Kafka producer service is shutting down or stopped."
                    )
            raise KafkaDisabledError("Kafka transaction ingestion is disabled.")

        event = TransactionSubmittedEvent(
            source=source,
            correlation_id=request.correlation_id,
            transaction=request.transaction,
            behavioral_features=request.behavioral_features,
        )
        key_bytes = event.partition_key.encode("utf-8")
        payload_bytes = event.model_dump_json().encode("utf-8")
        headers: dict[str, str] = {
            "event_id": event.event_id,
            "event_type": event.event_type,
            "schema_version": event.schema_version,
            "source": event.source,
        }
        if event.correlation_id is not None:
            headers["correlation_id"] = event.correlation_id

        producer = self._acquire_producer_for_publish(settings)
        try:
            metadata = _await_delivery_confirmation(
                producer=producer,
                topic=settings.kafka_raw_topic,
                payload_bytes=payload_bytes,
                key_bytes=key_bytes,
                headers=headers,
                produce_timeout_seconds=settings.kafka_produce_timeout_seconds,
                poll_timeout_seconds=settings.kafka_poll_timeout_seconds,
                transaction_id=event.transaction.transaction_id,
            )
        finally:
            self._release_in_flight_and_maybe_close(settings)

        logger.debug(
            "Kafka transaction ingested event_id=%s transaction_id=%s customer_id=%s topic=%s partition=%s offset=%s",
            event.event_id,
            event.transaction.transaction_id,
            event.transaction.customer_id,
            metadata.topic,
            metadata.partition,
            metadata.offset,
        )
        return TransactionIngestResponse(
            status="queued",
            event_id=event.event_id,
            transaction_id=event.transaction.transaction_id,
            customer_id=event.transaction.customer_id,
            topic=metadata.topic,
            partition=metadata.partition,
            offset=metadata.offset,
        )

    def shutdown(self, timeout: float | None = None) -> bool:
        """
        Reject new publications, drain in-flight calls up to timeout, and safely close producer.

        Never closes an active producer while another thread is still using it; instead,
        logs incomplete shutdown, leaves close pending for the final in-flight thread, and returns False.
        """
        settings = self._resolve_settings()
        effective_timeout = (
            settings.kafka_shutdown_timeout_seconds
            if timeout is None
            else max(0.0, float(timeout))
        )
        deadline = time.monotonic() + effective_timeout
        producer_to_close: KafkaProducerProtocol | None = None

        with self._condition:
            if self._state == KafkaProducerState.STOPPED and not self._closing_in_progress:
                return True

            if self._state == KafkaProducerState.UNINITIALIZED and not self._closing_in_progress:
                self._shutdown_requested = True
                self._state = KafkaProducerState.STOPPED
                self._condition.notify_all()
                return True

            self._shutdown_requested = True
            if self._state == KafkaProducerState.RUNNING:
                self._state = KafkaProducerState.SHUTTING_DOWN
            self._condition.notify_all()

            while (
                self._state == KafkaProducerState.STARTING
                or self._in_flight_publishes > 0
                or self._closing_in_progress
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                self._condition.wait(timeout=remaining)

            if self._state == KafkaProducerState.STOPPED and not self._closing_in_progress:
                return True

            if self._in_flight_publishes > 0 or self._state == KafkaProducerState.STARTING:
                self._close_pending = True
                if self._state != KafkaProducerState.STARTING:
                    self._state = KafkaProducerState.SHUTTING_DOWN
                self._condition.notify_all()
                logger.warning(
                    "Incomplete Kafka producer shutdown: timeout %.2fs expired with %d in-flight publication(s) "
                    "and state=%s; deferring producer close until active callers finish.",
                    effective_timeout,
                    self._in_flight_publishes,
                    self._state.value,
                )
                return False

            if self._closing_in_progress:
                logger.warning(
                    "Kafka producer shutdown timed out after %.2fs while deferred close is finishing.",
                    effective_timeout,
                )
                return False

            if self._producer is not None:
                producer_to_close = self._producer
                self._producer = None
                self._topics_ensured = False
                self._close_pending = False
                self._closing_in_progress = True

        if producer_to_close is not None:
            try:
                remaining_close = max(0.0, deadline - time.monotonic())
                self._close_producer_safely(producer_to_close, timeout=remaining_close)
            finally:
                with self._condition:
                    self._closing_in_progress = False
                    self._state = KafkaProducerState.STOPPED
                    self._condition.notify_all()
            return True

        with self._condition:
            if not self._close_pending and not self._closing_in_progress:
                self._state = KafkaProducerState.STOPPED
                self._condition.notify_all()
        return True


kafka_producer_service = KafkaProducerService()


def get_kafka_producer_service() -> KafkaProducerService:
    """FastAPI dependency returning the managed KafkaProducerService instance."""
    return kafka_producer_service
