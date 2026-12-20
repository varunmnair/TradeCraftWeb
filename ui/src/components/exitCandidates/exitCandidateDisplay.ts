import type {
  ExitAction,
  ExitCandidate,
  ExitDataQuality,
  ExitStrategy,
  ExitSupportingMetrics,
  ExitTrend,
  ExitUrgency,
} from '../../types';
import type { TradeStatusTone } from '../StatusChip';
import {
  formatCurrency,
  formatNumber,
  formatPercent,
} from '../tradeTable/formatters';

export type ExitCandidateCategory = 'READY' | 'HOLD' | 'REVIEW' | 'NONE';

export const EXIT_TRADING_TYPES = ['SWING', 'LONG', 'DAY'] as const;

export const EXIT_TREND_LABELS: Record<ExitTrend, string> = {
  STRONG: 'Strong',
  WEAKENING_UPTREND: 'Weakening Uptrend',
  WEAKENING: 'Weakening',
  SIDEWAYS: 'Sideways',
  MIXED: 'Mixed',
  FALLING: 'Falling',
  POTENTIAL_RECOVERY: 'Potential Recovery',
  UNKNOWN: 'Unknown',
};

export const EXIT_STRATEGY_LABELS: Record<ExitStrategy, string> = {
  CAPITAL_PROTECTION: 'Capital Protection',
  PROFIT_BOOKING: 'Profit Booking',
  PROFIT_PROTECTION: 'Profit Protection',
  CAPITAL_RECOVERY: 'Capital Recovery',
  CAPITAL_EFFICIENCY: 'Capital Efficiency',
};

export const EXIT_ACTION_LABELS: Record<ExitAction, string> = {
  FULL: 'Full Exit',
  PARTIAL: 'Partial Exit',
  HOLD_AND_PROTECT: 'Hold & Protect',
  REVIEW: 'Review Exit',
  NO_ACTION: 'No Action',
};

export const EXIT_URGENCY_LABELS: Record<ExitUrgency, string> = {
  CRITICAL: 'Critical',
  HIGH: 'High',
  MEDIUM: 'Medium',
  LOW: 'Low',
};

export const EXIT_DATA_QUALITY_LABELS: Record<ExitDataQuality, string> = {
  COMPLETE: 'Complete',
  PARTIAL: 'Partial',
  UNAVAILABLE: 'Unavailable',
};

const TREND_TONES: Record<ExitTrend, TradeStatusTone> = {
  STRONG: 'SUCCESS',
  WEAKENING_UPTREND: 'WARNING',
  WEAKENING: 'WARNING',
  SIDEWAYS: 'INFO',
  MIXED: 'INFO',
  FALLING: 'ERROR',
  POTENTIAL_RECOVERY: 'INFO',
  UNKNOWN: 'NEUTRAL',
};

const ACTION_TONES: Record<ExitAction, TradeStatusTone> = {
  FULL: 'ERROR',
  PARTIAL: 'WARNING',
  HOLD_AND_PROTECT: 'SUCCESS',
  REVIEW: 'INFO',
  NO_ACTION: 'NEUTRAL',
};

const URGENCY_TONES: Record<ExitUrgency, TradeStatusTone> = {
  CRITICAL: 'ERROR',
  HIGH: 'WARNING',
  MEDIUM: 'INFO',
  LOW: 'NEUTRAL',
};

const DATA_QUALITY_TONES: Record<ExitDataQuality, TradeStatusTone> = {
  COMPLETE: 'SUCCESS',
  PARTIAL: 'WARNING',
  UNAVAILABLE: 'ERROR',
};

export function exitTrendLabel(value: string): string {
  return EXIT_TREND_LABELS[value as ExitTrend] ?? titleCase(value);
}

export function exitStrategyLabel(value: string): string {
  return EXIT_STRATEGY_LABELS[value as ExitStrategy] ?? titleCase(value);
}

export function exitActionLabel(value: string): string {
  return EXIT_ACTION_LABELS[value as ExitAction] ?? titleCase(value);
}

export function exitUrgencyLabel(value: string): string {
  return EXIT_URGENCY_LABELS[value as ExitUrgency] ?? titleCase(value);
}

export function exitDataQualityLabel(value: string | null | undefined): string {
  if (!value) return 'Unknown';
  return EXIT_DATA_QUALITY_LABELS[value as ExitDataQuality] ?? titleCase(value);
}

export function exitTrendTone(value: string): TradeStatusTone {
  return TREND_TONES[value as ExitTrend] ?? 'NEUTRAL';
}

export function exitActionTone(value: string): TradeStatusTone {
  return ACTION_TONES[value as ExitAction] ?? 'NEUTRAL';
}

export function exitUrgencyTone(value: string): TradeStatusTone {
  return URGENCY_TONES[value as ExitUrgency] ?? 'NEUTRAL';
}

