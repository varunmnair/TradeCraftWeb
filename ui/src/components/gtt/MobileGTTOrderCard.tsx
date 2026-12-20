import { memo, useState } from 'react';
import {
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  Chip,
  Collapse,
  IconButton,
  Typography,
} from '@mui/material';
import {
  ExpandMore as ExpandIcon,
  Delete as DeleteIcon,
  Tune as NormalizeIcon,
  TrendingUp as RevisionIcon,
} from '@mui/icons-material';
import { ProtectionStatusChip } from './ProtectionStatusChip';
import type { GTTOrder } from './gttDisplay';
import {
  brokerLabel,
  formatCurrency,
  formatDateTime,
  formatNumber,
  orderPrice,
  orderProtectionStatus,
  orderSide,
  orderStatus,
  orderSuggestedTrigger,
  orderTriggerGap,
} from './gttDisplay';

interface MobileGTTOrderCardProps {
  order: GTTOrder;
  selected: boolean;
  duplicate: boolean;
  onToggleSelect: () => void;
  onDelete: () => void;
  onNormalize?: () => void;
  onRevise?: () => void;
}

function MobileGTTOrderCardBase({
  order,
  selected,
  duplicate,
  onToggleSelect,
  onDelete,
  onNormalize,
  onRevise,
}: MobileGTTOrderCardProps) {
  const [expanded, setExpanded] = useState(false);
  const side = orderSide(order);
  const status = orderStatus(order);

  return (
    <Card sx={{ mb: 1.5, overflow: 'hidden' }}>
      <CardContent sx={{ p: 1.5, '&:last-child': { pb: 1.5 } }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, minWidth: 0 }}>
          <Checkbox
            checked={selected}
            onChange={onToggleSelect}
            size="small"
            inputProps={{ 'aria-label': `Select ${order.Symbol}` }}
          />
          <Box sx={{ minWidth: 0, flex: 1 }}>
            <Typography variant="subtitle1" fontWeight={800} noWrap>
              {order.Symbol}
            </Typography>
            <Typography variant="caption" color="text.secondary" noWrap display="block">
              {order.Exchange} · {brokerLabel(order)}
            </Typography>
          </Box>
          <Chip label={side} size="small" color={side === 'SELL' ? 'error' : 'success'} />
          <Chip label={status} size="small" variant="outlined" />
          <IconButton
            size="small"
            onClick={() => setExpanded((value) => !value)}
            aria-label={expanded ? 'Collapse order details' : 'Expand order details'}
          >
            <ExpandIcon
              sx={{ transform: expanded ? 'rotate(180deg)' : 'none' }}
              fontSize="small"
            />
          </IconButton>
        </Box>

        <Box
          sx={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 1, mt: 1.5 }}
        >
          <Box>
            <Typography variant="caption" color="text.secondary" display="block">
              {side === 'SELL' ? 'CMP' : 'Trigger'}
            </Typography>
            <Typography variant="body2" fontWeight={700} noWrap>
              {formatNumber(side === 'SELL' ? order.LTP : order['Trigger Price'])}
            </Typography>
          </Box>
          <Box>
            <Typography variant="caption" color="text.secondary" display="block">
              {side === 'SELL' ? 'Current Trigger' : 'Order Price'}
            </Typography>
            <Typography variant="body2" fontWeight={700} noWrap>
              {formatNumber(side === 'SELL' ? order['Trigger Price'] : orderPrice(order))}
            </Typography>
          </Box>
          <Box>
            <Typography variant="caption" color="text.secondary" display="block">
              {side === 'SELL' ? 'Suggested Trigger' : 'Qty'}
            </Typography>
            <Typography variant="body2" fontWeight={700} noWrap>
              {side === 'SELL' ? formatNumber(orderSuggestedTrigger(order)) : order.Qty}
            </Typography>
          </Box>
        </Box>

        {side === 'SELL' ? (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 1, flexWrap: 'wrap' }}>
            <ProtectionStatusChip status={orderProtectionStatus(order)} />
            {order['Revision Available'] === false && order['Revision Reason'] ? (
              <Typography variant="caption" color="text.secondary" sx={{ minWidth: 0 }}>
                {order['Revision Reason']}
              </Typography>
            ) : null}
          </Box>
        ) : null}

        {duplicate && <Chip label="DUPLICATE SYMBOL" size="small" color="warning" sx={{ mt: 1 }} />}

        <Collapse in={expanded} unmountOnExit>
          <Box sx={{ mt: 1.5, pt: 1.5, borderTop: 1, borderColor: 'divider' }}>
            <Typography variant="body2" color="text.secondary">
              GTT / Order ID:{' '}
              <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                {order['GTT ID'] || '-'}
              </Box>
            </Typography>
            {side === 'SELL' ? (
              <>
                <Typography variant="body2" color="text.secondary">
                  Quantity:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {order.Qty}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Limit Price:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {order['Order Price'] == null ? 'Trigger only' : formatNumber(order['Order Price'])}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Trigger Gap:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatNumber(orderTriggerGap(order))}%
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  ATR:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatNumber(order.ATR, 4)}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Protected / Unprotected:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {order['Protected Qty'] ?? 'N/A'} / {order['Unprotected Qty'] ?? 'N/A'}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Broker:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {brokerLabel(order)}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Exit Strategy:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {String((order as unknown as Record<string, unknown>).ExitStrategy || 'Not linked')}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Last Trigger Change:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatDateTime(order['Last Revised At'])}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Creation Time:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatDateTime(order['Created At'])}
                  </Box>
                </Typography>
              </>
            ) : (
              <>
                <Typography variant="body2" color="text.secondary">
                  CMP:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatNumber(order.LTP)}
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Variance:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatNumber(order['Variance (%)'])}%
                  </Box>
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Order value:{' '}
                  <Box component="span" sx={{ color: 'text.primary', fontWeight: 700 }}>
                    {formatCurrency(order['Buy Amount'] ?? order.Qty * (orderPrice(order) || 0))}
                  </Box>
                </Typography>
              </>
            )}
            <Box sx={{ display: 'flex', gap: 1, mt: 1.5, flexWrap: 'wrap' }}>
              {side === 'SELL' && onRevise ? (
                <Button
                  size="small"
                  variant="contained"
                  color="info"
                  startIcon={<RevisionIcon />}
                  onClick={onRevise}
                  sx={{ minHeight: 40, flex: '1 1 150px' }}
                >
                  Review Revision
                </Button>
              ) : null}
              <Button
                size="small"
                variant="outlined"
                color="error"
                startIcon={<DeleteIcon />}
                onClick={onDelete}
                sx={{ minHeight: 40, flex: '1 1 150px' }}
              >
                {side === 'SELL' ? 'Cancel SELL GTT' : 'Delete'}
              </Button>
              {side !== 'SELL' && onNormalize ? (
                <Button
                  size="small"
                  variant="outlined"
                  color="info"
                  startIcon={<NormalizeIcon />}
                  onClick={onNormalize}
                  sx={{ minHeight: 40, flex: '1 1 150px' }}
                >
                  Normalize
                </Button>
              ) : null}
            </Box>
          </Box>
        </Collapse>
      </CardContent>
    </Card>
  );
}

export const MobileGTTOrderCard = memo(MobileGTTOrderCardBase);
