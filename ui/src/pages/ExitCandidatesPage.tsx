import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Box,
  Button,
  ButtonBase,
  Checkbox,
  Chip,
  CircularProgress,
  DialogActions,
  DialogContent,
  DialogTitle,
  LinearProgress,
  MenuItem,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  TableSortLabel,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import useMediaQuery from '@mui/material/useMediaQuery';
import {
  InfoOutlined as InfoIcon,
  PlayArrow as GenerateIcon,
  Sell as SellIcon,
  WarningAmberOutlined as WarningIcon,
} from '@mui/icons-material';
import { api } from '../api/client';
import type {
  ExitCandidate,
  ExitCandidateResult,
  ExitSellPlaceResponse,
  ExitTradingType,
} from '../types';
import { useSession } from '../context/SessionContext';
import { useBrokerSessionOrchestrator } from '../context/BrokerSessionContext';
import { useJobRunner } from '../hooks/useJobRunner';
import { useUiPageConfig, uiPageConfigToTradeTableConfig } from '../hooks/useUiPageConfig';
import { tradeTableRegistry } from '../config/tradeTableRegistry';
import { TradePageLayout } from '../components/TradePageLayout';
import { ResponsivePageHeader } from '../components/ResponsivePageHeader';
import { ResponsiveDialog } from '../components/ResponsiveDialog';
import { StatusChip } from '../components/StatusChip';
import { TradeStatusAlert } from '../components/TradeStatusAlert';
import { TradeColumnSelector } from '../components/tradeTable/TradeColumnSelector';
import { TradeSelectionToolbar } from '../components/tradeTable/TradeSelectionToolbar';
import { TradeEmptyState } from '../components/TradeEmptyState';
import { TradeLoadingState } from '../components/TradeLoadingState';
import { resolveTradeTableConfig } from '../components/tradeTable/config';
import { applyTradeSort } from '../components/tradeTable/tableState';
import { formatCurrency, signedValueColor } from '../components/tradeTable/formatters';
import type { TradeColumnDef, TradeSortState, TradeTableConfig } from '../components/tradeTable/types';
import { ExitCandidateDetails } from '../components/exitCandidates/ExitCandidateDetails';
import { ExitSellPlacementDialog } from '../components/exitCandidates/ExitSellPlacementDialog';
import { ExitSellMobileActionBar } from '../components/exitCandidates/ExitSellMobileActionBar';
import { MobileExitCandidateCard } from '../components/exitCandidates/MobileExitCandidateCard';
import {
  EXIT_TRADING_TYPES,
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
  formatEvaluatedAt,
  formatOptionalCurrency,
  formatPlainPercent,
  formatQuantity,
  formatSignedPercent,
  getAveragePrice,
  getExitCandidateCategory,
  isExitCandidateSelectable,
  isIndicativeTrigger,
  recommendationLabel,
  selectedEstimatedProceeds,
} from '../components/exitCandidates/exitCandidateDisplay';

type ExitCandidateRow = ExitCandidate & { id: string };
type CategoryFilter = 'ALL' | 'READY' | 'HOLD' | 'REVIEW';

const NOT_AVAILABLE_MESSAGE = 'Exit evaluation for this trading type is not available yet.';

const CATEGORY_OPTIONS: Array<{
  key: CategoryFilter;
  label: string;
  color: 'primary' | 'success' | 'info' | 'warning';
}> = [
  { key: 'ALL', label: 'All', color: 'primary' },
  { key: 'READY', label: 'Ready to Sell', color: 'success' },
  { key: 'HOLD', label: 'Hold & Protect', color: 'info' },
  { key: 'REVIEW', label: 'Needs Review', color: 'warning' },
];

const GLOBAL_SESSION_CODES = new Set([
  'session_not_found',
  'session_expired',
  'invalid_session',
  'no_active_connection',
  'connection_not_found',
  'session_restoration_required',
]);

interface PlacementNotice {
  kind: 'temporary' | 'actionable' | 'critical';
  title: string;
  message: string;
}

function apiErrorInfo(error: unknown): { message: string; code: string; status?: number } {
  const err = error as Error & { code?: string; status?: number };
  return {
    message: err?.message || 'The request failed. Please try again.',
    code: String(err?.code || '').toLowerCase(),
    status: err?.status,
  };
}

