import { ViewColumn as ViewColumnIcon } from '@mui/icons-material';
import {
  Checkbox,
  IconButton,
  ListItemText,
  Menu,
  MenuItem,
  Tooltip,
} from '@mui/material';
import { useState, type MouseEvent } from 'react';
import type { TradeTableResolvedConfig } from './types';

interface TradeColumnSelectorProps {
  config: TradeTableResolvedConfig<any>;
  columnVisibility: Record<string, boolean>;
  onColumnVisibilityChange: (columnId: string, visible: boolean) => void;
  onResetColumns: () => void;
  /** Visual size for the icon button. */
  size?: 'small' | 'medium';
}

export function TradeColumnSelector({
  config,
  columnVisibility,
  onColumnVisibilityChange,
  onResetColumns,
  size = 'small',
}: TradeColumnSelectorProps) {
  const [columnsAnchor, setColumnsAnchor] = useState<HTMLElement | null>(null);

  const openColumnsMenu = (e: MouseEvent<HTMLElement>) => setColumnsAnchor(e.currentTarget);
  const closeColumnsMenu = () => setColumnsAnchor(null);
  const open = Boolean(columnsAnchor);
  const menuId = `trade-columns-menu-${config.pageId}`;

  return (
    <>
      <Tooltip title="Choose visible columns">
        <IconButton
          id={`${menuId}-button`}
          aria-label="Choose visible columns"
          aria-haspopup="menu"
          aria-expanded={open ? 'true' : undefined}
          aria-controls={open ? menuId : undefined}
          onClick={openColumnsMenu}
          size={size}
          sx={{ minWidth: 40, minHeight: 40 }}
        >
          <ViewColumnIcon />
        </IconButton>
      </Tooltip>
      <Menu
        id={menuId}
        anchorEl={columnsAnchor}
        open={open}
        onClose={closeColumnsMenu}
        MenuListProps={{ 'aria-labelledby': `${menuId}-button`, dense: true }}
      >
        {config.columns
          .filter((c) => !c.tableHidden)
          .map((col) => {
            const visible = columnVisibility[col.id] !== false;
            return (
              <MenuItem
                key={col.id}
                disabled={Boolean(col.required)}
                onClick={() => onColumnVisibilityChange(col.id, !visible)}
                dense
              >
                <Checkbox
                  checked={visible}
                  size="small"
                  inputProps={{ 'aria-label': `Show ${col.label} column` }}
                />
                <ListItemText
                  primary={col.label}
                  secondary={col.required ? 'Required' : undefined}
                />
              </MenuItem>
            );
          })}
        <MenuItem
          onClick={() => {
            onResetColumns();
            closeColumnsMenu();
          }}
          dense
        >
          <ListItemText primary="Reset columns" />
        </MenuItem>
      </Menu>
    </>
  );
}
