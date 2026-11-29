import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  ArrowLeft,
  BellRing,
  Calendar,
  Cpu,
  CreditCard,
  FileSearch,
  FolderOpen,
  IndianRupee,
  Info,
  Layers,
  MapPin,
  RefreshCw,
  ShieldAlert,
  Smartphone,
  UserX,
} from 'lucide-react';
import { api, ApiError } from '../services/apiClient';
import { AlertItem, CustomerRiskProfileDetail } from '../types/api';
import { formatCurrencyINR } from '../utils/formatters';
import { Badge } from '../components/common/Badge';
import { EmptyState } from '../components/common/EmptyState';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { StatCard } from '../components/common/StatCard';
import {
  CustomerRiskBadge,
  DataSufficiencyBadge,
  EvidenceQualityBadge,
  OutcomeConfidenceBadge,
  ProfileConfidenceBadge,
  RiskFactorCategoryBadge,
} from '../components/customers/CustomerBadges';
import {
  InvestigationOutcomeBadge,
  InvestigationStatusBadge,
} from '../components/investigations/InvestigationBadges';

function renderAlertStatusBadge(status: string): React.ReactElement {
  const normalized = (status || '').toUpperCase();
  if (normalized === 'OPEN') {
    return (
      <Badge variant="warning" size="sm">
        OPEN
      </Badge>
    );
  }
  if (normalized === 'RESOLVED') {
    return (
      <Badge variant="success" size="sm">
        RESOLVED
      </Badge>
    );
  }
  if (normalized === 'DISMISSED') {
    return (
      <Badge variant="neutral" size="sm">
        DISMISSED
      </Badge>
    );
  }
  return (
    <Badge variant="neutral" size="sm">
      {status}
    </Badge>
  );
}

