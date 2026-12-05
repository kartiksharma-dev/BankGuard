from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
from typing import Any, Callable, Protocol, Sequence
import zlib

from backend.app.core.config import Settings


class KafkaClientError(RuntimeError):
    """Base exception raised for Kafka transport or broker failures."""


class KafkaDependencyError(KafkaClientError):
    """Raised when confluent-kafka is required at runtime but not installed."""


class KafkaDeliveryError(KafkaClientError):
    """Raised when Kafka rejects or fails to acknowledge message delivery."""


class KafkaDeliveryTimeoutError(KafkaClientError):
    """Raised when waiting for broker delivery confirmation expires."""


@dataclass(frozen=True)
class DeliveryMetadata:
    """Broker delivery confirmation metadata returned after produce acknowledgment."""

    topic: str
    partition: int
    offset: int
    key: bytes | None = None


@dataclass(frozen=True)
class KafkaTopicPartition:
    """Topic-partition-offset descriptor decoupled from confluent_kafka C types."""

    topic: str
    partition: int
    offset: int = -1


@dataclass(frozen=True)
class ConsumedKafkaRecord:
    """Normalized record returned by Kafka consumers."""

    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes | None
    headers: dict[str, bytes | None] = field(default_factory=dict)
    timestamp: datetime | None = None


@dataclass(frozen=True)
class TopicSpecification:
    """Administrative topic creation descriptor."""

    name: str
    num_partitions: int = 3
    replication_factor: int = 1
    config: dict[str, str] = field(default_factory=dict)


DeliveryCallback = Callable[[Exception | None, DeliveryMetadata | None], None]
RebalanceCallback = Callable[[Sequence[KafkaTopicPartition]], None]


class KafkaProducerProtocol(Protocol):
    """Abstract producer contract supporting both real confluent-kafka and test doubles."""

    def produce(
        self,
        topic: str,
        value: bytes,
        key: str | bytes | None = None,
        on_delivery: DeliveryCallback | None = None,
        headers: dict[str, str] | None = None,
    ) -> None: ...

    def poll(self, timeout: float = 0.0) -> int: ...

    def flush(self, timeout: float = 5.0) -> int: ...

    def close(self, timeout: float = 5.0) -> None: ...


class KafkaConsumerProtocol(Protocol):
    """Abstract consumer contract supporting per-partition pause/seek/resume and manual commit."""

    def subscribe(
        self,
        topics: Sequence[str],
        on_assign: RebalanceCallback | None = None,
        on_revoke: RebalanceCallback | None = None,
    ) -> None: ...

    def poll(self, timeout: float = 0.5) -> ConsumedKafkaRecord | None: ...

    def commit(
        self,
        offsets: Sequence[KafkaTopicPartition],
        asynchronous: bool = False,
    ) -> None: ...

    def pause(self, partitions: Sequence[KafkaTopicPartition]) -> None: ...

    def resume(self, partitions: Sequence[KafkaTopicPartition]) -> None: ...

    def seek(self, partition: KafkaTopicPartition) -> None: ...

    def assignment(self) -> list[KafkaTopicPartition]: ...

    def close(self) -> None: ...


class KafkaAdminProtocol(Protocol):
    """Abstract administrative interface for topic verification and broker health probing."""

    def ensure_topics(self, topics: Sequence[TopicSpecification], timeout: float = 5.0) -> None: ...

    def check_health(self, timeout: float = 2.0) -> dict[str, Any]: ...


def _load_confluent_kafka():
    """Import confluent_kafka lazily so disabled/offline tests never require C client init."""
    try:
        import confluent_kafka
        from confluent_kafka import admin as ck_admin
    except ImportError as exc:
        raise KafkaDependencyError(
            "confluent-kafka is not installed. Install backend/requirements.txt to enable Kafka."
        ) from exc
    return confluent_kafka, ck_admin


def _encode_key(key: str | bytes | None) -> bytes | None:
    if key is None:
        return None
    if isinstance(key, bytes):
        return key
    return key.encode("utf-8")


