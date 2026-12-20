import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ChangeEvent, MouseEvent, ReactNode } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  LinearProgress,
  ListItemIcon,
  ListItemText,
  Menu,
  MenuItem,
  Paper,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import {
  Add as AddIcon,
  CloudSync as FetchIcon,
  Refresh as RefreshIcon,
  Upload as UploadIcon,
} from '@mui/icons-material';
import { api } from '../api/client';
import { MobileTradeCard } from '../components/trade-history/MobileTradeCard';
import {
  formatStatusDate,
  formatTradeCurrency,
  formatTradeDate,
  formatTradeDateTime,
  formatTradeQuantity,
  formatTradeSide,
  formatTradeSource,
  toTradeHistoryRow,
  type TradeHistoryRow,
} from '../components/trade-history/tradeHistoryDisplay';
import {
  overallHistoryColor,
  overallHistoryLabel,
  symbolHistoryColor,
  symbolHistoryLabel,
} from '../components/holdings/historyStatus';
import { ResponsivePageHeader } from '../components/ResponsivePageHeader';
import { TradePageLayout } from '../components/TradePageLayout';
import { TradeStatusAlert } from '../components/TradeStatusAlert';
import { TradeDataTable } from '../components/tradeTable/TradeDataTable';
import { formatMissing } from '../components/tradeTable/formatters';
import type { TradeColumnDef } from '../components/tradeTable/types';
import { tradeTableRegistry } from '../config/tradeTableRegistry';
import { uiPageConfigToTradeTableConfig, useUiPageConfig } from '../hooks/useUiPageConfig';
import { useSession } from '../context/SessionContext';
import type {
  OrderHistoryStatus,
  ReconciliationSymbol,
  TradeHistoryReconciliation,
} from '../types';

type IngestMethodId = 'upload_csv' | 'fetch_broker';

interface IngestMethod {
  id: IngestMethodId;
  label: string;
  icon: ReactNode;
  brokers: string[];
}

/**
 * Registry-driven so later phases can add ingestion methods without changing
 * the page header/menu structure.
 */
const TRADE_INGEST_METHODS: IngestMethod[] = [
  {
    id: 'upload_csv',
    label: 'Upload CSV',
    icon: <UploadIcon fontSize="small" />,
    brokers: ['zerodha'],
  },
  {
    id: 'fetch_broker',
    label: 'Fetch from Broker',
    icon: <FetchIcon fontSize="small" />,
    brokers: ['upstox'],
  },
];

type Operation = 'idle' | 'uploading' | 'fetching';

function formatImportResult(result: OrderHistoryStatus): string {
  const counts: string[] = [];
  if (typeof result.records_inserted === 'number') counts.push(`${result.records_inserted} inserted`);
  if (typeof result.records_updated === 'number' && result.records_updated > 0) {
    counts.push(`${result.records_updated} updated`);
  }
  if (typeof result.records_duplicate === 'number' && result.records_duplicate > 0) {
    counts.push(`${result.records_duplicate} duplicate`);
  }
  if (typeof result.records_rejected === 'number' && result.records_rejected > 0) {
    counts.push(`${result.records_rejected} rejected`);
  }
  if (typeof result.records_ambiguous === 'number' && result.records_ambiguous > 0) {
    counts.push(`${result.records_ambiguous} ambiguous`);
  }
  if (!counts.length) return `${result.trade_count} trades are currently available.`;
  return `${counts.join(', ')}. ${result.trade_count} trades are currently available.`;
}