function isSessionRelatedMessage(message: string): boolean {
  return /session (not found|expired|invalid)|no active broker connection|connection not found|session restoration required/i.test(
    message,
  );
}

function isGlobalSessionIssue(code: string, message: string): boolean {
  return GLOBAL_SESSION_CODES.has(code) || isSessionRelatedMessage(message);
}

function SymbolCell({ row, onOpen }: { row: ExitCandidateRow; onOpen: () => void }) {
  const incomplete = row.data_quality !== 'COMPLETE';
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, minWidth: 0 }}>
      <Tooltip title="Why this recommendation?">
        <ButtonBase
          onClick={onOpen}
          aria-label={`Why this recommendation for ${row.symbol}?`}
          sx={{
            minWidth: 0,
            justifyContent: 'flex-start',
            borderRadius: 1,
            px: 0.5,
            py: 0.25,
            mx: -0.5,
          }}
        >
          <Typography variant="body2" sx={{ fontWeight: 700 }} noWrap>
            {row.symbol}
          </Typography>
          <InfoIcon sx={{ fontSize: 15, ml: 0.5, color: 'text.secondary' }} />
        </ButtonBase>
      </Tooltip>
      {incomplete ? (
        <Tooltip title={`Data quality: ${exitDataQualityLabel(row.data_quality)}`}>
          <WarningIcon sx={{ fontSize: 16, color: 'warning.main' }} />
        </Tooltip>
      ) : null}
    </Box>
  );
}

function buildBaseConfig(
  onOpenDetails: (row: ExitCandidateRow) => void,
): TradeTableConfig<ExitCandidateRow> {
  const source = tradeTableRegistry.exit_candidates.config as TradeTableConfig<ExitCandidateRow>;
  return {
    ...source,
    columns: source.columns.map((col) => {
      switch (col.id) {
        case 'symbol':
          return {
            ...col,
            renderCell: (row) => <SymbolCell row={row} onOpen={() => onOpenDetails(row)} />,
          };
        case 'profit_pct':
          return {
            ...col,
            renderCell: (row) => (
              <Typography
                variant="body2"
                sx={{ fontWeight: 600, color: signedValueColor(row.profit_pct) }}
              >
                {formatSignedPercent(row.profit_pct)}
              </Typography>
            ),
          };
        case 'holding_age_days':
          return { ...col, renderCell: (row) => formatAge(row.holding_age_days) };
        case 'trend':
          return {
            ...col,
            renderCell: (row) => (
              <StatusChip
                status={row.trend}
                label={exitTrendLabel(row.trend)}
                tone={exitTrendTone(row.trend)}
              />
            ),
          };
        case 'recommendation':
          return {
            ...col,
            valueGetter: (row) => recommendationLabel(row),
            renderCell: (row) => (
              <Tooltip title={row.reasons[0] ?? exitStrategyLabel(row.exit_strategy)}>
                <Box>
                  <StatusChip
                    status={row.exit_action}
                    label={recommendationLabel(row)}
                    tone={exitActionTone(row.exit_action)}
                  />
                </Box>
              </Tooltip>
            ),
          };
        case 'exit_strategy':
          return {
            ...col,
            renderCell: (row) => (
              <Typography variant="body2">{exitStrategyLabel(row.exit_strategy)}</Typography>
            ),
          };
        case 'exit_action':
          return {
            ...col,
            renderCell: (row) => (
              <StatusChip
                status={row.exit_action}
                label={exitActionLabel(row.exit_action)}
                tone={exitActionTone(row.exit_action)}
              />
            ),
          };
        case 'urgency':
          return {
            ...col,
            renderCell: (row) => (
              <StatusChip
                status={row.urgency}
                label={exitUrgencyLabel(row.urgency)}
                tone={exitUrgencyTone(row.urgency)}
                showIcon
              />
            ),
          };
        case 'suggested_sell_quantity':
          return {
            ...col,
            renderCell: (row) => (
              <Typography variant="body2">
                {isExitCandidateSelectable(row) ? formatQuantity(row.suggested_sell_quantity) : '—'}
              </Typography>
            ),
          };
        case 'suggested_trigger':
          return {
            ...col,
            renderCell: (row) => {
              if (!isExitCandidateSelectable(row)) return <Typography variant="body2">—</Typography>;
              const value = formatOptionalCurrency(row.suggested_trigger);
              return isIndicativeTrigger(row) ? (
                <Tooltip title="Indicative trigger">
                  <Typography variant="body2" color="text.secondary">{value}</Typography>
                </Tooltip>
              ) : (
                <Typography variant="body2">{value}</Typography>
              );
            },
          };
        case 'cmp':
          return { ...col, renderCell: (row) => formatOptionalCurrency(row.cmp) };
        case 'average_price':
          return {
            ...col,
            valueGetter: (row) => getAveragePrice(row),
            renderCell: (row) => formatOptionalCurrency(getAveragePrice(row)),
          };
        case 'allocation_utilization_pct':
          return {
            ...col,
            renderCell: (row) => formatPlainPercent(row.allocation_utilization_pct),
          };
        case 'trigger_gap_pct':
          return { ...col, renderCell: (row) => formatPlainPercent(row.trigger_gap_pct) };
        case 'estimated_proceeds':
          return { ...col, renderCell: (row) => formatOptionalCurrency(row.estimated_proceeds) };
        case 'data_quality':
          return {
            ...col,
            renderCell: (row) => (
              <StatusChip
                status={row.data_quality}
                label={exitDataQualityLabel(row.data_quality)}
                tone={exitDataQualityTone(row.data_quality)}
              />
            ),
          };
        case 'evaluated_at':
          return { ...col, renderCell: (row) => formatEvaluatedAt(row.evaluated_at) };
        default:
          return col;
      }
    }),
  };
}

