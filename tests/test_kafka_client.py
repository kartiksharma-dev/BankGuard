import sys
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from backend.app.core.config import Settings
from backend.app.services.kafka_client import (
    ConfluentKafkaAdmin,
    ConfluentKafkaConsumer,
    ConfluentKafkaProducer,
    DeliveryMetadata,
    InMemoryKafkaAdmin,
    InMemoryKafkaBroker,
    InMemoryKafkaConsumer,
    InMemoryKafkaProducer,
    KafkaClientError,
    KafkaDeliveryError,
    KafkaDependencyError,
    KafkaTopicPartition,
    TopicSpecification,
    build_admin_config,
    build_consumer_config,
    build_producer_config,
)


def test_kafka_client_import_does_not_require_confluent_kafka():
    """Importing kafka_client must not eagerly import confluent_kafka."""
    assert "confluent_kafka" not in sys.modules


def test_config_builders_enforce_safe_defaults_and_mask_secrets():
    """Producer, consumer, and admin config builders enforce safety and unwrap SecretStr."""
    settings = Settings(
        _env_file=None,
        kafka_bootstrap_servers="kafka-1:9092,kafka-2:9092",
        kafka_client_id="bg-test",
        kafka_consumer_group_id="bg-group",
        kafka_security_protocol="SASL_PLAINTEXT",
        kafka_sasl_mechanism="PLAIN",
        kafka_sasl_username="svc-user",
        kafka_sasl_password=SecretStr("top-secret-password"),
    )

    p_conf = build_producer_config(settings)
    assert p_conf["bootstrap.servers"] == "kafka-1:9092,kafka-2:9092"
    assert p_conf["acks"] == "all"
    assert p_conf["enable.idempotence"] is True
    assert p_conf["partitioner"] == "consistent_random"
    assert p_conf["sasl.password"] == "top-secret-password"

    c_conf = build_consumer_config(settings)
    assert c_conf["enable.auto.commit"] is False
    assert c_conf["group.id"] == "bg-group"
    assert c_conf["auto.offset.reset"] == "earliest"

    a_conf = build_admin_config(settings)
    assert a_conf["client.id"] == "bg-test-admin"


def test_in_memory_broker_deterministic_repeated_key_partitioning():
    """Repeated identical non-empty keys always hash deterministically to the same partition."""
    broker = InMemoryKafkaBroker(default_partitions=6)
    broker.ensure_topic("bankguard.transactions.raw", num_partitions=6)

    for customer_key in [b"C1000", b"C1005", b"C2042", b"C9999"]:
        observed = {broker.resolve_partition("bankguard.transactions.raw", customer_key) for _ in range(25)}
        assert len(observed) == 1
        assert 0 <= next(iter(observed)) < 6

    # Verify round-robin distribution when keys are absent or empty
    null_partitions = [broker.resolve_partition("bankguard.transactions.raw", None) for _ in range(6)]
    assert null_partitions == [0, 1, 2, 3, 4, 5]


def test_in_memory_producer_callbacks_and_fault_injection():
    """InMemoryKafkaProducer fires delivery metadata on poll/flush and propagates failures."""
    broker = InMemoryKafkaBroker(default_partitions=3)
    producer = InMemoryKafkaProducer(broker)
    deliveries: list[tuple[Exception | None, DeliveryMetadata | None]] = []

    for i in range(3):
        producer.produce(
            "bankguard.transactions.raw",
            value=f"payload-{i}".encode("utf-8"),
            key="C1005",
            on_delivery=lambda err, meta: deliveries.append((err, meta)),
        )
    producer.flush()

    assert len(deliveries) == 3
    partitions = {meta.partition for _, meta in deliveries if meta is not None}
    offsets = [meta.offset for _, meta in deliveries if meta is not None]
    assert len(partitions) == 1
    assert offsets == [0, 1, 2]

    # Simulate broker delivery failure
    broker.fail_produce_with = RuntimeError("Broker unavailable")
    failures: list[Exception | None] = []
    producer.produce(
        "bankguard.transactions.raw",
        value=b"fail-msg",
        key="C1005",
        on_delivery=lambda err, _meta: failures.append(err),
    )
    producer.poll()
    assert len(failures) == 1
    assert isinstance(failures[0], RuntimeError)

    # Closed producer rejects new writes
    broker.fail_produce_with = None
    producer.close()
    with pytest.raises(KafkaClientError):
        producer.produce("bankguard.transactions.raw", value=b"late")