export const CustomerProfilePage: React.FC = () => {
  const { customerId = '' } = useParams<{ customerId: string }>();
  const navigate = useNavigate();

  const [transactionLimit, setTransactionLimit] = useState<number>(25);
  const [profile, setProfile] = useState<CustomerRiskProfileDetail | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState<boolean>(false);

  const requestSeqRef = useRef<number>(0);

  const fetchProfile = useCallback(async () => {
    const reqId = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    setNotFound(false);

    if (!customerId.trim()) {
      setNotFound(false);
      setProfile(null);
      setError('Customer ID cannot be empty.');
      setLoading(false);
      return;
    }

    try {
      const res = await api.getCustomerProfile(customerId, transactionLimit);
      if (requestSeqRef.current !== reqId) return;
      setProfile(res);
    } catch (err: unknown) {
      if (requestSeqRef.current !== reqId) return;
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
        setProfile(null);
      } else {
        const msg =
          err instanceof Error ? err.message : 'Failed to load customer risk profile.';
        setError(msg);
      }
    } finally {
      if (requestSeqRef.current === reqId) {
        setLoading(false);
      }
    }
  }, [customerId, transactionLimit]);

  useEffect(() => {
    fetchProfile();
  }, [fetchProfile]);

  if (loading && !profile) {
    return (
      <div className="space-y-6">
        <Link
          to="/customers"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-emerald-400 transition-colors"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Customer Directory
        </Link>
        <div className="bg-slate-900/70 border border-slate-800/80 rounded-xl">
          <LoadingSpinner label={`Loading profile for ${customerId}...`} />
        </div>
      </div>
    );
  }

  if (notFound) {
    return (
      <div className="space-y-6">
        <Link
          to="/customers"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-emerald-400 transition-colors"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Customer Directory
        </Link>
        <EmptyState
          icon={<UserX className="w-6 h-6 text-slate-500" />}
          title="Customer not found"
          description={`No customer record exists with ID "${customerId}".`}
          actionText="Return to Customer Directory"
          onAction={() => navigate('/customers')}
        />
      </div>
    );
  }

  if (error && !profile) {
    return (
      <div className="space-y-6">
        <Link
          to="/customers"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-emerald-400 transition-colors"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Customer Directory
        </Link>
        <ErrorMessage
          title="Unable to Load Customer Profile"
          message={error}
          onRetry={fetchProfile}
        />
      </div>
    );
  }

  if (!profile) {
    return null;
  }

  const {
    transaction_summary: txSummary,
    investigation_summary: invSummary,
    alert_summary: alertSummary,
    incomplete_evidence_summary: incompleteSummary,
    ml_history: mlHistory,
    behavioral_indicators: behavioral,
  } = profile;

  const totalIncompleteGaps =
    incompleteSummary.legacy_closed_count +
    incompleteSummary.unalerted_ml_flag_count +
    incompleteSummary.orphan_alert_disposition_count +
    incompleteSummary.premature_outcome_metadata_count;

  const fraudCardSubtitle =
    invSummary.confirmed_fraud_count > 0
      ? `${invSummary.transactions_after_latest_confirmed_fraud} TX & ${invSummary.legitimate_clearances_after_latest_confirmed_fraud} clearance(s) since latest`
      : `${invSummary.legitimate_cleared_count} case(s) cleared LEGITIMATE`;

  return (
    <div className="space-y-6">
      {/* Top Breadcrumb & Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div className="space-y-1.5">
          <Link
            to="/customers"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-emerald-400 transition-colors"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Back to Customer Directory
          </Link>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-bold tracking-tight text-white font-mono">
              {profile.customer_id}
            </h1>
            <CustomerRiskBadge level={profile.risk_level} size="md" />
          </div>
          <p className="text-xs text-slate-400">
            Customer record created: {new Date(profile.created_at).toLocaleString()}
            {txSummary.first_transaction_at && (
              <>
                {' '}
                • First TX: {new Date(txSummary.first_transaction_at).toLocaleDateString()}
              </>
            )}
            {txSummary.last_transaction_at && (
              <>
                {' '}
                • Latest TX: {new Date(txSummary.last_transaction_at).toLocaleString()}
              </>
            )}
          </p>
        </div>

        <button
          type="button"
          onClick={fetchProfile}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium bg-slate-900 hover:bg-slate-800 text-slate-200 border border-slate-800 disabled:opacity-50 self-start sm:self-auto"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh Profile
        </button>
      </div>

      {/* Refresh Error Banner if stale profile exists */}
      {error && (
        <ErrorMessage
          title="Profile Refresh Failed"
          message={error}
          onRetry={fetchProfile}
        />
      )}

      {/* Calibration & Confidence Cap Warning */}
      <div className="p-4 rounded-xl bg-amber-950/25 border border-amber-800/50 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
          <div className="text-xs space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-amber-200">
                Provisional Phase 10 Risk Governance
              </span>
              <span className="px-2 py-0.5 rounded bg-amber-950/70 border border-amber-800/70 font-mono text-[10px] text-amber-300">
                {profile.calibration_status}
              </span>
            </div>
            <p className="text-amber-100/80">{profile.profile_confidence_note}</p>
          </div>
        </div>
        <div className="shrink-0">
          <ProfileConfidenceBadge confidence={profile.profile_confidence} size="md" />
        </div>
      </div>

      {/* Overview KPI Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard
          title="Transactions"
          value={txSummary.total_transactions.toLocaleString()}
          subtitle={`24h: ${txSummary.recent_24h_count} • 7d: ${txSummary.recent_7d_count}`}
          definition="Exact transaction count computed directly from customer transactions without alert join duplication."
          icon={<CreditCard className="w-5 h-5 text-emerald-400" />}
          loading={loading}
        />
        <StatCard
          title="Total Spend"
          value={formatCurrencyINR(txSummary.total_amount)}
          subtitle={`Avg ${formatCurrencyINR(txSummary.average_amount)}${
            txSummary.max_to_avg_ratio !== null
              ? ` • Max/Avg ${txSummary.max_to_avg_ratio.toFixed(2)}x`
              : ''
          }`}
          definition="Customer monetary aggregates computed independently from alert counts."
          icon={<IndianRupee className="w-5 h-5 text-sky-400" />}
          loading={loading}
        />
        <StatCard
          title="Confirmed Fraud"
          value={invSummary.confirmed_fraud_count}
          subtitle={fraudCardSubtitle}
          definition="Investigations resolved with verified CONFIRMED_FRAUD outcome. Historical incidents remain HIGH while surfacing post-incident activity."
          icon={<ShieldAlert className="w-5 h-5" />}
          variant={invSummary.confirmed_fraud_count > 0 ? 'danger' : 'default'}
          loading={loading}
        />
        <StatCard
          title="Open Alerts"
          value={alertSummary.open_alerts_count}
          subtitle={`${invSummary.active_investigations_count} active case(s) • ${alertSummary.total_alerts} total alert(s)`}
          definition="Unresolved alerts awaiting analyst disposition (not counted as confirmed fraud)."
          icon={<BellRing className="w-5 h-5" />}
          variant={alertSummary.open_alerts_count > 0 ? 'warning' : 'default'}
          loading={loading}
        />
      </div>

      {/* Assessment Summary & Epistemological Matrix */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 p-5 bg-slate-900/70 border border-slate-800/80 rounded-xl space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold text-white">
              Risk Assessment Summary
            </h2>
            <CustomerRiskBadge level={profile.risk_level} size="md" />
          </div>

          <p className="text-sm text-slate-200 leading-relaxed bg-slate-950/60 border border-slate-800/80 rounded-lg p-3.5">
            {profile.assessment_summary}
          </p>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1.5">
              <p className="text-[11px] uppercase tracking-wider text-slate-400 font-medium">
                Evidence Quality
              </p>
              <EvidenceQualityBadge level={profile.evidence_quality} />
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1.5">
              <p className="text-[11px] uppercase tracking-wider text-slate-400 font-medium">
                Data Sufficiency
              </p>
              <DataSufficiencyBadge level={profile.data_sufficiency} />
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1.5">
              <p className="text-[11px] uppercase tracking-wider text-slate-400 font-medium">
                Investigation Confidence
              </p>
              <OutcomeConfidenceBadge confidence={profile.investigation_outcome_confidence} />
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1.5">
              <p className="text-[11px] uppercase tracking-wider text-slate-400 font-medium">
                Profile Confidence
              </p>
              <ProfileConfidenceBadge confidence={profile.profile_confidence} />
            </div>
          </div>

          {invSummary.confirmed_fraud_count > 0 && invSummary.latest_confirmed_fraud_at && (
            <div className="p-3 rounded-lg bg-rose-950/20 border border-rose-900/40 text-xs text-rose-200 space-y-1">
              <p className="font-semibold text-rose-300">
                Historical Confirmed Fraud Context
              </p>
              <p>
                Latest confirmed fraud TX:{' '}
                <span className="font-mono">
                  {new Date(invSummary.latest_confirmed_fraud_at).toLocaleString()}
                </span>
                {invSummary.latest_confirmed_fraud_resolved_at && (
                  <>
                    {' '}
                    • Resolved:{' '}
                    <span className="font-mono">
                      {new Date(
                        invSummary.latest_confirmed_fraud_resolved_at
                      ).toLocaleString()}
                    </span>
                  </>
                )}
              </p>
              <p className="text-rose-200/80">
                Subsequent transactions: {invSummary.transactions_after_latest_confirmed_fraud}{' '}
                • Subsequent LEGITIMATE clearances:{' '}
                {invSummary.legitimate_clearances_after_latest_confirmed_fraud}
              </p>
            </div>
          )}

          {totalIncompleteGaps > 0 && (
            <div className="p-3 rounded-lg bg-violet-950/25 border border-violet-800/50 text-xs text-violet-200 space-y-1.5">
              <p className="font-semibold text-violet-300">
                Incomplete / Unverified Evidence Gaps ({totalIncompleteGaps})
              </p>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
                <div>
                  <span className="text-violet-300/70">Un-alerted ML flags:</span>{' '}
                  <strong>{incompleteSummary.unalerted_ml_flag_count}</strong>
                </div>
                <div>
                  <span className="text-violet-300/70">Legacy CLOSED cases:</span>{' '}
                  <strong>{incompleteSummary.legacy_closed_count}</strong>
                </div>
                <div>
                  <span className="text-violet-300/70">Orphan alert disp.:</span>{' '}
                  <strong>{incompleteSummary.orphan_alert_disposition_count}</strong>
                </div>
                <div>
                  <span className="text-violet-300/70">Premature outcomes:</span>{' '}
                  <strong>{incompleteSummary.premature_outcome_metadata_count}</strong>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Risk Factors */}
        <div className="p-5 bg-slate-900/70 border border-slate-800/80 rounded-xl space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-white">Risk Factors</h2>
            <span className="text-xs text-slate-400">
              {profile.risk_factors.length} factor(s)
            </span>
          </div>
          {profile.risk_factors.length === 0 ? (
            <EmptyState
              title="No risk factors"
              description="No explanatory factors were recorded for this customer."
            />
          ) : (
            <div className="space-y-2.5 max-h-[380px] overflow-y-auto pr-1">
              {profile.risk_factors.map((factor) => (
                <div
                  key={factor.code}
                  className="p-3 rounded-lg bg-slate-950/70 border border-slate-800/80 space-y-1.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <RiskFactorCategoryBadge category={factor.category} />
                    <span className="text-[10px] font-mono text-slate-500">
                      {factor.code}
                    </span>
                  </div>
                  <p className="text-xs font-semibold text-slate-100">{factor.label}</p>
                  <p className="text-xs text-slate-400 leading-relaxed">{factor.detail}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* ML Flag History & Behavioral Context */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* ML History */}
        <div className="p-5 bg-slate-900/70 border border-slate-800/80 rounded-xl space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <Cpu className="w-4 h-4 text-sky-400" />
              ML Prediction History
            </h2>
            <Badge variant="neutral" size="sm">
              {mlHistory.probability_available ? 'Probabilities Available' : 'Binary Only (0/1)'}
            </Badge>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70">
              <p className="text-[11px] text-slate-400">Flagged TXs</p>
              <p className="text-lg font-semibold text-white mt-0.5">
                {mlHistory.total_ml_flagged_transactions}
              </p>
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70">
              <p className="text-[11px] text-slate-400">Cleared (Legit)</p>
              <p className="text-lg font-semibold text-emerald-400 mt-0.5">
                {mlHistory.cleared_ml_flagged_transactions}
              </p>
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70">
              <p className="text-[11px] text-slate-400">Un-cleared</p>
              <p className="text-lg font-semibold text-amber-300 mt-0.5">
                {mlHistory.uncleared_ml_flagged_transactions}
              </p>
            </div>
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70">
              <p className="text-[11px] text-slate-400">Flag Rate</p>
              <p className="text-lg font-semibold text-slate-100 mt-0.5">
                {(mlHistory.ml_flag_rate * 100).toFixed(1)}%
              </p>
            </div>
          </div>

          <div className="p-3 rounded-lg bg-slate-950/50 border border-slate-800/70 flex items-start gap-2.5 text-xs text-slate-400">
            <Info className="w-4 h-4 text-sky-400 shrink-0 mt-0.5" />
            <span>
              Persisted XGBoost outputs store binary flags only (`fraud_prediction = 0 | 1`).
              Model flags provide triage signal history and are kept distinct from analyst-verified{' '}
              <strong className="text-slate-300">CONFIRMED_FRAUD</strong>.
            </span>
          </div>

          {/* Spend & Amount Bounds */}
          <div className="grid grid-cols-2 gap-3 pt-1 text-xs">
            <div className="p-2.5 rounded-lg bg-slate-950/60 border border-slate-800/70 flex justify-between">
              <span className="text-slate-400">Min TX Amount</span>
              <span className="font-medium text-slate-200">
                {txSummary.min_amount !== null ? formatCurrencyINR(txSummary.min_amount) : '—'}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/60 border border-slate-800/70 flex justify-between">
              <span className="text-slate-400">Max TX Amount</span>
              <span className="font-medium text-slate-200">
                {txSummary.max_amount !== null ? formatCurrencyINR(txSummary.max_amount) : '—'}
              </span>
            </div>
          </div>
        </div>

        {/* Behavioral Indicators & Breakdowns */}
        <div className="p-5 bg-slate-900/70 border border-slate-800/80 rounded-xl space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <Activity className="w-4 h-4 text-emerald-400" />
              Behavioral Context &amp; Breakdowns
            </h2>
            <span className="text-[11px] text-slate-400">Contextual Signals Only</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1">
              <p className="text-slate-400 flex items-center gap-1">
                <Smartphone className="w-3.5 h-3.5 text-slate-500" />
                Devices ({behavioral.distinct_devices})
              </p>
              <p className="text-slate-200 font-mono truncate">
                {behavioral.primary_device || '—'}
              </p>
              <p className="text-[11px] text-slate-500">
                {behavioral.device_switch_count} switch(es)
              </p>
            </div>

            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1">
              <p className="text-slate-400 flex items-center gap-1">
                <MapPin className="w-3.5 h-3.5 text-slate-500" />
                Locations ({behavioral.distinct_locations})
              </p>
              <p className="text-slate-200 truncate">
                {behavioral.primary_location || '—'}
              </p>
              <p className="text-[11px] text-slate-500">
                {behavioral.location_switch_count} switch(es)
              </p>
            </div>

            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-1">
              <p className="text-slate-400 flex items-center gap-1">
                <Layers className="w-3.5 h-3.5 text-slate-500" />
                Rapid Bursts
              </p>
              <p className="text-lg font-semibold text-slate-100">
                {behavioral.rapid_burst_count}
              </p>
              <p className="text-[11px] text-slate-500">&ge;3 TX in 5 min (provisional)</p>
            </div>
          </div>

          {/* Categories & Payment Methods */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-2">
              <p className="font-semibold text-slate-300">Top Categories</p>
              {profile.top_categories.length === 0 ? (
                <p className="text-slate-500 italic">No category history.</p>
              ) : (
                <ul className="space-y-1.5">
                  {profile.top_categories.slice(0, 4).map((cat) => (
                    <li
                      key={cat.category}
                      className="flex items-center justify-between gap-2 text-slate-300"
                    >
                      <span className="capitalize truncate">
                        {cat.category}{' '}
                        <span className="text-slate-500">({cat.transaction_count})</span>
                      </span>
                      <span className="font-medium text-slate-200 whitespace-nowrap">
                        {formatCurrencyINR(cat.total_amount)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="p-3 rounded-lg bg-slate-950/60 border border-slate-800/70 space-y-2">
              <p className="font-semibold text-slate-300">Payment Methods</p>
              {profile.top_payment_methods.length === 0 ? (
                <p className="text-slate-500 italic">No payment method history.</p>
              ) : (
                <ul className="space-y-1.5">
                  {profile.top_payment_methods.slice(0, 4).map((pm) => (
                    <li
                      key={pm.payment_method}
                      className="flex items-center justify-between gap-2 text-slate-300"
                    >
                      <span className="truncate">
                        {pm.payment_method}{' '}
                        <span className="text-slate-500">({pm.transaction_count})</span>
                      </span>
                      <span className="font-medium text-slate-200 whitespace-nowrap">
                        {formatCurrencyINR(pm.total_amount)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Investigation History */}
      <div className="bg-slate-900/70 border border-slate-800/80 rounded-xl overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800/80 flex items-center justify-between">
          <div>
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <FileSearch className="w-4 h-4 text-emerald-400" />
              Investigation History
            </h2>
            <p className="text-xs text-slate-400 mt-0.5">
              {profile.investigations.length} investigation record(s) linked to this customer
            </p>
          </div>
        </div>

        {profile.investigations.length === 0 ? (
          <EmptyState
            icon={<FileSearch className="w-6 h-6 text-slate-500" />}
            title="No investigations recorded"
            description="No fraud analyst investigations are linked to this customer's transactions."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm text-slate-300">
              <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
                <tr>
                  <th scope="col" className="px-4 py-3 font-semibold">Case</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Alert &amp; TX</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Analyst</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Status</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Outcome</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Findings</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Updated</th>
                  <th scope="col" className="px-4 py-3 font-semibold text-right">Workspace</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-sans">
                {profile.investigations.map((inv) => (
                  <tr key={inv.investigation_id} className="hover:bg-slate-800/40">
                    <td className="px-4 py-3 font-mono text-xs text-slate-200 whitespace-nowrap">
                      INV-{inv.investigation_id}
                    </td>
                    <td className="px-4 py-3 text-xs">
                      <div className="flex flex-col gap-0.5">
                        <span className="font-mono text-amber-300">
                          Alert #{inv.alert_id} ({inv.alert_type})
                        </span>
                        <span className="font-mono text-emerald-300">{inv.transaction_id}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-300 whitespace-nowrap">
                      {inv.assigned_to || <span className="text-slate-500 italic">Unassigned</span>}
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap">
                      <InvestigationStatusBadge status={inv.status} />
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap">
                      <InvestigationOutcomeBadge outcome={inv.outcome} />
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400 max-w-xs">
                      <span className="line-clamp-2">
                        {inv.findings || (
                          <span className="text-slate-600 italic">No findings text</span>
                        )}
                      </span>
                      {inv.notes_count > 0 && (
                        <span className="block text-[10px] text-slate-500 mt-0.5">
                          {inv.notes_count} note(s)
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400 whitespace-nowrap">
                      {new Date(inv.updated_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-3 text-right whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() =>
                          navigate(`/investigations?investigation_id=${inv.investigation_id}`)
                        }
                        className="px-2.5 py-1 text-xs font-medium text-emerald-300 bg-emerald-950/40 hover:bg-emerald-900/60 border border-emerald-800/50 rounded-lg inline-flex items-center gap-1"
                      >
                        <FolderOpen className="w-3 h-3" />
                        Open Case
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Alert History */}
      <div className="bg-slate-900/70 border border-slate-800/80 rounded-xl overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800/80 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <AlertOctagon className="w-4 h-4 text-amber-400" />
              Alert History
            </h2>
            <p className="text-xs text-slate-400 mt-0.5">
              Total: {alertSummary.total_alerts} • Open: {alertSummary.open_alerts_count} •
              Resolved: {alertSummary.resolved_alerts_count} • Dismissed:{' '}
              {alertSummary.dismissed_alerts_count}
            </p>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px] text-slate-400">
            <span>ML Detected: {alertSummary.ml_detected_alerts}</span>
            <span>• Behavioral: {alertSummary.high_behavioral_alerts}</span>
            <span>• Manual: {alertSummary.manual_alerts}</span>
          </div>
        </div>

        {profile.alerts.length === 0 ? (
          <EmptyState
            icon={<AlertOctagon className="w-6 h-6 text-slate-500" />}
            title="No alerts recorded"
            description="No fraud or behavioral alerts have been raised on this customer's transactions."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm text-slate-300">
              <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
                <tr>
                  <th scope="col" className="px-4 py-3 font-semibold">Alert ID</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Transaction ID</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Alert Type</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Status</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Created At</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-sans">
                {profile.alerts.map((alert: AlertItem) => (
                  <tr key={alert.alert_id} className="hover:bg-slate-800/40">
                    <td className="px-4 py-3 font-mono text-xs text-amber-300">
                      #{alert.alert_id}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-emerald-300">
                      {alert.transaction_id}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-200">{alert.alert_type}</td>
                    <td className="px-4 py-3 whitespace-nowrap">
                      {renderAlertStatusBadge(alert.status)}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400 whitespace-nowrap">
                      {new Date(alert.created_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Recent Transactions */}
      <div className="bg-slate-900/70 border border-slate-800/80 rounded-xl overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800/80 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <CreditCard className="w-4 h-4 text-emerald-400" />
              Recent Transactions
            </h2>
            <p className="text-xs text-slate-400 mt-0.5">
              Showing up to {transactionLimit} most recent transactions (counterparty balances excluded)
            </p>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <label htmlFor="cust-tx-limit" className="text-slate-400">
              Show latest:
            </label>
            <select
              id="cust-tx-limit"
              value={transactionLimit}
              onChange={(e) => setTransactionLimit(Number(e.target.value))}
              disabled={loading}
              className="px-2.5 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-slate-200 focus:outline-none focus:border-emerald-500"
            >
              <option value={10}>10</option>
              <option value={25}>25</option>
              <option value={50}>50</option>
              <option value={100}>100</option>
            </select>
          </div>
        </div>

        {profile.recent_transactions.length === 0 ? (
          <EmptyState
            icon={<CreditCard className="w-6 h-6 text-slate-500" />}
            title="No transaction history"
            description="No persisted transactions exist for this customer."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm text-slate-300">
              <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
                <tr>
                  <th scope="col" className="px-4 py-3 font-semibold">Transaction ID</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Amount</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Category &amp; Method</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Device &amp; Location</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Timestamp</th>
                  <th scope="col" className="px-4 py-3 font-semibold">ML Flag</th>
                  <th scope="col" className="px-4 py-3 font-semibold">Alerts</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-sans">
                {profile.recent_transactions.map((tx) => (
                  <tr key={tx.transaction_id} className="hover:bg-slate-800/40">
                    <td className="px-4 py-3 font-mono text-xs text-slate-200 whitespace-nowrap">
                      {tx.transaction_id}
                    </td>
                    <td className="px-4 py-3 font-medium text-slate-100 whitespace-nowrap">
                      {formatCurrencyINR(tx.amount)}
                    </td>
                    <td className="px-4 py-3 text-xs">
                      <span className="capitalize text-slate-200">{tx.merchant_category}</span>
                      <span className="block text-[11px] text-slate-400">
                        {tx.payment_method} • {tx.transaction_type}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-xs">
                      <span className="font-mono text-slate-300">{tx.device_id}</span>
                      <span className="flex items-center gap-1 text-[11px] text-slate-400">
                        <MapPin className="w-3 h-3 text-slate-500" />
                        {tx.location}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400 whitespace-nowrap">
                      <span className="flex items-center gap-1">
                        <Calendar className="w-3 h-3 text-slate-500" />
                        {new Date(tx.timestamp).toLocaleString()}
                      </span>
                    </td>
                    <td className="px-4 py-3 whitespace-nowrap">
                      <Badge
                        variant={tx.fraud_prediction === 1 ? 'danger' : 'success'}
                        size="sm"
                      >
                        {tx.fraud_prediction === 1 ? 'Flagged (1)' : 'Legit (0)'}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-xs">
                      {tx.alerts.length === 0 ? (
                        <span className="text-slate-500">None</span>
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {tx.alerts.map((a) => (
                            <Badge
                              key={a.alert_id}
                              variant={a.status === 'OPEN' ? 'warning' : 'neutral'}
                              size="sm"
                            >
                              {a.alert_type} ({a.status})
                            </Badge>
                          ))}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
