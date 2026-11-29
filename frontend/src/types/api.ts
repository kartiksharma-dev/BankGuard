export interface TransactionItem {
  transaction_id: string;
  customer_id: string;
  amount: number;
  merchant_category: string;
  device_id: string;
  location: string;
  timestamp: string;
  payment_method: string;
  transaction_type: string;
  fraud_prediction: number; // 0: Legitimate, 1: Fraud
  created_at: string;
}

export interface TransactionsResponse {
  items: TransactionItem[];
  limit: number;
  offset: number;
  returned: number;
}

export interface AlertItem {
  alert_id: number;
  transaction_id: string;
  alert_type: string;
  status: 'OPEN' | 'RESOLVED' | 'DISMISSED' | string;
  created_at: string;
}

export interface AlertCreatePayload {
  transaction_id: string;
  alert_type: string;
}

export type InvestigationStatus = 'OPEN' | 'IN_PROGRESS' | 'RESOLVED';
export type InvestigationStatusRead = InvestigationStatus | 'CLOSED' | string;
export type InvestigationOutcome = 'CONFIRMED_FRAUD' | 'LEGITIMATE';

export interface InvestigationNote {
  timestamp: string | null;
  author: string | null;
  content: string;
}

export interface LinkedTransactionSummary {
  transaction_id: string;
  customer_id: string;
  amount: number;
  merchant_category: string;
  device_id: string;
  location: string;
  timestamp: string;
  payment_method: string;
  transaction_type: string;
  fraud_prediction: number;
}

export interface LinkedAlertSummary {
  alert_id: number;
  transaction_id: string;
  alert_type: string;
  status: string;
  created_at: string;
  transaction: LinkedTransactionSummary | null;
}

export interface InvestigationItem {
  investigation_id: number;
  alert_id: number;
  assigned_to: string | null;
  status: InvestigationStatusRead;
  findings: string | null;
  outcome: InvestigationOutcome | null;
  notes: InvestigationNote[];
  created_at: string;
  updated_at: string;
  alert: LinkedAlertSummary | null;
}

export interface InvestigationCreatePayload {
  alert_id: number;
  assigned_to?: string | null;
  initial_note?: string | null;
}

export interface InvestigationUpdatePayload {
  assigned_to?: string | null;
  status?: string | null;
  findings?: string | null;
  note?: string | null;
  outcome?: InvestigationOutcome | null;
}

export interface InvestigationAssignPayload {
  assigned_to: string | null;
  note?: string | null;
  author?: string | null;
}

export interface InvestigationStartPayload {
  assigned_to?: string | null;
  note?: string | null;
}

export interface InvestigationNotePayload {
  note: string;
  author?: string | null;
}

export interface InvestigationResolvePayload {
  outcome: InvestigationOutcome;
  findings?: string | null;
  assigned_to?: string | null;
  author?: string | null;
}

export interface DashboardStats {
  total_transactions: number;
  fraud_detected: number;
  high_risk_transactions: number;
  open_alerts: number;
  investigations_in_progress: number;
  fraud_rate: number;
}

export interface ChartVolumePoint {
  date: string;
  total: number;
  fraud: number;
}

export interface ChartCategoryPoint {
  category: string;
  total: number;
  fraud: number;
}

export interface ChartLocationPoint {
  location: string;
  total: number;
  fraud: number;
}

export interface ChartRiskPoint {
  name: string;
  value: number;
  color: string;
}

export interface DashboardChartsData {
  volume_by_date: ChartVolumePoint[];
  category_distribution: ChartCategoryPoint[];
  location_distribution: ChartLocationPoint[];
  risk_distribution: ChartRiskPoint[];
}

export interface HealthResponse {
  status: string;
  application?: string;
  version?: string;
}

export interface RiskAssessmentData {
  model_prediction: number;
  behavioral_risk_score?: number;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH';
  recommended_action: 'ALLOW' | 'REVIEW';
}

export interface WebSocketTransactionPayload {
  transaction: TransactionItem;
  risk_assessment: RiskAssessmentData;
  alert: AlertItem | null;
}

export interface WebSocketAlertPayload {
  alert: AlertItem;
}

export interface WebSocketTransactionEvent {
  type: 'TRANSACTION_PROCESSED' | 'ALERT_CREATED' | 'CONNECTION_ESTABLISHED' | 'PONG';
  timestamp?: string;
  message?: string;
  data?: WebSocketTransactionPayload | WebSocketAlertPayload | any;
}

export interface SimulationStatusResponse {
  is_running: boolean;
  generation_interval: number;
  rate_per_second: number;
  scenario: string;
  total_generated: number;
  total_successful: number;
  total_failed: number;
  total_fraud: number;
  total_alerts: number;
  connected_clients: number;
  last_error: string | null;
  started_at: string | null;
  stopped_at: string | null;
}

export interface SimulationStartPayload {
  rate_per_second?: number;
  scenario?: string;
}

// Phase 10: Customer Risk Profile Types
export type CustomerRiskLevel =
  | 'HIGH'
  | 'MEDIUM'
  | 'INCOMPLETE_EVIDENCE'
  | 'LOW'
  | 'UNKNOWN';

export type DataSufficiencyLevel =
  | 'NO_HISTORY'
  | 'SINGLE_TRANSACTION'
  | 'LIMITED_HISTORY'
  | 'MULTI_TRANSACTION_HISTORY';

