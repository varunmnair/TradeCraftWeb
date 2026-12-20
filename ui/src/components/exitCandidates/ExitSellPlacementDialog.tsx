import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  TextField,
  Typography,
} from '@mui/material';
import { ResponsiveDialog } from '../ResponsiveDialog';
import { api } from '../../api/client';
import type {
  ExitCandidate,
  ExitSellPlaceResponse,
  ExitSellPlaceOrderResult,
} from '../../types';
import { newPlacementKey } from '../../utils/placementIdempotency';
import {
  exitActionLabel,
  exitStrategyLabel,
  exitUrgencyLabel,
  finiteNumber,
  formatOptionalCurrency,
  formatPlainPercent,
  formatQuantity,
} from './exitCandidateDisplay';

interface ExitSellPlacementDialogProps {
  open: boolean;
  candidates: ExitCandidate[];
  sessionId: string;
  brokerConnectionId: number | null;
  brokerName: string | null;
  evaluatedAt: string;
  onClose: (result: ExitSellPlaceResponse | null) => void;
}

interface DraftOrder {
  candidate: ExitCandidate;
  quantity: string;
  trigger: string;
  limit: string;
}

interface OrderValidation {
  quantity?: string;
  trigger?: string;
  limit?: string;
}

interface PlacementTotals {
  count: number;
  quantity: number;
  proceeds: number;
}

function isUpstox(brokerName: string | null): boolean {
  return String(brokerName || '').trim().toLowerCase() === 'upstox';
}

function tickAligned(value: number, tick: number): boolean {
  const units = Math.round(value / tick);
  return Math.abs(units * tick - value) < 0.0001;
}

function sellableQuantity(candidate: ExitCandidate): number {
  const metrics = candidate.supporting_metrics ?? {};
  return (
    finiteNumber(metrics.available_sell_quantity)
    ?? finiteNumber(metrics.sellable_quantity)
    ?? finiteNumber(candidate.suggested_sell_quantity)
    ?? 0
  );
}

function validateOrder(
  order: DraftOrder,
  brokerName: string | null,
): OrderValidation {
  const errors: OrderValidation = {};
  const cmp = finiteNumber(order.candidate.cmp);
  const quantity = finiteNumber(order.quantity);
  const trigger = finiteNumber(order.trigger);
  const limit = finiteNumber(order.limit);
  const available = sellableQuantity(order.candidate);
  const broker = String(brokerName || '').trim().toLowerCase();

  if (quantity == null || quantity <= 0 || !Number.isInteger(quantity)) {
    errors.quantity = 'Enter a positive whole quantity.';
  } else if (quantity > available) {
    errors.quantity = `Maximum confirmed sellable quantity is ${available}.`;
  }

  if (trigger == null || trigger <= 0) {
    errors.trigger = 'Enter a positive trigger price.';
  } else if (cmp != null && trigger >= cmp) {
    errors.trigger = 'Protective SELL trigger must be below CMP.';
  } else if (broker === 'zerodha' && !tickAligned(trigger, 0.05)) {
    errors.trigger = 'Zerodha trigger must align to the 0.05 tick size.';
  } else if (broker === 'upstox' && Math.abs(trigger - Math.round(trigger)) > 0.005) {
    errors.trigger = 'Upstox trigger must be a whole rupee value.';
  }

  if (broker === 'upstox') {
    if (order.limit.trim() !== '') {
      errors.limit = 'Upstox SELL GTT does not support a separate limit price.';
    }
  } else if (limit == null || limit <= 0) {
    errors.limit = 'Enter a positive limit price.';
  } else if (trigger != null && limit > trigger) {
    errors.limit = 'Limit price cannot exceed the trigger price.';
  } else if (broker === 'zerodha' && !tickAligned(limit, 0.05)) {
    errors.limit = 'Zerodha limit must align to the 0.05 tick size.';
  }

  return errors;
}

