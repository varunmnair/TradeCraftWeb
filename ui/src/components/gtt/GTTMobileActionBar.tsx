import { Box, Button, IconButton, Tooltip, Typography } from '@mui/material';
import {
  Delete as DeleteIcon,
  Tune as NormalizeIcon,
  TrendingUp as RevisionIcon,
} from '@mui/icons-material';
import { layout, overlayZIndex } from '../../theme';

interface GTTMobileActionBarProps {
  count: number;
  disabled: boolean;
  mode?: 'BUY' | 'SELL';
  onDelete: () => void;
  onNormalize?: () => void;
  onRevise?: () => void;
}

export function GTTMobileActionBar({
  count,
  disabled,
  mode = 'BUY',
  onDelete,
  onNormalize,
  onRevise,
}: GTTMobileActionBarProps) {
  if (count === 0) return null;

  return (
    <Box
      sx={{
        position: 'fixed',
        left: 16,
        right: 80,
        bottom: `calc(${layout.mobileNavHeight}px + 8px + ${layout.safeAreaBottom})`,
        zIndex: overlayZIndex.bottomNavigation - 10,
        display: { xs: 'flex', sm: 'none' },
        alignItems: 'center',
        gap: 0.75,
        minHeight: 60,
        boxSizing: 'border-box',
        px: 1,
        py: 0.75,
        borderRadius: 2,
        bgcolor: 'background.paper',
        border: 1,
        borderColor: 'divider',
        boxShadow: 6,
      }}
    >
      <Box sx={{ minWidth: 0, flex: 1 }}>
        <Typography variant="body2" fontWeight={800} noWrap>
          {count} selected
        </Typography>
      </Box>
      {mode === 'SELL' && onRevise ? (
        <Tooltip title={count === 1 ? 'Review revision' : 'Select one SELL GTT to revise'}>
          <span>
            <IconButton
              size="small"
              color="info"
              onClick={onRevise}
              disabled={disabled || count !== 1}
              aria-label="Review SELL GTT revision"
              sx={{ minWidth: 40, minHeight: 40 }}
            >
              <RevisionIcon />
            </IconButton>
          </span>
        </Tooltip>
      ) : null}
      <Button
        size="small"
        variant="contained"
        color="error"
        startIcon={<DeleteIcon />}
        onClick={onDelete}
        disabled={disabled}
        sx={{ minHeight: 40, px: 1, textTransform: 'none', whiteSpace: 'nowrap' }}
      >
        {mode === 'SELL' ? 'Cancel SELL' : 'Delete'}
      </Button>
      {mode === 'BUY' && onNormalize ? (
        <Button
          size="small"
          variant="outlined"
          color="info"
          startIcon={<NormalizeIcon />}
          onClick={onNormalize}
          disabled={disabled}
          sx={{ minHeight: 40, px: 1, textTransform: 'none', whiteSpace: 'nowrap' }}
        >
          Adjust
        </Button>
      ) : null}
    </Box>
  );
}
