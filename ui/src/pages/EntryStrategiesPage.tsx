import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Checkbox, Chip, CircularProgress, Dialog, DialogActions, DialogContent,
  DialogTitle, Divider, FormControl, FormControlLabel, IconButton, InputLabel, Menu, MenuItem, Paper,
  Select, Switch, Tab, Table, TableBody, TableCell, TableContainer, TableHead, TablePagination,
  TableRow, TableSortLabel, Tabs, TextField, Tooltip, Typography,
} from '@mui/material';
import type { SelectChangeEvent } from '@mui/material/Select';
import {
  CheckCircle as ActivateIcon,
  CloudUpload as UploadIcon,
  Download as DownloadIcon,
  Edit as EditIcon,
  MoreVert as MoreVertIcon,
  MoveToInbox as BankIcon,
  PlayArrow as EvaluateIcon,
  Refresh as RefreshIcon,
  WarningAmber as WarningAmberIcon,
} from '@mui/icons-material';
import { useNavigate } from 'react-router-dom';
import { useTheme } from '@mui/material/styles';
import useMediaQuery from '@mui/material/useMediaQuery';
import { api } from '../api/client';
import { useSession } from '../context/SessionContext';
import { useBrokerSessionOrchestrator } from '../context/BrokerSessionContext';
import type {
  CapitalSummary, EntryStrategySummary, CellStatus, OpportunityEvaluation, UserTradingSettings,
} from '../types';
import { BulkRevisionModal } from '../components/BulkRevisionModal';
import { InlineEditCell } from '../components/InlineEditCell';
import { MobileEntryStrategyCard } from '../components/entry-strategies/MobileEntryStrategyCard';
import { MobileStrategyEditDialog } from '../components/entry-strategies/MobileStrategyEditDialog';
import { MobileVersionHistory } from '../components/entry-strategies/MobileVersionHistory';
import { formatAllocation, formatCurrency, formatDate, formatPrice, parseNumericInput } from '../components/entry-strategies/strategyDisplay';
import { ResponsiveDialog } from '../components/ResponsiveDialog';
import { ResponsivePageHeader } from '../components/ResponsivePageHeader';
import { TradePageLayout } from '../components/TradePageLayout';
import { TradeStatusAlert } from '../components/TradeStatusAlert';

import { TradeColumnSelector } from '../components/tradeTable/TradeColumnSelector';
import { resolveTradeTableConfig } from '../components/tradeTable/config';
import { applyTradeFilters, applyTradeSort } from '../components/tradeTable/tableState';
import type { TradeColumnDef, TradeFilterRule, TradeSortState } from '../components/tradeTable/types';
import { tradeTableRegistry } from '../config/tradeTableRegistry';
import { uiPageConfigToTradeTableConfig, useUiPageConfig } from '../hooks/useUiPageConfig';

type TabKey = 'ACTIVE' | 'BANKED';
type StrategyRow = EntryStrategySummary & { id: string; cmp: number | null; delta_pct: number | null; [k: string]: unknown };

function dataQualityChip(q?: string | null) {
  const v = (q || '').toUpperCase();
  const color = v === 'COMPLETE' ? 'success' : v === 'PARTIAL' ? 'warning' : 'default';
  const label = v === 'UNAVAILABLE' ? 'Not Confirmed' : v || 'Unknown';
  return <Chip size="small" color={color as any} label={label} variant={v === 'COMPLETE' ? 'filled' : 'outlined'} />;
}


