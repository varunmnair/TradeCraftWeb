import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  CircularProgress,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  FormControlLabel,
  TextField,
  Typography,
} from '@mui/material';
import { api } from '../../api/client';
import type {
  ExitRevisionConfirmResponse,
  ExitRevisionProposal,
  ExitRevisionReviewResponse,
} from '../../types';
import { newPlacementKey } from '../../utils/placementIdempotency';
import { ResponsiveDialog } from '../ResponsiveDialog';
import { ProtectionStatusChip } from './ProtectionStatusChip';
import type { GTTOrder } from './gttDisplay';
import { formatDateTime, formatNumber, orderSide } from './gttDisplay';

interface SellRevisionDialogProps {
  open: boolean;
  order: GTTOrder | null;
  sessionId: string;
  onClose: () => void;
  onRefresh: () => void | Promise<void>;
}

function readNumber(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

function isTickAligned(value: number | null, tick: number | null): boolean {
  if (value === null || !tick || tick <= 0) return true;
  const steps = Math.round(value / tick);
  return Math.abs(value - steps * tick) <= Math.max(0.0001, tick * 0.0001);
}

function ReviewField({
  label,
  value,
  hint,
}: {
  label: string;
  value: ReactNode;
  hint?: string;
}) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" display="block">
        {label}
      </Typography>
      <Typography variant="body2" fontWeight={700} sx={{ wordBreak: 'break-word' }}>
        {value}
      </Typography>
      {hint ? (
        <Typography variant="caption" color="text.secondary" display="block">
          {hint}
        </Typography>
      ) : null}
    </Box>
  );
}

function resultSeverity(status: string): 'success' | 'error' | 'warning' | 'info' {
  switch (status) {
    case 'SUCCESS':
      return 'success';
    case 'FAILED':
      return 'error';
    case 'UNCERTAIN':
      return 'warning';
    default:
      return 'info';
  }
}

