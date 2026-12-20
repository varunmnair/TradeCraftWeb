import { Chip } from '@mui/material';

const STATUS_META: Record<
  string,
  { label: string; color: 'success' | 'info' | 'error' | 'warning' | 'default' }
> = {
  PROTECTED: { label: 'Protected', color: 'success' },
  REVISION_AVAILABLE: { label: 'Revision available', color: 'info' },
  UNPROTECTED: { label: 'Unprotected', color: 'error' },
  STATUS_UNKNOWN: { label: 'Unknown', color: 'warning' },
};

interface ProtectionStatusChipProps {
  status: string | null | undefined;
  size?: 'small' | 'medium';
}

export function ProtectionStatusChip({ status, size = 'small' }: ProtectionStatusChipProps) {
  const meta = STATUS_META[String(status || '').toUpperCase()] || STATUS_META.STATUS_UNKNOWN;
  return <Chip label={meta.label} color={meta.color} size={size} variant="filled" />;
}