function buildDrafts(candidates: ExitCandidate[], brokerName: string | null): DraftOrder[] {
  const upstox = isUpstox(brokerName);
  return candidates.map((candidate) => {
    const trigger = finiteNumber(candidate.suggested_trigger);
    return {
      candidate,
      quantity: String(Math.max(1, Math.round(finiteNumber(candidate.suggested_sell_quantity) ?? 0))),
      trigger: trigger == null ? '' : String(trigger),
      limit: upstox || trigger == null ? '' : String(trigger),
    };
  });
}

function resultStatusTone(status: string): 'success' | 'error' | 'warning' | 'default' {
  const normalized = status.toLowerCase();
  if (normalized === 'success') return 'success';
  if (normalized === 'failed') return 'error';
  if (normalized === 'uncertain') return 'warning';
  return 'default';
}

function ResultOrderCard({ result }: { result: ExitSellPlaceOrderResult }) {
  return (
    <Box
      sx={{
        border: 1,
        borderColor: 'divider',
        borderRadius: 2,
        p: 1.5,
        minWidth: 0,
      }}
    >
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Typography variant="subtitle2" sx={{ fontWeight: 800, flex: 1, minWidth: 80 }}>
          {result.symbol}
        </Typography>
        <Chip
          size="small"
          label={result.status}
          color={resultStatusTone(result.status)}
          variant={result.status.toLowerCase() === 'success' ? 'filled' : 'outlined'}
        />
      </Box>
      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
          gap: 1,
          mt: 1.25,
        }}
      >
        <Box>
          <Typography variant="caption" color="text.secondary" display="block">
            Quantity
          </Typography>
          <Typography variant="body2" fontWeight={700}>
            {formatQuantity(result.quantity)}
          </Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary" display="block">
            Trigger
          </Typography>
          <Typography variant="body2" fontWeight={700}>
            {formatOptionalCurrency(result.trigger_price)}
          </Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary" display="block">
            Limit
          </Typography>
          <Typography variant="body2" fontWeight={700}>
            {result.limit_price == null ? 'Trigger only' : formatOptionalCurrency(result.limit_price)}
          </Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary" display="block">
            Broker Order/GTT ID
          </Typography>
          <Typography variant="body2" fontWeight={700} sx={{ wordBreak: 'break-word' }}>
            {result.broker_order_id || '—'}
          </Typography>
        </Box>
      </Box>
      {result.message ? (
        <Typography
          variant="caption"
          color={result.status.toLowerCase() === 'success' ? 'text.secondary' : 'error.main'}
          display="block"
          sx={{ mt: 1, wordBreak: 'break-word' }}
        >
          {result.message}
        </Typography>
      ) : null}
    </Box>
  );
}

