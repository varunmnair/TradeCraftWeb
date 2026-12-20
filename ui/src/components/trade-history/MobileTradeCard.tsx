import { memo, useState } from 'react';
import type { ReactNode } from 'react';
import {
  Box,
  CardActionArea,
  Chip,
  Divider,
  Typography,
} from '@mui/material';
import {
  formatMissing,
} from '../tradeTable/formatters';
import type { TradeHistoryRow } from './tradeHistoryDisplay';
import {
  formatTradeCurrency,
  formatTradeDate,
  formatTradeDateTime,
  formatTradeQuantity,
  formatTradeSide,
  formatTradeSource,
} from './tradeHistoryDisplay';

interface MobileTradeCardProps {
  trade: TradeHistoryRow;
  primaryFields?: string[];
  detailFields?: string[];
}

const DEFAULT_PRIMARY = [
  'quantity',
  'price',
  'trade_value',
];

const DEFAULT_DETAIL = [
  'trade_date',
  'source',
  'trade_id',
  'order_id',
  'order_execution_time',
];

function DetailRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <Box
      sx={{
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'flex-start',
        gap: 2,
        py: 0.55,
        borderBottom: '1px solid',
        borderColor: 'divider',
      }}
    >
      <Typography variant="body2" color="text.secondary" sx={{ flexShrink: 0 }}>
        {label}
      </Typography>
      <Typography variant="body2" sx={{ fontWeight: 600, textAlign: 'right', minWidth: 0 }}>
        {value}
      </Typography>
    </Box>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" display="block">
        {label}
      </Typography>
      <Typography
        variant="body2"
        noWrap
        title={value}
        sx={{ fontWeight: 700, fontSize: '0.875rem' }}
      >
        {value}
      </Typography>
    </Box>
  );
}

function MobileTradeCardBase({ trade, primaryFields, detailFields }: MobileTradeCardProps) {
  const [expanded, setExpanded] = useState(false);
  const side = formatTradeSide(trade.side);
  const isBuy = side === 'BUY';
  const primary = primaryFields && primaryFields.length
    ? primaryFields.filter((field) => DEFAULT_PRIMARY.includes(field))
    : DEFAULT_PRIMARY;
  const visiblePrimary = primary.length ? primary : DEFAULT_PRIMARY;
  const detail = detailFields && detailFields.length ? detailFields : DEFAULT_DETAIL;

  const metricMap: Record<string, { label: string; value: string }> = {
    quantity: { label: 'Qty', value: formatTradeQuantity(trade.quantity) },
    price: { label: 'Price', value: formatTradeCurrency(trade.price) },
    trade_value: { label: 'Value', value: formatTradeCurrency(trade.trade_value) },
  };

  const detailRows: Array<{ id: string; node: ReactNode }> = [
    { id: 'trade_date', node: <DetailRow label="Execution date" value={formatTradeDate(trade.trade_date)} /> },
    { id: 'source', node: <DetailRow label="Source" value={formatTradeSource(trade.source)} /> },
    { id: 'trade_id', node: <DetailRow label="Trade ID" value={formatMissing(trade.trade_id)} /> },
    { id: 'order_id', node: <DetailRow label="Order ID" value={formatMissing(trade.order_id)} /> },
    {
      id: 'order_execution_time',
      node: (
        <DetailRow
          label="Executed at"
          value={trade.order_execution_time ? formatTradeDateTime(trade.order_execution_time) : '—'}
        />
      ),
    },
  ];

  return (
    <Box
      component="article"
      sx={{
        border: 1,
        borderColor: 'divider',
        borderRadius: 1,
        bgcolor: 'background.paper',
        overflow: 'hidden',
      }}
    >
      <CardActionArea
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
        sx={{ p: 1.5, '&:focus': { outline: 'none' } }}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 1, minWidth: 0 }}>
          <Typography variant="subtitle1" noWrap title={trade.symbol} sx={{ fontWeight: 800, letterSpacing: 0.3, minWidth: 0 }}>
            {trade.symbol}
          </Typography>
          <Chip
            label={side}
            size="small"
            color={isBuy ? 'success' : 'error'}
            variant="outlined"
            sx={{ fontWeight: 700, flexShrink: 0 }}
          />
        </Box>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.25 }}>
          {formatTradeDate(trade.trade_date)} · {formatTradeSource(trade.source)}
        </Typography>
        <Box
          sx={{
            display: 'grid',
            gridTemplateColumns: `repeat(${visiblePrimary.length}, minmax(0, 1fr))`,
            gap: 1,
            mt: 1.25,
          }}
        >
          {visiblePrimary.map((field) => (
            <Metric key={field} label={metricMap[field].label} value={metricMap[field].value} />
          ))}
        </Box>
        <Typography variant="body2" color="primary" sx={{ mt: 1.25, fontWeight: 700 }}>
          {expanded ? 'Hide Details' : 'View Details'}
        </Typography>
      </CardActionArea>

      {expanded && (
        <Box sx={{ px: 1.5, py: 1 }}>
          <Divider sx={{ mb: 0.5 }} />
          {detailRows.filter((row) => detail.includes(row.id)).map((row) => (
            <Box key={row.id}>{row.node}</Box>
          ))}
        </Box>
      )}
    </Box>
  );
}

export const MobileTradeCard = memo(MobileTradeCardBase);