export type EvidenceQualityLevel =
  | 'NO_EVIDENCE'
  | 'VERIFIED_OUTCOME'
  | 'UNREVIEWED_ALERTS'
  | 'CONFLICTING_OR_INCOMPLETE'
  | 'NO_ALERTS_OBSERVED';

export type InvestigationOutcomeConfidence =
  | 'VERIFIED'
  | 'MIXED'
  | 'PENDING'
  | 'NONE';

export type ProfileConfidenceLevel = 'MEDIUM' | 'LOW' | 'NONE';

export type RiskFactorCategory =
  | 'CONFIRMED_FRAUD'
  | 'UNRESOLVED_SUSPICION'
  | 'INCOMPLETE_EVIDENCE'
  | 'MITIGATING'
  | 'CONTEXTUAL'
  | 'LIMITATION';

export type CustomerSortField =
  | 'priority'
  | 'total_transactions'
  | 'total_amount'
  | 'fraud_prediction_count'
  | 'last_transaction_at';

export type SortDirection = 'asc' | 'desc';

export interface CustomerRiskFactor {
  code: string;
  category: RiskFactorCategory;
  label: string;
  detail: string;
}

export interface CustomerTransactionSummary {
  total_transactions: number;
  total_amount: number;
  average_amount: number;
  min_amount: number | null;
  max_amount: number | null;
  max_to_avg_ratio: number | null;
  first_transaction_at: string | null;
  last_transaction_at: string | null;
  recent_24h_count: number;
  recent_7d_count: number;
}

export interface CustomerInvestigationSummary {
  confirmed_fraud_count: number;
  legitimate_cleared_count: number;
  active_investigations_count: number;
  legacy_closed_count: number;
  latest_confirmed_fraud_at: string | null;
  latest_confirmed_fraud_resolved_at: string | null;
  transactions_after_latest_confirmed_fraud: number;
  legitimate_clearances_after_latest_confirmed_fraud: number;
}

export interface CustomerAlertSummary {
  total_alerts: number;
  open_alerts_count: number;
  resolved_alerts_count: number;
  dismissed_alerts_count: number;
  ml_detected_alerts: number;
  high_behavioral_alerts: number;
  manual_alerts: number;
}

export interface CustomerIncompleteEvidenceSummary {
  legacy_closed_count: number;
  unalerted_ml_flag_count: number;
  orphan_alert_disposition_count: number;
  premature_outcome_metadata_count: number;
}

export interface CustomerMLHistory {
  total_ml_flagged_transactions: number;
  cleared_ml_flagged_transactions: number;
  uncleared_ml_flagged_transactions: number;
  ml_flag_rate: number;
  probability_available: boolean;
}

export interface CustomerBehavioralIndicators {
  distinct_devices: number;
  primary_device: string | null;
  device_switch_count: number;
  distinct_locations: number;
  primary_location: string | null;
  location_switch_count: number;
  rapid_burst_count: number;
}

export interface CustomerCategoryBreakdown {
  category: string;
  transaction_count: number;
  total_amount: number;
  fraud_prediction_count: number;
}

export interface CustomerPaymentMethodBreakdown {
  payment_method: string;
  transaction_count: number;
  total_amount: number;
}

export interface CustomerTransactionItem {
  transaction_id: string;
  amount: number;
  merchant_category: string;
  device_id: string;
  location: string;
  timestamp: string;
  payment_method: string;
  transaction_type: string;
  fraud_prediction: number;
  created_at: string;
  alerts: AlertItem[];
}

export interface CustomerInvestigationItem {
  investigation_id: number;
  alert_id: number;
  transaction_id: string;
  alert_type: string;
  alert_status: string;
  assigned_to: string | null;
  status: InvestigationStatusRead;
  outcome: InvestigationOutcome | null;
  notes_count: number;
  findings: string | null;
  created_at: string;
  updated_at: string;
}

export interface CustomerRiskSummary {
  customer_id: string;
  created_at: string;
  risk_level: CustomerRiskLevel;
  assessment_summary: string;
  data_sufficiency: DataSufficiencyLevel;
  evidence_quality: EvidenceQualityLevel;
  investigation_outcome_confidence: InvestigationOutcomeConfidence;
  profile_confidence: ProfileConfidenceLevel;
  profile_confidence_note: string;
  calibration_status: string;
  transaction_summary: CustomerTransactionSummary;
  investigation_summary: CustomerInvestigationSummary;
  alert_summary: CustomerAlertSummary;
  incomplete_evidence_summary: CustomerIncompleteEvidenceSummary;
  ml_history: CustomerMLHistory;
  behavioral_indicators: CustomerBehavioralIndicators;
  risk_factors: CustomerRiskFactor[];
}

export interface CustomerRiskProfileDetail extends CustomerRiskSummary {
  top_categories: CustomerCategoryBreakdown[];
  top_payment_methods: CustomerPaymentMethodBreakdown[];
  recent_transactions: CustomerTransactionItem[];
  alerts: AlertItem[];
  investigations: CustomerInvestigationItem[];
}

export interface CustomerRiskListResponse {
  items: CustomerRiskSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface CustomerRiskListParams {
  search?: string;
  risk_level?: CustomerRiskLevel;
  evidence_quality?: EvidenceQualityLevel;
  data_sufficiency?: DataSufficiencyLevel;
  confirmed_fraud_only?: boolean;
  open_alerts_only?: boolean;
  sort_by?: CustomerSortField;
  sort_dir?: SortDirection;
  limit?: number;
  offset?: number;
}
