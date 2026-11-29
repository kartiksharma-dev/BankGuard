import React from 'react';
import {
  AlertTriangle,
  HelpCircle,
  MinusCircle,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react';
import { Badge, BadgeVariant } from '../common/Badge';
import {
  CustomerRiskLevel,
  DataSufficiencyLevel,
  EvidenceQualityLevel,
  InvestigationOutcomeConfidence,
  ProfileConfidenceLevel,
  RiskFactorCategory,
} from '../../types/api';

interface BadgeSpec {
  label: string;
  variant: BadgeVariant;
}

const RISK_LEVEL_SPECS: Record<CustomerRiskLevel, BadgeSpec> = {
  HIGH: { label: 'HIGH', variant: 'danger' },
  MEDIUM: { label: 'MEDIUM', variant: 'warning' },
  INCOMPLETE_EVIDENCE: { label: 'INCOMPLETE EVIDENCE', variant: 'purple' },
  LOW: { label: 'LOW', variant: 'success' },
  UNKNOWN: { label: 'UNKNOWN', variant: 'neutral' },
};

const DATA_SUFFICIENCY_SPECS: Record<DataSufficiencyLevel, BadgeSpec> = {
  MULTI_TRANSACTION_HISTORY: { label: 'Multi-Tx History', variant: 'info' },
  LIMITED_HISTORY: { label: 'Limited History', variant: 'warning' },
  SINGLE_TRANSACTION: { label: 'Single Transaction', variant: 'warning' },
  NO_HISTORY: { label: 'No History', variant: 'neutral' },
};

const EVIDENCE_QUALITY_SPECS: Record<EvidenceQualityLevel, BadgeSpec> = {
  VERIFIED_OUTCOME: { label: 'Verified Outcome', variant: 'success' },
  UNREVIEWED_ALERTS: { label: 'Unreviewed Alerts', variant: 'warning' },
  CONFLICTING_OR_INCOMPLETE: { label: 'Conflicting / Incomplete', variant: 'purple' },
  NO_ALERTS_OBSERVED: { label: 'No Alerts Observed', variant: 'info' },
  NO_EVIDENCE: { label: 'No Evidence', variant: 'neutral' },
};

const OUTCOME_CONFIDENCE_SPECS: Record<InvestigationOutcomeConfidence, BadgeSpec> = {
  VERIFIED: { label: 'VERIFIED', variant: 'success' },
  MIXED: { label: 'MIXED', variant: 'purple' },
  PENDING: { label: 'PENDING', variant: 'warning' },
  NONE: { label: 'NONE', variant: 'neutral' },
};

const PROFILE_CONFIDENCE_SPECS: Record<ProfileConfidenceLevel, BadgeSpec> = {
  MEDIUM: { label: 'MEDIUM (Capped)', variant: 'info' },
  LOW: { label: 'LOW', variant: 'warning' },
  NONE: { label: 'NONE', variant: 'neutral' },
};

const RISK_FACTOR_SPECS: Record<RiskFactorCategory, BadgeSpec> = {
  CONFIRMED_FRAUD: { label: 'Confirmed Fraud', variant: 'danger' },
  UNRESOLVED_SUSPICION: { label: 'Unresolved', variant: 'warning' },
  INCOMPLETE_EVIDENCE: { label: 'Incomplete Evidence', variant: 'purple' },
  MITIGATING: { label: 'Mitigating', variant: 'success' },
  CONTEXTUAL: { label: 'Contextual', variant: 'info' },
  LIMITATION: { label: 'Limitation', variant: 'neutral' },
};

function renderMappedBadge<T extends string>(
  value: T,
  specs: Record<T, BadgeSpec>,
  size: 'sm' | 'md' = 'sm',
  icon?: React.ReactNode
): React.ReactElement {
  const spec = specs[value] ?? { label: String(value), variant: 'neutral' as BadgeVariant };
  return (
    <Badge variant={spec.variant} size={size}>
      {icon}
      {spec.label}
    </Badge>
  );
}

export const CustomerRiskBadge: React.FC<{
  level: CustomerRiskLevel;
  size?: 'sm' | 'md';
}> = ({ level, size = 'sm' }) => {
  const icons: Record<CustomerRiskLevel, React.ReactNode> = {
    HIGH: <ShieldAlert className="w-3 h-3" />,
    MEDIUM: <AlertTriangle className="w-3 h-3" />,
    INCOMPLETE_EVIDENCE: <HelpCircle className="w-3 h-3" />,
    LOW: <ShieldCheck className="w-3 h-3" />,
    UNKNOWN: <MinusCircle className="w-3 h-3" />,
  };
  return renderMappedBadge(level, RISK_LEVEL_SPECS, size, icons[level]);
};

export const DataSufficiencyBadge: React.FC<{
  level: DataSufficiencyLevel;
  size?: 'sm' | 'md';
}> = ({ level, size = 'sm' }) =>
  renderMappedBadge(level, DATA_SUFFICIENCY_SPECS, size);

export const EvidenceQualityBadge: React.FC<{
  level: EvidenceQualityLevel;
  size?: 'sm' | 'md';
}> = ({ level, size = 'sm' }) =>
  renderMappedBadge(level, EVIDENCE_QUALITY_SPECS, size);

export const OutcomeConfidenceBadge: React.FC<{
  confidence: InvestigationOutcomeConfidence;
  size?: 'sm' | 'md';
}> = ({ confidence, size = 'sm' }) =>
  renderMappedBadge(confidence, OUTCOME_CONFIDENCE_SPECS, size);

export const ProfileConfidenceBadge: React.FC<{
  confidence: ProfileConfidenceLevel;
  size?: 'sm' | 'md';
}> = ({ confidence, size = 'sm' }) =>
  renderMappedBadge(confidence, PROFILE_CONFIDENCE_SPECS, size);

export const RiskFactorCategoryBadge: React.FC<{
  category: RiskFactorCategory;
  size?: 'sm' | 'md';
}> = ({ category, size = 'sm' }) =>
  renderMappedBadge(category, RISK_FACTOR_SPECS, size);
