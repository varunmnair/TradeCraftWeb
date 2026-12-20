import { Box, Button, Typography } from '@mui/material';
import { Sell as SellIcon } from '@mui/icons-material';
import { layout, overlayZIndex } from '../../theme';

interface ExitSellMobileActionBarProps {
  count: number;
  disabled?: boolean;
  onReview: () => void;
  onClear: () => void;
}

/** Mobile-only contextual action kept above the bottom navigation. */
export function ExitSellMobileActionBar({
  count,
  disabled = false,
  onReview,
  onClear,
}: ExitSellMobileActionBarProps) {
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
      <Button
        size="small"
        variant="contained"
        color="error"
        startIcon={<SellIcon />}
        onClick={onReview}
        disabled={disabled}
        sx={{ minHeight: 40, px: 1, textTransform: 'none', whiteSpace: 'nowrap' }}
      >
        Review SELL
      </Button>
      <Button size="small" onClick={onClear} disabled={disabled} sx={{ minHeight: 40, px: 0.5 }}>
        Clear
      </Button>
    </Box>
  );
}
