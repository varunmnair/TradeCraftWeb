import type { EntryStrategySummary } from '../../types';

export interface StrategyFormValues {
  allocated: number | null;
  entry1: number | null;
  entry2: number | null;
  entry3: number | null;
}

export type StrategyFormErrors = Partial<Record<keyof StrategyFormValues, string>>;

const inrFormatter = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

const inrPriceFormatter = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function formatCurrency(
  value: number | string | null | undefined,
  options?: { minimumFractionDigits?: number; maximumFractionDigits?: number },
): string {
  if (value === null || value === undefined || value === '') return '-';
  const n = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(n)) return '-';
  if (options) {
    return new Intl.NumberFormat('en-IN', {
      style: 'currency',
      currency: 'INR',
      minimumFractionDigits: options.minimumFractionDigits ?? 0,
      maximumFractionDigits: options.maximumFractionDigits ?? 2,
    }).format(n);
  }
  return inrFormatter.format(n);
}

export function formatAllocation(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  return formatCurrency(value, { minimumFractionDigits: 0, maximumFractionDigits: 0 });
}

export function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  const n = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(n)) return '-';
  return inrPriceFormatter.format(n);
}

export function parseNumericInput(input: string): number | null {
  const cleaned = input.replace(/[₹,\s]/g, '');
  if (!cleaned) return null;
  const value = Number(cleaned);
  return Number.isFinite(value) ? value : null;
}

export function getDeltaColor(delta: number | null): string {
  if (delta === null) return 'text.secondary';
  if (delta > 5) return 'success.main';
  if (delta >= 0) return 'warning.main';
  return 'error.main';
}

export function getReviewStatusColor(status: string | null | undefined):
  | 'success'
  | 'warning'
  | 'error' {
  if (status === 'ACTIVE') return 'success';
  if (status === 'REVIEW_REQUIRED') return 'warning';
  return 'error';
}

export function getReviewStatusLabel(status: string | null | undefined): string {
  if (!status) return '-';
  return status.replace(/_/g, ' ');
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return '-';
  return new Date(value).toLocaleDateString();
}

/** Mirrors the backend inline-update descending sort for display after a save. */
export function sortEntryValues(
  entry1: number | null,
  entry2: number | null,
  entry3: number | null,
): Pick<StrategyFormValues, 'entry1' | 'entry2' | 'entry3'> {
  const values = [entry1, entry2, entry3]
    .filter((value): value is number => value != null)
    .sort((a, b) => b - a);
  return {
    entry1: values[0] ?? entry1,
    entry2: values[1] ?? entry2,
    entry3: values[2] ?? entry3,
  };
}

export function validateStrategyForm(values: StrategyFormValues): StrategyFormErrors {
  const errors: StrategyFormErrors = {};
  if (values.allocated === null || values.allocated <= 0) {
    errors.allocated = 'Allocation must be greater than 0';
  }
  if (values.entry1 === null || values.entry1 <= 0) {
    errors.entry1 = 'Entry 1 must be greater than 0';
  }
  if (values.entry2 !== null && values.entry2 <= 0) {
    errors.entry2 = 'Entry 2 must be greater than 0';
  }
  if (values.entry3 !== null && values.entry3 <= 0) {
    errors.entry3 = 'Entry 3 must be greater than 0';
  }
  if (values.entry1 !== null && values.entry2 !== null && values.entry2 >= values.entry1) {
    errors.entry2 = 'Entry 2 must be lower than Entry 1';
  }
  if (values.entry2 !== null && values.entry3 !== null && values.entry3 >= values.entry2) {
    errors.entry3 = 'Entry 3 must be lower than Entry 2';
  }
  return errors;
}

export function getSwingFailureReasons(strategy: EntryStrategySummary): string[] {
  return strategy.swing_reasons ?? [];
}