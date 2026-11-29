from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.schemas.alert import AlertResponse
from backend.app.schemas.investigation import InvestigationOutcome

CustomerRiskLevel = Literal[
    "HIGH",
    "MEDIUM",
    "INCOMPLETE_EVIDENCE",
    "LOW",
    "UNKNOWN",
]
DataSufficiencyLevel = Literal[
    "NO_HISTORY",
    "SINGLE_TRANSACTION",
    "LIMITED_HISTORY",
    "MULTI_TRANSACTION_HISTORY",
]
EvidenceQualityLevel = Literal[
    "NO_EVIDENCE",
    "VERIFIED_OUTCOME",
    "UNREVIEWED_ALERTS",
    "CONFLICTING_OR_INCOMPLETE",
    "NO_ALERTS_OBSERVED",
]
InvestigationOutcomeConfidence = Literal["VERIFIED", "MIXED", "PENDING", "NONE"]
ProfileConfidenceLevel = Literal["MEDIUM", "LOW", "NONE"]
RiskFactorCategory = Literal[
    "CONFIRMED_FRAUD",
    "UNRESOLVED_SUSPICION",
    "INCOMPLETE_EVIDENCE",
    "MITIGATING",
    "CONTEXTUAL",
    "LIMITATION",
]

VALID_CUSTOMER_RISK_LEVELS: tuple[str, ...] = (
    "HIGH",
    "MEDIUM",
    "INCOMPLETE_EVIDENCE",
    "LOW",
    "UNKNOWN",
)
VALID_DATA_SUFFICIENCY_LEVELS: tuple[str, ...] = (
    "NO_HISTORY",
    "SINGLE_TRANSACTION",
    "LIMITED_HISTORY",
    "MULTI_TRANSACTION_HISTORY",
)
VALID_EVIDENCE_QUALITY_LEVELS: tuple[str, ...] = (
    "NO_EVIDENCE",
    "VERIFIED_OUTCOME",
    "UNREVIEWED_ALERTS",
    "CONFLICTING_OR_INCOMPLETE",
    "NO_ALERTS_OBSERVED",
)
VALID_CUSTOMER_SORT_FIELDS: tuple[str, ...] = (
    "priority",
    "total_transactions",
    "total_amount",
    "fraud_prediction_count",
    "last_transaction_at",
)
VALID_SORT_DIRECTIONS: tuple[str, ...] = ("asc", "desc")


class CustomerRiskFactor(BaseModel):
    """Structured explanation factor contributing to or qualifying a customer profile."""

    code: str
    category: RiskFactorCategory
    label: str
    detail: str


class CustomerTransactionSummary(BaseModel):
    """Aggregated transaction metrics for a customer."""

    total_transactions: int = Field(ge=0)
    total_amount: float = Field(ge=0.0)
    average_amount: float = Field(ge=0.0)
    min_amount: float | None = Field(default=None, ge=0.0)
    max_amount: float | None = Field(default=None, ge=0.0)
    max_to_avg_ratio: float | None = Field(default=None, ge=0.0)
    first_transaction_at: datetime | None = None
    last_transaction_at: datetime | None = None
    recent_24h_count: int = Field(default=0, ge=0)
    recent_7d_count: int = Field(default=0, ge=0)


class CustomerInvestigationSummary(BaseModel):
    """Summary of analyst investigation dispositions and confirmed fraud recency context."""

    confirmed_fraud_count: int = Field(default=0, ge=0)
    legitimate_cleared_count: int = Field(default=0, ge=0)
    active_investigations_count: int = Field(default=0, ge=0)
    legacy_closed_count: int = Field(default=0, ge=0)
    latest_confirmed_fraud_at: datetime | None = None
    latest_confirmed_fraud_resolved_at: datetime | None = None
    transactions_after_latest_confirmed_fraud: int = Field(default=0, ge=0)
    legitimate_clearances_after_latest_confirmed_fraud: int = Field(default=0, ge=0)


class CustomerAlertSummary(BaseModel):
    """Summary of alerts linked to a customer's transactions."""

    total_alerts: int = Field(default=0, ge=0)
    open_alerts_count: int = Field(default=0, ge=0)
    resolved_alerts_count: int = Field(default=0, ge=0)
    dismissed_alerts_count: int = Field(default=0, ge=0)
    ml_detected_alerts: int = Field(default=0, ge=0)
    high_behavioral_alerts: int = Field(default=0, ge=0)
    manual_alerts: int = Field(default=0, ge=0)