export function SellRevisionDialog({
  open,
  order,
  sessionId,
  onClose,
  onRefresh,
}: SellRevisionDialogProps) {
  const [review, setReview] = useState<ExitRevisionReviewResponse | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [reviewError, setReviewError] = useState('');
  const [proposedTrigger, setProposedTrigger] = useState('');
  const [proposedLimit, setProposedLimit] = useState('');
  const [approveCancelReplace, setApproveCancelReplace] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<ExitRevisionConfirmResponse | null>(null);
  const [submitError, setSubmitError] = useState('');

  const idempotencyKey = useRef(newPlacementKey('exit-sell-revision'));

  const gttId = order?.['GTT ID'] ? String(order['GTT ID']) : '';

  useEffect(() => {
    if (!open) return;
    setReview(null);
    setReviewError('');
    setProposedTrigger('');
    setProposedLimit('');
    setApproveCancelReplace(false);
    setResult(null);
    setSubmitError('');
    idempotencyKey.current = newPlacementKey('exit-sell-revision');
  }, [open, gttId, sessionId]);

  useEffect(() => {
    if (!open || !gttId || !sessionId) return;
    let cancelled = false;
    const load = async () => {
      setReviewing(true);
      setReviewError('');
      try {
        const response = await api.reviewSellRevision({
          session_id: sessionId,
          gtt_id: gttId,
          proposed_trigger: null,
          proposed_limit_price: null,
          allow_cancel_replace: false,
        });
        if (cancelled) return;
        setReview(response);
        setProposedTrigger(
          response.proposal.proposed_trigger !== null
            ? String(response.proposal.proposed_trigger)
            : '',
        );
        setProposedLimit(
          response.proposal.proposed_limit_price !== null
            ? String(response.proposal.proposed_limit_price)
            : '',
        );
      } catch (err) {
        if (cancelled) return;
        setReviewError(err instanceof Error ? err.message : 'Failed to review revision');
      } finally {
        if (!cancelled) setReviewing(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
    // The dialog deliberately revalidates only when the selected order changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, gttId, sessionId]);

  useEffect(() => {
    idempotencyKey.current = newPlacementKey('exit-sell-revision');
  }, [proposedTrigger, proposedLimit, approveCancelReplace]);

  const proposal: ExitRevisionProposal | null = review?.proposal ?? null;
  const supportsLimit = proposal
    ? proposal.revision_mode !== 'cancel_replace' && proposal.revision_mode !== 'unsupported'
    : false;
  const triggerValue = readNumber(proposedTrigger);
  const limitValue = readNumber(proposedLimit);

  const validationErrors = useMemo(() => {
    const errors: string[] = [];
    if (!proposal) return errors;
    if (proposal.revision_mode === 'unsupported') {
      errors.push('This broker does not support SELL GTT trigger revisions.');
      return errors;
    }
    if (triggerValue === null || triggerValue <= 0) {
      errors.push('Enter a valid proposed trigger.');
    } else {
      if (proposal.current_trigger !== null && triggerValue <= proposal.current_trigger) {
        errors.push('The new trigger must be above the current trigger.');
      }
      if (proposal.cmp !== null && triggerValue >= proposal.cmp) {
        errors.push('The new trigger must remain below the current market price.');
      }
      if (!isTickAligned(triggerValue, proposal.tick_size)) {
        errors.push(`Price must align to the broker tick size (${proposal.tick_size}).`);
      }
    }
    if (supportsLimit) {
      if (limitValue === null || limitValue <= 0) {
        errors.push('Enter a valid related limit price.');
      } else if (triggerValue !== null && limitValue > triggerValue) {
        errors.push('The limit price cannot be above the trigger price.');
      } else if (!isTickAligned(limitValue, proposal.tick_size)) {
        errors.push(`Limit price must align to the broker tick size (${proposal.tick_size}).`);
      }
    }
    return errors;
  }, [proposal, triggerValue, limitValue, supportsLimit]);

  const requiresApproval = Boolean(proposal?.requires_explicit_approval);
  const canSubmit =
    Boolean(review && review.status === 'READY') &&
    !reviewing &&
    !submitting &&
    !result &&
    validationErrors.length === 0 &&
    (!requiresApproval || approveCancelReplace);

  const handleRevalidate = async () => {
    if (!gttId || !sessionId || reviewing) return;
    setReviewing(true);
    setReviewError('');
    setSubmitError('');
    try {
      const response = await api.reviewSellRevision({
        session_id: sessionId,
        gtt_id: gttId,
        proposed_trigger: triggerValue,
        proposed_limit_price: supportsLimit ? limitValue : null,
        allow_cancel_replace: approveCancelReplace,
      });
      setReview(response);
      if (response.proposal.proposed_trigger !== null) {
        setProposedTrigger(String(response.proposal.proposed_trigger));
      }
      if (response.proposal.proposed_limit_price !== null) {
        setProposedLimit(String(response.proposal.proposed_limit_price));
      }
    } catch (err) {
      setReviewError(err instanceof Error ? err.message : 'Failed to revalidate revision');
    } finally {
      setReviewing(false);
    }
  };

  const handleConfirm = async () => {
    if (!canSubmit || !gttId || !sessionId || triggerValue === null) return;
    setSubmitting(true);
    setSubmitError('');
    try {
      const response = await api.confirmSellRevision({
        session_id: sessionId,
        gtt_id: gttId,
        proposed_trigger: triggerValue,
        proposed_limit_price: supportsLimit ? limitValue : null,
        allow_cancel_replace: approveCancelReplace,
        idempotency_key: idempotencyKey.current,
      });
      setResult(response);
      void onRefresh();
    } catch (err) {
      setSubmitError(
        err instanceof Error
          ? err.message
          : 'The revision outcome is unknown. Verify the GTT in the broker app before retrying.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleClose = () => {
    if (submitting) return;
    onClose();
  };

  return (
    <ResponsiveDialog open={open} onClose={handleClose} maxWidth="md" fullWidth>
      <DialogTitle sx={{ pr: 6 }}>
        Review SELL GTT Revision
        {order ? (
          <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
            {order.Symbol} · {orderSide(order)} · {gttId || 'Missing GTT id'}
          </Typography>
        ) : null}
      </DialogTitle>
      <DialogContent dividers>
        {reviewing && !proposal ? (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, py: 4 }}>
            <CircularProgress size={24} />
            <Typography>Revalidating live broker protection state…</Typography>
          </Box>
        ) : null}

        {reviewError ? (
          <Alert severity="error" sx={{ mb: 2 }}>
            {reviewError}
          </Alert>
        ) : null}

        {review && proposal ? (
          <>
            {review.status !== 'READY' ? (
              <Alert severity={review.status === 'UNSUPPORTED' ? 'info' : 'warning'} sx={{ mb: 2 }}>
                <Typography variant="subtitle2">{review.status}</Typography>
                {review.reasons.length > 0 ? (
                  <Box component="ul" sx={{ pl: 2.5, my: 0.5 }}>
                    {review.reasons.map((reason) => (
                      <li key={reason}>
                        <Typography variant="body2">{reason}</Typography>
                      </li>
                    ))}
                  </Box>
                ) : null}
              </Alert>
            ) : (
              <Alert severity="info" sx={{ mb: 2 }}>
                Upward-only revision. Quantity cannot be increased. The broker state is
                revalidated again when you confirm.
              </Alert>
            )}

            {requiresApproval ? (
              <Alert severity="warning" sx={{ mb: 2 }}>
                This broker requires cancel-and-replace. The existing SELL GTT will be
                cancelled first and a replacement will be placed. If the replacement fails,
                protection may be lost. No automatic retry will be attempted.
                <FormControlLabel
                  sx={{ mt: 1, display: 'flex' }}
                  control={
                    <Checkbox
                      checked={approveCancelReplace}
                      onChange={(event) => setApproveCancelReplace(event.target.checked)}
                    />
                  }
                  label="I understand and approve cancel-and-replace"
                />
              </Alert>
            ) : null}

            <Box
              sx={{
                display: 'grid',
                gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, minmax(0, 1fr))' },
                gap: 2,
                mb: 2,
              }}
            >
              <ReviewField label="Symbol" value={proposal.symbol || order?.Symbol || 'N/A'} />
              <ReviewField
                label="Broker Account"
                value={proposal.broker || order?.Broker || 'N/A'}
              />
              <ReviewField label="Current Market Price" value={formatNumber(proposal.cmp)} />
              <ReviewField
                label="Current Trigger"
                value={formatNumber(proposal.current_trigger)}
              />
              <Box sx={{ minWidth: 0 }}>
                <Typography variant="caption" color="text.secondary" display="block">
                  Proposed Trigger
                </Typography>
                <TextField
                  fullWidth
                  size="small"
                  type="number"
                  value={proposedTrigger}
                  onChange={(event) => setProposedTrigger(event.target.value)}
                  inputProps={{ step: proposal.tick_size ?? 0.05, min: 0 }}
                  disabled={Boolean(result) || reviewing}
                />
              </Box>
              <ReviewField
                label="Suggested Trigger"
                value={formatNumber(proposal.suggested_trigger)}
                hint={
                  proposal.improvement_pct !== null
                    ? `${formatNumber(proposal.improvement_pct)}% above current trigger`
                    : undefined
                }
              />
              <ReviewField
                label="Current Limit"
                value={formatNumber(proposal.current_limit_price)}
              />
              <Box sx={{ minWidth: 0 }}>
                <Typography variant="caption" color="text.secondary" display="block">
                  Proposed Limit
                </Typography>
                <TextField
                  fullWidth
                  size="small"
                  type="number"
                  value={proposedLimit}
                  onChange={(event) => setProposedLimit(event.target.value)}
                  inputProps={{ step: proposal.tick_size ?? 0.05, min: 0 }}
                  disabled={Boolean(result) || reviewing || !supportsLimit}
                  helperText={
                    supportsLimit
                      ? 'Must be at or below the proposed trigger.'
                      : 'This broker supports trigger-only SELL GTTs.'
                  }
                />
              </Box>
              <ReviewField
                label="Current Gap %"
                value={
                  proposal.current_gap_pct !== null
                    ? `${formatNumber(proposal.current_gap_pct)}%`
                    : 'N/A'
                }
              />
              <ReviewField
                label="Proposed Gap %"
                value={
                  proposal.proposed_gap_pct !== null
                    ? `${formatNumber(proposal.proposed_gap_pct)}%`
                    : 'N/A'
                }
              />
              <ReviewField
                label="Sell Quantity"
                value={proposal.quantity}
                hint="Quantity cannot be increased by a revision."
              />
              <ReviewField label="ATR" value={formatNumber(proposal.atr, 4)} />
              <ReviewField
                label="Protection"
                value={<ProtectionStatusChip status={proposal.protection_status} />}
                hint={`${proposal.protected_quantity} protected / ${proposal.holding_quantity} holding`}
              />
              <ReviewField
                label="Unprotected Quantity"
                value={proposal.unprotected_quantity}
                hint={
                  proposal.unprotected_quantity > 0
                    ? 'Only part of this holding is covered by protective SELL orders.'
                    : 'Full holding coverage from broker SELL orders.'
                }
              />
              <ReviewField
                label="Reason for Revision"
                value={
                  review.reasons[0] ||
                  (review.status === 'READY'
                    ? 'Upward ATR-based trigger revision is available.'
                    : 'No revision reason available.')
                }
              />
              <ReviewField
                label="Last Trigger Change"
                value={formatDateTime(proposal.last_revised_at)}
              />
              <ReviewField
                label="Broker Revision Mode"
                value={
                  proposal.revision_mode === 'in_place'
                    ? 'In-place modify'
                    : proposal.revision_mode === 'cancel_replace'
                      ? 'Cancel and replace'
                      : 'Unsupported'
                }
              />
            </Box>

            {validationErrors.length > 0 ? (
              <Alert severity="error" sx={{ mb: 2 }}>
                <Box component="ul" sx={{ pl: 2.5, my: 0 }}>
                  {validationErrors.map((message) => (
                    <li key={message}>
                      <Typography variant="body2">{message}</Typography>
                    </li>
                  ))}
                </Box>
              </Alert>
            ) : null}

            {submitError ? (
              <Alert severity="warning" sx={{ mb: 2 }}>
                {submitError}
              </Alert>
            ) : null}

            {result ? (
              <>
                <Divider sx={{ my: 2 }} />
                <Alert severity={resultSeverity(result.status)} sx={{ mb: 2 }}>
                  <Typography variant="subtitle2">{result.status}</Typography>
                  <Typography variant="body2">{result.message}</Typography>
                </Alert>
                {result.protection_lost ? (
                  <Alert severity="error" sx={{ mb: 2 }}>
                    PROTECTION MAY BE LOST. The previous SELL GTT is no longer confirmed.
                    Verify the broker immediately and place a new protective SELL GTT if
                    needed. No automatic retry was attempted.
                  </Alert>
                ) : null}
                <Box
                  sx={{
                    display: 'grid',
                    gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, minmax(0, 1fr))' },
                    gap: 2,
                  }}
                >
                  <ReviewField
                    label="Previous Trigger"
                    value={formatNumber(result.previous_trigger)}
                  />
                  <ReviewField
                    label="Requested Trigger"
                    value={formatNumber(result.requested_trigger)}
                  />
                  <ReviewField
                    label="Confirmed Trigger"
                    value={formatNumber(result.confirmed_trigger)}
                  />
                  <ReviewField label="Broker GTT ID" value={result.broker_order_id || 'N/A'} />
                  <ReviewField
                    label="Broker Status"
                    value={result.broker_status || 'N/A'}
                  />
                  <ReviewField
                    label="Protection After"
                    value={<ProtectionStatusChip status={result.protection_status} />}
                  />
                  <ReviewField
                    label="Cancel / Replace"
                    value={`${result.cancellation_status || 'Not used'} / ${
                      result.replacement_status || 'Not used'
                    }`}
                  />
                </Box>
                {result.replayed ? (
                  <Chip sx={{ mt: 2 }} size="small" label="Replayed from previous submission" />
                ) : null}
              </>
            ) : null}
          </>
        ) : null}
      </DialogContent>
      <DialogActions sx={{ px: 2, py: 1.5, flexWrap: 'wrap', gap: 1 }}>
        {result ? (
          <>
            <Button onClick={() => void onRefresh()} disabled={submitting}>
              Refresh Orders
            </Button>
            <Button onClick={handleClose} variant="contained">
              Done
            </Button>
          </>
        ) : (
          <>
            <Button onClick={handleClose} disabled={submitting || reviewing}>
              Cancel
            </Button>
            {review ? (
              <Button onClick={handleRevalidate} disabled={submitting || reviewing}>
                {reviewing ? 'Revalidating…' : 'Revalidate'}
              </Button>
            ) : null}
            <Button
              onClick={handleConfirm}
              variant="contained"
              color="info"
              disabled={!canSubmit}
            >
              {submitting ? 'Confirming…' : 'Confirm Revision'}
            </Button>
          </>
        )}
      </DialogActions>
    </ResponsiveDialog>
  );
}
