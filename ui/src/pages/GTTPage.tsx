import { useState, useEffect, useMemo } from 'react';
import {
  Box,
  Typography,
  Paper,
  Alert,
  CircularProgress,
  Button,
  ButtonBase,
  Chip,
  IconButton,
  TextField,
  Tooltip,
  DialogTitle,
  DialogContent,
  DialogActions,
  useMediaQuery,
  useTheme,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tabs,
  Tab,
} from '@mui/material';
import {
  InfoOutlined as InfoIcon,
  Refresh as RefreshIcon,
  Delete as DeleteIcon,
  Tune as AdjustIcon,
  TrendingUp as RevisionIcon,
} from '@mui/icons-material';
import { api } from '../api/client';
import { useSession } from '../context/SessionContext';
import { ResponsiveDialog } from '../components/ResponsiveDialog';
import { ResponsivePageHeader } from '../components/ResponsivePageHeader';
import { TradePageLayout } from '../components/TradePageLayout';
import { TradeSummaryStrip } from '../components/TradeSummaryStrip';
import { GTTMobileActionBar } from '../components/gtt/GTTMobileActionBar';
import { MobileGTTOrderCard } from '../components/gtt/MobileGTTOrderCard';
import { ProtectionStatusChip } from '../components/gtt/ProtectionStatusChip';
import { SellOrderDetailsDialog } from '../components/gtt/SellOrderDetailsDialog';
import { SellRevisionDialog } from '../components/gtt/SellRevisionDialog';
import type { GTTOrder } from '../components/gtt/gttDisplay';
import {
  orderProtectionStatus,
  orderSide,
  orderSuggestedTrigger,
  orderTriggerGap,
  orderValue,
} from '../components/gtt/gttDisplay';
import type { ExitSellProtectionRow } from '../types';
import { newPlacementKey } from '../utils/placementIdempotency';
import { TradeDataTable } from '../components/tradeTable/TradeDataTable';
import type { TradeColumnDef, TradeTableConfig } from '../components/tradeTable/types';
import { tradeTableRegistry } from '../config/tradeTableRegistry';
import { uiPageConfigToTradeTableConfig, useUiPageConfig } from '../hooks/useUiPageConfig';

const WARNING_TEXT = 'DELETE';
const SELL_CANCEL_TEXT = 'CANCEL';

type OrdersTab = 'BUY' | 'SELL';
type GTTOrderRow = GTTOrder & { id: string | number };