def _normalize_kafka_error(
    exc: Exception,
    *,
    context: str,
    delivery: bool = False,
) -> KafkaClientError:
    """Normalize synchronous BufferError/KafkaException/transport errors into BankGuard's hierarchy."""
    if isinstance(exc, KafkaClientError):
        return exc
    target_cls = KafkaDeliveryError if delivery else KafkaClientError
    return target_cls(f"{context}: {exc}")


def _apply_security_config(config: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Attach protocol and optional SASL settings without leaking secrets on repr."""
    protocol = settings.kafka_security_protocol
    config["security.protocol"] = protocol
    if settings.kafka_sasl_mechanism:
        config["sasl.mechanism"] = settings.kafka_sasl_mechanism
    if settings.kafka_sasl_username:
        config["sasl.username"] = settings.kafka_sasl_username
    if settings.kafka_sasl_password is not None:
        config["sasl.password"] = settings.kafka_sasl_password.get_secret_value()
    return config


def build_producer_config(settings: Settings) -> dict[str, Any]:
    """Build deterministic idempotent librdkafka producer configuration from Settings."""
    config: dict[str, Any] = {
        "bootstrap.servers": settings.kafka_bootstrap_servers,
        "client.id": settings.kafka_client_id,
        "acks": "all",
        "enable.idempotence": True,
        "partitioner": "consistent_random",
        "retries": settings.kafka_max_retries,
        "linger.ms": 5,
    }
    return _apply_security_config(config, settings)


def build_consumer_config(settings: Settings, group_id: str | None = None) -> dict[str, Any]:
    """Build manual-commit librdkafka consumer configuration from Settings."""
    config: dict[str, Any] = {
        "bootstrap.servers": settings.kafka_bootstrap_servers,
        "client.id": f"{settings.kafka_client_id}-consumer",
        "group.id": group_id or settings.kafka_consumer_group_id,
        "enable.auto.commit": False,
        "auto.offset.reset": settings.kafka_auto_offset_reset,
    }
    return _apply_security_config(config, settings)


def build_admin_config(settings: Settings) -> dict[str, Any]:
    """Build librdkafka AdminClient configuration from Settings."""
    config: dict[str, Any] = {
        "bootstrap.servers": settings.kafka_bootstrap_servers,
        "client.id": f"{settings.kafka_client_id}-admin",
    }
    return _apply_security_config(config, settings)


class ConfluentKafkaProducer:
    """Thread-safe wrapper around confluent_kafka.Producer with explicit flush/close lifecycle."""

    def __init__(self, settings: Settings, _producer: Any | None = None) -> None:
        if _producer is not None:
            self._producer = _producer
        else:
            confluent_kafka, _ = _load_confluent_kafka()
            try:
                self._producer = confluent_kafka.Producer(build_producer_config(settings))
            except Exception as exc:
                raise _normalize_kafka_error(
                    exc,
                    context="Failed to initialize Kafka producer",
                ) from exc
        self._lock = threading.RLock()
        self._closed = False

    def produce(
        self,
        topic: str,
        value: bytes,
        key: str | bytes | None = None,
        on_delivery: DeliveryCallback | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        encoded_key = _encode_key(key)
        ck_headers = list(headers.items()) if headers else None

        def _handle_delivery(err: Any, msg: Any) -> None:
            if on_delivery is None:
                return
            if err is not None:
                on_delivery(KafkaDeliveryError(str(err)), None)
                return
            metadata = DeliveryMetadata(
                topic=msg.topic(),
                partition=msg.partition(),
                offset=msg.offset(),
                key=msg.key(),
            )
            on_delivery(None, metadata)

        with self._lock:
            if self._closed:
                raise KafkaClientError("Kafka producer has already been closed.")
            try:
                kwargs: dict[str, Any] = {
                    "topic": topic,
                    "value": value,
                    "key": encoded_key,
                    "on_delivery": _handle_delivery,
                }
                if ck_headers is not None:
                    kwargs["headers"] = ck_headers
                self._producer.produce(**kwargs)
            except Exception as exc:
                raise _normalize_kafka_error(
                    exc,
                    context="Failed to enqueue Kafka message",
                    delivery=True,
                ) from exc

    def poll(self, timeout: float = 0.0) -> int:
        with self._lock:
            if self._closed:
                return 0
            try:
                return int(self._producer.poll(timeout))
            except Exception as exc:
                raise _normalize_kafka_error(
                    exc,
                    context="Kafka producer poll failed",
                    delivery=True,
                ) from exc

    def flush(self, timeout: float = 5.0) -> int:
        with self._lock:
            if self._closed:
                return 0
            try:
                return int(self._producer.flush(timeout))
            except Exception as exc:
                raise _normalize_kafka_error(
                    exc,
                    context="Kafka producer flush failed",
                    delivery=True,
                ) from exc

    def close(self, timeout: float = 5.0) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._producer.flush(timeout)
            finally:
                self._closed = True


class ConfluentKafkaConsumer:
    """Wrapper around confluent_kafka.Consumer enforcing manual single-partition offsets."""

    def __init__(
        self,
        settings: Settings,
        group_id: str | None = None,
        _consumer: Any | None = None,
    ) -> None:
        confluent_kafka, _ = _load_confluent_kafka()
        self._ck = confluent_kafka
        self._consumer = _consumer or confluent_kafka.Consumer(
            build_consumer_config(settings, group_id=group_id)
        )
        self._closed = False

    def _to_ck_tp(self, tp: KafkaTopicPartition):
        if tp.offset >= 0:
            return self._ck.TopicPartition(tp.topic, tp.partition, tp.offset)
        return self._ck.TopicPartition(tp.topic, tp.partition)

    @staticmethod
    def _from_ck_tps(tps: Sequence[Any]) -> list[KafkaTopicPartition]:
        return [
            KafkaTopicPartition(
                topic=tp.topic,
                partition=tp.partition,
                offset=getattr(tp, "offset", -1),
            )
            for tp in tps
        ]

    def subscribe(
        self,
        topics: Sequence[str],
        on_assign: RebalanceCallback | None = None,
        on_revoke: RebalanceCallback | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {}
        if on_assign is not None:
            kwargs["on_assign"] = lambda _c, parts: on_assign(self._from_ck_tps(parts))
        if on_revoke is not None:
            kwargs["on_revoke"] = lambda _c, parts: on_revoke(self._from_ck_tps(parts))
        self._consumer.subscribe(list(topics), **kwargs)

    def poll(self, timeout: float = 0.5) -> ConsumedKafkaRecord | None:
        if self._closed:
            return None
        msg = self._consumer.poll(timeout)
        if msg is None:
            return None
        err = msg.error()
        if err is not None:
            raise KafkaClientError(f"Kafka consumer poll error: {err}")

        raw_headers = msg.headers() or []
        headers: dict[str, bytes | None] = {}
        for h_key, h_val in raw_headers:
            headers[str(h_key)] = h_val if isinstance(h_val, (bytes, type(None))) else str(h_val).encode("utf-8")

        ts_type, ts_ms = msg.timestamp()
        parsed_ts = (
            datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
            if ts_type and ts_ms >= 0
            else None
        )
        return ConsumedKafkaRecord(
            topic=msg.topic(),
            partition=msg.partition(),
            offset=msg.offset(),
            key=msg.key(),
            value=msg.value(),
            headers=headers,
            timestamp=parsed_ts,
        )

    def commit(
        self,
        offsets: Sequence[KafkaTopicPartition],
        asynchronous: bool = False,
    ) -> None:
        if not offsets:
            raise ValueError("Explicit partition offsets are required for manual commit.")
        ck_offsets = [self._to_ck_tp(tp) for tp in offsets]
        try:
            self._consumer.commit(offsets=ck_offsets, asynchronous=asynchronous)
        except Exception as exc:
            raise KafkaClientError(f"Failed to commit Kafka offsets: {exc}") from exc

    def pause(self, partitions: Sequence[KafkaTopicPartition]) -> None:
        self._consumer.pause([self._to_ck_tp(tp) for tp in partitions])

    def resume(self, partitions: Sequence[KafkaTopicPartition]) -> None:
        self._consumer.resume([self._to_ck_tp(tp) for tp in partitions])

    def seek(self, partition: KafkaTopicPartition) -> None:
        self._consumer.seek(self._to_ck_tp(partition))

    def assignment(self) -> list[KafkaTopicPartition]:
        return self._from_ck_tps(self._consumer.assignment())

    def close(self) -> None:
        if not self._closed:
            try:
                self._consumer.close()
            finally:
                self._closed = True


class ConfluentKafkaAdmin:
    """Administrative wrapper around confluent_kafka.admin.AdminClient."""

    def __init__(self, settings: Settings, _admin: Any | None = None) -> None:
        _, ck_admin = _load_confluent_kafka()
        self._ck_admin = ck_admin
        try:
            self._admin = _admin or ck_admin.AdminClient(build_admin_config(settings))
        except Exception as exc:
            raise _normalize_kafka_error(
                exc,
                context="Failed to initialize Kafka admin client",
            ) from exc
        self._closed = False

    def ensure_topics(self, topics: Sequence[TopicSpecification], timeout: float = 5.0) -> None:
        if self._closed or self._admin is None:
            raise KafkaClientError("Kafka admin client has already been closed.")
        if not topics:
            return
        try:
            metadata = self._admin.list_topics(timeout=timeout)
            existing = set(metadata.topics.keys())
            missing = [
                self._ck_admin.NewTopic(
                    spec.name,
                    num_partitions=spec.num_partitions,
                    replication_factor=spec.replication_factor,
                    config=dict(spec.config) if spec.config else {},
                )
                for spec in topics
                if spec.name not in existing
            ]
            if not missing:
                return
            futures = self._admin.create_topics(missing, request_timeout=timeout)
            for topic_name, future in futures.items():
                try:
                    future.result(timeout=timeout)
                except Exception as exc:
                    if "TOPIC_ALREADY_EXISTS" not in str(exc).upper():
                        raise KafkaClientError(
                            f"Failed creating Kafka topic '{topic_name}': {exc}"
                        ) from exc
        except KafkaClientError:
            raise
        except Exception as exc:
            raise KafkaClientError(f"Kafka topic administration failed: {exc}") from exc

    def check_health(self, timeout: float = 2.0) -> dict[str, Any]:
        if self._closed or self._admin is None:
            return {
                "reachable": False,
                "broker_count": 0,
                "topic_count": 0,
                "error": "Kafka admin client has already been closed.",
            }
        try:
            metadata = self._admin.list_topics(timeout=timeout)
            return {
                "reachable": True,
                "broker_count": len(metadata.brokers),
                "topic_count": len(metadata.topics),
            }
        except Exception as exc:
            return {
                "reachable": False,
                "broker_count": 0,
                "topic_count": 0,
                "error": str(exc),
            }

    def close(self) -> None:
        """Release underlying AdminClient handle idempotently."""
        if not self._closed:
            self._admin = None
            self._closed = True


class InMemoryKafkaBroker:
    """
    Thread-safe in-memory Kafka test double for offline unit and integration tests.

    Contract note: Uses zlib.crc32 for deterministic affinity of repeated non-empty keys
    and round-robin fallback for None/empty keys. This verifies partition affinity and
    per-partition offset guarantees in tests without claiming binary equivalence with
    librdkafka's C partitioner edge cases.
    """

    def __init__(self, default_partitions: int = 3) -> None:
        self._lock = threading.RLock()
        self._default_partitions = max(1, default_partitions)
        self._topic_partitions: dict[str, int] = {}
        self._logs: dict[tuple[str, int], list[ConsumedKafkaRecord]] = defaultdict(list)
        self._committed_offsets: dict[tuple[str, str, int], int] = {}
        self._rr_counter = 0

        # Fault-injection hooks for tests
        self.fail_produce_with: Exception | None = None
        self.suppress_delivery_acks: bool = False
        self.fail_commit_with: Exception | None = None
        self.fail_health_check_error: str | None = None

    def ensure_topic(self, topic: str, num_partitions: int | None = None) -> int:
        with self._lock:
            if topic not in self._topic_partitions:
                self._topic_partitions[topic] = max(1, num_partitions or self._default_partitions)
            return self._topic_partitions[topic]

    def resolve_partition(self, topic: str, key: bytes | None) -> int:
        with self._lock:
            num_partitions = self.ensure_topic(topic)
            if key:
                return zlib.crc32(key) % num_partitions
            partition = self._rr_counter % num_partitions
            self._rr_counter += 1
            return partition

    def append(
        self,
        *,
        topic: str,
        value: bytes,
        key: bytes | None = None,
        headers: dict[str, bytes | None] | None = None,
    ) -> DeliveryMetadata:
        with self._lock:
            partition = self.resolve_partition(topic, key)
            log = self._logs[(topic, partition)]
            offset = len(log)
            record = ConsumedKafkaRecord(
                topic=topic,
                partition=partition,
                offset=offset,
                key=key,
                value=value,
                headers=dict(headers or {}),
                timestamp=datetime.now(timezone.utc),
            )
            log.append(record)
            return DeliveryMetadata(
                topic=topic,
                partition=partition,
                offset=offset,
                key=key,
            )

    def read_at(self, topic: str, partition: int, offset: int) -> ConsumedKafkaRecord | None:
        with self._lock:
            log = self._logs.get((topic, partition), [])
            if 0 <= offset < len(log):
                return log[offset]
            return None

    def topic_records(self, topic: str) -> list[ConsumedKafkaRecord]:
        with self._lock:
            num_partitions = self._topic_partitions.get(topic, 0)
            records: list[ConsumedKafkaRecord] = []
            for p in range(num_partitions):
                records.extend(self._logs[(topic, p)])
            return records

    def commit_offset(self, group_id: str, topic: str, partition: int, next_offset: int) -> None:
        with self._lock:
            if self.fail_commit_with is not None:
                raise self.fail_commit_with
            self._committed_offsets[(group_id, topic, partition)] = next_offset

    def committed_offset(self, group_id: str, topic: str, partition: int) -> int | None:
        with self._lock:
            return self._committed_offsets.get((group_id, topic, partition))


class InMemoryKafkaProducer:
    """In-memory KafkaProducerProtocol test double."""

    def __init__(self, broker: InMemoryKafkaBroker) -> None:
        self._broker = broker
        self._pending_callbacks: list[tuple[DeliveryCallback | None, Exception | None, DeliveryMetadata | None]] = []
        self._lock = threading.RLock()
        self._closed = False

    def produce(
        self,
        topic: str,
        value: bytes,
        key: str | bytes | None = None,
        on_delivery: DeliveryCallback | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                raise KafkaClientError("Producer is closed.")
            encoded_key = _encode_key(key)
            encoded_headers = (
                {k: v.encode("utf-8") for k, v in headers.items()} if headers else None
            )
            if self._broker.fail_produce_with is not None:
                err = self._broker.fail_produce_with
                self._pending_callbacks.append((on_delivery, err, None))
                return
            meta = self._broker.append(
                topic=topic,
                value=value,
                key=encoded_key,
                headers=encoded_headers,
            )
            if not self._broker.suppress_delivery_acks:
                self._pending_callbacks.append((on_delivery, None, meta))

    def poll(self, timeout: float = 0.0) -> int:
        with self._lock:
            callbacks = list(self._pending_callbacks)
            self._pending_callbacks.clear()
        for cb, err, meta in callbacks:
            if cb is not None:
                cb(err, meta)
        return len(callbacks)

    def flush(self, timeout: float = 5.0) -> int:
        self.poll(timeout=0.0)
        with self._lock:
            return 1 if self._broker.suppress_delivery_acks else 0

    def close(self, timeout: float = 5.0) -> None:
        with self._lock:
            if not self._closed:
                self.flush(timeout=timeout)
                self._closed = True


class InMemoryKafkaConsumer:
    """In-memory KafkaConsumerProtocol test double with faithful pause/seek/resume semantics."""

    def __init__(
        self,
        broker: InMemoryKafkaBroker,
        group_id: str = "bankguard-fraud-scoring-group",
        auto_offset_reset: str = "earliest",
    ) -> None:
        self._broker = broker
        self._group_id = group_id
        self._auto_offset_reset = auto_offset_reset
        self._lock = threading.RLock()
        self._topics: list[str] = []
        self._positions: dict[tuple[str, int], int] = {}
        self._paused: set[tuple[str, int]] = set()
        self._poll_cursor = 0
        self._on_revoke: RebalanceCallback | None = None
        self._closed = False

    def subscribe(
        self,
        topics: Sequence[str],
        on_assign: RebalanceCallback | None = None,
        on_revoke: RebalanceCallback | None = None,
    ) -> None:
        with self._lock:
            self._topics = list(topics)
            self._on_revoke = on_revoke
            assigned: list[KafkaTopicPartition] = []
            for topic in self._topics:
                num_partitions = self._broker.ensure_topic(topic)
                for partition in range(num_partitions):
                    committed = self._broker.committed_offset(self._group_id, topic, partition)
                    if committed is not None:
                        start_offset = committed
                    elif self._auto_offset_reset == "earliest":
                        start_offset = 0
                    else:
                        start_offset = len(self._broker._logs[(topic, partition)])
                    self._positions[(topic, partition)] = start_offset
                    assigned.append(KafkaTopicPartition(topic=topic, partition=partition, offset=start_offset))
            if on_assign is not None:
                on_assign(assigned)

    def poll(self, timeout: float = 0.5) -> ConsumedKafkaRecord | None:
        with self._lock:
            if self._closed or not self._positions:
                return None
            keys = sorted(self._positions.keys())
            total = len(keys)
            for idx in range(total):
                key = keys[(self._poll_cursor + idx) % total]
                if key in self._paused:
                    continue
                offset = self._positions[key]
                record = self._broker.read_at(key[0], key[1], offset)
                if record is not None:
                    self._positions[key] = offset + 1
                    self._poll_cursor = (self._poll_cursor + idx + 1) % total
                    return record
            return None

    def commit(
        self,
        offsets: Sequence[KafkaTopicPartition],
        asynchronous: bool = False,
    ) -> None:
        if not offsets:
            raise ValueError("Explicit partition offsets are required for manual commit.")
        with self._lock:
            for tp in offsets:
                if tp.offset < 0:
                    raise ValueError("Commit offset must be >= 0.")
                self._broker.commit_offset(self._group_id, tp.topic, tp.partition, tp.offset)

    def pause(self, partitions: Sequence[KafkaTopicPartition]) -> None:
        with self._lock:
            for tp in partitions:
                self._paused.add((tp.topic, tp.partition))

    def resume(self, partitions: Sequence[KafkaTopicPartition]) -> None:
        with self._lock:
            for tp in partitions:
                self._paused.discard((tp.topic, tp.partition))

    def seek(self, partition: KafkaTopicPartition) -> None:
        with self._lock:
            key = (partition.topic, partition.partition)
            if key not in self._positions:
                raise KafkaClientError(f"Cannot seek unassigned partition {key}.")
            if partition.offset < 0:
                raise ValueError("Seek offset must be >= 0.")
            self._positions[key] = partition.offset

    def assignment(self) -> list[KafkaTopicPartition]:
        with self._lock:
            return [
                KafkaTopicPartition(topic=t, partition=p, offset=offset)
                for (t, p), offset in sorted(self._positions.items())
            ]

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                if self._on_revoke is not None and self._positions:
                    self._on_revoke(self.assignment())
                self._paused.clear()
                self._positions.clear()
                self._closed = True


class InMemoryKafkaAdmin:
    """In-memory KafkaAdminProtocol test double."""

    def __init__(self, broker: InMemoryKafkaBroker) -> None:
        self._broker = broker
        self._closed = False

    def ensure_topics(self, topics: Sequence[TopicSpecification], timeout: float = 5.0) -> None:
        if self._closed:
            raise KafkaClientError("Kafka admin client has already been closed.")
        for spec in topics:
            self._broker.ensure_topic(spec.name, num_partitions=spec.num_partitions)

    def check_health(self, timeout: float = 2.0) -> dict[str, Any]:
        if self._closed:
            return {
                "reachable": False,
                "broker_count": 0,
                "topic_count": len(self._broker._topic_partitions),
                "error": "Kafka admin client has already been closed.",
            }
        if self._broker.fail_health_check_error is not None:
            return {
                "reachable": False,
                "broker_count": 0,
                "topic_count": len(self._broker._topic_partitions),
                "error": self._broker.fail_health_check_error,
            }
        return {
            "reachable": True,
            "broker_count": 1,
            "topic_count": len(self._broker._topic_partitions),
        }

    def close(self) -> None:
        self._closed = True
