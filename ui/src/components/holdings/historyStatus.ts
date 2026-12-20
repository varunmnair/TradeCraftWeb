import type {
  HoldingsRow,
  ReconciliationOverallStatus,
  ReconciliationReliability,
  ReconciliationStatus,
  ReconciliationSymbol,
  TradeHistoryReconciliation,
} from '../../types';

export const HISTORY_COLUMN_ID = 'history';

export const HISTORY_STATUS_VALUES: ReconciliationStatus[] = [
  'MATCHED',
  'MISMATCHED',
  'MISSING',
  'NOT_VERIFIED',
];

export function formatHistoryCode(value: string | null | undefined): string {
  if (!value) return '';
  return value.replace(/_/g, ' ');
}

export function overallHistoryLabel(status: ReconciliationOverallStatus): string {
  if (status === 'COMPLETE') return 'Complete';
  if (status === 'PARTIAL') return 'Partial';
  if (status === 'EMPTY') return 'Empty';
  return 'Not Verified';
}

export function overallHistoryColor(
  status: ReconciliationOverallStatus,
): 'success' | 'warning' | 'default' {
  if (status === 'COMPLETE') return 'success';
  if (status === 'PARTIAL') return 'warning';
  return 'default';
}

export function symbolHistoryLabel(status: ReconciliationStatus): string {
  return formatHistoryCode(status);
}

export function symbolHistoryColor(
  status: ReconciliationStatus,
): 'success' | 'error' | 'warning' | 'default' {
  if (status === 'MATCHED') return 'success';
  if (status === 'MISMATCHED') return 'error';
  if (status === 'MISSING') return 'warning';
  return 'default';
}

/**
 * Reconciliation groups trades by normalized symbol. Normalising the same way
 * keeps the Holding -> reconciliation join stable without relying on raw text.
 */
export function normalizeHistorySymbol(value: string | null | undefined): string {
  return String(value ?? '')
    .trim()
    .toUpperCase()
    .replace(/[-.](EQ|BE|BZ)$/, '');
}

export function historyInstrumentKey(
  symbol: string | null | undefined,
  exchange: string | null | undefined,
): string {
  return `${(exchange || 'NSE').trim().toUpperCase()}::${normalizeHistorySymbol(symbol)}`;
}

export function buildReconciliationIndex(
  reconciliation: TradeHistoryReconciliation | null,
): Map<string, ReconciliationSymbol> {
  const index = new Map<string, ReconciliationSymbol>();
  if (!reconciliation) return index;
  for (const symbol of reconciliation.symbols) {
    index.set(historyInstrumentKey(symbol.symbol, symbol.exchange), symbol);
  }
  return index;
}

/**
 * Reconciliation is account-scoped. Never attach symbol results when the
 * response's broker/account does not match the active session.
 */
export function reconciliationMatchesContext(
  reconciliation: TradeHistoryReconciliation,
  broker: string | null | undefined,
  brokerAccount: string | null | undefined,
): boolean {
  const responseBroker = String(reconciliation.broker || '').toLowerCase();
  const activeBroker = String(broker || '').toLowerCase();
  if (activeBroker && responseBroker && activeBroker !== responseBroker) return false;

  const responseAccount = String(reconciliation.broker_account || '');
  const activeAccount = String(brokerAccount || '');
  if (activeAccount && responseAccount && activeAccount !== responseAccount) return false;

  return true;
}

export interface HoldingHistoryMetadata {
  history_status: ReconciliationStatus | null;
  history_reason: string | null;
  history_reliability: ReconciliationReliability | null;
  history_warnings: string[];
  history_quantity_difference: number | null;
  history_trade_count: number | null;
}

export function deriveHoldingHistory(
  holding: Pick<HoldingsRow, 'symbol' | 'exchange'>,
  index: Map<string, ReconciliationSymbol>,
  reconciliationLoaded: boolean,
): HoldingHistoryMetadata {
  const match = index.get(historyInstrumentKey(holding.symbol, holding.exchange));
  if (!match) {
    return {
      history_status: reconciliationLoaded ? 'NOT_VERIFIED' : null,
      history_reason: reconciliationLoaded
        ? 'holding_not_in_reconciliation'
        : 'reconciliation_unavailable',
      history_reliability: null,
      history_warnings: [],
      history_quantity_difference: null,
      history_trade_count: null,
    };
  }

  return {
    history_status: match.status,
    history_reason: match.reason,
    history_reliability: match.reliability,
    history_warnings: match.warnings,
    history_quantity_difference: match.quantity_difference,
    history_trade_count: match.trade_count,
  };
}

export function holdingHistoryTooltip(
  holding: Pick<
    HoldingsRow,
    | 'history_status'
    | 'history_reason'
    | 'history_reliability'
    | 'history_warnings'
    | 'history_quantity_difference'
    | 'history_trade_count'
  >,
): string {
  const lines: string[] = [];
  const status = holding.history_status;
  if (status === 'MATCHED') {
    lines.push('Trade history matches the current holding quantity.');
  } else if (status === 'MISMATCHED') {
    const diff = holding.history_quantity_difference;
    lines.push(
      diff == null
        ? 'Historical net quantity does not match the current holding.'
        : `Historical net quantity differs from the holding by ${diff > 0 ? '+' : ''}${diff}.`,
    );
  } else if (status === 'MISSING') {
    lines.push('No matching trade history was found for this holding.');
  } else {
    lines.push('This holding could not be verified against trade history.');
  }

  if (holding.history_reason) {
    lines.push(`Reason: ${formatHistoryCode(holding.history_reason)}`);
  }
  if (holding.history_reliability) {
    lines.push(`Reliability: ${formatHistoryCode(holding.history_reliability)}`);
  }
  if (holding.history_trade_count != null) {
    lines.push(`Stored trades: ${holding.history_trade_count}`);
  }
  for (const warning of holding.history_warnings ?? []) {
    lines.push(`Warning: ${formatHistoryCode(warning)}`);
  }
  lines.push('Open Trade History for account-level details.');
  return lines.join('\n');
}
