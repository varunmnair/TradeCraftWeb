import {
  Clear as ClearIcon,
  FilterList as FilterListIcon,
  Search as SearchIcon,
} from '@mui/icons-material';
import {
  Badge,
  Box,
  Button,
  IconButton,
  InputAdornment,
  TextField,
  Typography,
} from '@mui/material';
import type { ReactNode } from 'react';
import { TradeColumnSelector } from './TradeColumnSelector';
import type { TradeColumnSelectorPlacement, TradeTableResolvedConfig } from './types';

interface TradeTableToolbarProps {
  config: TradeTableResolvedConfig<any>;
  search: string;
  onSearchChange: (value: string) => void;
  activeFilterCount: number;
  onClearFilters: () => void;
  onOpenMobileFilters?: () => void;
  columnVisibility: Record<string, boolean>;
  onColumnVisibilityChange: (columnId: string, visible: boolean) => void;
  onResetColumns: () => void;
  /** Show mobile filters button instead of relying on column headers. */
  mobile?: boolean;
  /** Extra page-specific controls rendered in the same row (left side). */
  extraContent?: ReactNode;
  /** Adaptive placement for the Columns selector. Defaults to auto. */
  columnSelectorPlacement?: TradeColumnSelectorPlacement;
}

export function TradeTableToolbar({
  config,
  search,
  onSearchChange,
  activeFilterCount,
  onClearFilters,
  onOpenMobileFilters,
  columnVisibility,
  onColumnVisibilityChange,
  onResetColumns,
  mobile = false,
  extraContent,
  columnSelectorPlacement = 'auto',
}: TradeTableToolbarProps) {
  const hasSearch = Boolean(config.searchEnabled && config.searchField);
  const hasFiltersButton = Boolean(onOpenMobileFilters);
  const hasActiveFilters = hasFiltersButton && activeFilterCount > 0;
  const hasFunctionalControls = hasSearch || hasFiltersButton || hasActiveFilters || Boolean(extraContent);

  const resolvedPlacement: TradeColumnSelectorPlacement =
    columnSelectorPlacement === 'auto'
      ? (hasFunctionalControls ? 'toolbar' : 'header')
      : columnSelectorPlacement;

  // Column visibility does not affect card-based mobile layouts.
  const showColumnSelector = !mobile && resolvedPlacement === 'toolbar';

  // Do not render an empty toolbar row. Header/hidden mode leaves no toolbar-only Columns row.
  if (!hasFunctionalControls && !showColumnSelector) {
    return null;
  }

  return (
    <Box
      sx={{
        display: 'flex',
        alignItems: { xs: 'stretch', sm: 'center' },
        justifyContent: 'space-between',
        gap: 1,
        flexWrap: 'wrap',
        mb: 1.5,
      }}
    >
      <Box
        sx={{
          display: 'flex',
          alignItems: 'center',
          gap: 1,
          flexWrap: 'wrap',
          flex: 1,
          minWidth: 0,
        }}
      >
        {hasSearch ? (
          <TextField
            size="small"
            placeholder="Search symbol"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            inputProps={{ 'aria-label': 'Search table' }}
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon fontSize="small" />
                </InputAdornment>
              ),
              endAdornment: search ? (
                <InputAdornment position="end">
                  <IconButton
                    aria-label="Clear search"
                    size="small"
                    edge="end"
                    onClick={() => onSearchChange('')}
                  >
                    <ClearIcon fontSize="small" />
                  </IconButton>
                </InputAdornment>
              ) : null,
            }}
            sx={{ width: { xs: '100%', sm: 260 }, maxWidth: '100%' }}
          />
        ) : null}

        {hasFiltersButton ? (
          <Button
            variant="outlined"
            size="small"
            startIcon={
              <Badge color="primary" badgeContent={activeFilterCount} invisible={activeFilterCount === 0}>
                <FilterListIcon />
              </Badge>
            }
            onClick={onOpenMobileFilters}
            sx={{ minHeight: 40 }}
          >
            Filters
          </Button>
        ) : null}

        {hasActiveFilters ? (
          <Box sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75 }}>
            <Typography variant="body2" color="primary" sx={{ fontWeight: 500 }}>
              {activeFilterCount} Filter{activeFilterCount === 1 ? '' : 's'} Active
            </Typography>
            <Button
              size="small"
              color="inherit"
              startIcon={<ClearIcon />}
              onClick={onClearFilters}
            >
              Clear Filters
            </Button>
          </Box>
        ) : null}

        {extraContent}
      </Box>

      {showColumnSelector ? (
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, ml: { sm: 'auto' } }}>
          <TradeColumnSelector
            config={config}
            columnVisibility={columnVisibility}
            onColumnVisibilityChange={onColumnVisibilityChange}
            onResetColumns={onResetColumns}
          />
        </Box>
      ) : null}
    </Box>
  );
}