export function exitDataQualityTone(value: string | null | undefined): TradeStatusTone {
  if (!value) return 'NEUTRAL';
  return DATA_QUALITY_TONES[value as ExitDataQuality] ?? 'NEUTRAL';
}

export function isExitCandidateSelectable(
  candidate: Pick<ExitCandidate, 'is_selectable' | 'exit_action'>,
): boolean {
  return Boolean(
    candidate.is_selectable
      && (candidate.exit_action === 'FULL' || candidate.exit_action === 'PARTIAL'),
  );
}

/**
 * Presentation-only grouping of backend recommendations. No exit rule is
 * recalculated here; selectability remains authoritative on the candidate.
 */
export function getExitCandidateCategory(
  candidate: Pick<ExitCandidate, 'is_selectable' | 'exit_action'>,
): ExitCandidateCategory {
  if (candidate.exit_action === 'HOLD_AND_PROTECT') return 'HOLD';
  if (candidate.exit_action === 'FULL' || candidate.exit_action === 'PARTIAL') {
    return isExitCandidateSelectable(candidate) ? 'READY' : 'REVIEW';
  }
  if (candidate.exit_action === 'REVIEW') return 'REVIEW';
  return 'NONE';
}

export function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

export function finiteNumber(value: unknown): number | null {
  if (value == null || value === '') return null;
  const num = typeof value === 'number' ? value : Number(String(value).replace(/,/g, ''));
  return Number.isFinite(num) ? num : null;
}

export function getTrendMetrics(candidate: ExitCandidate): Record<string, unknown> {
  const metrics = candidate.supporting_metrics ?? {};
  return asRecord(metrics.trend_metrics);
}

export function getDataQualityDetails(candidate: ExitCandidate): Record<string, unknown> {
  const metrics = candidate.supporting_metrics ?? {};
  return asRecord(metrics.data_quality_details);
}

export function getSupportingNumber(
  metrics: ExitSupportingMetrics | undefined,
  key: string,
): number | null {
  return finiteNumber(metrics?.[key]);
}

export function getAveragePrice(candidate: ExitCandidate): number | null {
  return getSupportingNumber(candidate.supporting_metrics, 'average_price');
}

export function getAtr(candidate: ExitCandidate): number | null {
  return finiteNumber(getTrendMetrics(candidate).atr);
}

export function formatSignedPercent(value: unknown): string {
  return formatPercent(value);
}

export function formatPlainPercent(value: unknown): string {
  const num = finiteNumber(value);
  if (num == null) return '—';
  return `${formatNumber(num, { maximumFractionDigits: 2 })}%`;
}

export function formatAge(value: unknown): string {
  const num = finiteNumber(value);
  if (num == null) return '—';
  return `${formatNumber(Math.max(0, Math.round(num)), { maximumFractionDigits: 0 })}d`;
}

export function formatQuantity(value: unknown): string {
  const num = finiteNumber(value);
  if (num == null || num <= 0) return '—';
  return formatNumber(num, { maximumFractionDigits: 0 });
}

export function formatOptionalCurrency(value: unknown): string {
  const num = finiteNumber(value);
  if (num == null || num === 0) return '—';
  return formatCurrency(num);
}

export function formatEvaluatedAt(value: unknown): string {
  if (value == null || value === '') return '—';
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString('en-IN', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatBoolean(value: unknown): string {
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (value == null || value === '') return '—';
  return String(value);
}

export function selectedEstimatedProceeds(
  candidates: ExitCandidate[],
  selectedIds: Array<string | number>,
): number {
  if (selectedIds.length === 0) return 0;
  const ids = new Set(selectedIds.map(String));
  return candidates.reduce(
    (sum, candidate) => (ids.has(candidate.candidate_id) ? sum + (candidate.estimated_proceeds || 0) : sum),
    0,
  );
}

export function getTriggerCalculation(candidate: ExitCandidate): Record<string, unknown> {
  return asRecord(candidate.supporting_metrics?.trigger_calculation);
}

export function getDecisionTrace(candidate: ExitCandidate): Record<string, unknown> {
  if (candidate.decision_trace && typeof candidate.decision_trace === 'object') {
    return candidate.decision_trace as Record<string, unknown>;
  }
  return asRecord(candidate.supporting_metrics?.decision_trace);
}

export function recommendationLabel(candidate: ExitCandidate): string {
  return exitActionLabel(candidate.exit_action);
}

export function isIndicativeTrigger(candidate: ExitCandidate): boolean {
  return !isExitCandidateSelectable(candidate)
    || candidate.exit_action === 'REVIEW'
    || candidate.trigger_warnings?.some((warning) => warning.toLowerCase().includes('no upward revision'))
    || Boolean(getTriggerCalculation(candidate).risk_budget_conflict);
}

function titleCase(value: string): string {
  return value
    .toLowerCase()
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}
