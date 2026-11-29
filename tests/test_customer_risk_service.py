from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.db.session import Base
from backend.app.models import Alert, Customer, Investigation, Transaction
from backend.app.services.customer_risk_service import (
    CALIBRATION_STATUS_LABEL,
    CustomerNotFoundError,
    CustomerValidationError,
    get_customer_risk_profile,
    list_customer_risk_profiles,
)
from backend.app.services.investigation_service import (
    create_investigation,
    resolve_investigation,
    start_investigation,
)


@pytest.fixture
def db_session():
    """Isolated in-memory SQLite session for Phase 10 Step 10.1 customer risk service tests."""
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
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _seed_customer(db, customer_id: str) -> Customer:
    cust = db.get(Customer, customer_id)
    if cust is None:
        cust = Customer(customer_id=customer_id)
        db.add(cust)
        db.commit()
        db.refresh(cust)
    return cust


def _seed_tx(
    db,
    *,
    customer_id: str,
    tx_id: str,
    amount: float = 1500.0,
    device_id: str = "DEV-1",
    location: str = "Mumbai",
    category: str = "retail",
    payment_method: str = "UPI",
    tx_type: str = "PAYMENT",
    timestamp: datetime | None = None,
    fraud_prediction: int = 0,
) -> Transaction:
    _seed_customer(db, customer_id)
    tx = Transaction(
        transaction_id=tx_id,
        customer_id=customer_id,
        amount=amount,
        merchant_category=category,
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
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return tx


def _seed_alert(
    db,
    *,
    tx_id: str,
    alert_type: str = "ML_FRAUD_DETECTED",
    status: str = "OPEN",
) -> Alert:
    alert = Alert(
        transaction_id=tx_id,
        alert_type=alert_type,
        status=status,
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert


# ---------------------------------------------------------------------------
# 1. Cold Start, Single Transaction & Limited History Semantics
# ---------------------------------------------------------------------------

def test_cold_start_customer_zero_transactions_is_unknown(db_session):
    """Customer with 0 transactions must return UNKNOWN and NONE confidence, never LOW."""
    _seed_customer(db_session, "CUST-ZERO")

    profile = get_customer_risk_profile(db_session, "CUST-ZERO")
    assert profile.customer_id == "CUST-ZERO"
    assert profile.risk_level == "UNKNOWN"
    assert profile.data_sufficiency == "NO_HISTORY"
    assert profile.evidence_quality == "NO_EVIDENCE"
    assert profile.investigation_outcome_confidence == "NONE"
    assert profile.profile_confidence == "NONE"
    assert profile.calibration_status == CALIBRATION_STATUS_LABEL
    assert profile.transaction_summary.total_transactions == 0
    assert profile.transaction_summary.total_amount == 0.0
    assert profile.transaction_summary.max_to_avg_ratio is None
    assert profile.ml_history.probability_available is False


def test_single_tx_resolved_legitimate_has_verified_outcome_but_low_profile_confidence(db_session):
    """Confidence separation: 1 TX cleared LEGITIMATE yields VERIFIED outcome confidence yet LOW profile confidence."""
    tx = _seed_tx(
        db_session,
        customer_id="CUST-ONE-TX",
        tx_id="TX-ONE-1",
        amount=4200.0,
        fraud_prediction=1,
    )
    alert = _seed_alert(db_session, tx_id=tx.transaction_id, alert_type="ML_FRAUD_DETECTED")
    inv = create_investigation(db_session, alert_id=alert.alert_id, assigned_to="analyst_1")
    start_investigation(db_session, inv.investigation_id)
    resolve_investigation(
        db_session,
        inv.investigation_id,
        outcome="LEGITIMATE",
        findings="Verified directly with cardholder.",
    )

    profile = get_customer_risk_profile(db_session, "CUST-ONE-TX")
    assert profile.risk_level == "LOW"
    assert profile.data_sufficiency == "SINGLE_TRANSACTION"
    assert profile.evidence_quality == "VERIFIED_OUTCOME"
    assert profile.investigation_outcome_confidence == "VERIFIED"
    assert profile.profile_confidence == "LOW"
    assert profile.transaction_summary.max_to_avg_ratio is None
    assert profile.behavioral_indicators.device_switch_count == 0
    assert profile.ml_history.total_ml_flagged_transactions == 1
    assert profile.ml_history.cleared_ml_flagged_transactions == 1
    assert profile.ml_history.uncleared_ml_flagged_transactions == 0


# ---------------------------------------------------------------------------
# 2. Historical vs Active Confirmed Fraud & Recency Context
# ---------------------------------------------------------------------------

def test_historical_vs_active_confirmed_fraud_policy_and_priority(db_session):
    """
    Both historical and repeat confirmed fraud stay HIGH conservatively, while exposing recency,
    post-incident clean counts, and deterministic triage ordering.
    """
    t0 = datetime(2026, 10, 1, 10, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 10, 15, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)

    # Customer 1: 1 historical confirmed fraud at t0, followed by 2 clean/cleared TXs at t1, t2
    tx_hist_fraud = _seed_tx(
        db_session,
        customer_id="CUST-HIST-FRAUD",
        tx_id="TX-HF-1",
        amount=30000.0,
        timestamp=t0,
        fraud_prediction=1,
    )
    a_hf = _seed_alert(db_session, tx_id=tx_hist_fraud.transaction_id, alert_type="ML_FRAUD_DETECTED")
    inv_hf = create_investigation(db_session, alert_id=a_hf.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_hf.investigation_id)
    resolve_investigation(
        db_session,
        inv_hf.investigation_id,
        outcome="CONFIRMED_FRAUD",
        findings="Confirmed unauthorized takeover.",
    )

    _seed_tx(
        db_session,
        customer_id="CUST-HIST-FRAUD",
        tx_id="TX-HF-2",
        amount=1200.0,
        timestamp=t1,
        fraud_prediction=0,
    )
    tx_later_cleared = _seed_tx(
        db_session,
        customer_id="CUST-HIST-FRAUD",
        tx_id="TX-HF-3",
        amount=1800.0,
        timestamp=t2,
        fraud_prediction=0,
    )
    a_later = _seed_alert(db_session, tx_id=tx_later_cleared.transaction_id, alert_type="FRAUD_SUSPECTED")
    inv_later = create_investigation(db_session, alert_id=a_later.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_later.investigation_id)
    resolve_investigation(
        db_session,
        inv_later.investigation_id,
        outcome="LEGITIMATE",
        findings="Customer verified subsequent travel spend.",
    )

    # Customer 2: Repeat / recent confirmed fraud
    for i, ts in enumerate((t1, t2), start=1):
        tx_r = _seed_tx(
            db_session,
            customer_id="CUST-REPEAT-FRAUD",
            tx_id=f"TX-RF-{i}",
            amount=40000.0,
            timestamp=ts,
            fraud_prediction=1,
        )
        a_r = _seed_alert(db_session, tx_id=tx_r.transaction_id, alert_type="ML_FRAUD_DETECTED")
        inv_r = create_investigation(db_session, alert_id=a_r.alert_id, assigned_to="a2")
        start_investigation(db_session, inv_r.investigation_id)
        resolve_investigation(
            db_session,
            inv_r.investigation_id,
            outcome="CONFIRMED_FRAUD",
            findings=f"Confirmed incident #{i}.",
        )

    hist_profile = get_customer_risk_profile(db_session, "CUST-HIST-FRAUD")
    assert hist_profile.risk_level == "HIGH"
    assert hist_profile.investigation_summary.confirmed_fraud_count == 1
    assert hist_profile.investigation_summary.legitimate_cleared_count == 1
    assert hist_profile.investigation_summary.latest_confirmed_fraud_at is not None
    assert hist_profile.investigation_summary.transactions_after_latest_confirmed_fraud == 2
    assert hist_profile.investigation_summary.legitimate_clearances_after_latest_confirmed_fraud == 1
    hist_codes = {f.code for f in hist_profile.risk_factors}
    assert "CONFIRMED_FRAUD_HISTORICAL" in hist_codes
    assert "CONFIRMED_FRAUD_ACTIVE_OR_RECENT" not in hist_codes
    assert hist_profile.assessment_summary == (
        "1 historical confirmed fraud case on record; 2 subsequent transaction(s)."
    )
    assert hist_profile.ml_history.total_ml_flagged_transactions == 1
    assert hist_profile.ml_history.cleared_ml_flagged_transactions == 0
    assert hist_profile.ml_history.uncleared_ml_flagged_transactions == 1
    assert hist_profile.profile_confidence == "LOW"  # < 5 TXs provisional floor

    repeat_profile = get_customer_risk_profile(db_session, "CUST-REPEAT-FRAUD")
    assert repeat_profile.risk_level == "HIGH"
    repeat_codes = {f.code for f in repeat_profile.risk_factors}
    assert "CONFIRMED_FRAUD_ACTIVE_OR_RECENT" in repeat_codes
    assert "CONFIRMED_FRAUD_HISTORICAL" not in repeat_codes
    assert repeat_profile.assessment_summary == (
        "2 analyst-confirmed fraud investigations on record."
    )

    # Priority directory ranks repeat/active fraud ahead of isolated historical case
    listed = list_customer_risk_profiles(db_session, risk_level="HIGH", sort_by="priority")
    assert [c.customer_id for c in listed.items] == [
        "CUST-REPEAT-FRAUD",
        "CUST-HIST-FRAUD",
    ]


def test_post_incident_unexplained_ml_flag_marks_confirmed_fraud_active(db_session):
    """Non-ML confirmed fraud plus a later unexplained ML flag must stay active/recent, never historical."""
    t0 = datetime(2026, 10, 10, 9, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(hours=2)

    tx_conf = _seed_tx(
        db_session,
        customer_id="CUST-POST-ML",
        tx_id="TX-POST-CF-1",
        amount=25000.0,
        timestamp=t0,
        fraud_prediction=0,
    )
    alert_cf = _seed_alert(
        db_session,
        tx_id=tx_conf.transaction_id,
        alert_type="HIGH_BEHAVIORAL_RISK",
    )
    inv_cf = create_investigation(db_session, alert_id=alert_cf.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_cf.investigation_id)
    resolve_investigation(
        db_session,
        inv_cf.investigation_id,
        outcome="CONFIRMED_FRAUD",
        findings="Confirmed behavioral fraud.",
    )

    # Later unexplained ML-flagged transaction occurring after latest confirmed fraud
    _seed_tx(
        db_session,
        customer_id="CUST-POST-ML",
        tx_id="TX-POST-CF-2",
        amount=8000.0,
        timestamp=t1,
        fraud_prediction=1,
    )

    profile = get_customer_risk_profile(db_session, "CUST-POST-ML")
    assert profile.risk_level == "HIGH"
    assert profile.evidence_quality == "CONFLICTING_OR_INCOMPLETE"
    assert profile.investigation_summary.confirmed_fraud_count == 1
    assert profile.investigation_summary.transactions_after_latest_confirmed_fraud == 1
    assert profile.incomplete_evidence_summary.unalerted_ml_flag_count == 1
    assert profile.ml_history.total_ml_flagged_transactions == 1
    assert profile.ml_history.cleared_ml_flagged_transactions == 0
    assert profile.ml_history.uncleared_ml_flagged_transactions == 1
    assert profile.assessment_summary == (
        "Confirmed fraud history accompanied by unresolved alerts or post-incident unexplained model flags."
    )
    codes = {f.code for f in profile.risk_factors}
    assert {"CONFIRMED_FRAUD_ACTIVE_OR_RECENT", "UNALERTED_ML_FLAG"} <= codes
    assert "CONFIRMED_FRAUD_HISTORICAL" not in codes


def test_pre_incident_unexplained_ml_flag_keeps_confirmed_fraud_historical(db_session):
    """An older unexplained ML flag predating confirmed fraud must not mark the incident active/recent."""
    t0 = datetime(2026, 9, 1, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)

    # Older un-alerted ML-flagged transaction before the confirmed fraud incident
    _seed_tx(
        db_session,
        customer_id="CUST-PRE-ML",
        tx_id="TX-PRE-ML-1",
        amount=3200.0,
        timestamp=t0,
        fraud_prediction=1,
    )
    tx_conf = _seed_tx(
        db_session,
        customer_id="CUST-PRE-ML",
        tx_id="TX-PRE-ML-2",
        amount=22000.0,
        timestamp=t1,
        fraud_prediction=0,
    )
    alert_cf = _seed_alert(
        db_session,
        tx_id=tx_conf.transaction_id,
        alert_type="HIGH_BEHAVIORAL_RISK",
    )
    inv_cf = create_investigation(db_session, alert_id=alert_cf.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_cf.investigation_id)
    resolve_investigation(
        db_session,
        inv_cf.investigation_id,
        outcome="CONFIRMED_FRAUD",
        findings="Confirmed account compromise.",
    )
    _seed_tx(
        db_session,
        customer_id="CUST-PRE-ML",
        tx_id="TX-PRE-ML-3",
        amount=950.0,
        timestamp=t2,
        fraud_prediction=0,
    )

    profile = get_customer_risk_profile(db_session, "CUST-PRE-ML")
    assert profile.risk_level == "HIGH"
    assert profile.evidence_quality == "CONFLICTING_OR_INCOMPLETE"
    assert profile.investigation_summary.confirmed_fraud_count == 1
    assert profile.investigation_summary.transactions_after_latest_confirmed_fraud == 1
    assert profile.incomplete_evidence_summary.unalerted_ml_flag_count == 1
    assert profile.ml_history.total_ml_flagged_transactions == 1
    assert profile.ml_history.cleared_ml_flagged_transactions == 0
    assert profile.ml_history.uncleared_ml_flagged_transactions == 1
    assert profile.assessment_summary == (
        "1 historical confirmed fraud case on record; 1 subsequent transaction(s)."
    )
    codes = {f.code for f in profile.risk_factors}
    assert {"CONFIRMED_FRAUD_HISTORICAL", "UNALERTED_ML_FLAG"} <= codes
    assert "CONFIRMED_FRAUD_ACTIVE_OR_RECENT" not in codes


# ---------------------------------------------------------------------------
# 3. Incomplete Evidence Classification (Must NEVER Default to LOW)
# ---------------------------------------------------------------------------

def test_incomplete_evidence_never_classifies_as_low(db_session):
    """Un-alerted ML flags, legacy CLOSED cases, orphan alerts, and premature outcomes become INCOMPLETE_EVIDENCE."""
    # Case A: Un-alerted ML fraud flag
    _seed_tx(
        db_session,
        customer_id="CUST-UNALERTED-ML",
        tx_id="TX-UAML-1",
        fraud_prediction=1,
    )
    p_uaml = get_customer_risk_profile(db_session, "CUST-UNALERTED-ML")
    assert p_uaml.risk_level == "INCOMPLETE_EVIDENCE"
    assert p_uaml.evidence_quality == "CONFLICTING_OR_INCOMPLETE"
    assert p_uaml.profile_confidence == "LOW"
    assert p_uaml.incomplete_evidence_summary.unalerted_ml_flag_count == 1
    assert any(f.code == "UNALERTED_ML_FLAG" for f in p_uaml.risk_factors)

    # Case B: Legacy Phase 6 CLOSED investigation without verified outcome
    tx_leg = _seed_tx(db_session, customer_id="CUST-LEGACY-CLOSED", tx_id="TX-LC-1")
    a_leg = _seed_alert(db_session, tx_id=tx_leg.transaction_id, status="RESOLVED")
    db_session.add(
        Investigation(
            alert_id=a_leg.alert_id,
            assigned_to="legacy_user",
            status="CLOSED",
            findings="Closed manually in Phase 6 without structured outcome.",
        )
    )
    db_session.commit()

    p_leg = get_customer_risk_profile(db_session, "CUST-LEGACY-CLOSED")
    assert p_leg.risk_level == "INCOMPLETE_EVIDENCE"
    assert p_leg.evidence_quality == "CONFLICTING_OR_INCOMPLETE"
    assert p_leg.investigation_summary.confirmed_fraud_count == 0
    assert p_leg.investigation_summary.legacy_closed_count == 1
    assert p_leg.incomplete_evidence_summary.legacy_closed_count == 1
    assert p_leg.investigation_outcome_confidence == "PENDING"

    # Case C: Orphan non-OPEN alert lacking an Investigation
    tx_orp = _seed_tx(db_session, customer_id="CUST-ORPHAN-ALERT", tx_id="TX-OA-1")
    _seed_alert(db_session, tx_id=tx_orp.transaction_id, status="DISMISSED")
    p_orp = get_customer_risk_profile(db_session, "CUST-ORPHAN-ALERT")
    assert p_orp.risk_level == "INCOMPLETE_EVIDENCE"
    assert p_orp.incomplete_evidence_summary.orphan_alert_disposition_count == 1

    # Case D: Premature outcome header inside non-RESOLVED investigation + closed alert
    tx_prem = _seed_tx(db_session, customer_id="CUST-PREMATURE-META", tx_id="TX-PM-1")
    a_prem = _seed_alert(db_session, tx_id=tx_prem.transaction_id, status="RESOLVED")
    db_session.add(
        Investigation(
            alert_id=a_prem.alert_id,
            status="IN_PROGRESS",
            findings="[OUTCOME: CONFIRMED_FRAUD]\nManually seeded anomaly.",
        )
    )
    db_session.commit()
    p_prem = get_customer_risk_profile(db_session, "CUST-PREMATURE-META")
    assert p_prem.risk_level == "MEDIUM"  # active IN_PROGRESS investigation still open
    assert p_prem.investigation_summary.confirmed_fraud_count == 0
    assert p_prem.incomplete_evidence_summary.premature_outcome_metadata_count == 1


# ---------------------------------------------------------------------------
# 4. Multi-Alert Invariants, LEGITIMATE Clearance & Profile Confidence Cap
# ---------------------------------------------------------------------------

def test_multi_alert_no_amount_inflation_and_partial_vs_full_clearance(db_session):
    """
    Multiple alerts on a single TX must never inflate transaction sums or counts.
    Resolving 1 of 2 alerts keeps customer MEDIUM; resolving both as LEGITIMATE moves customer to LOW,
    with profile_confidence capped at MEDIUM even with >= 5 transactions.
    """
    base_ts = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)
    tx_dual = _seed_tx(
        db_session,
        customer_id="CUST-DUAL",
        tx_id="TX-DUAL-1",
        amount=10000.0,
        timestamp=base_ts,
        fraud_prediction=1,
    )
    # 4 additional clean transactions to satisfy >= 5 multi-transaction history
    for i in range(2, 6):
        _seed_tx(
            db_session,
            customer_id="CUST-DUAL",
            tx_id=f"TX-DUAL-{i}",
            amount=1000.0,
            timestamp=base_ts + timedelta(hours=i),
            fraud_prediction=0,
        )

    a_ml = _seed_alert(db_session, tx_id=tx_dual.transaction_id, alert_type="ML_FRAUD_DETECTED")
    a_behav = _seed_alert(db_session, tx_id=tx_dual.transaction_id, alert_type="HIGH_BEHAVIORAL_RISK")

    # Resolve only the ML alert as LEGITIMATE while behavioral alert stays OPEN
    inv_ml = create_investigation(db_session, alert_id=a_ml.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_ml.investigation_id)
    resolve_investigation(
        db_session,
        inv_ml.investigation_id,
        outcome="LEGITIMATE",
        findings="ML alert cleared.",
    )

    partial = get_customer_risk_profile(db_session, "CUST-DUAL")
    assert partial.transaction_summary.total_transactions == 5
    assert partial.transaction_summary.total_amount == 14000.0  # 10k + 4*1k, NOT inflated by 2 alerts!
    assert partial.alert_summary.total_alerts == 2
    assert partial.alert_summary.open_alerts_count == 1
    assert partial.alert_summary.dismissed_alerts_count == 1
    assert partial.risk_level == "MEDIUM"  # second alert still OPEN
    assert partial.ml_history.cleared_ml_flagged_transactions == 0  # tx still has an OPEN alert
    assert partial.investigation_outcome_confidence == "MIXED"
    assert partial.profile_confidence == "LOW"

    # Now resolve the remaining behavioral alert as LEGITIMATE
    inv_behav = create_investigation(db_session, alert_id=a_behav.alert_id, assigned_to="a1")
    start_investigation(db_session, inv_behav.investigation_id)
    resolve_investigation(
        db_session,
        inv_behav.investigation_id,
        outcome="LEGITIMATE",
        findings="Behavioral alert cleared.",
    )

    cleared = get_customer_risk_profile(db_session, "CUST-DUAL")
    assert cleared.risk_level == "LOW"
    assert cleared.evidence_quality == "VERIFIED_OUTCOME"
    assert cleared.investigation_outcome_confidence == "VERIFIED"
    assert cleared.profile_confidence == "MEDIUM"  # Explicitly capped below HIGH
    assert cleared.ml_history.total_ml_flagged_transactions == 1
    assert cleared.ml_history.cleared_ml_flagged_transactions == 1
    assert cleared.ml_history.uncleared_ml_flagged_transactions == 0


# ---------------------------------------------------------------------------
# 5. Contextual Behavioral Signals, Isolation & Directory Query Controls
# ---------------------------------------------------------------------------

def test_benign_multi_device_and_burst_remain_low_and_contextual(db_session):
    """Diverse devices, locations, and rapid transactions without flags/alerts remain LOW (contextual only)."""
    ref = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)
    tx_specs = [
        ("TX-CTX-1", "DEV-A", "Mumbai", ref - timedelta(days=5)),
        ("TX-CTX-2", "DEV-B", "Pune", ref - timedelta(minutes=10)),
        ("TX-CTX-3", "DEV-B", "Pune", ref - timedelta(minutes=4)),
        ("TX-CTX-4", "DEV-C", "Delhi", ref - timedelta(minutes=2)),
        ("TX-CTX-5", "DEV-A", "Mumbai", ref - timedelta(minutes=1)),  # 3rd TX inside 5m window (TX2 at -10m excluded)
    ]
    for tx_id, dev, loc, ts in tx_specs:
        _seed_tx(
            db_session,
            customer_id="CUST-CONTEXT",
            tx_id=tx_id,
            amount=2000.0,
            device_id=dev,
            location=loc,
            timestamp=ts,
            fraud_prediction=0,
        )

    # Seed another customer to guarantee strict cross-customer isolation
    _seed_tx(
        db_session,
        customer_id="CUST-OTHER-FRAUD",
        tx_id="TX-OF-1",
        amount=99000.0,
        device_id="DEV-Z",
        location="Berlin",
        timestamp=ref,
        fraud_prediction=1,
    )

    profile = get_customer_risk_profile(db_session, "CUST-CONTEXT", reference_time=ref)
    assert profile.risk_level == "LOW"
    assert profile.data_sufficiency == "MULTI_TRANSACTION_HISTORY"
    assert profile.evidence_quality == "NO_ALERTS_OBSERVED"
    assert profile.profile_confidence == "MEDIUM"
    assert profile.behavioral_indicators.distinct_devices == 3
    assert profile.behavioral_indicators.device_switch_count == 3
    assert profile.behavioral_indicators.distinct_locations == 3
    assert profile.behavioral_indicators.location_switch_count == 3
    assert profile.behavioral_indicators.rapid_burst_count == 1
    assert profile.transaction_summary.recent_24h_count == 4
    assert profile.transaction_summary.recent_7d_count == 5
    assert profile.transaction_summary.total_amount == 10000.0  # Uncontaminated by CUST-OTHER-FRAUD


def test_list_filtering_sorting_pagination_and_validation_errors(db_session):
    """Verify directory search, tier filters, priority sorting, pagination, 404, and 422 validation errors."""
    ref = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)
    _seed_customer(db_session, "C-UNKNOWN")
    _seed_tx(db_session, customer_id="C-LOW", tx_id="TX-L1", amount=500.0, timestamp=ref)
    _seed_tx(db_session, customer_id="C-INCOMPLETE", tx_id="TX-I1", amount=700.0, timestamp=ref, fraud_prediction=1)
    tx_med = _seed_tx(db_session, customer_id="C-MEDIUM", tx_id="TX-M1", amount=1500.0, timestamp=ref)
    _seed_alert(db_session, tx_id=tx_med.transaction_id)
    tx_high = _seed_tx(db_session, customer_id="C-HIGH", tx_id="TX-H1", amount=5000.0, timestamp=ref)
    a_h = _seed_alert(db_session, tx_id=tx_high.transaction_id)
    inv_h = create_investigation(db_session, alert_id=a_h.alert_id)
    start_investigation(db_session, inv_h.investigation_id)
    resolve_investigation(db_session, inv_h.investigation_id, outcome="CONFIRMED_FRAUD", findings="Fraud.")

    all_priority = list_customer_risk_profiles(db_session, sort_by="priority", limit=10, offset=0, reference_time=ref)
    assert all_priority.total == 5
    assert [item.customer_id for item in all_priority.items] == [
        "C-HIGH",
        "C-MEDIUM",
        "C-INCOMPLETE",
        "C-LOW",
        "C-UNKNOWN",
    ]

    # Search, filters & pagination
    med_only = list_customer_risk_profiles(db_session, risk_level="medium", open_alerts_only=True)
    assert med_only.total == 1
    assert med_only.items[0].customer_id == "C-MEDIUM"

    paged = list_customer_risk_profiles(db_session, sort_by="total_amount", sort_dir="desc", limit=2, offset=1)
    assert paged.total == 5
    assert [item.customer_id for item in paged.items] == ["C-MEDIUM", "C-INCOMPLETE"]

    # Errors
    with pytest.raises(CustomerNotFoundError):
        get_customer_risk_profile(db_session, "NONEXISTENT-CUST")
    with pytest.raises(CustomerValidationError):
        get_customer_risk_profile(db_session, "   ")
    with pytest.raises(CustomerValidationError):
        list_customer_risk_profiles(db_session, risk_level="INVALID_LEVEL")
    with pytest.raises(CustomerValidationError):
        list_customer_risk_profiles(db_session, sort_by="invalid_field")
    with pytest.raises(CustomerValidationError):
        list_customer_risk_profiles(db_session, limit=101)
