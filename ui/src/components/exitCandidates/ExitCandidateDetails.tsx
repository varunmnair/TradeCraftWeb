import { Box, Chip, Divider, Stack, Typography } from '@mui/material';
import type { ReactNode } from 'react';
import type { ExitCandidate } from '../../types';
import { StatusChip } from '../StatusChip';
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
  finiteNumber,
  formatAge,
  formatBoolean,
  formatEvaluatedAt,
  formatOptionalCurrency,
  formatPlainPercent,
  formatQuantity,
  formatSignedPercent,
  getAtr,
  getAveragePrice,
  getDataQualityDetails,
  getDecisionTrace,
  getTriggerCalculation,
  isExitCandidateSelectable,
  isIndicativeTrigger,
} from './exitCandidateDisplay';

interface ExitCandidateDetailsProps {
  candidate: ExitCandidate;
  /** Tighter spacing for inline mobile expansion. */
  compact?: boolean;
}

interface DetailItemProps {
  label: string;
  value: ReactNode;
  valueColor?: string;
}

function DetailItem({ label, value, valueColor }: DetailItemProps) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" component="div">
        {label}
      </Typography>
      <Box sx={{ typography: 'body2', fontWeight: 600, color: valueColor ?? 'text.primary' }}>
        {value}
      </Box>
    </Box>
  );
}

function DetailGrid({ children, compact }: { children: ReactNode; compact?: boolean }) {
  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: {
          xs: 'repeat(2, minmax(0, 1fr))',
          sm: 'repeat(3, minmax(0, 1fr))',
        },
        gap: compact ? 1.25 : 1.5,
        columnGap: 2,
      }}
    >
      {children}
    </Box>
  );
}

function qualityValueColor(value: unknown): string {
  if (value === false) return 'warning.main';
  return 'text.primary';
}