export default function ExitCandidatesPage() {
  const { sessionId, selectedConnectionId } = useSession();
  const { status: brokerSessionStatus, message: brokerSessionMessage } = useBrokerSessionOrchestrator();
  const { config: uiConfig } = useUiPageConfig('exit_candidates');
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const [sort, setSort] = useState<TradeSortState | null>(null);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  const [columnVisibility, setColumnVisibility] = useState<Record<string, boolean>>({});
  const globalSessionBannerVisible = brokerSessionStatus === 'ERROR' && Boolean(brokerSessionMessage);

  const [tradingType, setTradingType] = useState<ExitTradingType>('SWING');
  const [data, setData] = useState<ExitCandidateResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('ALL');
  const [selectedIds, setSelectedIds] = useState<Array<string | number>>([]);
  const [detailsRow, setDetailsRow] = useState<ExitCandidateRow | null>(null);
  const [selectionVersion, setSelectionVersion] = useState(0);
  const [placementOpen, setPlacementOpen] = useState(false);
  const [placementNotice, setPlacementNotice] = useState<PlacementNotice | null>(null);
  const loadSequence = useRef(0);

  const loadLatest = useCallback(async () => {
    if (!sessionId) {
      setData(null);
      setLoading(false);
      return;
    }

    const requestSequence = ++loadSequence.current;
    setLoading(true);
    setPageError(null);

    try {
      const result = await api.getLatestExitCandidates(sessionId, tradingType);
      if (requestSequence !== loadSequence.current) return;
      setData(result);
    } catch (error) {
      if (requestSequence !== loadSequence.current) return;
      const info = apiErrorInfo(error);
      if (info.code === 'no_results') {
        setData(null);
      } else if (!isGlobalSessionIssue(info.code, info.message)) {
        setData(null);
        setPageError(info.message);
      } else {
        setData(null);
      }
    } finally {
      if (requestSequence === loadSequence.current) {
        setLoading(false);
      }
    }
  }, [sessionId, tradingType]);

  const {
    isRunning,
    errorMessage: jobErrorMessage,
    jobProgress,
    run: runJob,
    reset: resetJob,
  } = useJobRunner({
    onSuccess: async () => {
      setSelectionVersion((value) => value + 1);
      setCategoryFilter('ALL');
      await loadLatest();
    },
    onError: (message) => {
      if (!isSessionRelatedMessage(message)) {
        setPageError(message);
      }
    },
  });

  useEffect(() => {
    loadSequence.current += 1;
    resetJob();
    setData(null);
    setSelectedIds([]);
    setDetailsRow(null);
    setCategoryFilter('ALL');
    setPageError(null);
    setPlacementOpen(false);
    setPlacementNotice(null);
    setSelectionVersion((value) => value + 1);

    if (!sessionId || tradingType !== 'SWING') {
      setLoading(false);
      return;
    }

    void loadLatest();
  }, [sessionId, selectedConnectionId, tradingType, loadLatest, resetJob]);

  const scopedData = useMemo<ExitCandidateResult | null>(() => {
    if (!data) return null;
    if (data.session_id && data.session_id !== sessionId) return null;
    if (
      data.broker_connection_id != null
      && selectedConnectionId != null
      && data.broker_connection_id !== selectedConnectionId
    ) {
      return null;
    }
    return data;
  }, [data, sessionId, selectedConnectionId]);

  const rows = useMemo<ExitCandidateRow[]>(
    () => (scopedData?.candidates ?? []).map((candidate) => ({ ...candidate, id: candidate.candidate_id })),
    [scopedData],
  );

  const displayLoading = loading || Boolean(data && !scopedData);

  const baseConfig = useMemo(
    () => buildBaseConfig((row) => setDetailsRow(row)),
    [],
  );

  const tableConfig = useMemo(
    () => resolveTradeTableConfig<ExitCandidateRow>(
      (uiConfig
        ? uiPageConfigToTradeTableConfig<ExitCandidateRow>('exit_candidates', uiConfig, baseConfig)
        : baseConfig) as any,
    ),
    [uiConfig, baseConfig],
  );

  const categoryCounts = useMemo(() => {
    const counts: Record<CategoryFilter, number> = {
      ALL: rows.length,
      READY: 0,
      HOLD: 0,
      REVIEW: 0,
    };
    for (const row of rows) {
      const category = getExitCandidateCategory(row);
      if (category === 'READY' || category === 'HOLD' || category === 'REVIEW') {
        counts[category] += 1;
      }
    }
    return counts;
  }, [rows]);

  const dataQualityCounts = useMemo(() => {
    const counts = { COMPLETE: 0, PARTIAL: 0, UNAVAILABLE: 0 };
    for (const row of rows) {
      if (row.data_quality === 'COMPLETE') counts.COMPLETE += 1;
      else if (row.data_quality === 'PARTIAL') counts.PARTIAL += 1;
      else counts.UNAVAILABLE += 1;
    }
    return counts;
  }, [rows]);

  const rowFilter = useCallback(
    (row: ExitCandidateRow) => (
      categoryFilter === 'ALL' || getExitCandidateCategory(row) === categoryFilter
    ),
    [categoryFilter],
  );

  const handleSelectionChange = useCallback((ids: Array<string | number>) => {
    setSelectedIds(ids);
  }, []);

  const selectedProceeds = useMemo(
    () => selectedEstimatedProceeds(rows, selectedIds),
    [rows, selectedIds],
  );

  const selectedCandidates = useMemo(
    () => rows.filter((row) => (
      selectedIds.map(String).includes(row.candidate_id) && isExitCandidateSelectable(row)
    )),
    [rows, selectedIds],
  );

  const handleReviewSell = useCallback(() => {
    if (selectedCandidates.length === 0) return;
    setPlacementNotice(null);
    setPlacementOpen(true);
  }, [selectedCandidates.length]);

  const handlePlacementClose = useCallback((result: ExitSellPlaceResponse | null) => {
    setPlacementOpen(false);
    if (!result) return;

    setSelectedIds([]);
    setSelectionVersion((value) => value + 1);

    if (sessionId) {
      // Refresh the broker-backed SELL GTT listing after a placement attempt.
      void api.getGTTOrders(sessionId, 'SELL').catch(() => undefined);
    }
    void loadLatest();

    const successful = result.results.filter((item) => item.status.toLowerCase() === 'success');
    const failed = result.results.filter((item) => item.status.toLowerCase() !== 'success');
    const replayNote = result.replayed
      ? ' The existing placement outcome was replayed; no duplicate broker order was created.'
      : '';

    if (failed.length === 0) {
      setPlacementNotice({
        kind: 'temporary',
        title: 'SELL GTT orders placed',
        message: `${successful.length} SELL GTT order${successful.length === 1 ? '' : 's'} placed successfully.${replayNote}`,
      });
      return;
    }

    const details = failed
      .slice(0, 4)
      .map((item) => `${item.symbol}: ${item.status}${item.message ? ` – ${item.message}` : ''}`)
      .join('; ');
    setPlacementNotice({
      kind: failed.some((item) => item.status.toLowerCase() === 'uncertain') ? 'critical' : 'actionable',
      title: successful.length > 0 ? 'SELL GTT placement partially completed' : 'SELL GTT placement was not completed',
      message: `${successful.length} placed, ${failed.length} not placed.${replayNote} ${details}${failed.length > 4 ? '; …' : ''}`,
    });
  }, [sessionId, loadLatest]);

  const handleGenerate = useCallback(() => {
    if (!sessionId || tradingType !== 'SWING' || isRunning) return;
    setPageError(null);
    setDetailsRow(null);
    setPlacementOpen(false);
    setPlacementNotice(null);
    void runJob(() => api.generateExitCandidates({
      session_id: sessionId,
      trading_type: tradingType,
      broker_connection_id: selectedConnectionId ?? null,
    }));
  }, [sessionId, tradingType, selectedConnectionId, isRunning, runJob]);

  const displayError = useMemo(() => {
    if (pageError) return pageError;
    if (isRunning || !jobErrorMessage) return null;
    return isSessionRelatedMessage(jobErrorMessage) ? null : jobErrorMessage;
  }, [pageError, isRunning, jobErrorMessage]);

  const categoryEmpty = Boolean(
    scopedData
      && scopedData.candidates.length > 0
      && categoryFilter !== 'ALL'
      && categoryCounts[categoryFilter] === 0,
  );

  const emptyTitle = categoryEmpty
    ? `No candidates in ${CATEGORY_OPTIONS.find((option) => option.key === categoryFilter)?.label ?? 'this category'}`
    : !scopedData
      ? 'No exit candidates generated.'
      : scopedData.candidates.length === 0
        ? 'No exit candidates available'
        : 'No exit candidates match the current filters.';

  const emptyDescription = categoryEmpty
    ? 'Choose another category or All to see the remaining candidates.'
    : !scopedData
      ? 'Generate candidates to evaluate your current holdings for exit.'
      : scopedData.candidates.length === 0
        ? scopedData.message || 'No open holdings were available for exit evaluation.'
        : undefined;

  const selectionResetKey = `${sessionId ?? 'none'}:${selectedConnectionId ?? 'none'}:${tradingType}:${selectionVersion}`;

  const selectionSummary = selectedIds.length > 0 ? (
    <Typography variant="body2" color="text.secondary">
      Estimated proceeds:{' '}
      <Box component="span" sx={{ fontWeight: 700, color: 'text.primary' }}>
        {formatCurrency(selectedProceeds)}
      </Box>
    </Typography>
  ) : undefined;

  const selectionActions = useMemo(() => [
    {
      label: 'Review SELL Orders',
      icon: <SellIcon />,
      onClick: handleReviewSell,
      color: 'error' as const,
      variant: 'contained' as const,
    },
  ], [handleReviewSell]);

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
  const filteredRows = useMemo(
    () => rows.filter(rowFilter),
    [rows, rowFilter],
  );
  const sortedRows = useMemo(
    () => applyTradeSort(filteredRows, sort, tableConfig.columns as any),
    [filteredRows, sort, tableConfig.columns],
  );
  const pagedRows = useMemo(
    () => sortedRows.slice(page * pageSize, page * pageSize + pageSize),
    [sortedRows, page, pageSize],
  );
  useEffect(() => { setPage(0); }, [categoryFilter, sort, pageSize, sessionId]);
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

  const handleClearSelection = () => {
    setSelectedIds([]);
    setSelectionVersion((value) => value + 1);
  };

  const handleToggleSelect = (id: string | number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((value) => value !== id) : [...prev, id]));
  };

  const selectablePagedIds = pagedRows
    .filter(isExitCandidateSelectable)
    .map((row) => row.id);
  const allSelectableSelected = selectablePagedIds.length > 0
    && selectablePagedIds.every((id) => selectedIds.includes(id));
  const someSelectableSelected = selectablePagedIds.some((id) => selectedIds.includes(id));

  const handleSelectAll = () => {
    if (allSelectableSelected) {
      const remove = new Set(selectablePagedIds.map(String));
      setSelectedIds((prev) => prev.filter((id) => !remove.has(String(id))));
      return;
    }
    setSelectedIds((prev) => Array.from(new Set([...prev, ...selectablePagedIds]).values()));
  };

  const renderCell = (row: ExitCandidateRow, col: TradeColumnDef<ExitCandidateRow>) => {
    if (col.renderCell) return col.renderCell(row);
    const raw = col.valueGetter ? col.valueGetter(row) : (row as any)[col.id];
    if (col.formatValue) return col.formatValue(raw, row);
    if (raw == null || raw === '') return '-';
    if (typeof raw === 'boolean') return raw ? 'Yes' : 'No';
    return String(raw);
  };

  const categoryToolbar = (
    <Box
      sx={{
        mb: 1.5,
        display: 'flex',
        flexDirection: { xs: 'column', sm: 'row' },
        alignItems: { xs: 'flex-start', sm: 'center' },
        gap: 1,
        flexWrap: 'wrap',
      }}
    >
      <Typography variant="body2" color="text.secondary" sx={{ fontWeight: 600 }}>
        Show:
      </Typography>
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        {CATEGORY_OPTIONS.map((option) => {
          const active = categoryFilter === option.key;
          return (
            <Chip
              key={option.key}
              label={`${option.label} (${categoryCounts[option.key]})`}
              clickable
              color={active ? option.color : 'default'}
              variant={active ? 'filled' : 'outlined'}
              onClick={() => setCategoryFilter(option.key)}
              aria-pressed={active}
            />
          );
        })}
      </Box>
      <Tooltip
        title={
          <Box>
            <Typography variant="caption" component="div">Complete: {dataQualityCounts.COMPLETE}</Typography>
            <Typography variant="caption" component="div">Partial: {dataQualityCounts.PARTIAL}</Typography>
            <Typography variant="caption" component="div">Unavailable: {dataQualityCounts.UNAVAILABLE}</Typography>
          </Box>
        }
      >
        <Chip
          size="small"
          variant="outlined"
          color={scopedData?.data_quality && scopedData.data_quality !== 'COMPLETE' ? 'warning' : 'default'}
          label={`Data Quality: ${exitDataQualityLabel(scopedData?.data_quality ?? 'UNAVAILABLE')}`}
          sx={{ ml: { sm: 'auto' } }}
        />
      </Tooltip>
    </Box>
  );

  const header = (
    <ResponsivePageHeader
      title="Exit Candidates"
      recordCount={scopedData ? rows.length : undefined}
      primaryAction={(
        <Box
          sx={{
            display: 'flex',
            flexDirection: { xs: 'column', sm: 'row' },
            alignItems: { xs: 'stretch', sm: 'center' },
            gap: 1,
            width: { xs: '100%', sm: 'auto' },
          }}
        >
          <TextField
            select
            size="small"
            label="Trading Type"
            value={tradingType}
            onChange={(event) => setTradingType(event.target.value as ExitTradingType)}
            disabled={isRunning}
            sx={{ minWidth: { xs: '100%', sm: 150 } }}
          >
            {EXIT_TRADING_TYPES.map((type) => (
              <MenuItem key={type} value={type}>
                {type}
              </MenuItem>
            ))}
          </TextField>
          <Button
            variant="contained"
            startIcon={isRunning ? <CircularProgress size={16} color="inherit" /> : <GenerateIcon />}
            onClick={handleGenerate}
            disabled={!sessionId || tradingType !== 'SWING' || isRunning}
          >
            {isRunning ? 'Generating...' : 'Generate Candidates'}
          </Button>
        </Box>
      )}
    />
  );

  if (tradingType !== 'SWING') {
    return (
      <TradePageLayout header={header}>
        <TradeStatusAlert
          kind="persistent"
          severity="info"
          message={NOT_AVAILABLE_MESSAGE}
        />
      </TradePageLayout>
    );
  }

  if (!sessionId) {
    return (
      <TradePageLayout header={header}>
        {!globalSessionBannerVisible ? (
          <TradeStatusAlert
            kind="actionable"
            severity="warning"
            title="No active session"
            message="No active broker session. Connect a broker and start a session before generating exit candidates."
          />
        ) : null}
      </TradePageLayout>
    );
  }

  return (
    <TradePageLayout header={header} sx={{ pb: { xs: 10, sm: 0 } }}>
      {isRunning ? (
        <Box sx={{ mb: 2 }} aria-live="polite">
          <LinearProgress
            variant={jobProgress > 0 ? 'determinate' : 'indeterminate'}
            value={Math.min(100, Math.max(0, jobProgress))}
            sx={{ height: 6, borderRadius: 3 }}
          />
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
            {jobProgress > 0
              ? `Generating exit candidates… ${Math.round(Math.min(100, Math.max(0, jobProgress)))}%`
              : 'Generating exit candidates…'}
          </Typography>
        </Box>
      ) : null}

      {displayError ? (
        <TradeStatusAlert
          kind="critical"
          severity="error"
          title="Exit candidates could not be updated"
          message={displayError}
          sx={{ mb: 2 }}
        />
      ) : null}

      {placementNotice ? (
        <TradeStatusAlert
          kind={placementNotice.kind}
          title={placementNotice.title}
          message={placementNotice.message}
          onClose={() => setPlacementNotice(null)}
          sx={{ mb: 2 }}
        />
      ) : null}

      {categoryToolbar}

      <TradeSelectionToolbar
        selectedIds={selectedIds}
        actions={selectionActions}
        onClearSelection={handleClearSelection}
        summary={selectionSummary}
        showClearSelection={false}
      />

      {displayLoading ? (
        <TradeLoadingState message="Loading exit candidates..." compact />
      ) : filteredRows.length === 0 ? (
        <TradeEmptyState
          title={emptyTitle}
          description={emptyDescription}
        />
      ) : isMobile ? (
        <Box>
          {pagedRows.map((row) => (
            <Box key={row.id} sx={{ mb: 1 }}>
              <MobileExitCandidateCard
                candidate={row}
                selected={selectedIds.includes(row.id)}
                onToggleSelect={() => handleToggleSelect(row.id)}
                primaryFields={tableConfig.mobilePrimaryFields}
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
                  {tableConfig.selectionEnabled ? (
                    <TableCell padding="checkbox">
                      <Checkbox
                        checked={allSelectableSelected}
                        indeterminate={!allSelectableSelected && someSelectableSelected}
                        onChange={handleSelectAll}
                        disabled={selectablePagedIds.length === 0}
                        inputProps={{ 'aria-label': 'Select all exit candidates' }}
                      />
                    </TableCell>
                  ) : null}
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
                  <TableRow key={row.id} hover selected={selectedIds.includes(row.id)}>
                    {tableConfig.selectionEnabled ? (
                      <TableCell padding="checkbox">
                        <Checkbox
                          checked={selectedIds.includes(row.id)}
                          disabled={!isExitCandidateSelectable(row)}
                          onChange={() => handleToggleSelect(row.id)}
                          inputProps={{ 'aria-label': `Select ${row.symbol}` }}
                        />
                      </TableCell>
                    ) : null}
                    {visibleColumns.map((col) => (
                      <TableCell
                        key={col.id}
                        align={col.alignment === 'right' ? 'right' : col.alignment === 'center' ? 'center' : 'left'}
                      >
                        {renderCell(row, col as TradeColumnDef<ExitCandidateRow>)}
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

      <ExitSellMobileActionBar
        count={selectedCandidates.length}
        onReview={handleReviewSell}
        onClear={() => {
          setSelectedIds([]);
          setSelectionVersion((value) => value + 1);
        }}
      />

      <ExitSellPlacementDialog
        open={placementOpen}
        candidates={selectedCandidates}
        sessionId={sessionId}
        brokerConnectionId={scopedData?.broker_connection_id ?? selectedConnectionId ?? null}
        brokerName={scopedData?.broker ?? null}
        evaluatedAt={scopedData?.evaluated_at ?? ''}
        onClose={handlePlacementClose}
      />

      <ResponsiveDialog
        open={Boolean(detailsRow)}
        onClose={() => setDetailsRow(null)}
        fullWidth
        maxWidth="md"
        aria-labelledby="exit-candidate-details-title"
      >
        <DialogTitle id="exit-candidate-details-title">
          <Typography variant="h6" component="div">
            Why this recommendation?
          </Typography>
          {detailsRow ? (
            <Typography variant="body2" color="text.secondary">
              {detailsRow.symbol}
            </Typography>
          ) : null}
        </DialogTitle>
        <DialogContent dividers>
          {detailsRow ? <ExitCandidateDetails candidate={detailsRow} /> : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDetailsRow(null)}>Close</Button>
        </DialogActions>
      </ResponsiveDialog>
    </TradePageLayout>
  );
}