export default function TradeHistoryPage() {
  const { sessionId, sessionInfo } = useSession();
  const broker = (sessionInfo?.broker || '').toLowerCase();
  const contextKey = sessionId ? `${sessionId}:${broker}` : '';

  const [rows, setRows] = useState<TradeHistoryRow[]>([]);
  const [tradesLoading, setTradesLoading] = useState(false);
  const [tradesError, setTradesError] = useState<string | null>(null);
  const [status, setStatus] = useState<OrderHistoryStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [reconciliation, setReconciliation] = useState<TradeHistoryReconciliation | null>(null);
  const [reconciliationLoading, setReconciliationLoading] = useState(false);
  const [reconciliationError, setReconciliationError] = useState<string | null>(null);
  const [reconciliationOpen, setReconciliationOpen] = useState(false);
  const [searchByContext, setSearchByContext] = useState<{ contextKey: string; value: string }>({
    contextKey: '',
    value: '',
  });
  const [addMenuAnchorEl, setAddMenuAnchorEl] = useState<HTMLElement | null>(null);
  const [fetchDialogOpen, setFetchDialogOpen] = useState(false);
  const [fetchDays, setFetchDays] = useState(100);
  const [operation, setOperation] = useState<Operation>('idle');
  const [feedback, setFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const tradeRequestRef = useRef(0);
  const statusRequestRef = useRef(0);
  const reconciliationRequestRef = useRef(0);

  const { config: uiConfig } = useUiPageConfig('trade_history');

  const symbolSearch = searchByContext.contextKey === contextKey ? searchByContext.value : '';

  const loadTrades = useCallback(async (id: string, symbol: string) => {
    const requestId = ++tradeRequestRef.current;
    setTradesLoading(true);
    setTradesError(null);
    try {
      const result = await api.getTrades(id, symbol.trim() || undefined);
      if (requestId !== tradeRequestRef.current) return;
      setRows(result.trades.map((trade, index) => toTradeHistoryRow(trade, index)));
    } catch (err) {
      if (requestId !== tradeRequestRef.current) return;
      setRows([]);
      setTradesError(err instanceof Error ? err.message : 'Failed to load trade history');
    } finally {
      if (requestId === tradeRequestRef.current) setTradesLoading(false);
    }
  }, []);

  const loadStatus = useCallback(async (id: string) => {
    const requestId = ++statusRequestRef.current;
    setStatusLoading(true);
    setStatusError(null);
    try {
      const result = await api.getOrderHistoryStatus(id);
      if (requestId !== statusRequestRef.current) return;
      setStatus(result);
    } catch (err) {
      if (requestId !== statusRequestRef.current) return;
      setStatus(null);
      setStatusError(
        err instanceof Error ? err.message : 'Trade history status could not be verified',
      );
    } finally {
      if (requestId === statusRequestRef.current) setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    setRows([]);
    setStatus(null);
    setReconciliation(null);
    setTradesError(null);
    setStatusError(null);
    setReconciliationError(null);
    setFeedback(null);
    setActionError(null);
    setSearchByContext({ contextKey, value: '' });
  }, [contextKey]);

  useEffect(() => {
    if (!sessionId) return undefined;
    const delay = symbolSearch.trim() ? 300 : 0;
    const timer = window.setTimeout(() => {
      void loadTrades(sessionId, symbolSearch);
    }, delay);
    return () => window.clearTimeout(timer);
  }, [sessionId, broker, symbolSearch, loadTrades]);

  useEffect(() => {
    if (!sessionId) return;
    void loadStatus(sessionId);
  }, [sessionId, broker, loadStatus]);

  const loadReconciliation = useCallback(async (id: string) => {
    const requestId = ++reconciliationRequestRef.current;
    setReconciliationLoading(true);
    setReconciliationError(null);
    try {
      const result = await api.getTradeHistoryReconciliation(id);
      if (requestId !== reconciliationRequestRef.current) return;
      setReconciliation(result);
    } catch (err) {
      if (requestId !== reconciliationRequestRef.current) return;
      setReconciliation(null);
      setReconciliationError(
        err instanceof Error ? err.message : 'Trade history reconciliation could not be verified',
      );
    } finally {
      if (requestId === reconciliationRequestRef.current) setReconciliationLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!sessionId) return;
    void loadReconciliation(sessionId);
  }, [sessionId, broker, loadReconciliation]);

  const handleRefresh = useCallback(() => {
    if (!sessionId) return;
    setFeedback(null);
    void Promise.all([
      loadTrades(sessionId, symbolSearch),
      loadStatus(sessionId),
      loadReconciliation(sessionId),
    ]);
  }, [sessionId, symbolSearch, loadTrades, loadStatus, loadReconciliation]);

  const supportedMethods = useMemo(
    () => TRADE_INGEST_METHODS.filter((method) => method.brokers.includes(broker)),
    [broker],
  );

  const tableConfig = useMemo(() => {
    const base = tradeTableRegistry.trade_history.config;
    const runtimeColumns: TradeColumnDef<TradeHistoryRow>[] = (
      base.columns as TradeColumnDef<TradeHistoryRow>[]
    ).map((col) => {
      if (col.id === 'trade_date') {
        return {
          ...col,
          valueGetter: (row) => row.sort_value,
          formatValue: (_value, row) => formatTradeDate(row.trade_date),
        };
      }
      if (col.id === 'symbol') return { ...col, required: true };
      if (col.id === 'side') {
        return {
          ...col,
          renderCell: (row) => (
            <Chip
              label={formatTradeSide(row.side)}
              size="small"
              color={formatTradeSide(row.side) === 'BUY' ? 'success' : 'error'}
              variant="outlined"
              sx={{ fontWeight: 600 }}
            />
          ),
        };
      }
      if (col.id === 'quantity') {
        return { ...col, formatValue: (value) => formatTradeQuantity(value) };
      }
      if (col.id === 'price' || col.id === 'trade_value') {
        return { ...col, formatValue: (value) => formatTradeCurrency(value) };
      }
      if (col.id === 'source') {
        return { ...col, formatValue: (value) => formatTradeSource(value) };
      }
      if (col.id === 'trade_id' || col.id === 'order_id') {
        return { ...col, formatValue: (value) => formatMissing(value) };
      }
      if (col.id === 'order_execution_time') {
        return { ...col, formatValue: (value) => (value ? formatTradeDateTime(value) : '—') };
      }
      return col;
    });

    const baseConfig = { ...base, columns: runtimeColumns };
    const effective = uiConfig
      ? uiPageConfigToTradeTableConfig<TradeHistoryRow>('trade_history', uiConfig, baseConfig as any)
      : (baseConfig as any);
    const mergedColumns = (effective.columns as TradeColumnDef<TradeHistoryRow>[]).map((col) => {
      const runtime = runtimeColumns.find((candidate) => candidate.id === col.id);
      if (!runtime) return col;
      return {
        ...runtime,
        ...col,
        valueGetter: runtime.valueGetter ?? col.valueGetter,
        formatValue: runtime.formatValue ?? col.formatValue,
        renderCell: runtime.renderCell ?? col.renderCell,
        filterOptions: runtime.filterOptions ?? col.filterOptions,
      };
    });
    return { ...effective, columns: mergedColumns };
  }, [uiConfig]);

  const statusLabel = status == null
    ? 'Not Verified'
    : status.available
      ? 'Available'
      : 'Empty';
  const statusColor = status?.available ? 'success' : status == null ? 'warning' : 'default';

  const statusDetails = useMemo(() => {
    if (!status) return 'Trade history has not been verified for this session.';
    const parts: string[] = [];
    parts.push(`${status.trade_count} Trades`);
    parts.push(`${status.symbol_count} Symbols`);
    if (status.date_from && status.date_to) {
      parts.push(`${formatStatusDate(status.date_from)} - ${formatStatusDate(status.date_to)}`);
    }
    if (status.source) parts.push(formatTradeSource(status.source));
    const updated = status.fetched_at ? `Updated ${formatStatusDate(status.fetched_at)}` : null;
    return `${parts.join(' | ')}${updated ? ` | ${updated}` : ''}`;
  }, [status]);

  const reconciliationSummary = useMemo(() => {
    if (!reconciliation) return null;
    const matchedText = `${reconciliation.matched_holdings} of ${reconciliation.total_holdings} Holdings Matched`;
    return {
      label: `Trade History: ${overallHistoryLabel(reconciliation.overall_status)}`,
      color: overallHistoryColor(reconciliation.overall_status),
      matchedText,
      coverageText: `${reconciliation.coverage_pct.toFixed(0)}% coverage`,
      warnings: reconciliation.warnings,
    };
  }, [reconciliation]);

  const openAddMenu = (event: MouseEvent<HTMLElement>) => setAddMenuAnchorEl(event.currentTarget);
  const closeAddMenu = () => setAddMenuAnchorEl(null);

  const handleIngestMethod = (id: IngestMethodId) => {
    if (id === 'upload_csv') {
      fileInputRef.current?.click();
      return;
    }
    if (id === 'fetch_broker') {
      setFetchDays(100);
      setFetchDialogOpen(true);
    }
  };

  const refreshAfterIngest = async (id: string, symbol: string) => {
    await Promise.all([loadTrades(id, symbol), loadStatus(id), loadReconciliation(id)]);
  };

  const handleFileUpload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !sessionId) return;

    setOperation('uploading');
    setActionError(null);
    setFeedback(null);
    try {
      const result = await api.uploadOrderHistory(sessionId, file);
      await refreshAfterIngest(sessionId, symbolSearch);
      setFeedback(`Trade history updated. ${formatImportResult(result)}`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to upload tradebook CSV');
    } finally {
      setOperation('idle');
    }
  };

  const handleBrokerFetch = async () => {
    if (!sessionId) return;
    const days = Math.max(1, Math.floor(fetchDays) || 100);
    setFetchDialogOpen(false);
    setOperation('fetching');
    setActionError(null);
    setFeedback(null);
    try {
      const result = await api.fetchOrderHistory(sessionId, days);
      await refreshAfterIngest(sessionId, symbolSearch);
      setFeedback(`Trade history updated. ${formatImportResult(result)}`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to fetch trades from broker');
    } finally {
      setOperation('idle');
    }
  };

  if (!sessionId) {
    return (
      <TradePageLayout header={<ResponsivePageHeader title="Trade History" />}>
        <Alert severity="warning">
          No active session. Connect a broker session before managing trade history.
        </Alert>
      </TradePageLayout>
    );
  }

  const addTradesButton = (
    <Tooltip
      title={supportedMethods.length ? 'Add trades' : 'No trade import method is available for this broker'}
    >
      <span>
        <Button
          variant="contained"
          startIcon={<AddIcon />}
          onClick={openAddMenu}
          disabled={supportedMethods.length === 0 || operation !== 'idle'}
        >
          Add Trades
        </Button>
      </span>
    </Tooltip>
  );

  return (
    <TradePageLayout
      header={
        <ResponsivePageHeader
          title="Trade History"
          description="Review trades imported from your broker or tradebook CSV."
          recordCount={rows.length}
          primaryAction={addTradesButton}
          secondaryActions={[
            {
              label: 'Refresh',
              icon: <RefreshIcon />,
              onClick: handleRefresh,
              disabled: tradesLoading || statusLoading || operation !== 'idle',
            },
          ]}
        />
      }
      summary={
        <Box sx={{ mb: 1.5 }}>
          <Paper
            variant="outlined"
            sx={{
              p: 1.25,
              display: 'flex',
              alignItems: 'center',
              gap: 1,
              flexWrap: 'wrap',
              minWidth: 0,
            }}
          >
            <Chip label={statusLabel} size="small" color={statusColor as any} variant="outlined" />
            <Typography variant="body2" color="text.secondary" sx={{ minWidth: 0, wordBreak: 'break-word' }}>
              {statusDetails}
            </Typography>
            {reconciliationSummary && (
              <>
                <Chip
                  label={reconciliationSummary.label}
                  size="small"
                  color={reconciliationSummary.color}
                  variant="outlined"
                />
                <Typography variant="body2" color="text.secondary" sx={{ minWidth: 0 }}>
                  {reconciliationSummary.matchedText} ({reconciliationSummary.coverageText})
                </Typography>
                <Button
                  size="small"
                  onClick={() => setReconciliationOpen(true)}
                  sx={{ ml: { xs: 0, sm: 'auto' } }}
                >
                  View Reconciliation Details
                </Button>
              </>
            )}
            {reconciliationLoading && <CircularProgress size={16} />}
          </Paper>
          {reconciliationSummary && reconciliationSummary.warnings.length > 0 && (
            <Alert severity="warning" sx={{ mt: 1 }}>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>
                Reconciliation warnings
              </Typography>
              <Typography variant="body2">
                {reconciliationSummary.warnings
                  .slice(0, 4)
                  .map((warning) => warning.replace(/_/g, ' '))
                  .join('; ')}
                {reconciliationSummary.warnings.length > 4
                  ? `; +${reconciliationSummary.warnings.length - 4} more`
                  : ''}
              </Typography>
            </Alert>
          )}
          {status && typeof status.records_received === 'number' && (
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.75 }}>
              Last import: {formatImportResult(status)}
            </Typography>
          )}
          {operation !== 'idle' && <LinearProgress sx={{ mt: 1 }} />}
        </Box>
      }
    >
      {actionError && (
        <TradeStatusAlert
          kind="critical"
          message={actionError}
          onClose={() => setActionError(null)}
          sx={{ mb: 2 }}
        />
      )}
      {feedback && (
        <TradeStatusAlert
          kind="temporary"
          message={feedback}
          onClose={() => setFeedback(null)}
          sx={{ mb: 2 }}
        />
      )}
      {statusError && (
        <TradeStatusAlert
          kind="actionable"
          message={statusError}
          action={
            <Button color="inherit" size="small" onClick={() => void loadStatus(sessionId)}>
              Retry
            </Button>
          }
          onClose={() => setStatusError(null)}
          sx={{ mb: 2 }}
        />
      )}
      {reconciliationError && (
        <TradeStatusAlert
          kind="actionable"
          message={reconciliationError}
          action={
            <Button color="inherit" size="small" onClick={() => void loadReconciliation(sessionId)}>
              Retry
            </Button>
          }
          onClose={() => setReconciliationError(null)}
          sx={{ mb: 2 }}
        />
      )}

      <TradeDataTable<TradeHistoryRow>
        key={contextKey}
        config={tableConfig as any}
        rows={rows}
        getRowId={(row) => row.id}
        loading={tradesLoading}
        error={tradesError}
        onRetry={handleRefresh}
        onSearchChange={(value) => setSearchByContext({ contextKey, value })}
        emptyTitle={symbolSearch.trim() ? 'No matching trades' : 'No trade history available'}
        emptyDescription={
          symbolSearch.trim()
            ? 'Clear the symbol search to see all trades.'
            : 'Upload a tradebook CSV or fetch trades from your broker.'
        }
        renderMobileCard={(row) => (
          <MobileTradeCard
            trade={row}
            primaryFields={tableConfig.mobilePrimaryFields}
            detailFields={tableConfig.mobileDetailFields}
          />
        )}
      />

      <Menu
        anchorEl={addMenuAnchorEl}
        open={Boolean(addMenuAnchorEl)}
        onClose={closeAddMenu}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
        transformOrigin={{ vertical: 'top', horizontal: 'right' }}
      >
        {supportedMethods.map((method) => (
          <MenuItem
            key={method.id}
            onClick={() => {
              closeAddMenu();
              handleIngestMethod(method.id);
            }}
          >
            <ListItemIcon>{method.icon}</ListItemIcon>
            <ListItemText primary={method.label} />
          </MenuItem>
        ))}
      </Menu>

      <input
        ref={fileInputRef}
        type="file"
        accept=".csv,text/csv"
        hidden
        onChange={(event) => void handleFileUpload(event)}
      />

      <Dialog
        open={fetchDialogOpen}
        onClose={() => setFetchDialogOpen(false)}
        fullWidth
        maxWidth="xs"
      >
        <DialogTitle>Fetch from Broker</DialogTitle>
        <DialogContent>
          <DialogContentText>
            Fetch trades from the connected broker for the selected period.
          </DialogContentText>
          <TextField
            autoFocus
            margin="dense"
            label="Period (days)"
            type="number"
            fullWidth
            value={fetchDays}
            onChange={(event) => setFetchDays(Math.max(1, Number(event.target.value) || 100))}
            inputProps={{ min: 1 }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setFetchDialogOpen(false)} color="inherit" disabled={operation === 'fetching'}>
            Cancel
          </Button>
          <Button onClick={() => void handleBrokerFetch()} variant="contained" disabled={operation === 'fetching'}>
            {operation === 'fetching' ? <CircularProgress size={18} color="inherit" /> : 'Fetch'}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog
        open={reconciliationOpen}
        onClose={() => setReconciliationOpen(false)}
        fullWidth
        maxWidth="md"
      >
        <DialogTitle>Trade History Reconciliation</DialogTitle>
        <DialogContent dividers>
          {reconciliation ? (
            <>
              <Typography variant="body2" color="text.secondary" gutterBottom>
                {reconciliation.matched_holdings} of {reconciliation.total_holdings} holdings matched
                {' | '}
                {reconciliation.coverage_pct.toFixed(1)}% coverage
                {' | '}
                Reliability: {reconciliation.reliability.replace(/_/g, ' ')}
                {' | '}
                Reconciled {formatStatusDate(reconciliation.reconciled_at)}
              </Typography>
              <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1, mt: 1 }}>
                {reconciliation.symbols.map((symbol) => (
                  <ReconciliationSymbolCard key={`${symbol.exchange}:${symbol.symbol}`} symbol={symbol} />
                ))}
                {reconciliation.symbols.length === 0 && (
                  <Typography variant="body2" color="text.secondary">
                    No holdings are available to reconcile for this account.
                  </Typography>
                )}
                {reconciliation.extra_trade_symbols.length > 0 && (
                  <Typography variant="caption" color="text.secondary">
                    Trades without a current holding: {reconciliation.extra_trade_symbols.join(', ')}
                  </Typography>
                )}
              </Box>
            </>
          ) : (
            <Typography variant="body2" color="text.secondary">
              {reconciliationLoading
                ? 'Reconciliation is being calculated.'
                : reconciliationError || 'Reconciliation is not available.'}
            </Typography>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setReconciliationOpen(false)} color="inherit">
            Close
          </Button>
        </DialogActions>
      </Dialog>
    </TradePageLayout>
  );
}

