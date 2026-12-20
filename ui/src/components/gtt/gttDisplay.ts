export interface GTTOrder {
  id?: string | number;
  'GTT ID': string;
  Symbol: string;
  Exchange: string;
  'Trigger Price': number;
  LTP: number | null;
  'Variance (%)': number | null;
  'Trigger Gap (%)'?: number | null;
  Qty: number;
  'Buy Amount': number | null;
  'Estimated Proceeds'?: number | null;
  cmp_available?: boolean;
  Side?: string;
  'Order Status'?: string;
  'Order Price'?: number | null;
  Broker?: string;
  'Created At'?: string | null;
  'Updated At'?: string | null;
  // Phase 4 protection / revision fields, merged from /exit-candidates/sell-protection
  'Suggested Trigger'?: number | null;
  'Protection Status'?: string | null;
  'Protected Qty'?: number | null;
  'Unprotected Qty'?: number | null;
  'Holding Qty'?: number | null;
  ATR?: number | null;
  'Revision Available'?: boolean;
  'Revision Mode'?: string;
  'Revision Reason'?: string | null;
  'Requires Revision Approval'?: boolean;
  'Last Revised At'?: string | null;
}

export type GttSideFilter = 'all' | 'BUY' | 'SELL';
export type GttStatusFilter = 'all' | 'active' | 'other';

export function orderSide(order: GTTOrder): string {
  return String(order.Side || 'BUY').toUpperCase();
}

export function orderStatus(order: GTTOrder): string {
  return String(order['Order Status'] || 'active').toLowerCase();
}

export function orderPrice(order: GTTOrder): number | null {
  if (order['Order Price'] !== undefined && order['Order Price'] !== null) {
    return order['Order Price'];
  }
  return order['Trigger Price'];
}

export function orderValue(order: GTTOrder): number | null {
  if (order['Buy Amount'] !== undefined && order['Buy Amount'] !== null) {
    return order['Buy Amount'];
  }
  if (order['Estimated Proceeds'] !== undefined && order['Estimated Proceeds'] !== null) {
    return order['Estimated Proceeds'];
  }
  const qty = order.Qty;
  const price = orderPrice(order);
  return qty && price ? qty * price : null;
}

export function orderTriggerGap(order: GTTOrder): number | null {
  if (order['Trigger Gap (%)'] !== undefined && order['Trigger Gap (%)'] !== null) {
    return order['Trigger Gap (%)'];
  }
  const cmp = order.LTP;
  const trigger = order['Trigger Price'];
  if (cmp == null || !trigger || cmp <= 0) return null;
  return ((cmp - trigger) / cmp) * 100;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return 'N/A';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'N/A';
  return date.toLocaleString('en-IN', {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function brokerLabel(order: GTTOrder): string {
  return order.Broker || 'Active session';
}

export function orderProtectionStatus(order: GTTOrder): string {
  return String(order['Protection Status'] || 'STATUS_UNKNOWN').toUpperCase();
}

export function orderSuggestedTrigger(order: GTTOrder): number | null {
  const value = order['Suggested Trigger'];
  return value === undefined || value === null ? null : value;
}

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return value.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function formatCurrency(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return `₹${value.toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}