export function ExitCandidateDetails({ candidate, compact = false }: ExitCandidateDetailsProps) {
  const metrics = candidate.supporting_metrics ?? {};
  const quality = getDataQualityDetails(candidate);
  const averagePrice = getAveragePrice(candidate);
  const atr = getAtr(candidate);
  const selectable = isExitCandidateSelectable(candidate);
  const reasons = Array.isArray(candidate.reasons) ? candidate.reasons : [];
  const trendMetrics = metrics.trend_metrics && typeof metrics.trend_metrics === 'object'
    ? metrics.trend_metrics as Record<string, unknown>
    : {};
  const triggerDetails = getTriggerCalculation(candidate);
  const decisionTrace = getDecisionTrace(candidate);
  const indicativeTrigger = isIndicativeTrigger(candidate);

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: compact ? 1.5 : 2 }}>
      <Box>
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ mb: 1 }}>
          <StatusChip
            status={candidate.exit_action}
            label={exitActionLabel(candidate.exit_action)}
            tone={exitActionTone(candidate.exit_action)}
            showIcon
          />
          <StatusChip
            status={candidate.urgency}
            label={exitUrgencyLabel(candidate.urgency)}
            tone={exitUrgencyTone(candidate.urgency)}
            showIcon
          />
          <Chip
            size="small"
            variant="outlined"
            label={exitStrategyLabel(candidate.exit_strategy)}
          />
          <StatusChip
            status={candidate.trend}
            label={`Trend: ${exitTrendLabel(candidate.trend)}`}
            tone={exitTrendTone(candidate.trend)}
          />
        </Stack>
        <Typography variant="body2" color="text.secondary">
          {selectable
            ? 'The backend marks this recommendation as selectable for review.'
            : 'The backend marks this recommendation as not selectable.'}
        </Typography>
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
          Why this recommendation?
        </Typography>
        <Typography variant="body2" color="text.primary">
          {reasons[0] ?? 'The backend did not return a primary explanation.'}
        </Typography>
        {decisionTrace.primary_rule ? (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
            Primary rule: {String(decisionTrace.primary_rule)}
            {Array.isArray(decisionTrace.suppressed_lower_priority_rules) && decisionTrace.suppressed_lower_priority_rules.length > 0
              ? ` · Suppressed: ${(decisionTrace.suppressed_lower_priority_rules as unknown[]).map(String).join(', ')}`
              : ''}
          </Typography>
        ) : null}
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
          Supporting reasons
        </Typography>
        {reasons.length > 0 ? (
          <Box component="ul" sx={{ m: 0, pl: 2.5, display: 'grid', gap: 0.5 }}>
            {reasons.map((reason, index) => (
              <Typography component="li" variant="body2" key={`${index}-${reason}`}>
                {reason}
              </Typography>
            ))}
          </Box>
        ) : (
          <Typography variant="body2" color="text.secondary">
            No additional reasons were returned.
          </Typography>
        )}
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          Key metrics
        </Typography>
        <DetailGrid compact={compact}>
          <DetailItem label="Profit" value={formatSignedPercent(candidate.profit_pct)} />
          <DetailItem label="Holding age" value={formatAge(candidate.holding_age_days)} />
          <DetailItem label="CMP" value={formatOptionalCurrency(candidate.cmp)} />
          <DetailItem label="Average price" value={formatOptionalCurrency(averagePrice)} />
          <DetailItem
            label="Allocation utilization"
            value={formatPlainPercent(candidate.allocation_utilization_pct)}
          />
          <DetailItem
            label="Suggested quantity"
            value={selectable ? formatQuantity(candidate.suggested_sell_quantity) : '—'}
          />
          <DetailItem
            label={indicativeTrigger ? 'Indicative trigger' : 'Suggested trigger'}
            value={selectable ? formatOptionalCurrency(candidate.suggested_trigger) : formatOptionalCurrency(candidate.suggested_trigger)}
          />
          <DetailItem
            label="Trigger gap"
            value={formatPlainPercent(candidate.trigger_gap_pct)}
          />
          <DetailItem
            label="Trigger method"
            value={candidate.trigger_method ? candidate.trigger_method : '—'}
          />
          <DetailItem
            label="ATR14"
            value={formatOptionalCurrency(atr)}
          />
          <DetailItem label="EMA20" value={formatOptionalCurrency(trendMetrics.ema_fast)} />
          <DetailItem label="EMA50" value={formatOptionalCurrency(trendMetrics.ema_slow)} />
          <DetailItem
            label="EMA20 slope"
            value={formatPlainPercent(trendMetrics.ema_fast_slope_pct)}
          />
          <DetailItem label="Recent support" value={formatOptionalCurrency(trendMetrics.support)} />
          <DetailItem label="Recent resistance" value={formatOptionalCurrency(trendMetrics.resistance)} />
          <DetailItem
            label="Estimated proceeds"
            value={formatOptionalCurrency(candidate.estimated_proceeds)}
          />
          <DetailItem
            label="Data quality"
            value={
              <StatusChip
                status={candidate.data_quality}
                label={exitDataQualityLabel(candidate.data_quality)}
                tone={exitDataQualityTone(candidate.data_quality)}
              />
            }
          />
          <DetailItem label="Evaluated at" value={formatEvaluatedAt(candidate.evaluated_at)} />
        </DetailGrid>
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          Supporting metrics
        </Typography>
        <DetailGrid compact={compact}>
          <DetailItem label="Quantity held" value={formatQuantity(metrics.quantity)} />
          <DetailItem label="Sellable quantity" value={formatQuantity(metrics.sellable_quantity)} />
          <DetailItem label="Reserved by SELL orders" value={formatQuantity(metrics.reserved_sell_quantity)} />
          <DetailItem label="Available to sell" value={formatQuantity(metrics.available_sell_quantity)} />
          <DetailItem label="Allocation band" value={metrics.allocation_band ? String(metrics.allocation_band) : '—'} />
          <DetailItem label="Candles available" value={formatQuantity(metrics.candles_available)} />
          <DetailItem
            label="Existing SELL trigger"
            value={formatOptionalCurrency(metrics.existing_sell_trigger)}
          />
          <DetailItem
            label="Broker protection"
            value={
              metrics.broker_protection && typeof metrics.broker_protection === 'object'
                ? String((metrics.broker_protection as Record<string, unknown>).status ?? 'Unverified')
                : 'Unverified'
            }
          />
          <DetailItem
            label="DA status"
            value={
              metrics.da && typeof metrics.da === 'object'
                ? String((metrics.da as Record<string, unknown>).eligible ? 'Recovery eligible' : ((metrics.da as Record<string, unknown>).participation ? 'DA participant' : 'Not applicable'))
                : '—'
            }
          />
          <DetailItem
            label="Holding age source"
            value={metrics.holding_age_reason ? String(metrics.holding_age_reason) : '—'}
          />
        </DetailGrid>
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          Trigger calculation
        </Typography>
        <DetailGrid compact={compact}>
          <DetailItem label="Method" value={candidate.trigger_method ? candidate.trigger_method : '—'} />
          <DetailItem label="Reason" value={candidate.trigger_reason ? candidate.trigger_reason : '—'} />
          <DetailItem label="ATR trigger" value={formatOptionalCurrency(triggerDetails.atr_trigger)} />
          <DetailItem label="Structure trigger" value={formatOptionalCurrency(triggerDetails.structure_trigger)} />
          <DetailItem label="Recent support" value={formatOptionalCurrency(triggerDetails.recent_support)} />
          <DetailItem label="ATR14" value={formatOptionalCurrency(triggerDetails.atr14)} />
        </DetailGrid>
        {candidate.trigger_warnings && candidate.trigger_warnings.length > 0 ? (
          <Box component="ul" sx={{ m: 0, mt: 1, pl: 2.5 }}>
            {candidate.trigger_warnings.map((warning) => (
              <Typography component="li" variant="caption" color="warning.main" key={warning}>
                {warning}
              </Typography>
            ))}
          </Box>
        ) : null}
        {indicativeTrigger ? (
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
            Indicative Trigger: this is an analytical value and is not an actionable SELL recommendation.
          </Typography>
        ) : null}
      </Box>

      <Divider />

      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          Data quality
        </Typography>
        <DetailGrid compact={compact}>
          <DetailItem label="Holdings fresh" value={formatBoolean(quality.holdings_fresh)} valueColor={qualityValueColor(quality.holdings_fresh)} />
          <DetailItem label="CMP fresh" value={formatBoolean(quality.cmp_fresh)} valueColor={qualityValueColor(quality.cmp_fresh)} />
          <DetailItem label="OHLCV available" value={formatBoolean(quality.ohlcv_available)} valueColor={qualityValueColor(quality.ohlcv_available)} />
          <DetailItem label="Trade history reliable" value={formatBoolean(quality.trade_history_reliable)} valueColor={qualityValueColor(quality.trade_history_reliable)} />
          <DetailItem label="Sellable quantity confidence" value={quality.sellable_quantity_confidence ? String(quality.sellable_quantity_confidence) : '—'} />
          <DetailItem label="Existing SELL order state" value={quality.existing_sell_order_state ? String(quality.existing_sell_order_state) : '—'} />
        </DetailGrid>
        {candidate.data_quality === 'PARTIAL' || candidate.data_quality === 'UNAVAILABLE' ? (
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
            {candidate.data_quality === 'UNAVAILABLE'
              ? 'Required holding or market data is unavailable. This recommendation cannot be selected for review.'
              : 'Some inputs are incomplete. This recommendation can only be selected when the backend marks it selectable.'}
          </Typography>
        ) : null}
        {selectable && finiteNumber(candidate.suggested_sell_quantity) == null ? (
          <Typography variant="body2" color="warning.main" sx={{ mt: 1 }}>
            The backend did not return a suggested quantity.
          </Typography>
        ) : null}
      </Box>
    </Box>
  );
}