function ReconciliationSymbolCard({ symbol }: { symbol: ReconciliationSymbol }) {
  const reason = symbol.reason?.replace(/_/g, ' ');
  return (
    <Paper variant="outlined" sx={{ p: 1.25 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>
          {symbol.symbol}
        </Typography>
        <Chip
          label={symbolHistoryLabel(symbol.status)}
          size="small"
          color={symbolHistoryColor(symbol.status)}
          variant="outlined"
        />
        {symbol.reliability && (
          <Typography variant="caption" color="text.secondary">
            Reliability: {symbol.reliability.replace(/_/g, ' ')}
          </Typography>
        )}
      </Box>
      <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
        Holding {formatTradeQuantity(symbol.holding_quantity)} | History{' '}
        {formatTradeQuantity(symbol.historical_net_quantity)} | Difference{' '}
        {formatTradeQuantity(symbol.quantity_difference)}
      </Typography>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
        {symbol.trade_count} trade{symbol.trade_count === 1 ? '' : 's'}
        {symbol.t1_quantity ? ` | T1 ${formatTradeQuantity(symbol.t1_quantity)}` : ''}
        {symbol.exchange ? ` | ${symbol.exchange}` : ''}
      </Typography>
      {reason && (
        <Typography variant="caption" color="warning.main" sx={{ display: 'block' }}>
          {reason}
        </Typography>
      )}
      {symbol.warnings.length > 0 && (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          {symbol.warnings.map((warning) => warning.replace(/_/g, ' ')).join('; ')}
        </Typography>
      )}
    </Paper>
  );
}