export function ExitSellPlacementDialog({
  open,
  candidates,
  sessionId,
  brokerConnectionId,
  brokerName,
  evaluatedAt,
  onClose,
}: ExitSellPlacementDialogProps) {
  const [drafts, setDrafts] = useState<DraftOrder[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [response, setResponse] = useState<ExitSellPlaceResponse | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const idempotencyKey = useRef(newPlacementKey('exit-sell-gtt'));

  useEffect(() => {
    if (!open) return;
    setDrafts(buildDrafts(candidates, brokerName));
    setSubmitting(false);
    setAttempted(false);
    setResponse(null);
    setSubmitError(null);
    idempotencyKey.current = newPlacementKey('exit-sell-gtt');
  }, [open, candidates, brokerName]);

  const upstox = isUpstox(brokerName);

  const validation = useMemo(
    () => Object.fromEntries(
      drafts.map((order) => [order.candidate.candidate_id, validateOrder(order, brokerName)]),
    ),
    [drafts, brokerName],
  );

  const hasErrors = useMemo(
    () => Object.values(validation).some((errors) => Object.keys(errors).length > 0),
    [validation],
  );

  const totals = useMemo<PlacementTotals>(() => {
    return drafts.reduce<PlacementTotals>((acc, order) => {
      const quantity = finiteNumber(order.quantity);
      const trigger = finiteNumber(order.trigger);
      const limit = finiteNumber(order.limit);
      const price = limit ?? trigger;
      if ((quantity ?? 0) > 0) acc.quantity += quantity ?? 0;
      if ((quantity ?? 0) > 0 && (price ?? 0) > 0) {
        acc.proceeds += (quantity ?? 0) * (price ?? 0);
      }
      return acc;
    }, { count: drafts.length, quantity: 0, proceeds: 0 });
  }, [drafts]);

  const updateDraft = useCallback((candidateId: string, field: 'quantity' | 'trigger' | 'limit', value: string) => {
    setDrafts((current) => current.map((draft) => (
      draft.candidate.candidate_id === candidateId ? { ...draft, [field]: value } : draft
    )));
  }, []);

  const resultCounts = useMemo(() => {
    const results = response?.results ?? [];
    return {
      selected: results.length,
      success: results.filter((r) => r.status.toLowerCase() === 'success').length,
      failed: results.filter((r) => r.status.toLowerCase() === 'failed').length,
      uncertain: results.filter((r) => r.status.toLowerCase() === 'uncertain').length,
      skipped: results.filter((r) => !['success', 'failed', 'uncertain'].includes(r.status.toLowerCase())).length,
    };
  }, [response]);

  const handleSubmit = useCallback(async () => {
    if (submitting || attempted || drafts.length === 0 || hasErrors) return;
    setSubmitting(true);
    setSubmitError(null);
    setAttempted(true);
    try {
      const result = await api.placeExitSellGtts({
        session_id: sessionId,
        trading_type: 'SWING',
        broker_connection_id: brokerConnectionId,
        evaluated_at: evaluatedAt,
        idempotency_key: idempotencyKey.current,
        orders: drafts.map((draft) => ({
          candidate_id: draft.candidate.candidate_id,
          quantity: Math.round(finiteNumber(draft.quantity) ?? 0),
          trigger_price: finiteNumber(draft.trigger) ?? 0,
          limit_price: upstox ? null : finiteNumber(draft.limit),
        })),
      });
      setResponse(result);
    } catch (error) {
      const err = error as Error & { code?: string; status?: number };
      const message = err?.message || 'The SELL placement request failed.';
      const code = String(err?.code || '').toLowerCase();
      setSubmitError(
        code === 'duplicate_placement'
          ? `${message} No second broker order was created.`
          : message,
      );
    } finally {
      setSubmitting(false);
    }
  }, [
    submitting,
    attempted,
    drafts,
    hasErrors,
    sessionId,
    brokerConnectionId,
    evaluatedAt,
    upstox,
  ]);

  const handleClose = useCallback(() => {
    if (submitting) return;
    onClose(response);
  }, [submitting, response, onClose]);

  const showResults = Boolean(response) || Boolean(submitError);

  return (
    <ResponsiveDialog
      open={open}
      onClose={handleClose}
      fullWidth
      maxWidth="md"
      aria-labelledby="exit-sell-placement-title"
    >
      <DialogTitle id="exit-sell-placement-title">
        <Typography variant="h6" component="div">
          {showResults ? 'SELL GTT Placement Results' : 'Review SELL Orders'}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          {showResults
            ? 'Results reflect the broker response for this placement request.'
            : 'Confirm each order before placing protective SELL GTTs. No order is placed until you submit.'}
        </Typography>
      </DialogTitle>
      <DialogContent dividers>
        {showResults ? (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {submitError ? (
              <Alert severity="error">
                {submitError}
                <Typography variant="body2" sx={{ mt: 0.5 }}>
                  The result may be uncertain. Verify the order in your broker before retrying.
                </Typography>
              </Alert>
            ) : null}

            {response ? (
              <>
                <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                  <Chip label={`Selected: ${resultCounts.selected}`} />
                  <Chip label={`Placed: ${resultCounts.success}`} color="success" variant="outlined" />
                  <Chip label={`Failed: ${resultCounts.failed}`} color="error" variant="outlined" />
                  <Chip label={`Skipped: ${resultCounts.skipped}`} variant="outlined" />
                  {resultCounts.uncertain > 0 ? (
                    <Chip label={`Uncertain: ${resultCounts.uncertain}`} color="warning" variant="outlined" />
                  ) : null}
                </Box>

                {resultCounts.uncertain > 0 ? (
                  <Alert severity="warning">
                    One or more placements have an uncertain broker result. Verify them in the broker
                    app before placing another SELL order.
                  </Alert>
                ) : null}

                <Box
                  sx={{
                    display: 'grid',
                    gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, minmax(0, 1fr))' },
                    gap: 1.25,
                  }}
                >
                  {response.results.map((result, index) => (
                    <ResultOrderCard
                      key={`${result.candidate_id || result.symbol}-${result.broker_order_id || index}`}
                      result={result}
                    />
                  ))}
                </Box>
              </>
            ) : null}
          </Box>
        ) : (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
            {upstox ? (
              <Alert severity="info">
                Upstox SELL GTTs are placed with a trigger price only. A separate limit price is
                not supported by the verified Upstox GTT payload.
              </Alert>
            ) : null}

            {drafts.map((draft) => {
              const candidate = draft.candidate;
              const errors = validation[candidate.candidate_id] ?? {};
              const cmp = finiteNumber(candidate.cmp);
              const trigger = finiteNumber(draft.trigger);
              const quantity = finiteNumber(draft.quantity);
              const limit = finiteNumber(draft.limit);
              const gap = cmp != null && cmp > 0 && trigger != null
                ? ((cmp - trigger) / cmp) * 100
                : null;
              const estimated = (quantity ?? 0) > 0 && (limit ?? trigger ?? 0) > 0
                ? (quantity ?? 0) * (limit ?? trigger ?? 0)
                : 0;

              return (
                <Box
                  key={candidate.candidate_id}
                  sx={{
                    border: 1,
                    borderColor: 'divider',
                    borderRadius: 2,
                    p: 1.5,
                    minWidth: 0,
                  }}
                >
                  <Box sx={{ display: 'flex', gap: 1, alignItems: 'flex-start', flexWrap: 'wrap' }}>
                    <Box sx={{ minWidth: 0, flex: 1 }}>
                      <Typography variant="subtitle1" sx={{ fontWeight: 800 }}>
                        {candidate.symbol}
                      </Typography>
                      <Typography variant="caption" color="text.secondary">
                        {exitStrategyLabel(candidate.exit_strategy)} · {exitActionLabel(candidate.exit_action)} · {exitUrgencyLabel(candidate.urgency)}
                      </Typography>
                    </Box>
                    <Chip size="small" label={candidate.exit_action} color={candidate.exit_action === 'FULL' ? 'error' : 'warning'} />
                  </Box>

                  <Box
                    sx={{
                      display: 'grid',
                      gridTemplateColumns: {
                        xs: 'repeat(2, minmax(0, 1fr))',
                        sm: 'repeat(3, minmax(0, 1fr))',
                      },
                      gap: 1.25,
                      mt: 1.25,
                    }}
                  >
                    <TextField
                      label="Quantity"
                      type="number"
                      size="small"
                      value={draft.quantity}
                      onChange={(event) => updateDraft(candidate.candidate_id, 'quantity', event.target.value)}
                      error={Boolean(errors.quantity)}
                      helperText={errors.quantity || `Sellable: ${formatQuantity(sellableQuantity(candidate))}`}
                      inputProps={{ min: 1, step: 1 }}
                    />
                    <TextField
                      label="Trigger Price"
                      type="number"
                      size="small"
                      value={draft.trigger}
                      onChange={(event) => updateDraft(candidate.candidate_id, 'trigger', event.target.value)}
                      error={Boolean(errors.trigger)}
                      helperText={errors.trigger || `CMP ${formatOptionalCurrency(cmp)}`}
                      inputProps={{ step: upstox ? 1 : 0.05 }}
                    />
                    <TextField
                      label="Limit Price"
                      type="number"
                      size="small"
                      value={upstox ? '' : draft.limit}
                      onChange={(event) => updateDraft(candidate.candidate_id, 'limit', event.target.value)}
                      error={Boolean(errors.limit)}
                      disabled={upstox}
                      helperText={upstox ? 'Not supported by Upstox GTT' : (errors.limit || 'Limit at or below trigger')}
                      inputProps={{ step: 0.05 }}
                    />
                  </Box>

                  <Box
                    sx={{
                      display: 'grid',
                      gridTemplateColumns: {
                        xs: 'repeat(2, minmax(0, 1fr))',
                        sm: 'repeat(4, minmax(0, 1fr))',
                      },
                      gap: 1,
                      mt: 1.25,
                    }}
                  >
                    <Box>
                      <Typography variant="caption" color="text.secondary" display="block">CMP</Typography>
                      <Typography variant="body2" fontWeight={700}>{formatOptionalCurrency(cmp)}</Typography>
                    </Box>
                    <Box>
                      <Typography variant="caption" color="text.secondary" display="block">Trigger Gap</Typography>
                      <Typography variant="body2" fontWeight={700}>{formatPlainPercent(gap)}</Typography>
                    </Box>
                    <Box>
                      <Typography variant="caption" color="text.secondary" display="block">Estimated Proceeds</Typography>
                      <Typography variant="body2" fontWeight={700}>{formatOptionalCurrency(estimated)}</Typography>
                    </Box>
                    <Box>
                      <Typography variant="caption" color="text.secondary" display="block">Data Quality</Typography>
                      <Typography variant="body2" fontWeight={700}>{candidate.data_quality}</Typography>
                    </Box>
                  </Box>

                  <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
                    {candidate.reasons?.[0] || 'No additional supporting reason was returned.'}
                  </Typography>
                </Box>
              );
            })}

            <Divider />
            <Box
              sx={{
                display: 'grid',
                gridTemplateColumns: { xs: 'repeat(3, minmax(0, 1fr))' },
                gap: 1,
              }}
            >
              <Box>
                <Typography variant="caption" color="text.secondary" display="block">SELL Orders</Typography>
                <Typography variant="body1" fontWeight={800}>{totals.count}</Typography>
              </Box>
              <Box>
                <Typography variant="caption" color="text.secondary" display="block">Total Quantity</Typography>
                <Typography variant="body1" fontWeight={800}>{formatQuantity(totals.quantity)}</Typography>
              </Box>
              <Box>
                <Typography variant="caption" color="text.secondary" display="block">Estimated Proceeds</Typography>
                <Typography variant="body1" fontWeight={800}>{formatOptionalCurrency(totals.proceeds)}</Typography>
              </Box>
            </Box>

            {hasErrors ? (
              <Alert severity="error">
                Correct the highlighted order values before placing SELL GTTs.
              </Alert>
            ) : null}

            <Alert severity="warning">
              This will place SELL GTT orders with your broker. Verify quantities, triggers, and
              limits carefully. Existing SELL protection is never cancelled or replaced automatically.
            </Alert>
          </Box>
        )}
      </DialogContent>
      <DialogActions sx={{ px: 2, py: 1.5, gap: 1, flexWrap: 'wrap' }}>
        {showResults ? (
          <Button onClick={handleClose} variant="contained" autoFocus>
            Close
          </Button>
        ) : (
          <>
            <Button onClick={handleClose} disabled={submitting}>
              Cancel
            </Button>
            <Button
              onClick={() => void handleSubmit()}
              variant="contained"
              color="error"
              disabled={submitting || attempted || hasErrors || drafts.length === 0}
              startIcon={submitting ? <CircularProgress size={16} color="inherit" /> : undefined}
            >
              {submitting ? 'Placing SELL GTTs…' : 'Place SELL GTT Orders'}
            </Button>
          </>
        )}
      </DialogActions>
    </ResponsiveDialog>
  );
}
