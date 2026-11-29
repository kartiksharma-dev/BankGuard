import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Eye,
  Filter,
  Info,
  RotateCcw,
  Search,
  Users,
} from 'lucide-react';
import { api } from '../services/apiClient';
import {
  CustomerRiskLevel,
  CustomerRiskListResponse,
  CustomerSortField,
  DataSufficiencyLevel,
  EvidenceQualityLevel,
  SortDirection,
} from '../types/api';
import { formatCurrencyINR } from '../utils/formatters';
import { EmptyState } from '../components/common/EmptyState';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import {
  CustomerRiskBadge,
  DataSufficiencyBadge,
  EvidenceQualityBadge,
  ProfileConfidenceBadge,
} from '../components/customers/CustomerBadges';

const PAGE_SIZE = 20;

export const CustomersPage: React.FC = () => {
  const navigate = useNavigate();

  const [searchInput, setSearchInput] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [riskFilter, setRiskFilter] = useState<CustomerRiskLevel | 'all'>('all');
  const [evidenceFilter, setEvidenceFilter] = useState<EvidenceQualityLevel | 'all'>('all');
  const [sufficiencyFilter, setSufficiencyFilter] = useState<DataSufficiencyLevel | 'all'>('all');
  const [confirmedFraudOnly, setConfirmedFraudOnly] = useState<boolean>(false);
  const [openAlertsOnly, setOpenAlertsOnly] = useState<boolean>(false);
  const [sortBy, setSortBy] = useState<CustomerSortField>('priority');
  const [sortDir, setSortDir] = useState<SortDirection>('desc');
  const [offset, setOffset] = useState<number>(0);

  const [data, setData] = useState<CustomerRiskListResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const requestSeqRef = useRef<number>(0);

  const fetchCustomers = useCallback(async () => {
    const reqId = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await api.getCustomers({
        search: searchQuery || undefined,
        risk_level: riskFilter !== 'all' ? riskFilter : undefined,
        evidence_quality: evidenceFilter !== 'all' ? evidenceFilter : undefined,
        data_sufficiency: sufficiencyFilter !== 'all' ? sufficiencyFilter : undefined,
        confirmed_fraud_only: confirmedFraudOnly,
        open_alerts_only: openAlertsOnly,
        sort_by: sortBy,
        sort_dir: sortDir,
        limit: PAGE_SIZE,
        offset,
      });
      if (requestSeqRef.current !== reqId) return;
      setData(res);
    } catch (err: unknown) {
      if (requestSeqRef.current !== reqId) return;
      const msg =
        err instanceof Error ? err.message : 'Failed to load customer risk profiles.';
      setError(msg);
    } finally {
      if (requestSeqRef.current === reqId) {
        setLoading(false);
      }
    }
  }, [
    searchQuery,
    riskFilter,
    evidenceFilter,
    sufficiencyFilter,
    confirmedFraudOnly,
    openAlertsOnly,
    sortBy,
    sortDir,
    offset,
  ]);

  useEffect(() => {
    fetchCustomers();
  }, [fetchCustomers]);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setOffset(0);
    setSearchQuery(searchInput.trim());
  };

  const hasActiveFilters =
    Boolean(searchQuery) ||
    riskFilter !== 'all' ||
    evidenceFilter !== 'all' ||
    sufficiencyFilter !== 'all' ||
    confirmedFraudOnly ||
    openAlertsOnly ||
    sortBy !== 'priority' ||
    sortDir !== 'desc';

  const handleResetFilters = () => {
    setSearchInput('');
    setSearchQuery('');
    setRiskFilter('all');
    setEvidenceFilter('all');
    setSufficiencyFilter('all');
    setConfirmedFraudOnly(false);
    setOpenAlertsOnly(false);
    setSortBy('priority');
    setSortDir('desc');
    setOffset(0);
  };

  const items = data?.items ?? [];
  const total = data?.total ?? 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Customer Risk Profiles
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Evidence-based customer directory combining confirmed fraud outcomes, active
            alerts, incomplete risk signals, and historical activity.
          </p>
        </div>
        {!loading && data && (
          <div className="px-3 py-1.5 rounded-lg bg-slate-900/80 border border-slate-800 text-xs text-slate-300 self-start sm:self-auto">
            <span className="text-slate-400">Matched Customers:</span>{' '}
            <strong className="text-white">{total.toLocaleString()}</strong>
          </div>
        )}
      </div>

      {/* Classification Policy Context */}
      <div className="p-3.5 bg-slate-900/60 border border-slate-800 rounded-xl flex items-start gap-3 text-xs text-slate-300">
        <Info className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
        <div>
          <span className="font-semibold text-slate-200">
            Evidence-Based Classification (Provisional Rules):
          </span>{' '}
          <span className="text-slate-400">
            Risk tiers follow verified analyst outcomes and unresolved alert evidence (
            <strong className="text-slate-300">HIGH &gt; MEDIUM &gt; INCOMPLETE EVIDENCE &gt; LOW &gt; UNKNOWN</strong>
            ) rather than arbitrary numeric point weights. Historical confirmed fraud stays{' '}
            <strong className="text-slate-300">HIGH</strong> with post-incident context, and profile confidence is capped at{' '}
            <strong className="text-slate-300">MEDIUM</strong>.
          </span>
        </div>
      </div>

      {/* Search, Filters & Sorting */}
      <div className="p-4 bg-slate-900/70 border border-slate-800/80 rounded-xl space-y-3">
        <form
          onSubmit={handleSearchSubmit}
          className="flex flex-col sm:flex-row items-stretch sm:items-center gap-3"
        >
          <div className="relative flex-1">
            <Search className="absolute left-3 top-2.5 w-4 h-4 text-slate-400" />
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search by Customer ID..."
              aria-label="Search by Customer ID"
              className="w-full pl-9 pr-4 py-2 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
          </div>
          <div className="flex items-center gap-2">
            <button
              type="submit"
              className="px-4 py-2 bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg text-sm font-medium transition-colors"
            >
              Search
            </button>
            {hasActiveFilters && (
              <button
                type="button"
                onClick={handleResetFilters}
                className="px-3 py-2 bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 rounded-lg text-xs font-medium inline-flex items-center gap-1.5"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                Reset
              </button>
            )}
          </div>
        </form>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 pt-1">
          <div>
            <label
              htmlFor="cust-risk-filter"
              className="flex items-center gap-1 text-[11px] font-medium text-slate-400 mb-1"
            >
              <Filter className="w-3 h-3" />
              Risk Level
            </label>
            <select
              id="cust-risk-filter"
              value={riskFilter}
              onChange={(e) => {
                setRiskFilter(e.target.value as CustomerRiskLevel | 'all');
                setOffset(0);
              }}
              className="w-full px-3 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
            >
              <option value="all">All Risk Levels</option>
              <option value="HIGH">HIGH</option>
              <option value="MEDIUM">MEDIUM</option>
              <option value="INCOMPLETE_EVIDENCE">INCOMPLETE EVIDENCE</option>
              <option value="LOW">LOW</option>
              <option value="UNKNOWN">UNKNOWN</option>
            </select>
          </div>

          <div>
            <label
              htmlFor="cust-evidence-filter"
              className="block text-[11px] font-medium text-slate-400 mb-1"
            >
              Evidence Quality
            </label>
            <select
              id="cust-evidence-filter"
              value={evidenceFilter}
              onChange={(e) => {
                setEvidenceFilter(e.target.value as EvidenceQualityLevel | 'all');
                setOffset(0);
              }}
              className="w-full px-3 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
            >
              <option value="all">All Evidence</option>
              <option value="VERIFIED_OUTCOME">Verified Outcome</option>
              <option value="UNREVIEWED_ALERTS">Unreviewed Alerts</option>
              <option value="CONFLICTING_OR_INCOMPLETE">Conflicting / Incomplete</option>
              <option value="NO_ALERTS_OBSERVED">No Alerts Observed</option>
              <option value="NO_EVIDENCE">No Evidence</option>
            </select>
          </div>

          <div>
            <label
              htmlFor="cust-sufficiency-filter"
              className="block text-[11px] font-medium text-slate-400 mb-1"
            >
              Data Sufficiency
            </label>
            <select
              id="cust-sufficiency-filter"
              value={sufficiencyFilter}
              onChange={(e) => {
                setSufficiencyFilter(e.target.value as DataSufficiencyLevel | 'all');
                setOffset(0);
              }}
              className="w-full px-3 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
            >
              <option value="all">All History Depths</option>
              <option value="MULTI_TRANSACTION_HISTORY">Multi-Tx History (&ge;5)</option>
              <option value="LIMITED_HISTORY">Limited History (2–4)</option>
              <option value="SINGLE_TRANSACTION">Single Transaction</option>
              <option value="NO_HISTORY">No History</option>
            </select>
          </div>

          <div>
            <label
              htmlFor="cust-sort-by"
              className="flex items-center gap-1 text-[11px] font-medium text-slate-400 mb-1"
            >
              <ArrowUpDown className="w-3 h-3" />
              Sort By
            </label>
            <div className="flex gap-2">
              <select
                id="cust-sort-by"
                value={sortBy}
                onChange={(e) => {
                  setSortBy(e.target.value as CustomerSortField);
                  setOffset(0);
                }}
                className="flex-1 min-w-0 px-2.5 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
              >
                <option value="priority">Risk Priority</option>
                <option value="total_transactions">Transaction Count</option>
                <option value="total_amount">Total Amount</option>
                <option value="fraud_prediction_count">ML Flag Count</option>
                <option value="last_transaction_at">Last Activity</option>
              </select>
              <select
                aria-label="Sort Direction"
                value={sortDir}
                onChange={(e) => {
                  setSortDir(e.target.value as SortDirection);
                  setOffset(0);
                }}
                className="px-2.5 py-1.5 bg-slate-950/80 border border-slate-800 rounded-lg text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
              >
                <option value="desc">Desc</option>
                <option value="asc">Asc</option>
              </select>
            </div>
          </div>

          <div className="flex flex-col justify-end gap-1.5 pb-0.5">
            <label className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={confirmedFraudOnly}
                onChange={(e) => {
                  setConfirmedFraudOnly(e.target.checked);
                  setOffset(0);
                }}
                className="rounded border-slate-700 bg-slate-950 text-emerald-500 focus:ring-emerald-500"
              />
              <span>Confirmed fraud only</span>
            </label>
            <label className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={openAlertsOnly}
                onChange={(e) => {
                  setOpenAlertsOnly(e.target.checked);
                  setOffset(0);
                }}
                className="rounded border-slate-700 bg-slate-950 text-emerald-500 focus:ring-emerald-500"
              />
              <span>Open alerts only</span>
            </label>
          </div>
        </div>
      </div>

      {/* Error Message */}
      {error && (
        <ErrorMessage
          title="Customer Directory Query Failed"
          message={error}
          onRetry={fetchCustomers}
        />
      )}

      {/* Customer Table */}
      <div className="bg-slate-900/70 border border-slate-800/80 rounded-xl overflow-hidden">
        {loading ? (
          <LoadingSpinner label="Evaluating customer risk profiles..." />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Users className="w-6 h-6 text-slate-500" />}
            title="No customer profiles found"
            description={
              hasActiveFilters
                ? 'No customers match your current search or risk filters.'
                : 'No customer records have been persisted yet.'
            }
            actionText={hasActiveFilters ? 'Reset All Filters' : undefined}
            onAction={hasActiveFilters ? handleResetFilters : undefined}
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm text-slate-300">
              <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
                <tr>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Customer ID
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Risk Level
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Transactions
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Total Amount
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Confirmed Fraud
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Open Alerts
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold">
                    Evidence &amp; Confidence
                  </th>
                  <th scope="col" className="px-4 py-3 font-semibold text-right">
                    Profile
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-sans">
                {items.map((cust) => {
                  const detailPath = `/customers/${encodeURIComponent(cust.customer_id)}`;
                  return (
                    <tr
                      key={cust.customer_id}
                      onClick={() => navigate(detailPath)}
                      className="hover:bg-slate-800/40 transition-colors cursor-pointer"
                    >
                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-0.5">
                          <span className="font-mono text-xs font-medium text-emerald-300">
                            {cust.customer_id}
                          </span>
                          <span className="text-[11px] text-slate-400">
                            {cust.transaction_summary.last_transaction_at
                              ? `Last TX: ${new Date(
                                  cust.transaction_summary.last_transaction_at
                                ).toLocaleDateString()}`
                              : 'No transactions'}
                          </span>
                        </div>
                      </td>

                      <td className="px-4 py-3 whitespace-nowrap">
                        <CustomerRiskBadge level={cust.risk_level} />
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-0.5">
                          <span className="font-medium text-slate-100">
                            {cust.transaction_summary.total_transactions.toLocaleString()}
                          </span>
                          <span className="text-[11px] text-slate-400">
                            ML flags: {cust.ml_history.total_ml_flagged_transactions}
                          </span>
                        </div>
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-0.5">
                          <span className="font-medium text-slate-100">
                            {formatCurrencyINR(cust.transaction_summary.total_amount)}
                          </span>
                          <span className="text-[11px] text-slate-400">
                            Avg: {formatCurrencyINR(cust.transaction_summary.average_amount)}
                          </span>
                        </div>
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-0.5">
                          <span
                            className={`font-semibold ${
                              cust.investigation_summary.confirmed_fraud_count > 0
                                ? 'text-rose-400'
                                : 'text-slate-300'
                            }`}
                          >
                            {cust.investigation_summary.confirmed_fraud_count}
                          </span>
                          {cust.investigation_summary.confirmed_fraud_count > 0 && (
                            <span className="text-[11px] text-slate-400">
                              {cust.investigation_summary.transactions_after_latest_confirmed_fraud}{' '}
                              post-incident TX
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-0.5">
                          <span
                            className={`font-semibold ${
                              cust.alert_summary.open_alerts_count > 0
                                ? 'text-amber-300'
                                : 'text-slate-300'
                            }`}
                          >
                            {cust.alert_summary.open_alerts_count}
                          </span>
                          <span className="text-[11px] text-slate-400">
                            {cust.investigation_summary.active_investigations_count} active case(s)
                          </span>
                        </div>
                      </td>

                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5 max-w-xs">
                          <EvidenceQualityBadge level={cust.evidence_quality} />
                          <DataSufficiencyBadge level={cust.data_sufficiency} />
                          <ProfileConfidenceBadge confidence={cust.profile_confidence} />
                        </div>
                      </td>

                      <td className="px-4 py-3 text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            navigate(detailPath);
                          }}
                          className="px-2.5 py-1 text-xs font-medium text-emerald-300 bg-emerald-950/40 hover:bg-emerald-900/60 border border-emerald-800/50 rounded-lg transition-colors inline-flex items-center gap-1"
                        >
                          <Eye className="w-3 h-3" />
                          View Profile
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* Pagination Footer */}
        <div className="flex items-center justify-between px-4 py-3 border-t border-slate-800 text-xs text-slate-400">
          <div>
            Showing{' '}
            <span className="font-medium text-slate-200">
              {total > 0 && items.length > 0 ? offset + 1 : 0}
            </span>{' '}
            to{' '}
            <span className="font-medium text-slate-200">
              {offset + items.length}
            </span>{' '}
            of <span className="font-medium text-slate-200">{total}</span> customers
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
              disabled={offset === 0 || loading}
              className="flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-800 bg-slate-900 hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              Previous
            </button>
            <button
              type="button"
              onClick={() => {
                if (offset + items.length < total) {
                  setOffset((prev) => prev + PAGE_SIZE);
                }
              }}
              disabled={offset + items.length >= total || loading}
              className="flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-800 bg-slate-900 hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Next
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
