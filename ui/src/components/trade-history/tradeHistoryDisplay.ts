import type { Trade } from '../../types';
import {
  formatCurrency,
  formatDateValue,
  formatMissing,
  formatNumber,
} from '../tradeTable/formatters';

export interface TradeHistoryRow extends Trade {
  id: string;
  trade_value: number;
  sort_value: number;
  order_execution_time?: string | null;
  order_id?: string | null;
}

function stableHash(value: string): number {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

/** Presentation-only sort key: full execution time when present, plus a stable tie-break. */
export function tradeSortValue(trade: Trade): number {
  const raw = trade.order_execution_time || trade.trade_date || '';
  const parsed = Date.parse(raw);
  const timestamp = Number.isFinite(parsed) ? parsed : 0;
  const identity = [
    trade.symbol,
    trade.trade_date,
    trade.side,
    trade.quantity,
    trade.price,
    trade.trade_id,
    trade.source,
  ]
    .map((part) => String(part ?? ''))
    .join('|');
  const tieBreak = stableHash(identity) / 0xffffffff / 1000;
  return timestamp + tieBreak;
}

export function toTradeHistoryRow(trade: Trade, index: number): TradeHistoryRow {
  const identity = [
    trade.trade_id ?? '',
    trade.symbol,
    trade.trade_date ?? '',
    trade.side,
    trade.quantity,
    trade.price,
    trade.source,
    index,
  ].join('|');

  return {
    ...trade,
    id: `trade-${stableHash(identity).toString(36)}-${index}`,
    trade_value: trade.quantity * trade.price,
    sort_value: tradeSortValue(trade),
  };
}

export function formatTradeSide(value: unknown): string {
  if (value == null || value === '') return formatMissing(value);
  return String(value).toUpperCase();
}

export function formatTradeSource(value: unknown): string {
  if (value == null || value === '') return formatMissing(value);
  const text = String(value);
  if (text === 'upstox_api') return 'Upstox API';
  if (text === 'zerodha_csv') return 'Zerodha CSV';
  return text;
}

export function formatTradeQuantity(value: unknown): string {
  return formatNumber(value, { maximumFractionDigits: 0 });
}

export function formatTradeCurrency(value: unknown): string {
  return formatCurrency(value, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function formatTradeDate(value: unknown): string {
  return formatDateValue(value);
}

export function formatTradeDateTime(value: unknown): string {
  if (value == null || value === '') return formatMissing(value);
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return formatMissing(value);
  return date.toLocaleString('en-IN', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatStatusDate(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}