def test_in_memory_consumer_pause_seek_resume_and_explicit_commits():
    """Verify per-partition pause/seek/resume preserves earlier failed offset without stalling others."""
    broker = InMemoryKafkaBroker(default_partitions=2)
    broker.ensure_topic("bankguard.transactions.raw", num_partitions=2)
    # Place 2 messages directly on partition 0 and 1 message on partition 1
    broker._logs[("bankguard.transactions.raw", 0)].extend([])
    broker.append(topic="bankguard.transactions.raw", value=b"p0-off0", key=None)  # partition 0
    broker.append(topic="bankguard.transactions.raw", value=b"p1-off0", key=None)  # partition 1
    broker.append(topic="bankguard.transactions.raw", value=b"p0-off1", key=None)  # partition 0

    consumer = InMemoryKafkaConsumer(broker, group_id="test-group")
    assigned_log = []
    revoked_log = []
    consumer.subscribe(
        ["bankguard.transactions.raw"],
        on_assign=assigned_log.extend,
        on_revoke=revoked_log.extend,
    )
    assert len(assigned_log) == 2

    rec1 = consumer.poll()
    assert rec1 is not None and rec1.partition == 0 and rec1.offset == 0

    # Simulate failure on partition 0 offset 0 -> seek back to 0 and pause partition 0 only
    tp0 = KafkaTopicPartition(topic="bankguard.transactions.raw", partition=0, offset=0)
    consumer.seek(tp0)
    consumer.pause([tp0])

    # Partition 1 must continue polling and committing normally while partition 0 is paused
    rec2 = consumer.poll()
    assert rec2 is not None and rec2.partition == 1 and rec2.offset == 0
    consumer.commit([KafkaTopicPartition(topic="bankguard.transactions.raw", partition=1, offset=1)])
    assert broker.committed_offset("test-group", "bankguard.transactions.raw", 1) == 1
    assert broker.committed_offset("test-group", "bankguard.transactions.raw", 0) is None

    # Subsequent poll returns None while partition 0 remains paused
    assert consumer.poll() is None

    # Resume partition 0 -> re-delivers exact offset 0 before offset 1
    consumer.resume([tp0])
    replayed = consumer.poll()
    assert replayed is not None and replayed.partition == 0 and replayed.offset == 0
    next_p0 = consumer.poll()
    assert next_p0 is not None and next_p0.partition == 0 and next_p0.offset == 1

    consumer.close()
    assert len(revoked_log) == 2


def test_in_memory_admin_topics_and_health():
    """InMemoryKafkaAdmin creates missing topics and reports broker health."""
    broker = InMemoryKafkaBroker(default_partitions=3)
    admin = InMemoryKafkaAdmin(broker)

    admin.ensure_topics([TopicSpecification(name="bankguard.transactions.raw", num_partitions=3)])
    health = admin.check_health()
    assert health == {"reachable": True, "broker_count": 1, "topic_count": 1}

    broker.fail_health_check_error = "Connection refused"
    degraded = admin.check_health()
    assert degraded["reachable"] is False
    assert "Connection refused" in degraded["error"]


