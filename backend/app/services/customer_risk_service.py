from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.models.alert import Alert
from backend.app.models.customer import Customer
from backend.app.models.investigation import Investigation
from backend.app.models.transaction import Transaction
from backend.app.schemas.alert import AlertResponse
from backend.app.schemas.customer import (
    CustomerAlertSummary,
    CustomerBehavioralIndicators,
    CustomerCategoryBreakdown,
    CustomerIncompleteEvidenceSummary,
    CustomerInvestigationItem,
    CustomerInvestigationSummary,
    CustomerMLHistory,
    CustomerPaymentMethodBreakdown,
    CustomerRiskFactor,
    CustomerRiskLevel,
    CustomerRiskListResponse,
    CustomerRiskProfileDetail,
    CustomerRiskSummary,
    CustomerTransactionItem,
    CustomerTransactionSummary,
    DataSufficiencyLevel,
    EvidenceQualityLevel,
    InvestigationOutcomeConfidence,
    ProfileConfidenceLevel,
    VALID_CUSTOMER_RISK_LEVELS,
    VALID_CUSTOMER_SORT_FIELDS,
    VALID_DATA_SUFFICIENCY_LEVELS,
    VALID_EVIDENCE_QUALITY_LEVELS,
    VALID_SORT_DIRECTIONS,
)
from backend.app.schemas.investigation import parse_investigation_findings

# Provisional operational guardrails (not statistically calibrated against BankGuard ground truth).
MIN_TRANSACTIONS_FOR_PATTERN_CONTEXT = 5
RAPID_BURST_WINDOW_SECONDS = 300
RAPID_BURST_THRESHOLD = 3
CALIBRATION_STATUS_LABEL = "UNVALIDATED_PROVISIONAL_RULES"
PROFILE_CONFIDENCE_NOTE = (
    "Overall profile confidence is capped at MEDIUM in Phase 10 because transaction "
    "ML probabilities and customer behavioral baselines are uncalibrated and unpersisted."
)

AUTO_ML_ALERT_TYPE = "ML_FRAUD_DETECTED"
AUTO_BEHAVIORAL_ALERT_TYPE = "HIGH_BEHAVIORAL_RISK"

RISK_PRIORITY_RANK: dict[CustomerRiskLevel, int] = {
    "HIGH": 4,
    "MEDIUM": 3,
    "INCOMPLETE_EVIDENCE": 2,
    "LOW": 1,
    "UNKNOWN": 0,
}

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


class CustomerNotFoundError(LookupError):
    """Raised when a requested customer record does not exist."""


class CustomerValidationError(ValueError):
    """Raised when customer query filters, sorting, or pagination parameters are invalid."""


@dataclass
class _AggregatedCustomerData:
    customer_id: str
    created_at: datetime
    transaction_summary: CustomerTransactionSummary
    investigation_summary: CustomerInvestigationSummary
    alert_summary: CustomerAlertSummary
    incomplete_evidence_summary: CustomerIncompleteEvidenceSummary
    ml_history: CustomerMLHistory
    behavioral_indicators: CustomerBehavioralIndicators
    has_same_tx_outcome_conflict: bool = False
    unexplained_ml_flag_count: int = 0
    unexplained_ml_after_confirmed: int = 0
    top_categories: list[CustomerCategoryBreakdown] = field(default_factory=list)
    top_payment_methods: list[CustomerPaymentMethodBreakdown] = field(default_factory=list)
    alerts: list[AlertResponse] = field(default_factory=list)
    investigations: list[CustomerInvestigationItem] = field(default_factory=list)
    recent_transactions: list[CustomerTransactionItem] = field(default_factory=list)