export default function EntryStrategiesPage() {
  const navigate = useNavigate();
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));
  const { sessionId } = useSession();
  const { status: sessionReadiness, message: sessionMessage, retry: retrySession } = useBrokerSessionOrchestrator();
  const sessionReady = sessionReadiness === 'READY';

  const [tab, setTab] = useState<TabKey>('ACTIVE');
  const [strategies, setStrategies] = useState<EntryStrategySummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [includeHoldings, setIncludeHoldings] = useState(true);
  const [holdingsSymbols, setHoldingsSymbols] = useState<Set<string>>(new Set());
  const [holdingsLoading, setHoldingsLoading] = useState(false);
  const [revisionModalOpen, setRevisionModalOpen] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [fileInputKey, setFileInputKey] = useState(0);
  const [bankMoreAnchor, setBankMoreAnchor] = useState<HTMLElement | null>(null);
  const [editingStrategy, setEditingStrategy] = useState<EntryStrategySummary | null>(null);
  const [editSaving, setEditSaving] = useState(false);
  const [editError, setEditError] = useState('');
  const [historyDialogOpen, setHistoryDialogOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState('');
  const [historyVersions, setHistoryVersions] = useState<any[]>([]);
  const [historySymbol, setHistorySymbol] = useState('');
  const [cmpData, setCmpData] = useState<Record<string, number>>({});
  const [cellStatus, setCellStatus] = useState<Record<string, CellStatus>>({});
  const [cellErrors, setCellErrors] = useState<Record<string, string>>({});

  // Phase 4 state
  const [capital, setCapital] = useState<CapitalSummary | null>(null);
  const [capitalLoading, setCapitalLoading] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const [settingsForm, setSettingsForm] = useState<UserTradingSettings>({ trading_capital: 1000000, safety_reserve_pct: 30, active_opportunity_review_days: 60 });
  const [reviewDueOnly, setReviewDueOnly] = useState(false);
  const [bankDialogOpen, setBankDialogOpen] = useState(false);
  const [banking, setBanking] = useState(false);
  const [bankResults, setBankResults] = useState<any[]>([]);

  // Bank tab
  const [bankTradingType, setBankTradingType] = useState<'SWING' | 'LONG' | 'DAY'>('SWING');
  const [oppEvaluations, setOppEvaluations] = useState<Record<string, OpportunityEvaluation>>({});
  const [oppLoading, setOppLoading] = useState(false);
  const [oppError, setOppError] = useState('');
  const [activateOpen, setActivateOpen] = useState(false);
  const [activating, setActivating] = useState(false);
  const [activateResults, setActivateResults] = useState<any[]>([]);
  const [activateApprove, setActivateApprove] = useState<Record<string, boolean>>({});

  // Table config/state (independent per tab)
  const { config: activeUiConfig } = useUiPageConfig('entry_strategies');
  const { config: bankUiConfig } = useUiPageConfig('entry_strategies_bank');
  const uiConfig = tab === 'BANKED' ? bankUiConfig : activeUiConfig;
  const configPageId = tab === 'BANKED' ? 'entry_strategies_bank' : 'entry_strategies';
  const [filters, setFilters] = useState<TradeFilterRule[]>([]);

  const [sort, setSort] = useState<TradeSortState | null>(null);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  const [columnVisibility, setColumnVisibility] = useState<Record<string, boolean>>({});

  const getDelta = useCallback((symbol: string, entry1: number | null): number | null => {
    const cmp = cmpData[symbol];
    if (cmp == null || entry1 == null || entry1 === 0) return null;
    return ((cmp - entry1) / entry1) * 100;
  }, [cmpData]);

  const rows: StrategyRow[] = useMemo(() => strategies.map((s) => {
    const ev = oppEvaluations[s.symbol];
    const ageDays = s.review_age_days ?? null;
    return {
      ...s,
      id: s.symbol,
      cmp: cmpData[s.symbol] ?? null,
      delta_pct: getDelta(s.symbol, s.entry1),
      opportunity_age: ageDays,
      opportunity_score: ev?.opportunity_score ?? null,
      entry_readiness: ev?.entry_readiness ?? (tab === 'BANKED' && bankTradingType !== 'SWING' ? 'NOT_EVALUATED' : null),
      quality_tier: ev?.quality_tier ?? null,
      score_status: ev?.score_status ?? null,
    };
  }), [strategies, cmpData, getDelta, oppEvaluations, tab, bankTradingType]);

  const filteredByHoldings = useMemo(() => {
    if (includeHoldings || holdingsSymbols.size === 0) return rows;
    return rows.filter((s) => !holdingsSymbols.has(s.symbol));
  }, [rows, includeHoldings, holdingsSymbols]);

  const activeRows = useMemo(() => filteredByHoldings.filter((r) => (r.opportunity_state || 'ACTIVE') === 'ACTIVE'), [filteredByHoldings]);
  const bankRows = useMemo(() => rows.filter((r) => (r.opportunity_state || 'ACTIVE') === 'BANKED'), [rows]);
  const baseRows = tab === 'ACTIVE' ? activeRows : bankRows;
  const visibleRows = useMemo(() => {
    if (tab === 'ACTIVE' && reviewDueOnly) return baseRows.filter((r) => !!r.review_due);
    return baseRows;
  }, [baseRows, tab, reviewDueOnly]);

  const tableConfig = useMemo(() => {
    const base = (tradeTableRegistry as any)[configPageId]?.config ?? tradeTableRegistry.entry_strategies.config;
    const runtimeColumns = (base.columns as TradeColumnDef<StrategyRow>[]).map((col) => {
      if (col.id === 'symbol') return { ...col, required: true };
      if (col.id === 'review_status') return { ...col, filterOptions: ['ACTIVE', 'REVIEW_REQUIRED', 'PAUSED'].map((v) => ({ value: v, label: v.replace(/_/g, ' ') })) };
      if (col.id === 'swing_eligible') return { ...col, label: 'Swing', filterOptions: [{ value: 'true', label: 'Yes' }, { value: 'false', label: 'No' }] };
      if (col.id === 'review_due') return { ...col, filterOptions: [{ value: 'true', label: 'Due' }, { value: 'false', label: 'Not Due' }] };
      if (col.id === 'entry_readiness') return { ...col, filterOptions: ['READY', 'WATCH', 'NOT_READY', 'NOT_EVALUATED', 'UNAVAILABLE'].map((v) => ({ value: v, label: v.replace(/_/g, ' ') })) };
      return col;
    });

    const baseConfig = { ...base, columns: runtimeColumns };
    const effective = uiConfig ? uiPageConfigToTradeTableConfig<StrategyRow>(configPageId, uiConfig, baseConfig as any) : (baseConfig as any);
    const mergedColumns = (effective.columns as TradeColumnDef<StrategyRow>[]).map((col) => {
      const runtime = runtimeColumns.find((c) => c.id === col.id);
      const merged = runtime ? { ...runtime, ...col, renderCell: runtime.renderCell ?? col.renderCell, filterOptions: runtime.filterOptions ?? col.filterOptions } : col;
      return merged;
    });
    return resolveTradeTableConfig<StrategyRow>({ ...effective, columns: mergedColumns } as any);
  }, [uiConfig, configPageId]);

  const lastConfigRef = useRef<string>(configPageId);
  useEffect(() => {
    const configChanged = lastConfigRef.current !== configPageId;
    lastConfigRef.current = configPageId;
    setColumnVisibility(() => {
      const next: Record<string, boolean> = {};
      for (const col of tableConfig.columns) next[col.id] = col.visible;
      for (const col of tableConfig.columns) if (col.required) next[col.id] = true;
      return next;
    });
    setSort(tableConfig.defaultSort ?? null);
    setPageSize((prev) => (tableConfig.allowedPageSizes.includes(prev) && !configChanged ? prev : tableConfig.defaultPageSize));
    if (configChanged) {
      setFilters([]);
      setPage(0);
    }
  }, [tableConfig, configPageId]);

  const visibleColumns = useMemo(() => tableConfig.columns.filter((c) => !c.tableHidden).filter((c) => columnVisibility[c.id] !== false).sort((a, b) => a.position - b.position), [tableConfig.columns, columnVisibility]);
  const filterableColumns = useMemo(() => tableConfig.columns.filter((c) => c.filterable !== false), [tableConfig.columns]);
  const filteredRows = useMemo(() => applyTradeFilters(visibleRows, filters, tableConfig.columns as any), [visibleRows, filters, tableConfig.columns]);
  const sortedRows = useMemo(() => applyTradeSort(filteredRows, sort, tableConfig.columns as any), [filteredRows, sort, tableConfig.columns]);
  const pagedRows = useMemo(() => sortedRows.slice(page * pageSize, page * pageSize + pageSize), [sortedRows, page, pageSize]);

  useEffect(() => { setPage(0); }, [filters, sort, pageSize, includeHoldings, tab, reviewDueOnly]);
  useEffect(() => { setPage((p) => Math.min(p, Math.max(0, Math.ceil(sortedRows.length / pageSize) - 1))); }, [sortedRows.length, pageSize]);
  useEffect(() => { setSelected([]); setActivateApprove({}); setActivateResults([]); setBankResults([]); }, [sessionId]);
  useEffect(() => { setSelected([]); }, [tab]);

  const fetchCmp = useCallback(async (symbols: string[]) => {
    if (symbols.length === 0) return;
    try { const response = await api.getCmp(symbols); setCmpData((prev) => ({ ...prev, ...response.prices })); } catch { /* best effort */ }
  }, []);

  const fetchStrategies = useCallback(async () => {
    if (!sessionId) return;
    setLoading(true); setError('');
    try {
      const data = await api.listEntryStrategies(tab);
      setStrategies(data.strategies || []);
      if (data.strategies?.length) void fetchCmp(data.strategies.map((s: EntryStrategySummary) => s.symbol));
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed to fetch strategies'); }
    finally { setLoading(false); }
  }, [sessionId, tab, fetchCmp]);

  const fetchHoldings = useCallback(async () => {
    if (!sessionId) return;
    setHoldingsLoading(true);
    try {
      const data = await api.getHoldings(sessionId);
      setHoldingsSymbols(new Set((data.holdings || []).map((h: any) => h.symbol)));
    } catch (err) { console.error('Failed to fetch holdings:', err); }
    finally { setHoldingsLoading(false); }
  }, [sessionId]);

  const fetchCapital = useCallback(async () => {
    if (!sessionId) return;
    setCapitalLoading(true);
    try { setCapital(await api.getCapitalSummary(sessionId)); }
    catch { /* non-fatal */ }
    finally { setCapitalLoading(false); }
  }, [sessionId]);

  useEffect(() => { if (sessionReady) { void fetchStrategies(); void fetchHoldings(); void fetchCapital(); } }, [sessionReady, fetchStrategies, fetchHoldings, fetchCapital]);

  const handleSelectAll = (event: React.ChangeEvent<HTMLInputElement>) => {
    if (event.target.checked) setSelected(sortedRows.map((r) => r.symbol));
    else setSelected([]);
  };
  const handleSelectOne = (symbol: string) => setSelected((prev) => prev.includes(symbol) ? prev.filter((s) => s !== symbol) : [...prev, symbol]);
  const handleClearSelection = () => setSelected([]);



  const handleDownloadStrategies = async () => {
    try { await api.downloadStrategiesCSV(); }
    catch (err) { setError(err instanceof Error ? err.message : 'Failed to download Opportunity Bank CSV'); }
  };
  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]; if (!file) return;
    if (!file.name.endsWith('.csv')) { setError('Please select a CSV file'); return; }
    setUploading(true); setError(''); setSuccess('');
    try {
      const result = await api.uploadEntryStrategyCSV(file);
      const errorCount = result.errors.length;
      let msg = `Opportunity Bank upload complete: ${result.created_count} created, ${result.updated_count} updated`;
      if (errorCount > 0) msg += `. ${errorCount} error${errorCount === 1 ? '' : 's'}`;
      if (result.errors.length > 0) setError(result.errors.map((e: any) => `Row ${e.row}: ${e.message}`).join('; '));
      setSuccess(msg); setFileInputKey((k) => k + 1); await fetchStrategies();
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed to upload CSV'); }
    finally { setUploading(false); }
  };

  const handleOpenRevisionModal = () => setRevisionModalOpen(true);
  const handleRevisionModalClose = () => setRevisionModalOpen(false);
  const handleRevisionApplied = async () => { setRevisionModalOpen(false); setSelected([]); await fetchStrategies(); };

  const handleCellSave = async (symbol: string, field: string, value: number | null): Promise<boolean> => {
    const key = `${symbol}:${field}`;
    setCellStatus((prev) => ({ ...prev, [key]: 'saving' })); setCellErrors((prev) => ({ ...prev, [key]: '' }));
    try {
      await api.updateEntryStrategyField(symbol, { [field]: value });
      setCellStatus((prev) => ({ ...prev, [key]: 'saved' }));
      setStrategies((prev) => prev.map((s) => s.symbol === symbol ? { ...s, [field]: value } : s));
      setTimeout(() => setCellStatus((prev) => ({ ...prev, [key]: 'idle' })), 1500);
      return true;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Save failed';
      setCellStatus((prev) => ({ ...prev, [key]: 'error' })); setCellErrors((prev) => ({ ...prev, [key]: msg }));
      return false;
    }
  };

  const handleEvaluateAll = async () => {
    if (strategies.length === 0) return;
    setEvaluating(true); setError('');
    try {
      await api.evaluateAllStrategies();
      setSuccess('Swing evaluation complete.'); await fetchStrategies();
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed to evaluate strategies'); }
    finally { setEvaluating(false); }
  };

  const handleOpenEdit = (strategy: EntryStrategySummary) => { setEditingStrategy(strategy); setEditError(''); };
  const handleCloseEdit = () => { if (!editSaving) { setEditingStrategy(null); setEditError(''); } };
  const handleMobileSave = async (symbol: string, values: { allocated: number | null; entry1: number | null; entry2: number | null; entry3: number | null }) => {
    setEditSaving(true); setEditError('');
    try {
      await api.updateEntryStrategyField(symbol, values);
      setStrategies((prev) => prev.map((s) => s.symbol === symbol ? { ...s, ...values } : s));
      setEditingStrategy(null);
    } catch (err) { setEditError(err instanceof Error ? err.message : 'Failed to save'); }
    finally { setEditSaving(false); }
  };

  const handleViewHistory = async (symbol: string) => {
    setHistorySymbol(symbol); setHistoryDialogOpen(true); setHistoryLoading(true); setHistoryError(''); setHistoryVersions([]);
    try { const res = await api.getVersionHistory(symbol); setHistoryVersions(res.versions || []); }
    catch (err) { setHistoryError(err instanceof Error ? err.message : 'Failed to load version history'); }
    finally { setHistoryLoading(false); }
  };
  const handleCloseHistory = () => { if (historyLoading) return; setHistoryDialogOpen(false); setHistoryError(''); setHistoryVersions([]); setHistorySymbol(''); };
  const handleOpenFullDetailFromHistory = (symbol: string) => { if (!symbol) return; setHistoryDialogOpen(false); navigate(`/entry-strategies/${encodeURIComponent(symbol)}`); };

  // Phase 4 handlers
  const handleOpenSettings = async () => {
    setSettingsOpen(true);
    try {
      const [s] = await Promise.all([
        api.getUserTradingSettings(),
        fetchCapital(),
      ]);
      setSettingsForm(s);
    } catch {
      /* defaults */
    }
  };
  const handleSaveSettings = async () => {
    setSettingsSaving(true); setError('');
    try {
      const saved = await api.updateUserTradingSettings(settingsForm);
      setSettingsForm(saved); setSettingsOpen(false); setSuccess('Trading capital settings saved.');
      await fetchCapital();
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed to save settings'); }
    finally { setSettingsSaving(false); }
  };



  const handleMoveToBank = async () => {
    setBanking(true); setError(''); setBankResults([]);
    try {
      const res = await api.bulkBankEntryStrategies(selected, 'Moved to bank from UI');
      setBankResults(res.results || []);
      const ok = res.total_success ?? (res.results || []).filter((r: any) => r.success).length;
      const fail = res.total_failed ?? (res.results || []).filter((r: any) => !r.success).length;
      setSuccess(`Move to Bank: ${ok} succeeded${fail ? `, ${fail} failed` : ''}.`);
      if (ok > 0) { setSelected([]); await fetchStrategies(); await fetchCapital(); }
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed to move to bank'); }
    finally { setBanking(false); setBankDialogOpen(false); }
  };

  const handleEvaluateOpportunities = async () => {
    if (!sessionId) return;
    const symbols = bankRows.map((r) => r.symbol);
    if (symbols.length === 0) return;
    setOppLoading(true); setOppError('');
    try {
      if (bankTradingType === 'SWING') {
        const ranked = await api.rankOpportunities(sessionId, 'SWING', 'BANKED');
        const map: Record<string, OpportunityEvaluation> = {};
        [...(ranked.confirmed || []), ...(ranked.provisional || [])].forEach((e) => { map[e.symbol] = e; });
        setOppEvaluations(map);
        setSuccess(`Evaluated ${Object.keys(map).length} opportunity(ies).`);
      } else {
        // LONG/DAY not evaluated in Phase 3
        const map: Record<string, OpportunityEvaluation> = {};
        symbols.forEach((sym) => { map[sym] = { symbol: sym, trading_type: bankTradingType, score_status: 'UNAVAILABLE', entry_readiness: 'NOT_EVALUATED', component_scores: {}, entry_levels_revision_required: false, reasons: [`${bankTradingType} scoring not implemented in Phase 3`], missing_inputs: ['scoring_model'] } as any; });
        setOppEvaluations(map);
      }
    } catch (err) { setOppError(err instanceof Error ? err.message : 'Failed to evaluate opportunities'); }
    finally { setOppLoading(false); }
  };

  const openActivateDialog = () => {
    if (selected.length === 0) return;
    const init: Record<string, boolean> = {};
    selected.forEach((s) => { init[s] = false; });
    setActivateApprove(init);
    setActivateResults([]);
    setActivateOpen(true);
  };

  const handleActivateSelected = async () => {
    const approved = selected.filter((s) => activateApprove[s]);
    if (approved.length === 0) { setError('Approve entry levels for at least one selected strategy before activation.'); return; }
    setActivating(true); setError('');
    const results: any[] = [];
    for (const sym of approved) {
      try {
        const r = await api.activateEntryStrategy(sym, { trading_type: bankTradingType, approve_entry_levels: true, reason: 'Activated from Opportunity Bank UI' });
        results.push(r);
      } catch (err: any) {
        results.push({ symbol: sym, success: false, message: err?.message || 'Activation failed', reason_code: err?.errorCode || err?.reason_code });
      }
    }
    setActivateResults(results);
    const ok = results.filter((r) => r.success).length;
    const fail = results.length - ok;
    if (ok > 0) { setSuccess(`Activation: ${ok} succeeded${fail ? `, ${fail} failed` : ''}.`); await fetchStrategies(); await fetchCapital(); }
    if (fail > 0) setError(`Activation: ${fail} failed. Review per-symbol results.`);
    // keep failed selected
    const okSyms = new Set(results.filter((r) => r.success).map((r) => r.symbol));
    setSelected((prev) => prev.filter((s) => !okSyms.has(s)));
    setActivating(false);
  };

  const isAllSelected = sortedRows.length > 0 && selected.length === sortedRows.length;
  const isIndeterminate = selected.length > 0 && selected.length < sortedRows.length;
  const hasActiveFilters = filters.length > 0;

  const headroomDisplay = useMemo(() => {
    if (!capital) {
      return {
        label: 'Deployment Headroom',
        value: capitalLoading ? 'Loading...' : 'Not Confirmed',
        color: 'text.secondary' as string,
      };
    }
    const q = capital.data_quality;
    if (q === 'UNAVAILABLE') return { label: 'Deployment Headroom', value: 'Not Confirmed', color: 'error.main' };
    if (q === 'PARTIAL') return { label: 'Deployment Headroom (Provisional)', value: formatCurrency(capital.deployment_headroom), color: 'warning.main' };
    return { label: 'Deployment Headroom', value: formatCurrency(capital.deployment_headroom), color: 'text.primary' };
  }, [capital, capitalLoading]);

  const selectedPlannedAllocation = useMemo(
    () => selected.reduce((sum, sym) => sum + (strategies.find((s) => s.symbol === sym)?.allocated || 0), 0),
    [selected, strategies],
  );

  const toggleSort = (field: string) => {
    const col = tableConfig.columns.find((c) => c.id === field);
    if (!col?.sortable) return;
    setSort((prev) => {
      if (!prev || prev.field !== field) return { field, direction: 'asc' };
      if (prev.direction === 'asc') return { field, direction: 'desc' };
      return tableConfig.defaultSort?.field === field ? { field, direction: 'asc' } : null;
    });
  };

  const renderDesktopTable = () => (
    <Paper variant="outlined" sx={{ position: 'relative' }}>
      {!isMobile ? (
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
      ) : null}
      <TableContainer sx={{ overflowX: 'auto' }}>
        <Table
          size={tableConfig.density === 'compact' ? 'small' : 'medium'}
          stickyHeader
          sx={{ '& .MuiTableCell-head:last-of-type': { paddingRight: '52px' } }}
        >
          <TableHead>
            <TableRow>
              {tableConfig.selectionEnabled && (
                <TableCell padding="checkbox">
                  <Checkbox indeterminate={isIndeterminate} checked={isAllSelected} onChange={handleSelectAll} inputProps={{ 'aria-label': 'Select all strategies' }} />
                </TableCell>
              )}
              {visibleColumns.map((col) => (
                <TableCell key={col.id} align={col.alignment === 'right' ? 'right' : 'left'} style={col.width ? { width: col.width } : undefined}>
                  {col.sortable ? (
                    <TableSortLabel active={sort?.field === col.id} direction={sort?.field === col.id ? sort.direction : 'asc'} onClick={() => toggleSort(col.id)}>
                      {col.label}
                    </TableSortLabel>
                  ) : col.label}
                </TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {pagedRows.map((strategy) => (
              <TableRow key={strategy.symbol} hover selected={selected.includes(strategy.symbol)}>
                {tableConfig.selectionEnabled && (
                  <TableCell padding="checkbox">
                    <Checkbox checked={selected.includes(strategy.symbol)} onChange={() => handleSelectOne(strategy.symbol)} inputProps={{ 'aria-label': `Select ${strategy.symbol}` }} />
                  </TableCell>
                )}
                {visibleColumns.map((col) => {
                  const align = col.alignment === 'right' ? 'right' : 'left';
                  const ev = oppEvaluations[strategy.symbol];
                  if (col.id === 'symbol') return <TableCell key={col.id} align={align}><Typography variant="body2" sx={{ fontWeight: 500, cursor: 'pointer' }} onClick={() => navigate(`/entry-strategies/${encodeURIComponent(strategy.symbol)}`)}>{strategy.symbol}</Typography></TableCell>;
                  if (col.id === 'cmp') return <TableCell key={col.id} align={align}>{formatPrice(strategy.cmp)}</TableCell>;
                  if (col.id === 'delta_pct') {
                    const delta = strategy.delta_pct;
                    if (delta == null) return <TableCell key={col.id} align={align}>-</TableCell>;
                    const color = delta > 5 ? 'success.main' : delta >= 0 ? 'warning.main' : 'error.main';
                    return <TableCell key={col.id} align={align}><Typography variant="body2" sx={{ color, fontWeight: 600 }}>{delta > 0 ? '+' : ''}{delta.toFixed(2)}%</Typography></TableCell>;
                  }
                  if (col.id === 'allocated') return <TableCell key={col.id} align={align}><InlineEditCell value={strategy.allocated} format={formatAllocation} parse={parseNumericInput} onSave={async (v) => { await handleCellSave(strategy.symbol, 'allocated', v); }} status={cellStatus[`${strategy.symbol}:allocated`] || 'idle'} errorMessage={cellErrors[`${strategy.symbol}:allocated`]} /></TableCell>;
                  if (col.id === 'entry1') return <TableCell key={col.id} align={align}><InlineEditCell value={strategy.entry1} format={formatPrice} parse={parseNumericInput} onSave={async (v) => { await handleCellSave(strategy.symbol, 'entry1', v); }} status={cellStatus[`${strategy.symbol}:entry1`] || 'idle'} errorMessage={cellErrors[`${strategy.symbol}:entry1`]} /></TableCell>;
                  if (col.id === 'entry2') return <TableCell key={col.id} align={align}><InlineEditCell value={strategy.entry2} format={formatPrice} parse={parseNumericInput} onSave={async (v) => { await handleCellSave(strategy.symbol, 'entry2', v); }} status={cellStatus[`${strategy.symbol}:entry2`] || 'idle'} errorMessage={cellErrors[`${strategy.symbol}:entry2`]} /></TableCell>;
                  if (col.id === 'entry3') return <TableCell key={col.id} align={align}><InlineEditCell value={strategy.entry3} format={formatPrice} parse={parseNumericInput} onSave={async (v) => { await handleCellSave(strategy.symbol, 'entry3', v); }} status={cellStatus[`${strategy.symbol}:entry3`] || 'idle'} errorMessage={cellErrors[`${strategy.symbol}:entry3`]} /></TableCell>;
                  if (col.id === 'swing_eligible') return <TableCell key={col.id} align={align}>{strategy.swing_eligible == null ? '-' : (<Tooltip title={strategy.swing_reasons?.length ? strategy.swing_reasons.join('\n') : "No swing reasons"} arrow><Chip label={strategy.swing_eligible ? 'Yes' : 'No'} size="small" color={strategy.swing_eligible ? 'success' : 'default'} variant={strategy.swing_eligible ? 'filled' : 'outlined'} /></Tooltip>)}</TableCell>;
                  if (col.id === 'review_status') return <TableCell key={col.id} align={align}>{strategy.review_status ? <Chip label={strategy.review_status.replace(/_/g, ' ')} size="small" color={strategy.review_status === 'ACTIVE' ? 'success' : strategy.review_status === 'REVIEW_REQUIRED' ? 'warning' : 'error'} /> : '-'}</TableCell>;
                  if (col.id === 'review_due') return <TableCell key={col.id} align={align}>{strategy.review_due ? <Chip label="Due" size="small" color="warning" /> : <Chip label="OK" size="small" variant="outlined" />}</TableCell>;
                  if (col.id === 'opportunity_age') return <TableCell key={col.id} align={align}>{strategy.review_age_days ?? '-'}</TableCell>;
                  if (col.id === 'opportunity_score') return <TableCell key={col.id} align={align}>{ev?.opportunity_score != null ? <Tooltip title={ev.score_status === 'PARTIAL' ? `Provisional: ${(ev.missing_inputs||[]).join(', ')}` : 'Screening priority, not probability of profit'}><span>{ev.opportunity_score.toFixed(1)}{ev.score_status === 'PARTIAL' ? '*' : ''}</span></Tooltip> : (ev?.score_status || '-')}</TableCell>;
                  if (col.id === 'entry_readiness') return <TableCell key={col.id} align={align}>{ev?.entry_readiness ? <Chip size="small" label={ev.entry_readiness.replace(/_/g,' ')} color={ev.entry_readiness === 'READY' ? 'success' : ev.entry_readiness === 'WATCH' ? 'warning' : ev.entry_readiness === 'NOT_READY' ? 'error' : 'default'} variant="outlined" /> : '-'}</TableCell>;
                  if (col.id === 'quality_tier') return <TableCell key={col.id} align={align}>{ev?.quality_tier || '-'}</TableCell>;
                  if (col.id === 'last_reviewed_at') return <TableCell key={col.id} align={align}>{strategy.last_reviewed_at ? formatDate(strategy.last_reviewed_at) : '-'}</TableCell>;
                  if (col.id === 'updated_at') return <TableCell key={col.id} align={align}><Typography variant="body2" color="text.secondary">{strategy.updated_at ? new Date(strategy.updated_at).toLocaleDateString() : '-'}</Typography></TableCell>;
                  return <TableCell key={col.id} align={align}>{String((strategy as any)[col.id] ?? '-')}</TableCell>;
                })}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      <TablePagination component="div" count={sortedRows.length} page={page} onPageChange={(_, p) => setPage(p)} rowsPerPage={pageSize} onRowsPerPageChange={(e) => { setPageSize(parseInt(e.target.value, 10)); setPage(0); }} rowsPerPageOptions={tableConfig.allowedPageSizes} />
    </Paper>
  );

  const renderMobile = () => (
    <Box>
      {sortedRows.length === 0 ? (
        <Paper sx={{ p: 3, textAlign: 'center' }}><Typography variant="body1" color="text.secondary">No strategies match the current filters.</Typography></Paper>
      ) : pagedRows.map((strategy) => (
        <MobileEntryStrategyCard
          key={strategy.symbol}
          strategy={strategy}
          cmp={strategy.cmp}
          delta={strategy.delta_pct}
          primaryFields={tableConfig.mobilePrimaryFields}
          detailFields={tableConfig.mobileDetailFields}
          onEdit={handleOpenEdit}
          onOpenDetail={(symbol) => navigate(`/entry-strategies/${encodeURIComponent(symbol)}`)}
          onViewHistory={(s) => void handleViewHistory(s.symbol)}
        />
      ))}
      <TablePagination component="div" count={sortedRows.length} page={page} onPageChange={(_, p) => setPage(p)} rowsPerPage={pageSize} onRowsPerPageChange={(e) => { setPageSize(parseInt(e.target.value, 10)); setPage(0); }} rowsPerPageOptions={tableConfig.allowedPageSizes} />
    </Box>
  );

  const refreshAll = () => { void fetchStrategies(); void fetchHoldings(); void fetchCapital(); };
  const capitalWarnings = capital?.warnings ?? [];

  return (
    <TradePageLayout
      header={
        <ResponsivePageHeader
          title="Entry Strategies"
          description={
            <Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75, flexWrap: 'wrap' }}>
              <Box component="span" sx={{ fontWeight: 600, color: headroomDisplay.color }}>
                {headroomDisplay.label}: {headroomDisplay.value}
              </Box>
              {capitalWarnings.length > 0 && (
                <Tooltip
                  title={
                    <Box>
                      <Typography variant="caption" sx={{ fontWeight: 700, display: 'block', mb: 0.5 }}>Capital warnings</Typography>
                      {capitalWarnings.map((w, i) => (
                        <Typography key={`${i}-${w}`} variant="caption" display="block">• {w}</Typography>
                      ))}
                    </Box>
                  }
                >
                  <Box component="span" sx={{ display: 'inline-flex', color: capital?.data_quality === 'UNAVAILABLE' ? 'error.main' : 'warning.main' }}>
                    <WarningAmberIcon fontSize="small" />
                  </Box>
                </Tooltip>
              )}
            </Box>
          }
          primaryAction={
            <Button variant="outlined" startIcon={<EditIcon />} onClick={() => void handleOpenSettings()}>
              Edit Trading Capital
            </Button>
          }
          secondaryActions={[
            { label: 'Refresh', onClick: refreshAll, icon: <RefreshIcon />, disabled: loading || holdingsLoading || capitalLoading },
          ]}
        />
      }
    >
      <input id="es-csv-upload" key={fileInputKey} type="file" accept=".csv" hidden onChange={handleFileChange} disabled={uploading} />
      {error && <TradeStatusAlert kind="critical" message={error} onClose={() => setError('')} sx={{ mb: 1.5 }} />}
      {success && <Alert severity="success" sx={{ mb: 1.5 }} onClose={() => setSuccess('')}>{success}</Alert>}
      {oppError && <Alert severity="warning" sx={{ mb: 1.5 }} onClose={() => setOppError('')}>{oppError}</Alert>}

      {capital && capital.data_quality === 'UNAVAILABLE' && (
        <Alert severity="error" sx={{ mb: 1.5 }}>
          Capital data not confirmed. {capital.warnings?.[0] || 'Refresh and try again.'}
        </Alert>
      )}

      <Paper variant="outlined" sx={{ mb: 1.5 }}>
        <Tabs value={tab} onChange={(_, v) => setTab(v)} variant={isMobile ? 'fullWidth' : 'standard'}>
          <Tab label="Active Opportunities" value="ACTIVE" />
          <Tab label="Opportunity Bank" value="BANKED" />
        </Tabs>
      </Paper>

      <Paper variant="outlined" sx={{ p: 1.25, mb: 1.5 }}>
        <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
          {tab === 'ACTIVE' ? (
            <>
              <FormControlLabel
                control={<Switch size="small" checked={includeHoldings} onChange={(e) => setIncludeHoldings(e.target.checked)} color="primary" />}
                label="Include Holding Symbols"
                sx={{ mr: 0 }}
              />
              <FormControlLabel
                control={<Switch size="small" checked={reviewDueOnly} onChange={(e) => setReviewDueOnly(e.target.checked)} color="warning" />}
                label="Review Due"
                sx={{ mr: 0 }}
              />
              <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
              <Button variant="contained" size="small" startIcon={<EditIcon />} onClick={handleOpenRevisionModal} disabled={selected.length === 0}>Revise Entries</Button>
              <Button variant="outlined" size="small" startIcon={<BankIcon />} onClick={() => setBankDialogOpen(true)} disabled={selected.length === 0}>Move to Bank</Button>
              <Box sx={{ flexGrow: 1 }} />
              {selected.length > 0 && <Chip size="small" label={`${selected.length} selected`} />}
            </>
          ) : (
            <>
              <FormControl size="small" sx={{ minWidth: 140 }}>
                <InputLabel id="tt-label">Trading Type</InputLabel>
                <Select labelId="tt-label" value={bankTradingType} label="Trading Type" onChange={(e: SelectChangeEvent) => { setBankTradingType(e.target.value as any); setSelected([]); setOppEvaluations({}); }}>
                  <MenuItem value="SWING">SWING</MenuItem>
                  <MenuItem value="LONG">LONG</MenuItem>
                  <MenuItem value="DAY">DAY</MenuItem>
                </Select>
              </FormControl>
              <Button variant="outlined" size="small" startIcon={<EvaluateIcon />} onClick={() => void handleEvaluateOpportunities()} disabled={oppLoading || bankRows.length === 0}>
                {oppLoading ? 'Evaluating...' : 'Evaluate Opportunities'}
              </Button>
              <Button variant="contained" size="small" startIcon={<ActivateIcon />} onClick={openActivateDialog} disabled={selected.length === 0 || bankTradingType !== 'SWING'}>
                Review & Activate
              </Button>
              <Box sx={{ flexGrow: 1 }} />
              {selected.length > 0 && <Chip size="small" label={`${selected.length} selected`} />}
              <Tooltip title="More Opportunity Bank actions">
                <IconButton size="small" aria-label="More opportunity bank actions" onClick={(e) => setBankMoreAnchor(e.currentTarget)}>
                  <MoreVertIcon />
                </IconButton>
              </Tooltip>
              <Menu anchorEl={bankMoreAnchor} open={Boolean(bankMoreAnchor)} onClose={() => setBankMoreAnchor(null)}>
                <MenuItem disabled={uploading} onClick={() => { setBankMoreAnchor(null); document.getElementById('es-csv-upload')?.click(); }}>
                  <UploadIcon fontSize="small" sx={{ mr: 1 }} /> Upload CSV
                </MenuItem>
                <MenuItem onClick={() => { setBankMoreAnchor(null); void handleDownloadStrategies(); }}>
                  <DownloadIcon fontSize="small" sx={{ mr: 1 }} /> Download CSV
                </MenuItem>
                <MenuItem disabled={oppLoading || bankRows.length === 0} onClick={() => { setBankMoreAnchor(null); void handleEvaluateOpportunities(); }}>
                  <EvaluateIcon fontSize="small" sx={{ mr: 1 }} /> {oppLoading ? 'Evaluating...' : 'Evaluate All Opportunities'}
                </MenuItem>
              </Menu>
            </>
          )}
        </Box>
      </Paper>


      {loading || holdingsLoading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}><CircularProgress /></Box>
      ) : !sessionReady ? (
        <Paper sx={{ p: 4, textAlign: 'center' }}>
          <Typography variant="body1" color="text.secondary">{!sessionId ? 'No active session. Open Broker Accounts to prepare a trading session.' : sessionReadiness === 'ERROR' ? sessionMessage || 'Unable to prepare trading session. Retry.' : 'Preparing trading session...'}</Typography>
          {sessionReadiness === 'ERROR' && <Button size="small" sx={{ mt: 1 }} onClick={() => void retrySession()}>Retry</Button>}
        </Paper>
      ) : strategies.length === 0 ? (
        <Paper sx={{ p: 4, textAlign: 'center' }}><Typography variant="body1" color="text.secondary">{tab === 'ACTIVE' ? 'No active opportunities. Activate from Opportunity Bank.' : 'No banked opportunities found. Upload a CSV from the actions menu.'}</Typography></Paper>
      ) : sortedRows.length === 0 ? (
        <Paper sx={{ p: 4, textAlign: 'center' }}><Typography variant="body1" color="text.secondary">{hasActiveFilters ? 'No strategies match the current filters.' : 'No strategies match the current view.'}</Typography></Paper>
      ) : isMobile ? renderMobile() : renderDesktopTable()}


      {revisionModalOpen && (
        <BulkRevisionModal open={revisionModalOpen} onClose={handleRevisionModalClose} selectedSymbols={selected} strategies={strategies} onApply={() => { void handleRevisionApplied(); }} />
      )}



      <Dialog open={bankDialogOpen} onClose={() => !banking && setBankDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Move to Bank</DialogTitle>
        <DialogContent>
          <Alert severity="info" sx={{ mb: 2 }}>BANKED strategies will no longer generate Entry Candidates. Active broker orders are not cancelled automatically.</Alert>
          <Typography variant="body2" sx={{ mb: 1 }}><strong>{selected.length}</strong> strategy(ies) selected:</Typography>
          <Typography variant="body2" color="text.secondary">{selected.join(', ')}</Typography>
          {bankResults.length > 0 && (
            <Box sx={{ mt: 2 }}>{bankResults.map((r: any) => (<Alert key={r.symbol} severity={r.success ? 'success' : 'warning'} sx={{ mb: 0.5 }}>{r.symbol}: {r.message || r.reason_code || (r.success ? 'Banked' : 'Failed')}</Alert>))}</Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setBankDialogOpen(false)} disabled={banking}>Cancel</Button>
          <Button onClick={() => void handleMoveToBank()} variant="contained" disabled={banking || selected.length === 0}>{banking ? 'Moving...' : 'Move to Bank'}</Button>
        </DialogActions>
      </Dialog>

      <ResponsiveDialog open={settingsOpen} onClose={() => !settingsSaving && setSettingsOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Edit Trading Capital</DialogTitle>
        <DialogContent dividers>
          <Box sx={{ display: 'grid', gap: 2, mt: 1 }}>
            <TextField label="Trading Capital" type="number" value={settingsForm.trading_capital} onChange={(e) => setSettingsForm((p) => ({ ...p, trading_capital: Number(e.target.value) }))} fullWidth />
            <TextField label="Safety Reserve %" type="number" value={settingsForm.safety_reserve_pct} onChange={(e) => setSettingsForm((p) => ({ ...p, safety_reserve_pct: Number(e.target.value) }))} fullWidth />
            <TextField label="Active Opportunity Review Days" type="number" value={settingsForm.active_opportunity_review_days} onChange={(e) => setSettingsForm((p) => ({ ...p, active_opportunity_review_days: Number(e.target.value) }))} fullWidth />
          </Box>

          <Divider sx={{ my: 2 }} />
          <Typography variant="subtitle2" gutterBottom>Capital Summary</Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 1.5 }}>
            <Box>
              <Typography variant="caption" color="text.secondary">Trading Capital</Typography>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>{capital ? formatCurrency(capital.trading_capital) : '-'}</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">Safety Reserve %</Typography>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>{capital?.safety_reserve_pct ?? settingsForm.safety_reserve_pct ?? '-'}%</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">Deployment Limit</Typography>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>{capital ? formatCurrency(capital.deployment_limit) : '-'}</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">Committed Capital</Typography>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>{capital ? formatCurrency(capital.committed_capital) : '-'}</Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">
                {capital?.data_quality === 'PARTIAL' ? 'Deployment Headroom (Provisional)' : 'Deployment Headroom'}
              </Typography>
              <Typography variant="body2" sx={{ fontWeight: 600, color: capital?.data_quality === 'UNAVAILABLE' ? 'error.main' : capital?.data_quality === 'PARTIAL' ? 'warning.main' : 'text.primary' }}>
                {!capital || capital.data_quality === 'UNAVAILABLE' ? 'Not Confirmed' : formatCurrency(capital.deployment_headroom)}
              </Typography>
            </Box>
            <Box>
              <Typography variant="caption" color="text.secondary">Capital Data Quality</Typography>
              <Box sx={{ mt: 0.25 }}>{dataQualityChip(capital?.data_quality)}</Box>
            </Box>
          </Box>

          <Box sx={{ mt: 2 }}>
            <Typography variant="caption" color="text.secondary" display="block" gutterBottom>Relevant Warnings</Typography>
            {capital?.warnings?.length ? (
              <Box sx={{ display: 'grid', gap: 0.75 }}>
                {capital.warnings.map((w, i) => (
                  <Alert key={`${i}-${w}`} severity={capital.data_quality === 'UNAVAILABLE' ? 'error' : 'warning'} variant="outlined">{w}</Alert>
                ))}
              </Box>
            ) : (
              <Typography variant="body2" color="text.secondary">No capital warnings.</Typography>
            )}
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setSettingsOpen(false)} disabled={settingsSaving}>Cancel</Button>
          <Button onClick={() => void handleSaveSettings()} variant="contained" disabled={settingsSaving}>{settingsSaving ? 'Saving...' : 'Save'}</Button>
        </DialogActions>
      </ResponsiveDialog>

      <ResponsiveDialog open={activateOpen} onClose={() => !activating && setActivateOpen(false)} maxWidth="md" fullWidth>
        <DialogTitle>Review & Activate</DialogTitle>
        <DialogContent dividers>
          <Alert severity="info" sx={{ mb: 2 }}>Phase 2 activation guardrails remain authoritative. Approve entry levels explicitly for each strategy before activation.</Alert>
          {capital && capital.data_quality !== 'COMPLETE' && (
            <Alert severity={capital.data_quality === 'PARTIAL' ? 'warning' : 'error'} sx={{ mb: 2 }}>
              Capital data is {capital.data_quality.toLowerCase()}. Headroom is {capital.data_quality === 'PARTIAL' ? 'provisional' : 'not confirmed'} and must not be treated as confirmed capacity.
            </Alert>
          )}
          <Typography variant="subtitle2" sx={{ mb: 1 }}>Capital Review</Typography>
          <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap', mb: 2 }}>
            <Chip label={`Selected Planned Allocation: ${formatCurrency(selectedPlannedAllocation)}`} />
            <Chip label={`Deployment Headroom: ${capital?.data_quality === 'UNAVAILABLE' ? 'Not Confirmed' : formatCurrency(capital?.deployment_headroom ?? 0)}`} color={capital?.data_quality === 'COMPLETE' ? 'default' : 'warning'} />
            {capital && dataQualityChip(capital.data_quality)}
          </Box>
          <Divider sx={{ my: 2 }} />
          <Typography variant="subtitle2" sx={{ mb: 1 }}>Entry Level Review & Approval</Typography>
          {selected.map((sym) => {
            const st = strategies.find((s) => s.symbol === sym);
            const ev = oppEvaluations[sym];
            return (
              <Paper key={sym} variant="outlined" sx={{ p: 1.5, mb: 1 }}>
                <Box sx={{ display: 'flex', justifyContent: 'space-between', gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
                  <Box>
                    <Typography variant="body2" sx={{ fontWeight: 600 }}>{sym} <Typography component="span" variant="caption" color="text.secondary">({bankTradingType}, {ev?.entry_readiness || 'N/A'}, score {ev?.opportunity_score?.toFixed?.(1) ?? 'N/A'})</Typography></Typography>
                    <Typography variant="caption" color="text.secondary">Allocation: {formatCurrency(st?.allocated ?? 0)} | Entry 1/2/3: {st?.entry1 ?? '-'} / {st?.entry2 ?? '-'} / {st?.entry3 ?? '-'} | CMP: {formatPrice(cmpData[sym])}</Typography>
                    {ev?.entry_levels_revision_required && <Alert severity="warning" sx={{ mt: 1 }}>Entry levels revision required by evaluation. Review carefully before approving.</Alert>}
                  </Box>
                  <FormControlLabel control={<Checkbox checked={!!activateApprove[sym]} onChange={(e) => setActivateApprove((p) => ({ ...p, [sym]: e.target.checked }))} />} label="Approve entry levels" />
                </Box>
              </Paper>
            );
          })}
          <Divider sx={{ my: 2 }} />
          <Typography variant="subtitle2" sx={{ mb: 1 }}>Final Confirmation</Typography>
          <Typography variant="body2" color="text.secondary">Approved symbols: {selected.filter((s) => activateApprove[s]).join(', ') || 'None'}</Typography>
          {activateResults.length > 0 && (
            <Box sx={{ mt: 2 }}>
              <Typography variant="subtitle2" sx={{ mb: 1 }}>Results</Typography>
              {activateResults.map((r: any) => (
                <Alert key={r.symbol} severity={r.success ? 'success' : 'warning'} sx={{ mb: 0.5 }}>
                  {r.symbol}: {r.success ? 'ACTIVATED' : (r.reason_code || 'REJECTED')} - {r.message || ''}
                </Alert>
              ))}
            </Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setActivateOpen(false)} disabled={activating}>Close</Button>
          <Button onClick={() => void handleActivateSelected()} variant="contained" disabled={activating || selected.filter((s) => activateApprove[s]).length === 0}>{activating ? 'Activating...' : 'Confirm Activation'}</Button>
        </DialogActions>
      </ResponsiveDialog>

      <MobileStrategyEditDialog open={editingStrategy !== null} strategy={editingStrategy} saving={editSaving} errorMessage={editError} onClose={handleCloseEdit} onSave={async (values) => { if (editingStrategy) await handleMobileSave(editingStrategy.symbol, values as any); }} />
      <ResponsiveDialog open={historyDialogOpen} onClose={handleCloseHistory} maxWidth="sm" fullWidth>
        <DialogTitle>Version History - {historySymbol}</DialogTitle>
        <DialogContent dividers>
          <MobileVersionHistory versions={historyVersions} currentAllocation={strategies.find((s) => s.symbol === historySymbol)?.allocated ?? null} loading={historyLoading} error={historyError} onOpenFullDetail={() => handleOpenFullDetailFromHistory(historySymbol)} />
        </DialogContent>
        <DialogActions><Button onClick={handleCloseHistory}>Close</Button></DialogActions>
      </ResponsiveDialog>
    </TradePageLayout>
  );
}
