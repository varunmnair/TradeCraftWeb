import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  IconButton,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  TableSortLabel,
  Tooltip,
  Typography,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import useMediaQuery from '@mui/material/useMediaQuery';
import {
  InfoOutlined,
  Refresh as RefreshIcon,
} from '@mui/icons-material';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import { useSession } from '../context/SessionContext';
import type {
  HoldingsRow,
  TradeHistoryReconciliation,
  WroiScore,
} from '../types';
import {
  getAgeTooltipText,
  NOT_CALCULATED_TOOLTIP,
} from '../components/holdings/holdingDisplay';
import {
  buildReconciliationIndex,
  deriveHoldingHistory,
  formatHistoryCode,
  HISTORY_COLUMN_ID,
  HISTORY_STATUS_VALUES,
  historyInstrumentKey,
  holdingHistoryTooltip,
  overallHistoryColor,
  overallHistoryLabel,
  reconciliationMatchesContext,
  symbolHistoryColor,
  symbolHistoryLabel,
} from '../components/holdings/historyStatus';
import { MobileHoldingCard } from '../components/holdings/MobileHoldingCard';
import { ResponsivePageHeader } from '../components/ResponsivePageHeader';
import { TradePageLayout } from '../components/TradePageLayout';
import { TradeStatusAlert } from '../components/TradeStatusAlert';
import { TradeSummaryStrip } from '../components/TradeSummaryStrip';
import { TradeLoadingState } from '../components/TradeLoadingState';
import { TradeEmptyState } from '../components/TradeEmptyState';
import {
  formatCurrency,
  formatNumber,
  formatPercent,
} from '../components/tradeTable/formatters';
import { TradeColumnSelector } from '../components/tradeTable/TradeColumnSelector';
import { applyTradeSort } from '../components/tradeTable/tableState';
import { resolveTradeTableConfig } from '../components/tradeTable/config';
import type { TradeColumnDef, TradeSortState } from '../components/tradeTable/types';
import { tradeTableRegistry } from '../config/tradeTableRegistry';
import { uiPageConfigToTradeTableConfig, useUiPageConfig } from '../hooks/useUiPageConfig';

const UnpopulatedIcon = () => (
  <Tooltip title={NOT_CALCULATED_TOOLTIP} arrow>
    <InfoOutlined sx={{ fontSize: 16, color: '#999', cursor: 'help' }} />
  </Tooltip>
);

type HoldingDisplayRow = HoldingsRow & {
  id: string;
  wroi_trend?: string | null;
};

function isSessionExpired(message: string): boolean {
  return message.includes('Session expired') || message.includes('Session not found');
}

function friendlyError(message: string, fallback: string): string {
  if (isSessionExpired(message)) {
    return 'Session expired. Please restart your session from the Sessions page.';
  }
  return message || fallback;
}

function warningTooltipTitle(warnings: string[]): string {
  const shown = warnings.slice(0, 8).map((warning) => formatHistoryCode(warning));
  if (warnings.length > shown.length) {
    shown.push(`+${warnings.length - shown.length} more`);
  }
  return shown.join('\n');
}