def _as_utc(value: datetime | None) -> datetime | None:
    """Normalize naive or aware datetimes into UTC for consistent SQLite and PostgreSQL comparisons."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize_enum_filter(
    value: str | None,
    allowed_values: tuple[str, ...],
    field_label: str,
) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    if normalized not in allowed_values:
        allowed_str = ", ".join(allowed_values)
        raise CustomerValidationError(
            f"Invalid {field_label} '{value}'. Allowed values: {allowed_str}."
        )
    return normalized


def _normalize_sort_param(
    value: str,
    allowed_values: tuple[str, ...],
    field_label: str,
) -> str:
    normalized = value.strip().lower()
    if normalized not in allowed_values:
        allowed_str = ", ".join(allowed_values)
        raise CustomerValidationError(
            f"Invalid {field_label} '{value}'. Allowed values: {allowed_str}."
        )
    return normalized


def classify_customer_risk(
    *,
    transaction_summary: CustomerTransactionSummary,
    investigation_summary: CustomerInvestigationSummary,
    alert_summary: CustomerAlertSummary,
    incomplete_evidence_summary: CustomerIncompleteEvidenceSummary,
    ml_history: CustomerMLHistory,
    behavioral_indicators: CustomerBehavioralIndicators,
    has_same_tx_outcome_conflict: bool = False,
    unexplained_ml_flag_count: int | None = None,
    unexplained_ml_after_latest_confirmed_fraud: int | None = None,
) -> tuple[
    CustomerRiskLevel,
    str,
    DataSufficiencyLevel,
    EvidenceQualityLevel,
    InvestigationOutcomeConfidence,
    ProfileConfidenceLevel,
    list[CustomerRiskFactor],
]:
    """
    Classify a customer's historical risk profile deterministically from persisted facts.

    Maintains strict separation across risk level, data sufficiency, evidence quality,
    investigation outcome confidence, and overall profile confidence without arbitrary point weights.
    """
    total_tx = transaction_summary.total_transactions
    confirmed_count = investigation_summary.confirmed_fraud_count
    legit_count = investigation_summary.legitimate_cleared_count
    active_inv_count = investigation_summary.active_investigations_count
    open_alerts = alert_summary.open_alerts_count

    legacy_closed = incomplete_evidence_summary.legacy_closed_count
    unalerted_ml = incomplete_evidence_summary.unalerted_ml_flag_count
    orphan_alerts = incomplete_evidence_summary.orphan_alert_disposition_count
    premature_outcomes = incomplete_evidence_summary.premature_outcome_metadata_count

    has_incomplete_gap = (
        legacy_closed > 0
        or unalerted_ml > 0
        or orphan_alerts > 0
        or premature_outcomes > 0
    )
    has_verified_outcome = confirmed_count > 0 or legit_count > 0
    has_pending = open_alerts > 0 or active_inv_count > 0
    unexplained_ml = (
        ml_history.uncleared_ml_flagged_transactions
        if unexplained_ml_flag_count is None
        else max(0, unexplained_ml_flag_count)
    )
    unexplained_ml_post_fraud = (
        unexplained_ml
        if unexplained_ml_after_latest_confirmed_fraud is None
        else max(0, unexplained_ml_after_latest_confirmed_fraud)
    )
    has_post_confirmed_unexplained_ml = unexplained_ml_post_fraud > 0
    has_active_confirmed_fraud_context = (
        confirmed_count >= 2
        or has_pending
        or has_post_confirmed_unexplained_ml
    )

    # 1. Data sufficiency (structural sample-depth state)
    if total_tx == 0:
        data_sufficiency: DataSufficiencyLevel = "NO_HISTORY"
    elif total_tx == 1:
        data_sufficiency = "SINGLE_TRANSACTION"
    elif total_tx < MIN_TRANSACTIONS_FOR_PATTERN_CONTEXT:
        data_sufficiency = "LIMITED_HISTORY"
    else:
        data_sufficiency = "MULTI_TRANSACTION_HISTORY"

    # 2. Evidence quality & Investigation outcome confidence
    if total_tx == 0 and not (
        alert_summary.total_alerts > 0 or has_verified_outcome or has_incomplete_gap
    ):
        evidence_quality: EvidenceQualityLevel = "NO_EVIDENCE"
        inv_confidence: InvestigationOutcomeConfidence = "NONE"
    else:
        if has_verified_outcome and not has_pending and not has_incomplete_gap and not has_same_tx_outcome_conflict:
            evidence_quality = "VERIFIED_OUTCOME"
            inv_confidence = "VERIFIED"
        elif (
            has_incomplete_gap
            or has_same_tx_outcome_conflict
            or (has_verified_outcome and has_pending)
        ):
            evidence_quality = "CONFLICTING_OR_INCOMPLETE"
            if has_verified_outcome:
                inv_confidence = "MIXED"
            elif has_pending or legacy_closed > 0 or orphan_alerts > 0 or premature_outcomes > 0:
                inv_confidence = "PENDING"
            else:
                inv_confidence = "NONE"
        elif has_pending:
            evidence_quality = "UNREVIEWED_ALERTS"
            inv_confidence = "PENDING"
        else:
            evidence_quality = "NO_ALERTS_OBSERVED"
            inv_confidence = "NONE"

    # 3. Primary Customer Risk Classification (mutually exclusive)
    if total_tx == 0:
        risk_level: CustomerRiskLevel = "UNKNOWN"
        assessment_summary = "No persisted transactions exist for this customer."
    elif confirmed_count >= 1:
        risk_level = "HIGH"
        if confirmed_count >= 2:
            assessment_summary = f"{confirmed_count} analyst-confirmed fraud investigations on record."
        elif has_active_confirmed_fraud_context:
            assessment_summary = (
                "Confirmed fraud history accompanied by unresolved alerts or post-incident unexplained model flags."
            )
        else:
            assessment_summary = (
                f"1 historical confirmed fraud case on record; "
                f"{investigation_summary.transactions_after_latest_confirmed_fraud} subsequent transaction(s)."
            )
    elif has_pending:
        risk_level = "MEDIUM"
        assessment_summary = (
            f"{open_alerts} open alert(s) and {active_inv_count} active investigation(s) awaiting review."
        )
    elif has_incomplete_gap:
        risk_level = "INCOMPLETE_EVIDENCE"
        assessment_summary = (
            "Unverified risk signals remain (legacy CLOSED investigations, un-alerted ML flags, "
            "or incomplete alert dispositions) requiring analyst verification."
        )
    else:
        risk_level = "LOW"
        if legit_count > 0:
            assessment_summary = (
                f"No unresolved suspicion; {legit_count} prior alert investigation(s) resolved LEGITIMATE."
            )
        else:
            assessment_summary = "No confirmed fraud, open alerts, or incomplete risk evidence observed."

    # 4. Overall Profile Confidence (strictly capped at MEDIUM in Phase 10)
    if data_sufficiency == "NO_HISTORY":
        profile_confidence: ProfileConfidenceLevel = "NONE"
    elif (
        data_sufficiency in ("SINGLE_TRANSACTION", "LIMITED_HISTORY")
        or risk_level in ("MEDIUM", "INCOMPLETE_EVIDENCE", "UNKNOWN")
        or evidence_quality in ("UNREVIEWED_ALERTS", "CONFLICTING_OR_INCOMPLETE")
    ):
        profile_confidence = "LOW"
    else:
        profile_confidence = "MEDIUM"

    # 5. Structured Risk & Context Explanations
    factors: list[CustomerRiskFactor] = []

    if confirmed_count >= 1:
        if has_active_confirmed_fraud_context:
            factors.append(
                CustomerRiskFactor(
                    code="CONFIRMED_FRAUD_ACTIVE_OR_RECENT",
                    category="CONFIRMED_FRAUD",
                    label="Active or Repeat Confirmed Fraud",
                    detail=(
                        f"{confirmed_count} confirmed fraud investigation(s) with unresolved activity "
                        f"or multiple confirmed incidents (retained conservatively under HIGH)."
                    ),
                )
            )
        else:
            factors.append(
                CustomerRiskFactor(
                    code="CONFIRMED_FRAUD_HISTORICAL",
                    category="CONFIRMED_FRAUD",
                    label="Historical Confirmed Fraud Incident",
                    detail=(
                        f"1 confirmed fraud case on record; "
                        f"{investigation_summary.transactions_after_latest_confirmed_fraud} subsequent "
                        f"transaction(s) and {investigation_summary.legitimate_clearances_after_latest_confirmed_fraud} "
                        f"subsequent LEGITIMATE clearance(s) observed."
                    ),
                )
            )

    if has_pending:
        factors.append(
            CustomerRiskFactor(
                code="OPEN_ALERTS_PENDING",
                category="UNRESOLVED_SUSPICION",
                label="Unresolved Alert Backlog",
                detail=(
                    f"{open_alerts} open alert(s) and {active_inv_count} active investigation(s) "
                    f"awaiting disposition (not treated as confirmed fraud)."
                ),
            )
        )

    if legacy_closed > 0:
        factors.append(
            CustomerRiskFactor(
                code="LEGACY_CLOSED_UNVERIFIED",
                category="INCOMPLETE_EVIDENCE",
                label="Legacy Closed Investigation Without Outcome",
                detail=f"{legacy_closed} historical CLOSED investigation(s) lack a verified fraud/legitimate outcome.",
            )
        )
    if unalerted_ml > 0:
        factors.append(
            CustomerRiskFactor(
                code="UNALERTED_ML_FLAG",
                category="INCOMPLETE_EVIDENCE",
                label="Un-Alerted ML Fraud Flag",
                detail=f"{unalerted_ml} ML-flagged transaction(s) have no associated alert or investigation.",
            )
        )
    if orphan_alerts > 0:
        factors.append(
            CustomerRiskFactor(
                code="ORPHAN_ALERT_DISPOSITION",
                category="INCOMPLETE_EVIDENCE",
                label="Alert Disposition Without Investigation Outcome",
                detail=f"{orphan_alerts} closed/dismissed alert(s) lack a completed Phase 9 investigation outcome.",
            )
        )
    if premature_outcomes > 0:
        factors.append(
            CustomerRiskFactor(
                code="PREMATURE_OUTCOME_METADATA",
                category="INCOMPLETE_EVIDENCE",
                label="Non-Resolved Investigation Outcome Metadata",
                detail=f"{premature_outcomes} non-terminal investigation(s) contain outcome markers requiring verification.",
            )
        )

    if legit_count > 0:
        factors.append(
            CustomerRiskFactor(
                code="LEGITIMATE_CLEARANCE_HISTORY",
                category="MITIGATING",
                label="Analyst-Verified Legitimate Clearances",
                detail=(
                    f"{legit_count} investigation(s) resolved as LEGITIMATE "
                    f"({ml_history.cleared_ml_flagged_transactions} ML-flagged transaction(s) cleared)."
                ),
            )
        )

    if ml_history.total_ml_flagged_transactions > 0:
        factors.append(
            CustomerRiskFactor(
                code="ML_FLAG_HISTORY_INFO",
                category="CONTEXTUAL",
                label="Binary ML Fraud Flag History (Informational)",
                detail=(
                    f"{ml_history.total_ml_flagged_transactions} of {total_tx} transaction(s) flagged by "
                    f"binary XGBoost model ({ml_history.cleared_ml_flagged_transactions} cleared, "
                    f"{ml_history.uncleared_ml_flagged_transactions} un-cleared; continuous probabilities unavailable)."
                ),
            )
        )

    if behavioral_indicators.rapid_burst_count > 0:
        factors.append(
            CustomerRiskFactor(
                code="RAPID_TRANSACTION_BURST",
                category="CONTEXTUAL",
                label="Short-Window Transaction Burst Observed",
                detail=(
                    f"{behavioral_indicators.rapid_burst_count} transaction(s) matched the provisional "
                    f">=3-in-5-minute velocity pattern (supporting context only)."
                ),
            )
        )

    if behavioral_indicators.distinct_devices > 1 or behavioral_indicators.distinct_locations > 1:
        factors.append(
            CustomerRiskFactor(
                code="MULTI_DEVICE_OR_LOCATION_CONTEXT",
                category="CONTEXTUAL",
                label="Device & Location Diversity Context",
                detail=(
                    f"{behavioral_indicators.distinct_devices} distinct device(s) ({behavioral_indicators.device_switch_count} switch(es)) "
                    f"and {behavioral_indicators.distinct_locations} distinct location(s) "
                    f"({behavioral_indicators.location_switch_count} switch(es)) observed."
                ),
            )
        )

    if data_sufficiency in ("NO_HISTORY", "SINGLE_TRANSACTION", "LIMITED_HISTORY"):
        factors.append(
            CustomerRiskFactor(
                code=f"DATA_SUFFICIENCY_{data_sufficiency}",
                category="LIMITATION",
                label="Limited Historical Sample Depth",
                detail=(
                    f"{total_tx} persisted transaction(s) available; customer behavioral averages and "
                    f"multi-event baselines remain unestablished or provisional (< {MIN_TRANSACTIONS_FOR_PATTERN_CONTEXT} transactions)."
                ),
            )
        )

    return (
        risk_level,
        assessment_summary,
        data_sufficiency,
        evidence_quality,
        inv_confidence,
        profile_confidence,
        factors,
    )


def _compute_behavioral_and_recency_metrics(
    tx_rows: list[Any],
    *,
    reference_time: datetime,
    alerted_tx_ids: set[str],
    latest_confirmed_fraud_at: datetime | None,
) -> tuple[
    int,
    int,
    CustomerBehavioralIndicators,
    int,
    int,
    list[CustomerCategoryBreakdown],
    list[CustomerPaymentMethodBreakdown],
]:
    """Compute chronological switches, burst velocity, recency windows, and category/method breakdowns."""
    if not tx_rows:
        return (
            0,
            0,
            CustomerBehavioralIndicators(),
            0,
            0,
            [],
            [],
        )

    cutoff_24h = reference_time - timedelta(hours=24)
    cutoff_7d = reference_time - timedelta(days=7)

    recent_24h = 0
    recent_7d = 0
    device_counts: Counter[str] = Counter()
    location_counts: Counter[str] = Counter()
    device_last_seen: dict[str, int] = {}
    location_last_seen: dict[str, int] = {}

    prev_device: str | None = None
    prev_location: str | None = None
    device_switches = 0
    location_switches = 0

    burst_window: deque[datetime] = deque()
    rapid_burst_count = 0
    unalerted_ml_flags = 0

    tx_after_confirmed = 0

    cat_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "amount": 0.0, "fraud": 0}
    )
    pm_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "amount": 0.0}
    )

    for idx, row in enumerate(tx_rows):
        tx_ts = _as_utc(row.timestamp) or _EPOCH_UTC
        if tx_ts >= cutoff_24h:
            recent_24h += 1
        if tx_ts >= cutoff_7d:
            recent_7d += 1

        device_id = row.device_id
        location = row.location
        device_counts[device_id] += 1
        location_counts[location] += 1
        device_last_seen[device_id] = idx
        location_last_seen[location] = idx

        if prev_device is not None and device_id != prev_device:
            device_switches += 1
        if prev_location is not None and location != prev_location:
            location_switches += 1
        prev_device = device_id
        prev_location = location

        burst_cutoff = tx_ts - timedelta(seconds=RAPID_BURST_WINDOW_SECONDS)
        while burst_window and burst_window[0] < burst_cutoff:
            burst_window.popleft()
        burst_window.append(tx_ts)
        if len(burst_window) >= RAPID_BURST_THRESHOLD:
            rapid_burst_count += 1

        if row.fraud_prediction == 1 and row.transaction_id not in alerted_tx_ids:
            unalerted_ml_flags += 1

        if latest_confirmed_fraud_at is not None and tx_ts > latest_confirmed_fraud_at:
            tx_after_confirmed += 1

        cat_entry = cat_stats[row.merchant_category]
        cat_entry["count"] += 1
        cat_entry["amount"] += float(row.amount)
        cat_entry["fraud"] += 1 if row.fraud_prediction == 1 else 0

        pm_entry = pm_stats[row.payment_method]
        pm_entry["count"] += 1
        pm_entry["amount"] += float(row.amount)

    primary_device = max(
        device_counts.keys(),
        key=lambda d: (device_counts[d], device_last_seen[d], d),
    )
    primary_location = max(
        location_counts.keys(),
        key=lambda loc: (location_counts[loc], location_last_seen[loc], loc),
    )

    top_categories = [
        CustomerCategoryBreakdown(
            category=cat,
            transaction_count=stats["count"],
            total_amount=round(stats["amount"], 2),
            fraud_prediction_count=stats["fraud"],
        )
        for cat, stats in sorted(
            cat_stats.items(),
            key=lambda kv: (-kv[1]["count"], -kv[1]["amount"], kv[0]),
        )
    ]
    top_payment_methods = [
        CustomerPaymentMethodBreakdown(
            payment_method=pm,
            transaction_count=stats["count"],
            total_amount=round(stats["amount"], 2),
        )
        for pm, stats in sorted(
            pm_stats.items(),
            key=lambda kv: (-kv[1]["count"], -kv[1]["amount"], kv[0]),
        )
    ]

    indicators = CustomerBehavioralIndicators(
        distinct_devices=len(device_counts),
        primary_device=primary_device,
        device_switch_count=device_switches,
        distinct_locations=len(location_counts),
        primary_location=primary_location,
        location_switch_count=location_switches,
        rapid_burst_count=rapid_burst_count,
    )

    return (
        recent_24h,
        recent_7d,
        indicators,
        unalerted_ml_flags,
        tx_after_confirmed,
        top_categories,
        top_payment_methods,
    )


def _load_customer_aggregates(
    db: Session,
    *,
    customer_id: str | None = None,
    search: str | None = None,
    reference_time: datetime | None = None,
    include_detail_records: bool = False,
    transaction_limit: int = 25,
) -> list[_AggregatedCustomerData]:
    """
    Execute inflation-free multi-query SQL aggregations and return structured customer bundles.

    Query 1 aggregates Customer + Transaction volume independently of alerts to avoid Cartesian
    multipliers when a single transaction produces multiple alerts.
    Query 2 retrieves Alert + Investigation disposition records parsed identically to Phase 9 schemas.
    Query 3 retrieves chronological Transaction sequences for device/location shifts and bursts.
    """
    ref_time = _as_utc(reference_time) or datetime.now(timezone.utc)

    # Query 1: Customer + Transaction Base Aggregates
    base_query = (
        select(
            Customer.customer_id.label("customer_id"),
            Customer.created_at.label("created_at"),
            func.count(Transaction.transaction_id).label("total_transactions"),
            func.coalesce(func.sum(Transaction.amount), 0.0).label("total_amount"),
            func.avg(Transaction.amount).label("average_amount"),
            func.min(Transaction.amount).label("min_amount"),
            func.max(Transaction.amount).label("max_amount"),
            func.coalesce(
                func.sum(case((Transaction.fraud_prediction == 1, 1), else_=0)),
                0,
            ).label("fraud_prediction_count"),
            func.min(Transaction.timestamp).label("first_transaction_at"),
            func.max(Transaction.timestamp).label("last_transaction_at"),
        )
        .outerjoin(Transaction, Customer.customer_id == Transaction.customer_id)
        .group_by(Customer.customer_id, Customer.created_at)
    )

    if customer_id is not None:
        base_query = base_query.where(Customer.customer_id == customer_id)
    if search is not None and search.strip():
        base_query = base_query.where(Customer.customer_id.ilike(f"%{search.strip()}%"))

    base_rows = db.execute(base_query).all()
    if not base_rows:
        return []

    target_customer_ids = [row.customer_id for row in base_rows]

    # Query 2: Alerts & Investigations grouped safely by customer_id
    alert_inv_query = (
        select(
            Transaction.customer_id.label("customer_id"),
            Transaction.transaction_id.label("transaction_id"),
            Transaction.timestamp.label("tx_timestamp"),
            Transaction.fraud_prediction.label("fraud_prediction"),
            Alert.alert_id.label("alert_id"),
            Alert.alert_type.label("alert_type"),
            Alert.status.label("alert_status"),
            Alert.created_at.label("alert_created_at"),
            Investigation.investigation_id.label("investigation_id"),
            Investigation.assigned_to.label("assigned_to"),
            Investigation.status.label("inv_status"),
            Investigation.findings.label("inv_findings"),
            Investigation.created_at.label("inv_created_at"),
            Investigation.updated_at.label("inv_updated_at"),
        )
        .join(Transaction, Alert.transaction_id == Transaction.transaction_id)
        .outerjoin(Investigation, Investigation.alert_id == Alert.alert_id)
        .where(Transaction.customer_id.in_(target_customer_ids))
        .order_by(Alert.created_at.desc(), Alert.alert_id.desc())
    )
    alert_inv_rows = db.execute(alert_inv_query).all()

    # Group alert & investigation records per customer and per transaction
    alerts_by_customer: dict[str, list[Any]] = defaultdict(list)
    for row in alert_inv_rows:
        alerts_by_customer[row.customer_id].append(row)

    # Query 3: Ordered transaction sequences
    tx_seq_query = (
        select(
            Transaction.customer_id,
            Transaction.transaction_id,
            Transaction.amount,
            Transaction.merchant_category,
            Transaction.device_id,
            Transaction.location,
            Transaction.timestamp,
            Transaction.payment_method,
            Transaction.transaction_type,
            Transaction.fraud_prediction,
            Transaction.created_at,
        )
        .where(Transaction.customer_id.in_(target_customer_ids))
        .order_by(
            Transaction.customer_id.asc(),
            Transaction.timestamp.asc(),
            Transaction.created_at.asc(),
            Transaction.transaction_id.asc(),
        )
    )
    tx_rows_all = db.execute(tx_seq_query).all()
    tx_by_customer: dict[str, list[Any]] = defaultdict(list)
    for row in tx_rows_all:
        tx_by_customer[row.customer_id].append(row)

    results: list[_AggregatedCustomerData] = []
    for base in base_rows:
        cid = base.customer_id
        cust_alerts = alerts_by_customer.get(cid, [])
        cust_txs = tx_by_customer.get(cid, [])

        total_tx = int(base.total_transactions or 0)
        total_amount = round(float(base.total_amount or 0.0), 2)
        avg_amount = round(float(base.average_amount or 0.0), 2) if total_tx > 0 else 0.0
        min_amount = round(float(base.min_amount), 2) if base.min_amount is not None else None
        max_amount = round(float(base.max_amount), 2) if base.max_amount is not None else None
        max_to_avg = (
            round(float(base.max_amount) / float(base.average_amount), 2)
            if total_tx >= 2
            and base.max_amount is not None
            and base.average_amount is not None
            and float(base.average_amount) > 0.0
            else None
        )

        # Analyze alert & investigation state for this customer
        open_alerts = 0
        resolved_alerts = 0
        dismissed_alerts = 0
        ml_alerts = 0
        behav_alerts = 0
        manual_alerts = 0

        confirmed_fraud = 0
        legit_cleared = 0
        active_invs = 0
        legacy_closed = 0
        orphan_alert_disp = 0
        premature_outcome_meta = 0
        latest_confirmed_at: datetime | None = None
        latest_confirmed_resolved_at: datetime | None = None

        alerted_tx_ids: set[str] = set()
        confirmed_tx_ids: set[str] = set()
        legit_tx_ids: set[str] = set()
        open_alert_tx_ids: set[str] = set()
        incomplete_tx_ids: set[str] = set()
        tx_alerts_map: dict[str, list[AlertResponse]] = defaultdict(list)

        detail_alerts: list[AlertResponse] = []
        detail_investigations: list[CustomerInvestigationItem] = []

        for r in cust_alerts:
            tx_id = r.transaction_id
            alerted_tx_ids.add(tx_id)

            a_status = (r.alert_status or "").strip().upper()
            a_type = (r.alert_type or "").strip()

            if a_status == "OPEN":
                open_alerts += 1
                open_alert_tx_ids.add(tx_id)
            elif a_status == "RESOLVED":
                resolved_alerts += 1
            elif a_status == "DISMISSED":
                dismissed_alerts += 1

            if a_type == AUTO_ML_ALERT_TYPE:
                ml_alerts += 1
            elif a_type == AUTO_BEHAVIORAL_ALERT_TYPE:
                behav_alerts += 1
            else:
                manual_alerts += 1

            alert_model = AlertResponse(
                alert_id=r.alert_id,
                transaction_id=tx_id,
                alert_type=r.alert_type,
                status=r.alert_status,
                created_at=r.alert_created_at,
            )
            tx_alerts_map[tx_id].append(alert_model)
            if include_detail_records:
                detail_alerts.append(alert_model)

            if r.investigation_id is not None:
                inv_status = (r.inv_status or "").strip().upper()
                parsed_outcome, clean_findings, parsed_notes = parse_investigation_findings(
                    r.inv_findings
                )

                if inv_status == "RESOLVED":
                    if parsed_outcome == "CONFIRMED_FRAUD":
                        confirmed_fraud += 1
                        confirmed_tx_ids.add(tx_id)
                        cand_ts = _as_utc(r.tx_timestamp) or _as_utc(r.inv_updated_at)
                        res_ts = _as_utc(r.inv_updated_at)
                        if cand_ts is not None and (
                            latest_confirmed_at is None or cand_ts > latest_confirmed_at
                        ):
                            latest_confirmed_at = cand_ts
                            latest_confirmed_resolved_at = res_ts
                    elif parsed_outcome == "LEGITIMATE":
                        legit_cleared += 1
                        legit_tx_ids.add(tx_id)
                    else:
                        orphan_alert_disp += 1
                        incomplete_tx_ids.add(tx_id)
                elif inv_status in ("OPEN", "IN_PROGRESS"):
                    active_invs += 1
                    open_alert_tx_ids.add(tx_id)
                    if parsed_outcome is not None:
                        premature_outcome_meta += 1
                        incomplete_tx_ids.add(tx_id)
                elif inv_status == "CLOSED":
                    legacy_closed += 1
                    incomplete_tx_ids.add(tx_id)
                    if parsed_outcome is not None:
                        premature_outcome_meta += 1
                else:
                    orphan_alert_disp += 1
                    incomplete_tx_ids.add(tx_id)

                if include_detail_records:
                    detail_investigations.append(
                        CustomerInvestigationItem(
                            investigation_id=r.investigation_id,
                            alert_id=r.alert_id,
                            transaction_id=tx_id,
                            alert_type=r.alert_type,
                            alert_status=r.alert_status,
                            assigned_to=r.assigned_to,
                            status=r.inv_status,
                            outcome=parsed_outcome,
                            notes_count=len(parsed_notes),
                            findings=clean_findings,
                            created_at=r.inv_created_at,
                            updated_at=r.inv_updated_at,
                        )
                    )
            else:
                if a_status != "OPEN":
                    orphan_alert_disp += 1
                    incomplete_tx_ids.add(tx_id)

        same_tx_conflict = bool(confirmed_tx_ids & legit_tx_ids)

        # Separate ML-flagged transactions into cleared (LEGITIMATE), explained (CONFIRMED_FRAUD),
        # and remaining unexplained/uncleared sets while preserving CustomerMLHistory counts.
        ml_flagged_tx_ids = {
            row.transaction_id for row in cust_txs if row.fraud_prediction == 1
        }
        cleared_ml_tx_ids: set[str] = set()
        confirmed_ml_tx_ids: set[str] = set()
        for ml_tx_id in ml_flagged_tx_ids:
            if ml_tx_id in open_alert_tx_ids or ml_tx_id in incomplete_tx_ids:
                continue
            if ml_tx_id in confirmed_tx_ids:
                confirmed_ml_tx_ids.add(ml_tx_id)
            elif ml_tx_id in legit_tx_ids:
                cleared_ml_tx_ids.add(ml_tx_id)

        unexplained_ml_tx_ids = (
            ml_flagged_tx_ids - cleared_ml_tx_ids - confirmed_ml_tx_ids
        )

        (
            recent_24h,
            recent_7d,
            indicators,
            unalerted_ml_flags,
            tx_after_confirmed,
            top_categories,
            top_payment_methods,
        ) = _compute_behavioral_and_recency_metrics(
            cust_txs,
            reference_time=ref_time,
            alerted_tx_ids=alerted_tx_ids,
            latest_confirmed_fraud_at=latest_confirmed_at,
        )

        # Count post-fraud LEGITIMATE clearances cleanly from legit_tx_ids
        legit_after_confirmed = 0
        if latest_confirmed_at is not None:
            for row in cust_txs:
                row_ts = _as_utc(row.timestamp) or _EPOCH_UTC
                if (
                    row_ts > latest_confirmed_at
                    and row.transaction_id in legit_tx_ids
                    and row.transaction_id not in confirmed_tx_ids
                    and row.transaction_id not in open_alert_tx_ids
                ):
                    legit_after_confirmed += 1

        unexplained_ml_flags = len(unexplained_ml_tx_ids)
        unexplained_ml_after_confirmed = 0
        if latest_confirmed_at is not None and unexplained_ml_tx_ids:
            for row in cust_txs:
                if row.transaction_id in unexplained_ml_tx_ids:
                    row_ts = _as_utc(row.timestamp) or _EPOCH_UTC
                    if row_ts > latest_confirmed_at:
                        unexplained_ml_after_confirmed += 1

        total_ml_flags = len(ml_flagged_tx_ids)
        cleared_ml_flags = len(cleared_ml_tx_ids)
        uncleared_ml_flags = max(0, total_ml_flags - cleared_ml_flags)
        ml_flag_rate = round(total_ml_flags / total_tx, 4) if total_tx > 0 else 0.0

        recent_transactions_items: list[CustomerTransactionItem] = []
        if include_detail_records:
            for row in reversed(cust_txs[-transaction_limit:]):
                recent_transactions_items.append(
                    CustomerTransactionItem(
                        transaction_id=row.transaction_id,
                        amount=float(row.amount),
                        merchant_category=row.merchant_category,
                        device_id=row.device_id,
                        location=row.location,
                        timestamp=row.timestamp,
                        payment_method=row.payment_method,
                        transaction_type=row.transaction_type,
                        fraud_prediction=int(row.fraud_prediction),
                        created_at=row.created_at,
                        alerts=tx_alerts_map.get(row.transaction_id, []),
                    )
                )

        tx_summary = CustomerTransactionSummary(
            total_transactions=total_tx,
            total_amount=total_amount,
            average_amount=avg_amount,
            min_amount=min_amount,
            max_amount=max_amount,
            max_to_avg_ratio=max_to_avg,
            first_transaction_at=base.first_transaction_at,
            last_transaction_at=base.last_transaction_at,
            recent_24h_count=recent_24h,
            recent_7d_count=recent_7d,
        )
        inv_summary = CustomerInvestigationSummary(
            confirmed_fraud_count=confirmed_fraud,
            legitimate_cleared_count=legit_cleared,
            active_investigations_count=active_invs,
            legacy_closed_count=legacy_closed,
            latest_confirmed_fraud_at=latest_confirmed_at,
            latest_confirmed_fraud_resolved_at=latest_confirmed_resolved_at,
            transactions_after_latest_confirmed_fraud=tx_after_confirmed,
            legitimate_clearances_after_latest_confirmed_fraud=legit_after_confirmed,
        )
        alert_summary = CustomerAlertSummary(
            total_alerts=len(cust_alerts),
            open_alerts_count=open_alerts,
            resolved_alerts_count=resolved_alerts,
            dismissed_alerts_count=dismissed_alerts,
            ml_detected_alerts=ml_alerts,
            high_behavioral_alerts=behav_alerts,
            manual_alerts=manual_alerts,
        )
        incomplete_summary = CustomerIncompleteEvidenceSummary(
            legacy_closed_count=legacy_closed,
            unalerted_ml_flag_count=unalerted_ml_flags,
            orphan_alert_disposition_count=orphan_alert_disp,
            premature_outcome_metadata_count=premature_outcome_meta,
        )
        ml_hist = CustomerMLHistory(
            total_ml_flagged_transactions=total_ml_flags,
            cleared_ml_flagged_transactions=cleared_ml_flags,
            uncleared_ml_flagged_transactions=uncleared_ml_flags,
            ml_flag_rate=ml_flag_rate,
            probability_available=False,
        )

        results.append(
            _AggregatedCustomerData(
                customer_id=cid,
                created_at=base.created_at,
                transaction_summary=tx_summary,
                investigation_summary=inv_summary,
                alert_summary=alert_summary,
                incomplete_evidence_summary=incomplete_summary,
                ml_history=ml_hist,
                behavioral_indicators=indicators,
                has_same_tx_outcome_conflict=same_tx_conflict,
                unexplained_ml_flag_count=unexplained_ml_flags,
                unexplained_ml_after_confirmed=unexplained_ml_after_confirmed,
                top_categories=top_categories if include_detail_records else [],
                top_payment_methods=top_payment_methods if include_detail_records else [],
                alerts=detail_alerts if include_detail_records else [],
                investigations=detail_investigations if include_detail_records else [],
                recent_transactions=recent_transactions_items,
            )
        )

    return results


def _build_summary_model(agg: _AggregatedCustomerData) -> CustomerRiskSummary:
    (
        risk_level,
        assessment_summary,
        data_sufficiency,
        evidence_quality,
        inv_confidence,
        profile_confidence,
        factors,
    ) = classify_customer_risk(
        transaction_summary=agg.transaction_summary,
        investigation_summary=agg.investigation_summary,
        alert_summary=agg.alert_summary,
        incomplete_evidence_summary=agg.incomplete_evidence_summary,
        ml_history=agg.ml_history,
        behavioral_indicators=agg.behavioral_indicators,
        has_same_tx_outcome_conflict=agg.has_same_tx_outcome_conflict,
        unexplained_ml_flag_count=agg.unexplained_ml_flag_count,
        unexplained_ml_after_latest_confirmed_fraud=agg.unexplained_ml_after_confirmed,
    )

    return CustomerRiskSummary(
        customer_id=agg.customer_id,
        created_at=agg.created_at,
        risk_level=risk_level,
        assessment_summary=assessment_summary,
        data_sufficiency=data_sufficiency,
        evidence_quality=evidence_quality,
        investigation_outcome_confidence=inv_confidence,
        profile_confidence=profile_confidence,
        profile_confidence_note=PROFILE_CONFIDENCE_NOTE,
        calibration_status=CALIBRATION_STATUS_LABEL,
        transaction_summary=agg.transaction_summary,
        investigation_summary=agg.investigation_summary,
        alert_summary=agg.alert_summary,
        incomplete_evidence_summary=agg.incomplete_evidence_summary,
        ml_history=agg.ml_history,
        behavioral_indicators=agg.behavioral_indicators,
        risk_factors=factors,
    )


def _sort_customer_summaries(
    items: list[CustomerRiskSummary],
    *,
    sort_by: str,
    sort_dir: str,
) -> list[CustomerRiskSummary]:
    reverse = sort_dir == "desc"
    # Pre-sort stably by customer_id ascending as deterministic tie-breaker
    tie_broken = sorted(items, key=lambda item: item.customer_id)

    if sort_by == "priority":
        return sorted(
            tie_broken,
            key=lambda item: (
                RISK_PRIORITY_RANK[item.risk_level],
                item.investigation_summary.confirmed_fraud_count,
                item.alert_summary.open_alerts_count,
                item.investigation_summary.active_investigations_count,
                item.ml_history.uncleared_ml_flagged_transactions,
                (
                    _as_utc(item.investigation_summary.latest_confirmed_fraud_at)
                    or _as_utc(item.transaction_summary.last_transaction_at)
                    or _as_utc(item.created_at)
                    or _EPOCH_UTC
                ),
            ),
            reverse=reverse,
        )

    if sort_by == "total_transactions":
        return sorted(
            tie_broken,
            key=lambda item: item.transaction_summary.total_transactions,
            reverse=reverse,
        )

    if sort_by == "total_amount":
        return sorted(
            tie_broken,
            key=lambda item: item.transaction_summary.total_amount,
            reverse=reverse,
        )

    if sort_by == "fraud_prediction_count":
        return sorted(
            tie_broken,
            key=lambda item: item.ml_history.total_ml_flagged_transactions,
            reverse=reverse,
        )

    # sort_by == "last_transaction_at": always keep customers with zero transactions last
    with_ts = [item for item in tie_broken if item.transaction_summary.last_transaction_at is not None]
    without_ts = [item for item in tie_broken if item.transaction_summary.last_transaction_at is None]
    sorted_with_ts = sorted(
        with_ts,
        key=lambda item: _as_utc(item.transaction_summary.last_transaction_at) or _EPOCH_UTC,
        reverse=reverse,
    )
    return sorted_with_ts + without_ts


def list_customer_risk_profiles(
    db: Session,
    *,
    search: str | None = None,
    risk_level: str | None = None,
    evidence_quality: str | None = None,
    data_sufficiency: str | None = None,
    confirmed_fraud_only: bool = False,
    open_alerts_only: bool = False,
    sort_by: str = "priority",
    sort_dir: str = "desc",
    limit: int = 20,
    offset: int = 0,
    reference_time: datetime | None = None,
) -> CustomerRiskListResponse:
    """List dynamically computed customer risk summaries with filtering, sorting, and pagination."""
    if limit < 1 or limit > 100:
        raise CustomerValidationError("limit must be between 1 and 100.")
    if offset < 0:
        raise CustomerValidationError("offset must be greater than or equal to 0.")

    norm_risk = _normalize_enum_filter(risk_level, VALID_CUSTOMER_RISK_LEVELS, "risk_level")
    norm_evidence = _normalize_enum_filter(
        evidence_quality,
        VALID_EVIDENCE_QUALITY_LEVELS,
        "evidence_quality",
    )
    norm_sufficiency = _normalize_enum_filter(
        data_sufficiency,
        VALID_DATA_SUFFICIENCY_LEVELS,
        "data_sufficiency",
    )
    norm_sort_by = _normalize_sort_param(sort_by, VALID_CUSTOMER_SORT_FIELDS, "sort_by")
    norm_sort_dir = _normalize_sort_param(sort_dir, VALID_SORT_DIRECTIONS, "sort_dir")

    aggregates = _load_customer_aggregates(
        db,
        search=search,
        reference_time=reference_time,
        include_detail_records=False,
    )
    summaries = [_build_summary_model(agg) for agg in aggregates]

    filtered: list[CustomerRiskSummary] = []
    for summary in summaries:
        if norm_risk is not None and summary.risk_level != norm_risk:
            continue
        if norm_evidence is not None and summary.evidence_quality != norm_evidence:
            continue
        if norm_sufficiency is not None and summary.data_sufficiency != norm_sufficiency:
            continue
        if confirmed_fraud_only and summary.investigation_summary.confirmed_fraud_count == 0:
            continue
        if open_alerts_only and summary.alert_summary.open_alerts_count == 0:
            continue
        filtered.append(summary)

    sorted_items = _sort_customer_summaries(
        filtered,
        sort_by=norm_sort_by,
        sort_dir=norm_sort_dir,
    )
    total = len(sorted_items)
    page_items = sorted_items[offset : offset + limit]

    return CustomerRiskListResponse(
        items=page_items,
        total=total,
        limit=limit,
        offset=offset,
    )


def get_customer_risk_profile(
    db: Session,
    customer_id: str,
    *,
    transaction_limit: int = 25,
    reference_time: datetime | None = None,
) -> CustomerRiskProfileDetail:
    """Retrieve one complete customer risk profile with breakdowns and linked records."""
    clean_id = customer_id.strip() if isinstance(customer_id, str) else ""
    if not clean_id:
        raise CustomerValidationError("customer_id cannot be empty.")
    if transaction_limit < 1 or transaction_limit > 100:
        raise CustomerValidationError("transaction_limit must be between 1 and 100.")

    existing = db.get(Customer, clean_id)
    if existing is None:
        raise CustomerNotFoundError("Customer not found.")

    aggregates = _load_customer_aggregates(
        db,
        customer_id=clean_id,
        reference_time=reference_time,
        include_detail_records=True,
        transaction_limit=transaction_limit,
    )
    if not aggregates:
        raise CustomerNotFoundError("Customer not found.")

    agg = aggregates[0]
    summary = _build_summary_model(agg)

    return CustomerRiskProfileDetail(
        **summary.model_dump(),
        top_categories=agg.top_categories,
        top_payment_methods=agg.top_payment_methods,
        recent_transactions=agg.recent_transactions,
        alerts=agg.alerts,
        investigations=agg.investigations,
    )