export default function GTTPage() {
  const { sessionId } = useSession();
  
  const [orders, setOrders] = useState<GTTOrderRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [successMsg, setSuccessMsg] = useState('');
  const [ordersTab, setOrdersTab] = useState<OrdersTab>('BUY');
  const [detailOrder, setDetailOrder] = useState<GTTOrderRow | null>(null);
  const [revisionOrder, setRevisionOrder] = useState<GTTOrderRow | null>(null);
  const [protectionRows, setProtectionRows] = useState<Record<string, ExitSellProtectionRow>>({});
  const [protectionWarnings, setProtectionWarnings] = useState<string[]>([]);
  const [protectionError, setProtectionError] = useState('');
  const [protectionLoading, setProtectionLoading] = useState(false);
  
  const [selectedRows, setSelectedRows] = useState<Array<string | number>>([]);

  const { config: buyUiConfig } = useUiPageConfig('orders_buy');
  const { config: sellUiConfig } = useUiPageConfig('orders_sell');
  const uiConfig = ordersTab === 'SELL' ? sellUiConfig : buyUiConfig;
  const isSellTab = ordersTab === 'SELL';
  const confirmationText = isSellTab ? SELL_CANCEL_TEXT : WARNING_TEXT;

  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));
  
  // Delete dialog
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState('');
  const [deleting, setDeleting] = useState(false);

  // Adjust variance dialog
  const [normalizeDialogOpen, setNormalizeDialogOpen] = useState(false);
  const [targetVariance, setTargetVariance] = useState<number>(-2);
  const [normalizing, setNormalizing] = useState(false);
  const [normalizeResult, setNormalizeResult] = useState<{
    adjusted: Array<{ GTT_ID: string; Symbol: string; old_trigger: number; new_trigger: number; old_variance: number; new_variance: number; status: string; reason?: string }>;
    failed: Array<{ GTT_ID: string; Symbol: string; status: string; reason: string }>;
  } | null>(null);

  // Fetch orders
  const fetchOrders = async (): Promise<boolean> => {
    console.log('GTTPage: fetchOrders called, sessionId:', sessionId);
    if (!sessionId || sessionId.trim() === '') {
      setError('No session ID available - please start a session first');
      return false;
    }
    setLoading(true);
    setError('');
    try {
      // Skip session refresh for now - fetch GTT orders directly
      console.log('GTTPage: Fetching GTT orders for session:', sessionId);
      const data = await api.getGTTOrders(sessionId, 'ALL');
      console.log('GTTPage: Got GTT orders:', data);
      const ordersWithId = (data.orders || []).map((item, index) => {
        const order = item as unknown as GTTOrder;
        // Create unique ID: prefer GTT ID, then Symbol+Trigger+index
        const uniqueId = order['GTT ID'] || `${order.Symbol}-${order['Trigger Price']}-${index}`;
        return {
          id: uniqueId,
          ...order
        };
      });
      setOrders(ordersWithId);
      return true;
    } catch (err) {
      console.error('GTT fetch error:', err);
      setError(err instanceof Error ? err.message : 'Failed to load orders');
      return false;
    } finally {
      setLoading(false);
    }
  };

  const fetchProtection = async (): Promise<boolean> => {
    if (!sessionId || sessionId.trim() === '') return false;
    setProtectionLoading(true);
    setProtectionError('');
    try {
      const data = await api.getSellProtection(sessionId);
      const rows: Record<string, ExitSellProtectionRow> = {};
      data.rows.forEach((row) => {
        if (row.gtt_id) rows[String(row.gtt_id)] = row;
      });
      setProtectionRows(rows);
      setProtectionWarnings(data.warnings || []);
      return true;
    } catch (err) {
      setProtectionError(
        err instanceof Error ? err.message : 'Failed to reconcile SELL GTT protection',
      );
      return false;
    } finally {
      setProtectionLoading(false);
    }
  };

  useEffect(() => {
    if (sessionId && sessionId.trim()) {
      fetchOrders();
    }
  }, [sessionId]);

  useEffect(() => {
    if (sessionId && ordersTab === 'SELL') {
      fetchProtection();
    }
  }, [sessionId, ordersTab]);

  // Merge broker-backed protection/revision data into the SELL order rows.
  // Prefer protection CMP (holding last_price / same source as revision service)
  // so SELL rows use the same, fresher CMP source as the revision/protection flow.
  const enrichedOrders = useMemo(() => {
    return orders.map((order) => {
      const protection = protectionRows[String(order['GTT ID'] || '')];
      if (!protection) return order;
      return {
        ...order,
        LTP: protection.cmp ?? order.LTP,
        'Suggested Trigger': protection.suggested_trigger,
        'Protection Status': protection.protection_status,
        'Protected Qty': protection.protected_quantity,
        'Unprotected Qty': protection.unprotected_quantity,
        'Holding Qty': protection.holding_quantity,
        ATR: protection.atr,
        'Revision Available': protection.revision_available,
        'Revision Mode': protection.revision_mode,
        'Revision Reason': protection.revision_reason,
        'Requires Revision Approval': protection.requires_explicit_approval,
        'Last Revised At': protection.last_revised_at,
      };
    });
  }, [orders, protectionRows]);

  // Orders are scoped to the active BUY/SELL tab; no user-configurable filters are applied.
  const filteredOrders = useMemo(
    () => enrichedOrders.filter((order) => orderSide(order) === ordersTab),
    [enrichedOrders, ordersTab],
  );

  const buyOrderCount = useMemo(
    () => orders.filter((order) => orderSide(order) === 'BUY').length,
    [orders],
  );
  const sellOrderCount = useMemo(
    () => orders.filter((order) => orderSide(order) === 'SELL').length,
    [orders],
  );

  // Total amount and duplicates
  const totalAmount = useMemo(() => {
    if (isSellTab) {
      return filteredOrders.reduce((sum, o) => sum + (orderValue(o) ?? 0), 0);
    }
    return filteredOrders.reduce((sum, o) => sum + (o['Buy Amount'] ?? 0), 0);
  }, [filteredOrders, isSellTab]);

  const duplicateSymbols = useMemo(() => {
    const symbolCount: Record<string, number> = {};
    filteredOrders.forEach(o => {
      symbolCount[o.Symbol] = (symbolCount[o.Symbol] || 0) + 1;
    });
    return new Set(Object.keys(symbolCount).filter(s => symbolCount[s] > 1));
  }, [filteredOrders]);

  const tableConfig = useMemo(() => {
    const pageId = isSellTab ? 'orders_sell' : 'orders_buy';
    const base = tradeTableRegistry[pageId].config;
    const numericColumnIds = new Set([
      'Trigger Price',
      'LTP',
      'Order Price',
      'Estimated Proceeds',
      'Buy Amount',
      'ATR',
      'Protected Qty',
      'Holding Qty',
      'Unprotected Qty',
    ]);
    const runtimeColumns = (base.columns as TradeColumnDef<GTTOrderRow>[]).map((col) => {
      if (col.id === 'Symbol') {
        return {
          ...col,
          required: true,
          valueGetter: (row: GTTOrderRow) => row.Symbol,
          renderCell: (row: GTTOrderRow) => {
            const isDup = duplicateSymbols.has(row.Symbol);
            const color = isDup ? '#ed6c02' : 'inherit';
            return (
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, minWidth: 0 }}>
                {isDup && <Chip label="DUP" size="small" color="warning" sx={{ height: 18, fontSize: '0.65rem' }} />}
                {isSellTab ? (
                  <Tooltip title="View SELL order details">
                    <ButtonBase
                      onClick={() => setDetailOrder(row)}
                      aria-label={`View SELL order details for ${row.Symbol}`}
                      sx={{ borderRadius: 1, px: 0.5, py: 0.25, mx: -0.5, minWidth: 0 }}
                    >
                      <span style={{ color }}>{row.Symbol}</span>
                      <InfoIcon sx={{ fontSize: 15, ml: 0.5, color: 'text.secondary' }} />
                    </ButtonBase>
                  </Tooltip>
                ) : (
                  <span style={{ color }}>{row.Symbol}</span>
                )}
              </Box>
            );
          },
        };
      }
      if (numericColumnIds.has(col.id)) {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => (row as unknown as Record<string, unknown>)[col.id],
          formatValue: (val: unknown) => (val == null ? 'N/A' : Number(val).toLocaleString()),
        };
      }
      if (col.id === 'Variance (%)') {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => row['Variance (%)'],
          renderCell: (row: GTTOrderRow) => {
            const val = row['Variance (%)'];
            if (val == null) return <Typography variant="body2" color="text.disabled">N/A</Typography>;
            const bg = val < 0 ? '#ffcdd2' : '#c8e6c9';
            return <Box sx={{ backgroundColor: bg, width: '100%', height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'flex-end', px: 1 }}>{val.toFixed(2)}%</Box>;
          },
        };
      }
      if (col.id === 'Trigger Gap (%)') {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => orderTriggerGap(row),
          renderCell: (row: GTTOrderRow) => {
            const val = orderTriggerGap(row);
            if (val == null) return <Typography variant="body2" color="text.disabled">N/A</Typography>;
            return <Typography variant="body2" fontWeight={700}>{val.toFixed(2)}%</Typography>;
          },
        };
      }
      if (col.id === 'Suggested Trigger') {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => orderSuggestedTrigger(row),
          renderCell: (row: GTTOrderRow) => {
            const value = orderSuggestedTrigger(row);
            if (value == null) {
              return <Typography variant="body2" color="text.disabled">N/A</Typography>;
            }
            return (
              <Typography variant="body2" fontWeight={700} color="info.main">
                {value.toLocaleString()}
              </Typography>
            );
          },
        };
      }
      if (col.id === 'Protection Status') {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => orderProtectionStatus(row),
          renderCell: (row: GTTOrderRow) => (
            <ProtectionStatusChip status={orderProtectionStatus(row)} />
          ),
        };
      }
      if (col.id === 'Status') {
        return {
          ...col,
          valueGetter: (row: GTTOrderRow) => (row as unknown as Record<string, unknown>)['Order Status']
            ?? (row as unknown as Record<string, unknown>).Status
            ?? '',
          filterOptions: [{ value: 'ACTIVE', label: 'Active' }, { value: 'TRIGGERED', label: 'Triggered' }, { value: 'CANCELLED', label: 'Cancelled' }, { value: 'DELETED', label: 'Deleted' }, { value: 'EXPIRED', label: 'Expired' }],
        };
      }
      if (col.id === 'GTT ID') {
        return { ...col, valueGetter: (row: GTTOrderRow) => row['GTT ID'] };
      }
      if (col.id === 'Qty') {
        return { ...col, valueGetter: (row: GTTOrderRow) => row.Qty };
      }
      if (col.id === 'Broker') {
        return { ...col, valueGetter: (row: GTTOrderRow) => row.Broker ?? '' };
      }
      if (col.id === 'Created At') {
        return { ...col, valueGetter: (row: GTTOrderRow) => row['Created At'] ?? null };
      }
      return col;
    });
    const baseConfig = { ...base, columns: runtimeColumns };
    const effective = uiConfig
      ? uiPageConfigToTradeTableConfig<GTTOrderRow>(pageId, uiConfig, baseConfig as TradeTableConfig<GTTOrderRow>)
      : baseConfig;
    const mergedColumns = (effective.columns as TradeColumnDef<GTTOrderRow>[]).map((col) => {
      const runtime = runtimeColumns.find((c) => c.id === col.id);
      return runtime ? { ...runtime, ...col, renderCell: runtime.renderCell ?? col.renderCell, formatValue: runtime.formatValue ?? col.formatValue, filterOptions: runtime.filterOptions ?? col.filterOptions, valueGetter: runtime.valueGetter ?? col.valueGetter } : col;
    });
    return { ...effective, columns: mergedColumns };
  }, [uiConfig, duplicateSymbols, isSellTab]);

  const handleRefresh = () => {
    void fetchOrders();
    if (isSellTab) {
      void fetchProtection();
    }
  };

  const handleReviewRevision = (rowId?: string | number) => {
    const next = rowId ?? selectedRows[0];
    if (next === undefined) {
      setError('Select one SELL GTT to review a revision.');
      return;
    }
    if (rowId === undefined && selectedRows.length !== 1) {
      setError('Select exactly one SELL GTT to review a revision.');
      return;
    }
    const order = enrichedOrders.find((item) => item.id === next);
    if (!order || orderSide(order) !== 'SELL') {
      setError('Select an active SELL GTT to review a revision.');
      return;
    }
    if (!order['GTT ID']) {
      setError('This SELL order does not expose a broker GTT id.');
      return;
    }
    setError('');
    setRevisionOrder(order);
  };

  const handleRevisionRefresh = async () => {
    await fetchOrders();
    await fetchProtection();
  };

  const handleDeleteClick = (rowId?: string | number, ids?: Array<string | number>) => {
    const next = ids ?? (rowId !== undefined ? [rowId] : selectedRows);
    if (next.length === 0) return;
    setSelectedRows(next);
    setError('');
    setDeleteDialogOpen(true);
    setDeleteConfirmText('');
  };

  const handleDeleteConfirm = async () => {
    if (deleteConfirmText !== confirmationText || !sessionId || deleting) return;
    
    setDeleting(true);
    setError('');
    
    try {
      // selectedRows contains row IDs, not indices - find matching orders
      const selectedOrders = orders.filter(o => o.id !== undefined && selectedRows.includes(o.id));
      const orderIds = selectedOrders.map(o => String(o['GTT ID'] || o.Symbol));
      
      const result = await api.deleteGTTOrders(sessionId, orderIds);
      const refreshed = await fetchOrders();
      
      if (refreshed) {
        setSuccessMsg(
          isSellTab
            ? `Cancelled ${result.count} SELL GTT order(s). Broker state refreshed.`
            : `Successfully deleted ${result.count} order(s)`,
        );
        setDeleteDialogOpen(false);
        setSelectedRows([]);
      } else {
        setError(
          `${isSellTab ? 'SELL GTT cancellation' : 'GTT deletion'} request completed for ${result.count} order(s), but the broker state could not be refreshed. Verify the orders in your broker before retrying.`,
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to delete orders');
    } finally {
      setDeleting(false);
    }
  };

  const handleNormalizeClick = (rowId?: string | number, ids?: Array<string | number>) => {
    const next = ids ?? (rowId !== undefined ? [rowId] : selectedRows);
    if (next.length === 0) return;
    setSelectedRows(next);
    setError('');
    setNormalizeDialogOpen(true);
    setNormalizeResult(null);
  };

  const handleNormalizeConfirm = async () => {
    if (!sessionId || normalizing) return;
    
    setNormalizing(true);
    setError('');
    
    try {
      // selectedRows contains row IDs, not indices
      const selectedOrders = orders.filter(o => o.id !== undefined && selectedRows.includes(o.id));
      const orderIds = selectedOrders.map(o => String(o['GTT ID'] || o.Symbol));
      
      const result = await api.adjustGTTOrders(
        sessionId,
        orderIds,
        targetVariance,
        newPlacementKey('gtt-adjust'),
      );
      
      setNormalizeResult(result);
      setSuccessMsg(`Adjusted variance: ${result.adjusted.length} adjusted, ${result.failed.length} failed`);
      
      // Refresh after completion so the browser and broker state stay aligned.
      fetchOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to adjust variance');
    } finally {
      setNormalizing(false);
    }
  };

  const handleCloseNormalizeDialog = () => {
    setNormalizeDialogOpen(false);
    setNormalizeResult(null);
  };

  if (!sessionId) {
    return (
      <TradePageLayout header={<ResponsivePageHeader title="Orders" />}>
        <Alert severity="warning">
          No active session. Please start a session from the Sessions page first.
        </Alert>
      </TradePageLayout>
    );
  }

  return (
    <TradePageLayout
      sx={{ pb: isMobile ? '88px' : 0 }}
      header={
        <ResponsivePageHeader
          title="Orders"
          primaryAction={
            <Tooltip title="Refresh orders">
              <span>
                <IconButton
                  aria-label="Refresh orders"
                  color="primary"
                  size="small"
                  onClick={handleRefresh}
                  disabled={loading || protectionLoading}
                  sx={{ minWidth: 44, minHeight: 44 }}
                >
                  <RefreshIcon />
                </IconButton>
              </span>
            </Tooltip>
          }
        />
      }
    >
      <Paper sx={{ mb: 2 }}>
        <Tabs
          value={ordersTab}
          onChange={(_event, value: OrdersTab) => {
            setOrdersTab(value);
            setSelectedRows([]);
            setDetailOrder(null);
          }}
          variant="fullWidth"
          aria-label="Order side"
        >
          <Tab value="BUY" label={`BUY Orders (${buyOrderCount})`} />
          <Tab value="SELL" label={`SELL Orders (${sellOrderCount})`} />
        </Tabs>
      </Paper>

      {/* Compact summary */}
      {orders.length > 0 ? (
        <TradeSummaryStrip
          ariaLabel="Orders summary"
          items={[
            {
              label: `Total ${isSellTab ? 'SELL ' : ''}Orders`,
              value: filteredOrders.length,
            },
            {
              label: isSellTab ? 'Total Estimated SELL Proceeds' : 'Total Buy Amount Required',
              value: `₹${totalAmount.toLocaleString()}`,
            },
            ...(duplicateSymbols.size > 0
              ? [{
                  label: 'Duplicates',
                  value: `${duplicateSymbols.size} symbol(s)`,
                  tone: 'warning' as const,
                }]
              : []),
          ]}
        />
      ) : null}

      {/* Error/Success Messages */}
      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError('')}>
          {error}
        </Alert>
      )}
      
      {successMsg && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setSuccessMsg('')}>
          {successMsg}
        </Alert>
      )}

      {isSellTab && protectionError ? (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setProtectionError('')}>
          Protection reconciliation failed: {protectionError}. Revision actions are disabled
          until the broker state can be read.
        </Alert>
      ) : null}

      {isSellTab && protectionWarnings.length > 0 ? (
        <Alert severity="warning" sx={{ mb: 2 }}>
          <Typography variant="subtitle2">Protection data quality warnings</Typography>
          <Box component="ul" sx={{ pl: 2.5, my: 0.5 }}>
            {protectionWarnings.map((warning) => (
              <li key={warning}>
                <Typography variant="body2">{warning}</Typography>
              </li>
            ))}
          </Box>
        </Alert>
      ) : null}

      {/* Orders Table */}
      <TradeDataTable<GTTOrderRow>
        config={tableConfig}
        rows={filteredOrders as GTTOrderRow[]}
        getRowId={(row) => row.id}
        loading={loading}
        error={error || null}
        onRetry={handleRefresh}
        emptyTitle={`No ${ordersTab} GTT orders found`}
        onSelectionChange={setSelectedRows}
        isRowSelectable={(row) => orderSide(row) === ordersTab}
        showClearSelection={false}
        showFiltersButton={false}
        selectionActions={
          isSellTab
            ? [
                {
                  label: 'Review Revision',
                  color: 'info',
                  variant: 'contained',
                  icon: <RevisionIcon />,
                  disabled: selectedRows.length !== 1,
                  onClick: (ids) => handleReviewRevision(ids[0]),
                },
                {
                  label: 'Cancel SELL GTT',
                  color: 'error',
                  variant: 'contained',
                  icon: <DeleteIcon />,
                  onClick: (ids) => handleDeleteClick(undefined, ids),
                },
              ]
            : [
                {
                  label: 'Delete Selected',
                  color: 'error',
                  variant: 'contained',
                  icon: <DeleteIcon />,
                  onClick: (ids) => handleDeleteClick(undefined, ids),
                },
                {
                  label: 'Adjust Variance',
                  color: 'info',
                  variant: 'contained',
                  icon: <AdjustIcon />,
                  onClick: (ids) => handleNormalizeClick(undefined, ids),
                },
              ]
        }
        renderMobileCard={(row, selected, toggleSelect) => (
          <MobileGTTOrderCard
            order={row}
            selected={selected}
            duplicate={duplicateSymbols.has(row.Symbol)}
            onToggleSelect={() => toggleSelect()}
            onDelete={() => handleDeleteClick(row.id)}
            onNormalize={isSellTab
              ? undefined
              : () => handleNormalizeClick(row.id)}
            onRevise={isSellTab ? () => handleReviewRevision(row.id) : undefined}
          />
        )}
      />

      {/* Status Bar */}
      <Paper sx={{ p: 1, mt: 2 }}>
        <Box sx={{ display: 'flex', gap: 2, alignItems: 'center', flexWrap: 'wrap' }}>
          <Chip label={`Total: ${isSellTab ? sellOrderCount : buyOrderCount}`} size="small" />
          <Chip label={`Showing: ${filteredOrders.length}`} size="small" color="primary" />
          <Chip label={`Selected: ${selectedRows.length}`} size="small" color="secondary" />
        </Box>
      </Paper>

      <GTTMobileActionBar
        count={selectedRows.length}
        disabled={deleting || normalizing || protectionLoading}
        mode={ordersTab}
        onDelete={() => handleDeleteClick()}
        onNormalize={isSellTab ? undefined : () => handleNormalizeClick()}
        onRevise={isSellTab ? () => handleReviewRevision() : undefined}
      />

      {/* SELL order detail view (broker-backed, read-only) */}
      <SellOrderDetailsDialog
        open={Boolean(detailOrder)}
        order={detailOrder}
        onClose={() => setDetailOrder(null)}
      />

      <SellRevisionDialog
        open={Boolean(revisionOrder)}
        order={revisionOrder}
        sessionId={sessionId || ''}
        onClose={() => setRevisionOrder(null)}
        onRefresh={handleRevisionRefresh}
      />

      {/* Delete / Cancel Confirmation Dialog */}
      <ResponsiveDialog open={deleteDialogOpen} onClose={() => setDeleteDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>
          {isSellTab ? 'Confirm Cancel SELL GTT Orders' : 'Confirm Delete GTT Orders'}
        </DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 2 }}>
            {isSellTab ? (
              <>
                You are about to cancel <strong>{selectedRows.length}</strong> SELL GTT order(s).
                This removes the broker-side protective SELL order. No replacement SELL GTT is
                placed automatically, and protection will not be active after cancellation.
              </>
            ) : (
              <>
                You are about to delete <strong>{selectedRows.length}</strong> GTT order(s). This action cannot be undone.
              </>
            )}
          </Alert>
          
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>GTT ID</TableCell>
                  <TableCell>Symbol</TableCell>
                  <TableCell>Qty</TableCell>
                  <TableCell>Trigger</TableCell>
                  <TableCell>Order Price</TableCell>
                  <TableCell>CMP</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {selectedRows.slice(0, 10).map((id) => {
                  const order = orders.find(o => o.id === id);
                  if (!order) return null;
                  return (
                    <TableRow key={order['GTT ID'] || order.Symbol || id}>
                      <TableCell>{order['GTT ID'] || '-'}</TableCell>
                      <TableCell>{order.Symbol}</TableCell>
                      <TableCell>{order.Qty}</TableCell>
                      <TableCell>{order['Trigger Price']}</TableCell>
                      <TableCell>{order['Order Price'] ?? order['Trigger Price']}</TableCell>
                      <TableCell>{order.LTP !== null && order.LTP !== undefined ? order.LTP.toFixed(2) : 'N/A'}</TableCell>
                    </TableRow>
                  );
                })}
                {selectedRows.length > 10 && (
                  <TableRow>
                    <TableCell colSpan={6}>...and {selectedRows.length - 10} more</TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </TableContainer>

          <Box sx={{ mt: 2 }}>
            <TextField
              fullWidth
              label={`Type "${confirmationText}" to confirm`}
              value={deleteConfirmText}
              onChange={(e) => setDeleteConfirmText(e.target.value)}
              helperText={
                isSellTab
                  ? 'This cancels the selected broker SELL GTTs; it does not place replacement protection.'
                  : 'This will permanently delete the selected GTT orders'
              }
            />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleteDialogOpen(false)} disabled={deleting}>
            Cancel
          </Button>
          <Button 
            onClick={handleDeleteConfirm} 
            variant="contained" 
            color="error"
            disabled={deleteConfirmText !== confirmationText || deleting}
          >
            {deleting
              ? (isSellTab ? 'Cancelling...' : 'Deleting...')
              : (isSellTab ? `Cancel ${selectedRows.length} SELL GTTs` : `Delete ${selectedRows.length} Orders`)}
          </Button>
        </DialogActions>
      </ResponsiveDialog>

      {/* Adjust Variance Dialog */}
      <ResponsiveDialog open={normalizeDialogOpen} onClose={handleCloseNormalizeDialog} maxWidth="sm" fullWidth>
        <DialogTitle>
          Adjust Variance for Selected Orders
        </DialogTitle>
        <DialogContent>
          {normalizeResult ? (
            <Box>
              <Alert severity="success" sx={{ mb: 2 }}>
                Variance adjustment complete!
              </Alert>
              <Typography variant="subtitle2" gutterBottom>
                Adjusted Orders:
              </Typography>
              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>Symbol</TableCell>
                      <TableCell>Old Trigger</TableCell>
                      <TableCell>New Trigger</TableCell>
                      <TableCell>Old Var %</TableCell>
                      <TableCell>New Var %</TableCell>
                      <TableCell>Status</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {normalizeResult.adjusted.map((order) => (
                      <TableRow key={order.GTT_ID}>
                        <TableCell>{order.Symbol}</TableCell>
                        <TableCell>{order.old_trigger}</TableCell>
                        <TableCell>{order.new_trigger}</TableCell>
                        <TableCell>{order.old_variance}%</TableCell>
                        <TableCell>{order.new_variance}%</TableCell>
                        <TableCell>
                          {order.status === 'adjusted' ? (
                            <Chip label="Adjusted" size="small" color="success" />
                          ) : (
                            <Chip label="Skipped" size="small" color="default" />
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
              
              {normalizeResult.failed.length > 0 && (
                <>
                  <Typography variant="subtitle2" gutterBottom sx={{ mt: 2 }}>
                    Failed Orders:
                  </Typography>
                  <TableContainer>
                    <Table size="small">
                      <TableHead>
                        <TableRow>
                          <TableCell>Symbol</TableCell>
                          <TableCell>Reason</TableCell>
                        </TableRow>
                      </TableHead>
                      <TableBody>
                        {normalizeResult.failed.map((order) => (
                          <TableRow key={order.GTT_ID}>
                            <TableCell>{order.Symbol}</TableCell>
                            <TableCell>{order.reason}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </TableContainer>
                </>
              )}
            </Box>
          ) : (
            <>
              <TextField
                fullWidth
                type="number"
                label="Target Variance (%)"
                value={targetVariance}
                onChange={(e) => setTargetVariance(Number(e.target.value))}
                helperText="Enter target variance percentage (e.g., -2 for -2%)"
                sx={{ mb: 2 }}
              />

              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>GTT ID</TableCell>
                      <TableCell>Symbol</TableCell>
                      <TableCell>Qty</TableCell>
                      <TableCell>Current Trigger</TableCell>
                      <TableCell>Order Price</TableCell>
                      <TableCell>CMP</TableCell>
                      <TableCell>Current Var %</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {selectedRows.slice(0, 10).map((id) => {
                      const order = orders.find(o => o.id === id);
                      if (!order) return null;
                      const hasCmp = order.LTP !== null && order.LTP !== undefined;
                      const ltp = order.LTP;
                      const variance = order['Variance (%)'];
                      return (
                        <TableRow key={order['GTT ID'] || order.Symbol || id}>
                          <TableCell>{order['GTT ID'] || '-'}</TableCell>
                          <TableCell>{order.Symbol}</TableCell>
                          <TableCell>{order.Qty}</TableCell>
                          <TableCell>{order['Trigger Price']}</TableCell>
                          <TableCell>{order['Order Price'] ?? order['Trigger Price']}</TableCell>
                          <TableCell>{hasCmp && ltp !== null ? ltp.toFixed(2) : 'N/A'}</TableCell>
                          <TableCell>{variance !== null && variance !== undefined ? `${variance.toFixed(2)}%` : 'N/A'}</TableCell>
                        </TableRow>
                      );
                    })}
                    {selectedRows.length > 10 && (
                      <TableRow>
                        <TableCell colSpan={7}>...and {selectedRows.length - 10} more</TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </TableContainer>
            </>
          )}
        </DialogContent>
        <DialogActions>
          {normalizeResult ? (
            <Button onClick={handleCloseNormalizeDialog} variant="contained" autoFocus>
              Done
            </Button>
          ) : (
            <>
              <Button onClick={handleCloseNormalizeDialog} disabled={normalizing}>
                Cancel
              </Button>
              <Button 
                onClick={handleNormalizeConfirm} 
                variant="contained" 
                color="info"
                disabled={normalizing}
              >
                {normalizing ? 'Adjusting...' : `Adjust ${selectedRows.length} Orders`}
              </Button>
            </>
          )}
        </DialogActions>
      </ResponsiveDialog>
    </TradePageLayout>
  );
}