def test_confluent_wrappers_with_mocked_module_and_missing_dependency(monkeypatch):
    """Verify ConfluentKafka* wrappers operate via mocked confluent_kafka without live broker."""
    settings = Settings(_env_file=None)

    # 1. Missing library raises KafkaDependencyError lazily
    monkeypatch.setitem(sys.modules, "confluent_kafka", None)
    with pytest.raises(KafkaDependencyError):
        ConfluentKafkaProducer(settings)

    # 2. Mocked confluent_kafka C module exercises wrappers cleanly
    created_topics = []
    committed_calls = []
    paused_calls = []
    resumed_calls = []
    seek_calls = []

    class FakeTopicPartition:
        def __init__(self, topic, partition, offset=-1001):
            self.topic = topic
            self.partition = partition
            self.offset = offset

    class FakeNewTopic:
        def __init__(self, name, num_partitions=1, replication_factor=1, config=None):
            if not isinstance(config, dict):
                raise TypeError("config must be a dict of strings")
            self.name = name
            self.num_partitions = num_partitions

    class FakeMsg:
        def error(self):
            return None

        def topic(self):
            return "bankguard.transactions.raw"

        def partition(self):
            return 2

        def offset(self):
            return 7

        def key(self):
            return b"C100"

        def value(self):
            return b'{"tx": 1}'

        def headers(self):
            return [("trace", b"abc")]

        def timestamp(self):
            return (1, 1700000000000)

    class FakeProducer:
        def __init__(self, _conf):
            self.callbacks = []

        def produce(self, topic, value, key=None, on_delivery=None, headers=None):
            self.callbacks.append(on_delivery)

        def poll(self, timeout=0.0):
            return 0

        def flush(self, timeout=5.0):
            for cb in self.callbacks:
                if cb:
                    cb(None, FakeMsg())
            self.callbacks.clear()
            return 0

    class FakeConsumer:
        def __init__(self, _conf):
            self.closed = False

        def subscribe(self, topics, on_assign=None, on_revoke=None):
            if on_assign:
                on_assign(self, [FakeTopicPartition(topics[0], 2, 0)])

        def poll(self, timeout=0.5):
            return FakeMsg()

        def commit(self, offsets=None, asynchronous=False):
            committed_calls.append((offsets, asynchronous))

        def pause(self, parts):
            paused_calls.append(parts)

        def resume(self, parts):
            resumed_calls.append(parts)

        def seek(self, part):
            seek_calls.append(part)

        def assignment(self):
            return [FakeTopicPartition("bankguard.transactions.raw", 2, 7)]

        def close(self):
            self.closed = True

    class FakeAdminClient:
        def __init__(self, _conf):
            pass

        def list_topics(self, timeout=5.0):
            return SimpleNamespace(brokers={1: object()}, topics={})

        def create_topics(self, specs, request_timeout=5.0):
            for s in specs:
                created_topics.append(s.name)
            fut = SimpleNamespace(result=lambda timeout=None: None)
            return {s.name: fut for s in specs}

    fake_admin_mod = SimpleNamespace(AdminClient=FakeAdminClient, NewTopic=FakeNewTopic)
    fake_ck = SimpleNamespace(
        Producer=FakeProducer,
        Consumer=FakeConsumer,
        TopicPartition=FakeTopicPartition,
        admin=fake_admin_mod,
    )
    monkeypatch.setitem(sys.modules, "confluent_kafka", fake_ck)
    monkeypatch.setitem(sys.modules, "confluent_kafka.admin", fake_admin_mod)

    deliveries = []
    prod = ConfluentKafkaProducer(settings)
    prod.produce(
        "bankguard.transactions.raw",
        b"{}",
        key="C100",
        on_delivery=lambda err, meta: deliveries.append((err, meta)),
    )
    prod.close()
    assert len(deliveries) == 1
    assert deliveries[0][0] is None
    assert deliveries[0][1].offset == 7

    cons = ConfluentKafkaConsumer(settings)
    cons.subscribe(["bankguard.transactions.raw"])
    rec = cons.poll()
    assert rec is not None and rec.partition == 2 and rec.offset == 7
    tp = KafkaTopicPartition("bankguard.transactions.raw", 2, 8)
    cons.commit([tp], asynchronous=False)
    cons.pause([tp])
    cons.seek(KafkaTopicPartition("bankguard.transactions.raw", 2, 7))
    cons.resume([tp])
    assert len(committed_calls) == 1
    assert len(paused_calls) == 1
    assert len(seek_calls) == 1
    assert len(resumed_calls) == 1
    cons.close()

    adm = ConfluentKafkaAdmin(settings)
    adm.ensure_topics([TopicSpecification(name="bankguard.transactions.raw", num_partitions=3)])
    assert created_topics == ["bankguard.transactions.raw"]
    assert adm.check_health()["reachable"] is True
