from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.db.session import Base, get_db
from backend.app.main import app
from backend.app.models import Alert, Customer, Transaction as TransactionModel
from backend.app.schemas.customer import (
    CustomerRiskListResponse,
    CustomerRiskProfileDetail,
)
from backend.app.services.customer_risk_service import CALIBRATION_STATUS_LABEL
from backend.app.services.risk_service import score_submitted_transaction
from simulator.schemas import Transaction as SimTransaction
from tests.test_persistence import mock_model_predictions


@pytest.fixture
def test_db(monkeypatch):
    """Create an isolated in-memory SQLite database for each Customer API test."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    Base.metadata.create_all(bind=engine)

    monkeypatch.setattr(
        "backend.app.services.risk_service.SessionLocal",
        TestingSessionLocal,
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setitem(
        app.dependency_overrides,
        get_db,
        override_get_db,
    )

    try:
        yield TestingSessionLocal
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture
def client():
    """Create a FastAPI test client."""
    return TestClient(app)


def _seed_customer(SessionFactory, customer_id: str) -> None:
    with SessionFactory() as db:
        if db.get(Customer, customer_id) is None:
            db.add(Customer(customer_id=customer_id))
            db.commit()


def _seed_tx(
    SessionFactory,
    *,
    customer_id: str,
    tx_id: str,
    amount: float = 1500.0,
    merchant_category: str = "retail",
    device_id: str = "DEV-1",
    location: str = "Mumbai",
    payment_method: str = "UPI",
    tx_type: str = "PAYMENT",
    timestamp: datetime | None = None,
    fraud_prediction: int = 0,
) -> None:
    with SessionFactory() as db:
        if db.get(Customer, customer_id) is None:
            db.add(Customer(customer_id=customer_id))
            db.flush()

        db.add(
            TransactionModel(
                transaction_id=tx_id,
                customer_id=customer_id,
                amount=amount,
                merchant_category=merchant_category,
                device_id=device_id,
                location=location,
                timestamp=timestamp or datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc),
                payment_method=payment_method,
                transaction_type=tx_type,
                oldbalance_org=50000.0,
                newbalance_orig=max(0.0, 50000.0 - amount),
                oldbalance_dest=1000.0,
                newbalance_dest=1000.0 + amount,
                step=1,
                fraud_prediction=fraud_prediction,
            )
        )
        db.commit()


def _seed_alert(
    SessionFactory,
    *,
    tx_id: str,
    alert_type: str = "ML_FRAUD_DETECTED",
    status: str = "OPEN",
) -> int:
    with SessionFactory() as db:
        alert = Alert(
            transaction_id=tx_id,
            alert_type=alert_type,
            status=status,
        )
        db.add(alert)
        db.commit()
        db.refresh(alert)
        return alert.alert_id


def test_list_customers_empty_dataset(client, test_db):
    """Empty DB returns a valid empty CustomerRiskListResponse wrapper."""
    response = client.get("/api/v1/customers")
    assert response.status_code == 200

    payload = response.json()
    validated = CustomerRiskListResponse.model_validate(payload)
    assert validated.items == []
    assert validated.total == 0
    assert validated.limit == 20
    assert validated.offset == 0


def test_list_and_detail_end_to_end_scoring_and_investigation_flow(
    client,
    test_db,
    monkeypatch,
):
    """End-to-end transaction scoring + Phase 9 investigation APIs flow cleanly into Customer endpoints."""
    t0 = datetime(2026, 11, 10, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)

    mock_model_predictions(monkeypatch, fraud_prediction=1)
    scored = score_submitted_transaction(
        SimTransaction(
            transaction_id="API-E2E-TX-1",
            customer_id="CUST-E2E-HIGH",
            amount=18000.0,
            merchant_category="electronics",
            device_id="DEV-E2E-1",
            location="Mumbai",
            timestamp=t0,
            payment_method="credit_card",
            transaction_type="purchase",
            oldbalance_org=50000.0,
            newbalance_orig=32000.0,
            oldbalance_dest=1000.0,
            newbalance_dest=19000.0,
            step=1,
        )
    )
    assert scored["fraud_prediction"] == 1

    alerts_resp = client.get(
        "/api/v1/alerts",
        params={"transaction_id": "API-E2E-TX-1"},
    )
    assert alerts_resp.status_code == 200
    ml_alerts = [a for a in alerts_resp.json() if a["alert_type"] == "ML_FRAUD_DETECTED"]
    assert len(ml_alerts) == 1
    alert_id = ml_alerts[0]["alert_id"]

    inv = client.post(
        "/api/v1/investigations",
        json={"alert_id": alert_id, "assigned_to": "analyst_api"},
    )
    assert inv.status_code == 201
    inv_id = inv.json()["investigation_id"]
    assert client.post(f"/api/v1/investigations/{inv_id}/start").status_code == 200
    assert (
        client.post(
            f"/api/v1/investigations/{inv_id}/resolve",
            json={
                "outcome": "CONFIRMED_FRAUD",
                "findings": "Verified unauthorized purchase via API flow.",
            },
        ).status_code
        == 200
    )

    # Add 2 clean post-incident transactions
    _seed_tx(
        test_db,
        customer_id="CUST-E2E-HIGH",
        tx_id="API-E2E-TX-2",
        amount=1000.0,
        merchant_category="grocery",
        payment_method="UPI",
        timestamp=t1,
        fraud_prediction=0,
    )
    _seed_tx(
        test_db,
        customer_id="CUST-E2E-HIGH",
        tx_id="API-E2E-TX-3",
        amount=2000.0,
        merchant_category="grocery",
        payment_method="UPI",
        timestamp=t2,
        fraud_prediction=0,
    )

    # Also seed a >=5 TX clean customer to verify MEDIUM profile_confidence cap
    for idx in range(1, 6):
        _seed_tx(
            test_db,
            customer_id="CUST-E2E-CLEAN",
            tx_id=f"API-CLN-TX-{idx}",
            amount=500.0,
            timestamp=t0 + timedelta(hours=idx),
            fraud_prediction=0,
        )

    list_resp = client.get("/api/v1/customers")
    assert list_resp.status_code == 200
    list_model = CustomerRiskListResponse.model_validate(list_resp.json())
    assert list_model.total == 2
    assert [c.customer_id for c in list_model.items] == [
        "CUST-E2E-HIGH",
        "CUST-E2E-CLEAN",
    ]

    detail_resp = client.get("/api/v1/customers/CUST-E2E-HIGH")
    assert detail_resp.status_code == 200
    detail = CustomerRiskProfileDetail.model_validate(detail_resp.json())
    assert detail.risk_level == "HIGH"
    assert detail.calibration_status == CALIBRATION_STATUS_LABEL
    assert detail.investigation_summary.confirmed_fraud_count == 1
    assert detail.investigation_summary.transactions_after_latest_confirmed_fraud == 2
    assert any(f.code == "CONFIRMED_FRAUD_HISTORICAL" for f in detail.risk_factors)
    assert detail.investigation_outcome_confidence == "VERIFIED"
    assert detail.profile_confidence == "LOW"  # < 5 TXs provisional floor
    assert detail.transaction_summary.total_transactions == 3
    assert detail.transaction_summary.total_amount == 21000.0
    assert [cat.category for cat in detail.top_categories] == ["grocery", "electronics"]
    assert [pm.payment_method for pm in detail.top_payment_methods] == ["UPI", "credit_card"]
    assert len(detail.recent_transactions) == 3
    assert detail.recent_transactions[0].transaction_id == "API-E2E-TX-3"
    assert len(detail.investigations) == 1
    assert detail.investigations[0].outcome == "CONFIRMED_FRAUD"

    clean_detail = CustomerRiskProfileDetail.model_validate(
        client.get("/api/v1/customers/CUST-E2E-CLEAN").json()
    )
    assert clean_detail.risk_level == "LOW"
    assert clean_detail.profile_confidence == "MEDIUM"


def test_list_customers_search_filters_sorting_and_pagination(client, test_db):
    """Directory endpoint supports search, all filter params, all sort modes, and pagination."""
    base_ts = datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)

    # 1. UNKNOWN (0 TXs)
    _seed_customer(test_db, "C-API-UNK")

    # 2. LOW (5 clean TXs -> total 2500.0, last_tx = base_ts + 4h)
    for i in range(5):
        _seed_tx(
            test_db,
            customer_id="C-API-LOW",
            tx_id=f"TX-L-{i}",
            amount=500.0,
            timestamp=base_ts + timedelta(hours=i),
            fraud_prediction=0,
        )

    # 3. INCOMPLETE_EVIDENCE (2 un-alerted ML TXs -> total 4000.0)
    for i in range(2):
        _seed_tx(
            test_db,
            customer_id="C-API-INC",
            tx_id=f"TX-I-{i}",
            amount=2000.0,
            timestamp=base_ts + timedelta(hours=10 + i),
            fraud_prediction=1,
        )

    # 4. MEDIUM (1 TX + OPEN alert -> total 9000.0)
    _seed_tx(
        test_db,
        customer_id="C-API-MED",
        tx_id="TX-M-1",
        amount=9000.0,
        timestamp=base_ts + timedelta(hours=20),
        fraud_prediction=0,
    )
    _seed_alert(test_db, tx_id="TX-M-1", status="OPEN")

    # 5. HIGH (1 TX + CONFIRMED_FRAUD -> total 15000.0, last_tx = base_ts + 30h)
    _seed_tx(
        test_db,
        customer_id="C-API-HIGH",
        tx_id="TX-H-1",
        amount=15000.0,
        timestamp=base_ts + timedelta(hours=30),
        fraud_prediction=1,
    )
    high_alert_id = _seed_alert(test_db, tx_id="TX-H-1", status="OPEN")
    inv_id = client.post(
        "/api/v1/investigations",
        json={"alert_id": high_alert_id},
    ).json()["investigation_id"]
    client.post(f"/api/v1/investigations/{inv_id}/start")
    client.post(
        f"/api/v1/investigations/{inv_id}/resolve",
        json={"outcome": "CONFIRMED_FRAUD", "findings": "Confirmed."},
    )

    # Default priority sorting across all 5 tiers
    priority_resp = client.get("/api/v1/customers")
    assert priority_resp.status_code == 200
    assert [item["customer_id"] for item in priority_resp.json()["items"]] == [
        "C-API-HIGH",
        "C-API-MED",
        "C-API-INC",
        "C-API-LOW",
        "C-API-UNK",
    ]

    # Search substring (case-insensitive) & empty search string equivalence
    search_resp = client.get("/api/v1/customers", params={"search": "api-med"})
    assert search_resp.status_code == 200
    assert [item["customer_id"] for item in search_resp.json()["items"]] == ["C-API-MED"]

    blank_search_resp = client.get("/api/v1/customers", params={"search": ""})
    assert blank_search_resp.status_code == 200
    assert blank_search_resp.json()["total"] == 5

    # Enum & boolean filters
    med_resp = client.get(
        "/api/v1/customers",
        params={"risk_level": "medium", "open_alerts_only": "true"},
    )
    assert med_resp.status_code == 200
    assert [i["customer_id"] for i in med_resp.json()["items"]] == ["C-API-MED"]

    high_only = client.get(
        "/api/v1/customers",
        params={
            "evidence_quality": "verified_outcome",
            "confirmed_fraud_only": "true",
        },
    )
    assert high_only.status_code == 200
    assert [i["customer_id"] for i in high_only.json()["items"]] == ["C-API-HIGH"]

    multi_tx_only = client.get(
        "/api/v1/customers",
        params={"data_sufficiency": "MULTI_TRANSACTION_HISTORY"},
    )
    assert multi_tx_only.status_code == 200
    assert [i["customer_id"] for i in multi_tx_only.json()["items"]] == ["C-API-LOW"]

    # Sort by total_transactions, total_amount, fraud_prediction_count, last_transaction_at
    tx_sort = client.get(
        "/api/v1/customers",
        params={"sort_by": "total_transactions", "sort_dir": "desc"},
    )
    assert tx_sort.json()["items"][0]["customer_id"] == "C-API-LOW"

    ml_sort = client.get(
        "/api/v1/customers",
        params={"sort_by": "fraud_prediction_count", "sort_dir": "desc"},
    )
    assert ml_sort.json()["items"][0]["customer_id"] == "C-API-INC"

    last_tx_asc = client.get(
        "/api/v1/customers",
        params={"sort_by": "last_transaction_at", "sort_dir": "asc"},
    )
    assert last_tx_asc.status_code == 200
    last_tx_ids = [i["customer_id"] for i in last_tx_asc.json()["items"]]
    assert last_tx_ids[0] == "C-API-LOW"
    assert last_tx_ids[-1] == "C-API-UNK"  # 0-TX customer always kept last

    # Pagination preserves filtered total while returning slice
    paged = client.get(
        "/api/v1/customers",
        params={"sort_by": "total_amount", "sort_dir": "desc", "limit": 2, "offset": 1},
    )
    assert paged.status_code == 200
    paged_data = CustomerRiskListResponse.model_validate(paged.json())
    assert paged_data.total == 5
    assert paged_data.limit == 2
    assert paged_data.offset == 1
    assert [item.customer_id for item in paged_data.items] == ["C-API-MED", "C-API-INC"]


def test_get_customer_detail_transaction_limit_multi_alert_and_isolation(client, test_db):
    """Detail endpoint enforces transaction_limit, multi-alert non-inflation, and customer isolation."""
    base_ts = datetime(2026, 11, 20, 8, 0, 0, tzinfo=timezone.utc)
    for i in range(6):
        _seed_tx(
            test_db,
            customer_id="CUST-ISO-A",
            tx_id=f"TX-ISO-A-{i}",
            amount=1000.0,
            timestamp=base_ts + timedelta(hours=i),
            fraud_prediction=1 if i == 0 else 0,
        )
    # Attach dual alerts to the single ML-flagged transaction
    _seed_alert(test_db, tx_id="TX-ISO-A-0", alert_type="ML_FRAUD_DETECTED")
    _seed_alert(test_db, tx_id="TX-ISO-A-0", alert_type="HIGH_BEHAVIORAL_RISK")

    # Separate customer with unrelated confirmed fraud must not leak into CUST-ISO-A
    _seed_tx(
        test_db,
        customer_id="CUST-ISO-B",
        tx_id="TX-ISO-B-1",
        amount=95000.0,
        timestamp=base_ts + timedelta(hours=10),
        fraud_prediction=1,
    )
    alert_b = _seed_alert(test_db, tx_id="TX-ISO-B-1")
    inv_b = client.post("/api/v1/investigations", json={"alert_id": alert_b}).json()["investigation_id"]
    client.post(f"/api/v1/investigations/{inv_b}/start")
    client.post(
        f"/api/v1/investigations/{inv_b}/resolve",
        json={"outcome": "CONFIRMED_FRAUD", "findings": "Isolated other fraud."},
    )

    resp = client.get("/api/v1/customers/CUST-ISO-A", params={"transaction_limit": 3})
    assert resp.status_code == 200
    detail = CustomerRiskProfileDetail.model_validate(resp.json())
    assert detail.risk_level == "MEDIUM"
    assert detail.investigation_summary.confirmed_fraud_count == 0
    assert detail.transaction_summary.total_transactions == 6
    assert detail.transaction_summary.total_amount == 6000.0
    assert detail.alert_summary.total_alerts == 2
    assert [tx.transaction_id for tx in detail.recent_transactions] == [
        "TX-ISO-A-5",
        "TX-ISO-A-4",
        "TX-ISO-A-3",
    ]

    full_resp = client.get("/api/v1/customers/CUST-ISO-A", params={"transaction_limit": 10})
    full_detail = CustomerRiskProfileDetail.model_validate(full_resp.json())
    flagged_tx = next(t for t in full_detail.recent_transactions if t.transaction_id == "TX-ISO-A-0")
    assert {a.alert_type for a in flagged_tx.alerts} == {
        "ML_FRAUD_DETECTED",
        "HIGH_BEHAVIORAL_RISK",
    }

    # Customer with zero transactions returns clean UNKNOWN detail response
    _seed_customer(test_db, "CUST-ISO-ZERO")
    zero_resp = client.get("/api/v1/customers/CUST-ISO-ZERO")
    assert zero_resp.status_code == 200
    zero_detail = CustomerRiskProfileDetail.model_validate(zero_resp.json())
    assert zero_detail.risk_level == "UNKNOWN"
    assert zero_detail.data_sufficiency == "NO_HISTORY"
    assert zero_detail.evidence_quality == "NO_EVIDENCE"
    assert zero_detail.recent_transactions == []
    assert zero_detail.alerts == []


def test_customer_api_error_handling_validation_and_db_failure(client, test_db, monkeypatch):
    """Verify 404, project-standard 422 validation errors, and safe 500 DB error mapping."""
    missing = client.get("/api/v1/customers/CUSTOMER-DOES-NOT-EXIST")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Customer not found."

    blank_id = client.get("/api/v1/customers/%20%20%20")
    assert blank_id.status_code == 422
    assert blank_id.json()["detail"] == "customer_id cannot be empty."

    invalid_queries = [
        {"risk_level": "NOT_A_TIER"},
        {"risk_level": ""},
        {"evidence_quality": "INVALID"},
        {"data_sufficiency": "INVALID"},
        {"sort_by": "unsupported"},
        {"sort_dir": "sideways"},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ]
    for params in invalid_queries:
        resp = client.get("/api/v1/customers", params=params)
        assert resp.status_code == 422, f"Expected 422 for {params}, got {resp.status_code}"

    for tx_limit in (0, 101):
        bad_detail = client.get(
            "/api/v1/customers/ANY-CUST",
            params={"transaction_limit": tx_limit},
        )
        assert bad_detail.status_code == 422

    def raise_db_list_error(*args, **kwargs):
        raise SQLAlchemyError("Simulated connection drop")

    with monkeypatch.context() as mp:
        mp.setattr(
            "backend.app.services.customer_risk_service.list_customer_risk_profiles",
            raise_db_list_error,
        )
        list_err = client.get("/api/v1/customers")
        assert list_err.status_code == 500
        assert list_err.json()["detail"] == "Unable to retrieve customer risk profiles."

        mp.setattr(
            "backend.app.services.customer_risk_service.get_customer_risk_profile",
            raise_db_list_error,
        )
        detail_err = client.get("/api/v1/customers/ANY-CUST")
        assert detail_err.status_code == 500
        assert detail_err.json()["detail"] == "Unable to retrieve customer risk profile."


def test_customer_api_uses_injected_test_db_without_live_session(client, test_db, monkeypatch):
    """Verify Customer API uses FastAPI get_db override and never touches global SessionLocal."""
    def fail_session_local():
        raise AssertionError("Customer API must use injected get_db dependency, not global SessionLocal.")

    monkeypatch.setattr("backend.app.db.session.SessionLocal", fail_session_local)

    _seed_tx(
        test_db,
        customer_id="CUST-DEP-INJ",
        tx_id="TX-DEP-1",
        amount=750.0,
    )
    list_resp = client.get("/api/v1/customers")
    assert list_resp.status_code == 200
    assert [i["customer_id"] for i in list_resp.json()["items"]] == ["CUST-DEP-INJ"]

    detail_resp = client.get("/api/v1/customers/CUST-DEP-INJ")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["customer_id"] == "CUST-DEP-INJ"