class CustomerIncompleteEvidenceSummary(BaseModel):
    """Counts of unverified, orphaned, or legacy records preventing definitive clearance."""

    legacy_closed_count: int = Field(default=0, ge=0)
    unalerted_ml_flag_count: int = Field(default=0, ge=0)
    orphan_alert_disposition_count: int = Field(default=0, ge=0)
    premature_outcome_metadata_count: int = Field(default=0, ge=0)


class CustomerMLHistory(BaseModel):
    """Informational binary ML flag history kept distinct from confirmed fraud."""

    total_ml_flagged_transactions: int = Field(default=0, ge=0)
    cleared_ml_flagged_transactions: int = Field(default=0, ge=0)
    uncleared_ml_flagged_transactions: int = Field(default=0, ge=0)
    ml_flag_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    probability_available: bool = False


class CustomerBehavioralIndicators(BaseModel):
    """Contextual customer-level device, location, and short-burst patterns."""

    distinct_devices: int = Field(default=0, ge=0)
    primary_device: str | None = None
    device_switch_count: int = Field(default=0, ge=0)
    distinct_locations: int = Field(default=0, ge=0)
    primary_location: str | None = None
    location_switch_count: int = Field(default=0, ge=0)
    rapid_burst_count: int = Field(default=0, ge=0)


class CustomerCategoryBreakdown(BaseModel):
    """Aggregated customer spend and flags by merchant category."""

    category: str
    transaction_count: int = Field(ge=0)
    total_amount: float = Field(ge=0.0)
    fraud_prediction_count: int = Field(ge=0)


class CustomerPaymentMethodBreakdown(BaseModel):
    """Aggregated customer transaction breakdown by payment method."""

    payment_method: str
    transaction_count: int = Field(ge=0)
    total_amount: float = Field(ge=0.0)


class CustomerTransactionItem(BaseModel):
    """Customer-scoped transaction view excluding counterparty destination balances."""

    model_config = ConfigDict(from_attributes=True)

    transaction_id: str
    amount: float
    merchant_category: str
    device_id: str
    location: str
    timestamp: datetime
    payment_method: str
    transaction_type: str
    fraud_prediction: int
    created_at: datetime
    alerts: list[AlertResponse] = Field(default_factory=list)


class CustomerInvestigationItem(BaseModel):
    """Investigation history record enriched with linked transaction and alert context."""

    investigation_id: int
    alert_id: int
    transaction_id: str
    alert_type: str
    alert_status: str
    assigned_to: str | None
    status: str
    outcome: InvestigationOutcome | None = None
    notes_count: int = Field(default=0, ge=0)
    findings: str | None = None
    created_at: datetime
    updated_at: datetime


class CustomerRiskSummary(BaseModel):
    """Evidence-based customer risk classification summary for directory views."""

    customer_id: str
    created_at: datetime
    risk_level: CustomerRiskLevel
    assessment_summary: str
    data_sufficiency: DataSufficiencyLevel
    evidence_quality: EvidenceQualityLevel
    investigation_outcome_confidence: InvestigationOutcomeConfidence
    profile_confidence: ProfileConfidenceLevel
    profile_confidence_note: str
    calibration_status: str
    transaction_summary: CustomerTransactionSummary
    investigation_summary: CustomerInvestigationSummary
    alert_summary: CustomerAlertSummary
    incomplete_evidence_summary: CustomerIncompleteEvidenceSummary
    ml_history: CustomerMLHistory
    behavioral_indicators: CustomerBehavioralIndicators
    risk_factors: list[CustomerRiskFactor] = Field(default_factory=list)


class CustomerRiskProfileDetail(CustomerRiskSummary):
    """Full customer risk profile including breakdowns, alerts, investigations, and recent transactions."""

    top_categories: list[CustomerCategoryBreakdown] = Field(default_factory=list)
    top_payment_methods: list[CustomerPaymentMethodBreakdown] = Field(default_factory=list)
    recent_transactions: list[CustomerTransactionItem] = Field(default_factory=list)
    alerts: list[AlertResponse] = Field(default_factory=list)
    investigations: list[CustomerInvestigationItem] = Field(default_factory=list)


class CustomerRiskListResponse(BaseModel):
    """Paginated response wrapper for customer risk profile directory queries."""

    items: list[CustomerRiskSummary]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
