import type { ReactNode } from 'react';
import {
  Box,
  Button,
  Chip,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Typography,
} from '@mui/material';
import { ResponsiveDialog } from '../ResponsiveDialog';
import { ProtectionStatusChip } from './ProtectionStatusChip';
import type { GTTOrder } from './gttDisplay';
import {
  brokerLabel,
  formatDateTime,
  formatNumber,
  orderPrice,
  orderProtectionStatus,
  orderSide,
  orderStatus,
  orderSuggestedTrigger,
  orderTriggerGap,
  orderValue,
} from './gttDisplay';

interface SellOrderDetailsDialogProps {
  open: boolean;
  order: GTTOrder | null;
  onClose: () => void;
}

function DetailField({ label, value }: { label: string; value: ReactNode }) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" display="block">
        {label}
      </Typography>
      <Typography variant="body2" fontWeight={700} sx={{ wordBreak: 'break-word' }}>
        {value}
      </Typography>
    </Box>
  );
}

/** Read-only detail view for a broker-backed SELL GTT order. */
export function SellOrderDetailsDialog({ open, order, onClose }: SellOrderDetailsDialogProps) {
  const exitStrategy = order
    ? String((order as unknown as Record<string, unknown>).ExitStrategy || 'Not linked')
    : 'Not linked';

  return (
    <ResponsiveDialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>
        <Typography variant="h6" component="div">
          SELL Order Details
        </Typography>
        {order ? (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 0.5 }}>
            <Typography variant="body2" color="text.secondary">
              {order.Symbol}
            </Typography>
            <Chip label={orderSide(order)} size="small" color="error" />
            <Chip label={orderStatus(order)} size="small" variant="outlined" />
            <ProtectionStatusChip status={orderProtectionStatus(order)} />
          </Box>
        ) : null}
      </DialogTitle>
      <DialogContent dividers>
        {order ? (
          <>
            <Box
              sx={{
                display: 'grid',
                gridTemplateColumns: { xs: 'repeat(2, minmax(0, 1fr))', sm: 'repeat(3, minmax(0, 1fr))' },
                gap: 2,
              }}
            >
              <DetailField label="Symbol" value={order.Symbol} />
              <DetailField label="Exchange" value={order.Exchange || 'N/A'} />
              <DetailField label="Broker account" value={brokerLabel(order)} />
              <DetailField label="Quantity" value={String(order.Qty ?? 'N/A')} />
              <DetailField label="Trigger price" value={formatNumber(order['Trigger Price'])} />
              <DetailField label="Limit price" value={formatNumber(orderPrice(order))} />
              <DetailField label="CMP" value={formatNumber(order.LTP)} />
              <DetailField label="Trigger gap" value={`${formatNumber(orderTriggerGap(order))}%`} />
              <DetailField label="Suggested trigger" value={formatNumber(orderSuggestedTrigger(order))} />
              <DetailField label="ATR" value={formatNumber(order.ATR, 4)} />
              <DetailField label="Status" value={orderStatus(order)} />
              <DetailField label="Protection" value={<ProtectionStatusChip status={orderProtectionStatus(order)} />} />
              <DetailField label="Protected quantity" value={String(order['Protected Qty'] ?? 'N/A')} />
              <DetailField label="Unprotected quantity" value={String(order['Unprotected Qty'] ?? 'N/A')} />
              <DetailField label="Holding quantity" value={String(order['Holding Qty'] ?? 'N/A')} />
              <DetailField label="Broker GTT ID" value={order['GTT ID'] || 'N/A'} />
              <DetailField label="Created at" value={formatDateTime(order['Created At'])} />
              <DetailField label="Updated at" value={formatDateTime(order['Updated At'])} />
              <DetailField label="Last trigger change" value={formatDateTime(order['Last Revised At'])} />
              <DetailField label="Estimated proceeds" value={formatNumber(orderValue(order))} />
              <DetailField label="Exit strategy" value={exitStrategy} />
            </Box>
            <Divider sx={{ my: 2 }} />
            <Typography variant="caption" color="text.secondary">
              Order status and identifiers are returned by the broker for the active session and are
              not inferred by this page. Refreshing re-reads the broker GTT list.
            </Typography>
          </>
        ) : null}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} variant="contained">
          Close
        </Button>
      </DialogActions>
    </ResponsiveDialog>
  );
}
