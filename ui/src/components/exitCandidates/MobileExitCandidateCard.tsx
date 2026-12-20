import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import {
  Box,
  Button,
  Checkbox,
  Chip,
  Collapse,
  Divider,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import {
  ExpandLess as CollapseIcon,
  ExpandMore as ExpandIcon,
} from '@mui/icons-material';
import type { ExitCandidate } from '../../types';
import { StatusChip } from '../StatusChip';
import { signedValueColor } from '../tradeTable/formatters';
import { ExitCandidateDetails } from './ExitCandidateDetails';
import {
  exitActionLabel,
  exitActionTone,
  exitDataQualityLabel,
  exitDataQualityTone,
  exitStrategyLabel,
  exitTrendLabel,
  exitTrendTone,
  exitUrgencyLabel,
  exitUrgencyTone,
  formatAge,
  formatOptionalCurrency,
  formatPlainPercent,
  formatQuantity,
  formatSignedPercent,
  getAveragePrice,
  isExitCandidateSelectable,
  isIndicativeTrigger,
  recommendationLabel,
} from './exitCandidateDisplay';

interface MobileExitCandidateCardProps {
  candidate: ExitCandidate;
  selected: boolean;
  onToggleSelect: () => void;
  primaryFields?: string[];
}

const REQUIRED_PRIMARY_FIELDS = new Set([
  'symbol',
  'recommendation',
  'exit_action',
  'trend',
  'urgency',
  'profit_pct',
  'suggested_sell_quantity',
  'suggested_trigger',
  'data_quality',
]);

interface MiniMetric {
  label: string;
  value: ReactNode;
  color?: string;
}

function MiniMetricRow({ label, value, color }: MiniMetric) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" component="div" noWrap>
        {label}
      </Typography>
      <Box sx={{ typography: 'body2', fontWeight: 600, color: color ?? 'text.primary', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
        {value}
      </Box>
    </Box>
  );
}

export function MobileExitCandidateCard({
  candidate,
  selected,
  onToggleSelect,
  primaryFields = [],
}: MobileExitCandidateCardProps) {
  const [expanded, setExpanded] = useState(false);
  const selectable = isExitCandidateSelectable(candidate);

  const extraMetrics = useMemo(
    () => buildExtraMetrics(candidate, primaryFields),
    [candidate, primaryFields],
  );

  return (
    <Paper
      component="article"
      variant="outlined"
      sx={{
        borderColor: selected ? 'primary.main' : undefined,
        borderWidth: selected ? 2 : 1,
        overflow: 'hidden',
      }}
    >
      <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 0.5, p: 1.25 }}>
        <Checkbox
          checked={selected}
          onChange={onToggleSelect}
          disabled={!selectable}
          inputProps={{
            'aria-label': `Select ${candidate.symbol} for exit review`,
          }}
          sx={{ p: 1, mt: -0.5 }}
        />
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ mb: 1 }}>
            <Typography
              variant="subtitle1"
              component="h3"
              sx={{ fontWeight: 700, lineHeight: 1.3, overflowWrap: 'anywhere' }}
            >
              {candidate.symbol}
            </Typography>
            <StatusChip
              status={candidate.exit_action}
              label={recommendationLabel(candidate)}
              tone={exitActionTone(candidate.exit_action)}
            />
            <StatusChip
              status={candidate.urgency}
              label={exitUrgencyLabel(candidate.urgency)}
              tone={exitUrgencyTone(candidate.urgency)}
            />
            <StatusChip
              status={candidate.trend}
              label={exitTrendLabel(candidate.trend)}
              tone={exitTrendTone(candidate.trend)}
            />
            {candidate.data_quality !== 'COMPLETE' ? (
              <StatusChip
                status={candidate.data_quality}
                label={exitDataQualityLabel(candidate.data_quality)}
                tone={exitDataQualityTone(candidate.data_quality)}
                showIcon
              />
            ) : null}
          </Stack>

          <Box
            sx={{
              display: 'grid',
              gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
              gap: 1,
              columnGap: 1.5,
            }}
          >
            <MiniMetricRow
              label="Profit"
              value={formatSignedPercent(candidate.profit_pct)}
              color={signedValueColor(candidate.profit_pct)}
            />
            <MiniMetricRow
              label="Suggested qty"
              value={selectable ? formatQuantity(candidate.suggested_sell_quantity) : '—'}
            />
            <MiniMetricRow
              label={isIndicativeTrigger(candidate) ? 'Indicative trigger' : 'Suggested trigger'}
              value={selectable ? formatOptionalCurrency(candidate.suggested_trigger) : '—'}
            />
            <MiniMetricRow
              label="Data quality"
              value={exitDataQualityLabel(candidate.data_quality)}
            />
            {extraMetrics.map((metric) => (
              <MiniMetricRow key={metric.label} {...metric} />
            ))}
          </Box>

          <Divider sx={{ my: 1 }} />

          <Button
            size="small"
            variant="text"
            fullWidth
            endIcon={expanded ? <CollapseIcon /> : <ExpandIcon />}
            onClick={() => setExpanded((value) => !value)}
            aria-expanded={expanded}
            sx={{ justifyContent: 'space-between', minHeight: 44, px: 0.5 }}
          >
            Why this recommendation?
          </Button>
        </Box>
      </Box>

      <Collapse in={expanded} timeout="auto" unmountOnExit>
        <Box sx={{ px: 1.5, pb: 1.5, pt: 0.5, borderTop: 1, borderColor: 'divider' }}>
          <ExitCandidateDetails candidate={candidate} compact />
        </Box>
      </Collapse>
    </Paper>
  );
}

function buildExtraMetrics(candidate: ExitCandidate, primaryFields: string[]): MiniMetric[] {
  const seen = new Set<string>();
  const metrics: MiniMetric[] = [];

  for (const field of primaryFields) {
    if (REQUIRED_PRIMARY_FIELDS.has(field) || seen.has(field)) continue;
    const metric = metricForField(candidate, field);
    if (!metric) continue;
    seen.add(field);
    metrics.push(metric);
  }

  return metrics;
}

function metricForField(candidate: ExitCandidate, field: string): MiniMetric | null {
  switch (field) {
    case 'trend':
      return {
        label: 'Trend',
        value: (
          <StatusChip
            status={candidate.trend}
            label={exitTrendLabel(candidate.trend)}
            tone={exitTrendTone(candidate.trend)}
          />
        ),
      };
    case 'recommendation':
      return { label: 'Recommendation', value: recommendationLabel(candidate) };
    case 'exit_strategy':
      return { label: 'Exit strategy', value: exitStrategyLabel(candidate.exit_strategy) };
    case 'holding_age_days':
      return { label: 'Age', value: formatAge(candidate.holding_age_days) };
    case 'allocation_utilization_pct':
      return {
        label: 'Allocation used',
        value: formatPlainPercent(candidate.allocation_utilization_pct),
      };
    case 'cmp':
      return { label: 'CMP', value: formatOptionalCurrency(candidate.cmp) };
    case 'average_price':
      return { label: 'Average price', value: formatOptionalCurrency(getAveragePrice(candidate)) };
    case 'trigger_gap_pct':
      return { label: 'Trigger gap', value: formatPlainPercent(candidate.trigger_gap_pct) };
    case 'estimated_proceeds':
      return {
        label: 'Estimated proceeds',
        value: formatOptionalCurrency(candidate.estimated_proceeds),
      };
    case 'data_quality':
      return {
        label: 'Data quality',
        value: (
          <Chip
            size="small"
            variant="outlined"
            label={exitDataQualityLabel(candidate.data_quality)}
          />
        ),
      };
    default:
      return null;
  }
}