export default function HoldingsPage() {
  const { sessionId, sessionInfo } = useSession();
  const navigate = useNavigate();

  const [holdings, setHoldings] = useState<HoldingsRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [reconciliation, setReconciliation] = useState<TradeHistoryReconciliation | null>(null);
  const [reconciliationLoading, setReconciliationLoading] = useState(false);
  const [reconciliationError, setReconciliationError] = useState('');
  const [wroiTrends, setWroiTrends] = useState<Record<string, string> | null>(null);
  const [scores, setScores] = useState<Record<string, WroiScore> | null>(null);
  const [computingWroiTrend, setComputingWroiTrend] = useState(false);

  const holdingsRequestRef = useRef(0);
  const reconciliationRequestRef = useRef(0);
  const broker = (sessionInfo?.broker || '').toLowerCase();
  const brokerAccount = sessionInfo?.user_id || '';
  const contextKey = sessionId ? `${sessionId}:${broker}:${brokerAccount}` : '';

  const { config: uiConfig } = useUiPageConfig('holdings');
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const [sort, setSort] = useState<TradeSortState | null>(null);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  const [columnVisibility, setColumnVisibility] = useState<Record<string, boolean>>({});

  const loadHoldings = useCallback(async (id: string) => {
    const requestId = ++holdingsRequestRef.current;
    setLoading(true);
    try {
      const data = await api.getAnalyzedHoldings(id);
      if (requestId !== holdingsRequestRef.current) return;
      setHoldings(data.results as HoldingsRow[]);
      setLastUpdated(new Date());
      setError('');
    } catch (err) {
      if (requestId !== holdingsRequestRef.current) return;
      const message = err instanceof Error ? err.message : '';
      if (isSessionExpired(message)) {
        setHoldings([]);
        setWroiTrends(null);
        setScores(null);
        setLastUpdated(null);
      }
      setError(friendlyError(message, 'Failed to fetch holdings'));
    } finally {
      if (requestId === holdingsRequestRef.current) setLoading(false);
    }
  }, []);

  const loadReconciliation = useCallback(
    async (id: string) => {
      const requestId = ++reconciliationRequestRef.current;
      setReconciliationLoading(true);
      try {
        const result = await api.getTradeHistoryReconciliation(id);
        if (requestId !== reconciliationRequestRef.current) return;
        if (!reconciliationMatchesContext(result, broker, brokerAccount)) {
          setReconciliation(null);
          setReconciliationError(
            'Trade history reconciliation belongs to a different broker account. Refresh to reload.',
          );
          return;
        }
        setReconciliation(result);
        setReconciliationError('');
      } catch (err) {
        if (requestId !== reconciliationRequestRef.current) return;
        const message = err instanceof Error ? err.message : '';
        setReconciliation(null);
        setReconciliationError(
          friendlyError(message, 'Trade history reconciliation could not be verified'),
        );
      } finally {
        if (requestId === reconciliationRequestRef.current) setReconciliationLoading(false);
      }
    },
    [broker, brokerAccount],
  );

  const handleRefresh = useCallback(async () => {
    if (!sessionId) return;
    await Promise.all([loadHoldings(sessionId), loadReconciliation(sessionId)]);
  }, [sessionId, loadHoldings, loadReconciliation]);

  useEffect(() => {
    // Invalidate in-flight requests before clearing account-scoped data.
    holdingsRequestRef.current += 1;
    reconciliationRequestRef.current += 1;
    setHoldings([]);
    setReconciliation(null);
    setWroiTrends(null);
    setScores(null);
    setError('');
    setReconciliationError('');
    setLastUpdated(null);
    setLoading(false);
    setReconciliationLoading(false);
    if (!sessionId) return;
    void loadHoldings(sessionId);
    void loadReconciliation(sessionId);
  }, [contextKey, sessionId, loadHoldings, loadReconciliation]);

  const handleComputeWroiTrend = async () => {
    if (!sessionId) return;
    setComputingWroiTrend(true);
    try {
      const result = await api.computeWroiTrend(sessionId);
      setWroiTrends(result.wroi_trends);
      setScores(result.scores);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to compute trend and scores');
    } finally {
      setComputingWroiTrend(false);
    }
  };

  const reconciliationIndex = useMemo(
    () => buildReconciliationIndex(reconciliation),
    [reconciliation],
  );

  const displayHoldings = useMemo<HoldingDisplayRow[]>(
    () =>
      holdings.map((item) => ({
        ...item,
        id: historyInstrumentKey(item.symbol, item.exchange),
        wroi_trend: wroiTrends?.[item.symbol] ?? 'NA',
        ...(scores?.[item.symbol] || {}),
        ...deriveHoldingHistory(item, reconciliationIndex, reconciliation != null),
      })),
    [holdings, wroiTrends, scores, reconciliationIndex, reconciliation],
  );

  const summary = useMemo(() => {
    const totalHoldings = displayHoldings.length;
    const totalInvested = displayHoldings.reduce((sum, h) => sum + (h.invested || 0), 0);
    const totalProfit = displayHoldings.reduce((sum, h) => sum + (h.profit || 0), 0);
    const breakCount = displayHoldings.filter((h) => h.exit_action === 'BREAK').length;
    return { totalHoldings, totalInvested, totalProfit, breakCount };
  }, [displayHoldings]);

  const historySummary = useMemo(() => {
    if (reconciliation) {
      return {
        label: overallHistoryLabel(reconciliation.overall_status),
        color: overallHistoryColor(reconciliation.overall_status),
        matchedText:
          `${reconciliation.matched_holdings} / ${reconciliation.total_holdings} matched`,
        warnings: reconciliation.warnings,
        reliability: reconciliation.reliability,
        hasError: false,
      };
    }
    if (reconciliationError) {
      return {
        label: 'Not Verified',
        color: 'warning' as const,
        matchedText: null,
        warnings: [],
        reliability: null,
        hasError: true,
      };
    }
    return {
      label: 'Not Verified',
      color: 'default' as const,
      matchedText: null,
      warnings: [],
      reliability: null,
      hasError: false,
    };
  }, [reconciliation, reconciliationError]);

  const reconciliationTooltip = useMemo(() => {
    if (reconciliation) {
      const lines = [
        `Coverage: ${reconciliation.matched_holdings} / ${reconciliation.total_holdings} holdings`,
        `Reliability: ${formatHistoryCode(reconciliation.reliability)}`,
      ];
      if (reconciliation.warnings.length > 0) {
        lines.push(warningTooltipTitle(reconciliation.warnings));
      }
      return lines.join('\n');
    }
    if (reconciliationError) return reconciliationError;
    return reconciliationLoading
      ? 'Checking trade history reconciliation…'
      : 'Trade history reconciliation is unavailable.';
  }, [reconciliation, reconciliationError, reconciliationLoading]);

  const tableConfig = useMemo(() => {
    const base = tradeTableRegistry.holdings.config;
    const runtimeColumns: TradeColumnDef<HoldingDisplayRow>[] = (base.columns as TradeColumnDef<HoldingDisplayRow>[]).map((col) => {
      if (col.id === 'symbol') {
        return { ...col, required: true };
      }
      if (col.id === 'exit_action') {
        return {
          ...col,
          filterOptions: ['HOLD', 'WATCH', 'REDUCE', 'EXIT', 'BREAK'].map((v) => ({ value: v, label: v })),
          renderCell: (row: HoldingDisplayRow) => {
            if (wroiTrends == null) return <UnpopulatedIcon />;
            const action = row.exit_action;
            if (!action) return <span style={{ color: '#999' }}>-</span>;
            if (action === 'BREAK') {
              const breakPrice = row.thesis_break_price;
              const cmp = row.last_price;
              const breakPct = row.thesis_break_pct;
              const breakLines: string[] = [];
              if (breakPrice != null) breakLines.push(`Thesis Break Price: ₹${breakPrice}`);
              if (cmp != null) breakLines.push(`CMP: ₹${cmp.toFixed(2)}`);
              if (breakPct != null) breakLines.push(`% below break: ${breakPct.toFixed(2)}%`);
              breakLines.push('', 'Automation Paused – Manual Review Required');
              return (
                <Tooltip title={breakLines.join('\n')} arrow>
                  <Chip label="BREAK" size="small" color="error" variant="outlined" />
                </Tooltip>
              );
            }
            const color = action === 'HOLD' ? 'success' : action === 'WATCH' ? 'warning' : action === 'REDUCE' ? 'warning' : 'error';
            const ema = row.ema_score;
            const vol = row.volume_score;
            const wroi = row.wroi_score;
            const total = row.exit_score;
            const breakdown = [ema != null ? `EMA: ${ema}/50` : 'EMA: --', vol != null ? `Volume: ${vol}/30` : 'Volume: --', wroi != null ? `WROI: ${wroi}/20` : 'WROI: --'].join(' • ');
            const summaryText = total != null ? `Total: ${total}/100 → ${action}` : '';
            return (
              <Tooltip title={`${breakdown}${summaryText ? `\n${summaryText}` : ''}`} arrow>
                <Chip label={action} size="small" color={color as any} variant={action === 'REDUCE' ? 'outlined' : 'filled'} />
              </Tooltip>
            );
          },
        };
      }
      if (col.id === 'weighted_roi') {
        return { ...col, formatValue: (v: unknown) => formatNumber(v, { minimumFractionDigits: 4, maximumFractionDigits: 4 }) };
      }
      if (col.id === 'wroi_trend') {
        return {
          ...col,
          filterOptions: ['STRONG_UP', 'UP', 'NEUTRAL', 'DOWN', 'NA'].map((v) => ({ value: v, label: v.replace('_', ' ') })),
          renderCell: (row: HoldingDisplayRow) => {
            if (wroiTrends == null) return <UnpopulatedIcon />;
            const val = row.wroi_trend;
            if (!val || val === 'NA') return <span style={{ color: '#999' }}>-</span>;
            const color = val === 'STRONG_UP' ? '#1b5e20' : val === 'UP' ? '#2e7d32' : val === 'NEUTRAL' ? '#e65100' : '#c62828';
            return <span style={{ color, fontWeight: 600 }}>{String(val).replace('_', ' ')}</span>;
          },
        };
      }
      if (col.id === 'profit') {
        return { ...col, formatValue: (v: unknown) => formatCurrency(v, { minimumFractionDigits: 0, maximumFractionDigits: 0 }) };
      }
      if (col.id === 'profit_pct') {
        return { ...col, formatValue: (v: unknown) => formatPercent(v, 1) };
      }
      if (col.id === 'profit_per_day') {
        return { ...col, formatValue: (v: unknown) => formatCurrency(v, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) };
      }
      if (col.id === 'age') {
        return {
          ...col,
          renderCell: (row: HoldingDisplayRow) => {
            if (row.age == null && row.age_reason) {
              const tooltipText = getAgeTooltipText(row) || 'Age is unavailable.';
              return (
                <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 0.5, width: '100%' }}>
                  <span style={{ color: '#999' }}>-</span>
                  <Tooltip title={`${tooltipText}\nOpen Trade History`} arrow>
                    <InfoOutlined
                      role="button"
                      tabIndex={0}
                      aria-label={`${tooltipText}. Open Trade History.`}
                      onClick={(event) => {
                        event.stopPropagation();
                        navigate('/trade-history');
                      }}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' || event.key === ' ') {
                          event.preventDefault();
                          navigate('/trade-history');
                        }
                      }}
                      sx={{ fontSize: 16, color: '#999', cursor: 'pointer' }}
                    />
                  </Tooltip>
                </Box>
              );
            }
            if (row.age == null) return <span style={{ color: '#999' }}>-</span>;
            return formatNumber(row.age, { maximumFractionDigits: 0 });
          },
        };
      }
      if (col.id === 'invested') {
        return { ...col, formatValue: (v: unknown) => formatCurrency(v, { minimumFractionDigits: 0, maximumFractionDigits: 0 }) };
      }
      if (col.id === 'average_price') {
        return { ...col, formatValue: (v: unknown) => formatCurrency(v, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) };
      }
      if (col.id === 'last_price') {
        return { ...col, formatValue: (v: unknown) => formatCurrency(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) };
      }
      if (col.id === 'quality') {
        const qualityOptions = Array.from(new Set(holdings.map((h) => h.quality).filter(Boolean))) as string[];
        return { ...col, filterOptions: qualityOptions.map((v) => ({ value: v, label: v })) };
      }
      if (col.id === 'exit_score') {
        return {
          ...col,
          renderCell: (row: HoldingDisplayRow) => {
            if (wroiTrends == null) return <UnpopulatedIcon />;
            const score = row.exit_score;
            if (score == null) return <span style={{ color: '#999' }}>-</span>;
            const bg = score >= 80 ? 'rgba(76, 175, 80, 0.15)' : score >= 60 ? 'rgba(255, 193, 7, 0.15)' : score >= 40 ? 'rgba(255, 152, 0, 0.15)' : 'rgba(244, 67, 54, 0.15)';
            const fg = score >= 80 ? '#1b5e20' : score >= 60 ? '#e65100' : score >= 40 ? '#bf360c' : '#b71c1c';
            return <Box sx={{ backgroundColor: bg, color: fg, fontWeight: 600, width: '100%', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>{score}</Box>;
          },
        };
      }
      if (col.id === HISTORY_COLUMN_ID) {
        return {
          ...col,
          valueGetter: (row: HoldingDisplayRow) => row.history_status ?? '',
          filterOptions: HISTORY_STATUS_VALUES.map((value) => ({
            value,
            label: symbolHistoryLabel(value),
          })),
          renderCell: (row: HoldingDisplayRow) => {
            if (!row.history_status) {
              return (
                <Tooltip
                  title={reconciliationLoading ? 'Checking trade history reconciliation…' : 'Trade history reconciliation is unavailable.'}
                  arrow
                >
                  <span style={{ color: '#999' }}>-</span>
                </Tooltip>
              );
            }
            const label = symbolHistoryLabel(row.history_status);
            return (
              <Tooltip
                title={<Box component="span" sx={{ whiteSpace: 'pre-line' }}>{holdingHistoryTooltip(row)}</Box>}
                arrow
              >
                <Chip
                  label={label}
                  size="small"
                  color={symbolHistoryColor(row.history_status)}
                  variant="outlined"
                  onClick={() => navigate('/trade-history')}
                  aria-label={`History ${label}. ${holdingHistoryTooltip(row)}`}
                />
              </Tooltip>
            );
          },
        };
      }
      return col;
    });

    const baseConfig = { ...base, columns: runtimeColumns };
    const effective = uiConfig ? uiPageConfigToTradeTableConfig<HoldingDisplayRow>('holdings', uiConfig, baseConfig as any) : (baseConfig as any);
    const mergedColumns = (effective.columns as TradeColumnDef<HoldingDisplayRow>[]).map((col) => {
      const runtime = runtimeColumns.find((c) => c.id === col.id);
      return runtime ? { ...runtime, ...col, renderCell: runtime.renderCell ?? col.renderCell, formatValue: runtime.formatValue ?? col.formatValue, filterOptions: runtime.filterOptions ?? col.filterOptions } : col;
    });
    return resolveTradeTableConfig<HoldingDisplayRow>({ ...effective, columns: mergedColumns } as any);
  }, [uiConfig, wroiTrends, holdings, reconciliationLoading, navigate]);

  if (!sessionId) {
    return (
      <TradePageLayout header={<ResponsivePageHeader title="Holdings" />}>
        <Alert severity="warning">No active session. Please start a session from the Sessions page first.</Alert>
      </TradePageLayout>
    );
  }

  useEffect(() => {
    setColumnVisibility((prev) => {
      const next: Record<string, boolean> = {};
      for (const col of tableConfig.columns) next[col.id] = prev[col.id] ?? col.visible;
      for (const col of tableConfig.columns) if (col.required) next[col.id] = true;
      return next;
    });
    setSort((prev) => prev ?? tableConfig.defaultSort ?? null);
    setPageSize((prev) => (tableConfig.allowedPageSizes.includes(prev) ? prev : tableConfig.defaultPageSize));
  }, [tableConfig]);

  const visibleColumns = useMemo(
    () => tableConfig.columns
      .filter((c) => !c.tableHidden)
      .filter((c) => columnVisibility[c.id] !== false)
      .sort((a, b) => a.position - b.position),
    [tableConfig.columns, columnVisibility],
  );
  const sortedRows = useMemo(
    () => applyTradeSort(displayHoldings, sort, tableConfig.columns as any),
    [displayHoldings, sort, tableConfig.columns],
  );
  const pagedRows = useMemo(
    () => sortedRows.slice(page * pageSize, page * pageSize + pageSize),
    [sortedRows, page, pageSize],
  );
  useEffect(() => { setPage(0); }, [sort, pageSize, sessionId]);
  useEffect(() => { setPage((p) => Math.min(p, Math.max(0, Math.ceil(sortedRows.length / pageSize) - 1))); }, [sortedRows.length, pageSize]);

  const toggleSort = (field: string) => {
    const col = tableConfig.columns.find((c) => c.id === field);
    if (!col?.sortable) return;
    setSort((prev) => {
      if (!prev || prev.field !== field) return { field, direction: 'asc' };
      if (prev.direction === 'asc') return { field, direction: 'desc' };
      return tableConfig.defaultSort?.field === field ? { field, direction: 'asc' } : null;
    });
  };

  const renderCell = (row: HoldingDisplayRow, col: TradeColumnDef<HoldingDisplayRow>) => {
    if (col.renderCell) return col.renderCell(row);
    const raw = (row as any)[col.id];
    if (col.formatValue) return col.formatValue(raw, row);
    if (raw == null || raw === '') return '-';
    return String(raw);
  };

  return (
    <TradePageLayout
      header={
        <ResponsivePageHeader
          title="Holdings"
          recordCount={displayHoldings.length}
          primaryAction={
            <Tooltip title="Refresh holdings">
              <span>
                <IconButton
                  aria-label="Refresh holdings"
                  color="primary"
                  size="small"
                  onClick={() => void handleRefresh()}
                  disabled={loading || reconciliationLoading}
                  sx={{ minWidth: 44, minHeight: 44 }}
                >
                  <RefreshIcon />
                </IconButton>
              </span>
            </Tooltip>
          }
          actions={
            <Button
              variant="text"
              onClick={() => void handleComputeWroiTrend()}
              disabled={computingWroiTrend}
            >
              {computingWroiTrend ? 'Computing...' : 'Calculate Trend'}
            </Button>
          }
        />
      }
      summary={
        !loading ? (
          <TradeSummaryStrip
            ariaLabel="Holdings summary"
            items={[
              { label: 'Total Holdings', value: summary.totalHoldings },
              { label: 'Total Invested', value: `₹${summary.totalInvested.toFixed(0)}` },
              { label: 'Total P/L', value: `${summary.totalProfit >= 0 ? '+' : ''}₹${summary.totalProfit.toFixed(0)}`, tone: summary.totalProfit >= 0 ? 'success' : 'error' },
              { label: 'BREAK', value: summary.breakCount, tone: summary.breakCount > 0 ? 'error' : 'default' },
              {
                label: 'Trade History',
                tone: historySummary.color,
                value: (
                  <Tooltip
                    title={<Box component="span" sx={{ whiteSpace: 'pre-line' }}>{reconciliationTooltip}</Box>}
                    arrow
                  >
                    <Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5 }}>
                      <Chip
                        label={historySummary.label}
                        size="small"
                        color={historySummary.color}
                        variant="outlined"
                        aria-label={`Trade history status ${historySummary.label}. ${reconciliationTooltip}`}
                      />
                      {historySummary.matchedText ? (
                        <Box component="span">{historySummary.matchedText}</Box>
                      ) : null}
                      {historySummary.hasError ? (
                        <Button
                          size="small"
                          color="warning"
                          onClick={() => void handleRefresh()}
                          disabled={reconciliationLoading}
                        >
                          Retry
                        </Button>
                      ) : (
                        <Button size="small" onClick={() => navigate('/trade-history')}>
                          View
                        </Button>
                      )}
                    </Box>
                  </Tooltip>
                ),
              },
            ]}
          />
        ) : undefined
      }
    >
      {error && <TradeStatusAlert kind="critical" message={error} onClose={() => setError('')} sx={{ mb: 2 }} />}


      {loading ? (
        <TradeLoadingState message="Loading holdings..." />
      ) : displayHoldings.length === 0 ? (
        <TradeEmptyState
          title="No holdings data"
          description='No holdings data. Click "Refresh" to fetch holdings from your broker.'
          action={<Button variant="outlined" size="small" onClick={() => void handleRefresh()}>Refresh</Button>}
        />
      ) : isMobile ? (
        <Box>
          {pagedRows.map((row) => (
            <Box key={row.id} sx={{ mb: 1 }}>
              <MobileHoldingCard
                holding={row}
                trendsPopulated={wroiTrends != null}
                primaryFields={tableConfig.mobilePrimaryFields}
                detailFields={tableConfig.mobileDetailFields}
                onOpenTradeHistory={() => navigate('/trade-history')}
              />
            </Box>
          ))}
          <TablePagination
            component="div"
            count={sortedRows.length}
            page={page}
            onPageChange={(_, p) => setPage(p)}
            rowsPerPage={pageSize}
            onRowsPerPageChange={(e) => { setPageSize(parseInt(e.target.value, 10)); setPage(0); }}
            rowsPerPageOptions={tableConfig.allowedPageSizes}
          />
        </Box>
      ) : (
        <Paper variant="outlined" sx={{ position: 'relative' }}>
          <Box
            sx={{
              position: 'absolute',
              top: 0,
              right: 0,
              width: 44,
              height: 40,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              bgcolor: 'background.paper',
              borderLeft: '1px solid',
              borderBottom: '1px solid',
              borderColor: 'divider',
              zIndex: 3,
            }}
          >
            <TradeColumnSelector
              config={tableConfig as any}
              columnVisibility={columnVisibility}
              onColumnVisibilityChange={(id, visible) => setColumnVisibility((prev) => ({ ...prev, [id]: visible }))}
              onResetColumns={() => {
                const next: Record<string, boolean> = {};
                for (const col of tableConfig.columns) next[col.id] = col.visible;
                setColumnVisibility(next);
              }}
            />
          </Box>
          <TableContainer sx={{ overflowX: 'auto' }}>
            <Table
              size={tableConfig.density === 'compact' ? 'small' : 'medium'}
              stickyHeader
              sx={{ '& .MuiTableCell-head:last-of-type': { paddingRight: '52px' } }}
            >
              <TableHead>
                <TableRow>
                  {visibleColumns.map((col) => (
                    <TableCell
                      key={col.id}
                      align={col.alignment === 'right' ? 'right' : col.alignment === 'center' ? 'center' : 'left'}
                      style={col.width ? { width: col.width } : undefined}
                    >
                      {col.sortable ? (
                        <TableSortLabel
                          active={sort?.field === col.id}
                          direction={sort?.field === col.id ? sort.direction : 'asc'}
                          onClick={() => toggleSort(col.id)}
                        >
                          {col.label}
                        </TableSortLabel>
                      ) : col.label}
                    </TableCell>
                  ))}
                </TableRow>
              </TableHead>
              <TableBody>
                {pagedRows.map((row) => (
                  <TableRow key={row.id} hover>
                    {visibleColumns.map((col) => (
                      <TableCell
                        key={col.id}
                        align={col.alignment === 'right' ? 'right' : col.alignment === 'center' ? 'center' : 'left'}
                      >
                        {renderCell(row, col as TradeColumnDef<HoldingDisplayRow>)}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
          <TablePagination
            component="div"
            count={sortedRows.length}
            page={page}
            onPageChange={(_, p) => setPage(p)}
            rowsPerPage={pageSize}
            onRowsPerPageChange={(e) => { setPageSize(parseInt(e.target.value, 10)); setPage(0); }}
            rowsPerPageOptions={tableConfig.allowedPageSizes}
          />
        </Paper>
      )}

    </TradePageLayout>
  );
}
