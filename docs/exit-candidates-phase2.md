# Swing Exit Candidates — Phase 2 UI Implementation Report

**Status:** Phase 2 review UI complete. The page consumes the Phase 1 API only. No SELL
order placement, trigger modification, trailing revision, auto-selling, or LONG/DAY
evaluation was added.

---

## 1. Scope delivered

- New authenticated route `/exit-candidates`.
- Sidebar entry **Exit Candidates** after **Entry Candidates** and before **Buy Orders**.
- Mobile access through the existing **More** menu; primary mobile navigation is unchanged.
- Shared `TradePageLayout`, `ResponsivePageHeader`, `TradeDataTable`, selection toolbar,
  status chips, responsive dialogs, and UI Configuration registry.
- Latest-result loading on page open, scoped to the active session and trading type.
- Explicit **Generate Candidates** action only; no generation on page load.
- `SWING` is the default trading type. `LONG` and `DAY` show exactly:
  `Exit evaluation for this trading type is not available yet.`
- No summary cards, no duplicate generate buttons, and no symbol search.

---

## 2. Files added or changed

### Added

- `ui/src/pages/ExitCandidatesPage.tsx`
- `ui/src/components/exitCandidates/exitCandidateDisplay.ts`
- `ui/src/components/exitCandidates/ExitCandidateDetails.tsx`
- `ui/src/components/exitCandidates/MobileExitCandidateCard.tsx`
- `docs/exit-candidates-phase2.md`

### Changed

- `ui/src/types/index.ts` — Phase 1 exit-candidate API types.
- `ui/src/api/client.ts` — `generateExitCandidates` and `getLatestExitCandidates`.
- `ui/src/config/tradeTableRegistry.ts` — `exit_candidates` page configuration.
- `core/ui_config_registry.py` — page registration and built-in configuration.
- `ui/src/App.tsx` — `/exit-candidates` route.
- `ui/src/components/Layout.tsx` — desktop navigation placement.
- `ui/src/components/MobileNavigation.tsx` — mobile More-menu entry.
- `ui/src/components/tradeTable/TradeDataTable.tsx` — optional row filter, selection reset,
  selection summary, and `keepNonExistentRowsSelected`.
- `ui/src/components/tradeTable/TradeSelectionToolbar.tsx` — optional page summary slot.
- `ui/src/components/tradeTable/tableState.ts` — optional page-level row filter.
- `tests/test_ui_config.py` — exit-page registration and required-column protection tests.

---

## 3. Page behavior

### Header and generation

- Header title: **Exit Candidates**.
- Trading Type selector: `SWING`, `LONG`, `DAY`; default `SWING`.
- Primary button: **Generate Candidates**.
- Generation requires an active broker session and a `SWING` selection.
- While a job runs, the button is disabled, a progress bar is shown, and the selector is
  disabled to prevent changing scope mid-run.
- Duplicate generation requests are blocked by the running-state guard.
- Results are loaded only after the job succeeds.
- A failed latest-result load or generation job is shown in a single error banner.

### Latest result

- On page open, the latest Phase 1 result for the current session and trading type is
  fetched.
- `no_results` is treated as an empty state, not an error.
- Switching trading type or broker/session clears the visible result immediately.
- Results are also scope-checked against `session_id` and `broker_connection_id` before
  display to prevent cross-broker or cross-session display.
- Backend ordering is preserved; default sort is `null`.

### Categories

Category chips are presentation-only filters derived from backend values. Exit rules are
not recalculated.

| Filter | Source |
|---|---|
| **Ready to Sell** | `exit_action` is `FULL` or `PARTIAL` and `is_selectable` is true |
| **Hold & Protect** | `exit_action` is `HOLD_AND_PROTECT` |
| **Needs Review** | `exit_action` is `REVIEW`, or a full/partial exit blocked by the backend |
| **All** | Every returned candidate |

Counts are shown beside each filter label. Category filtering does not clear selected
candidate IDs.

### Table

Default visible columns:

- Selection
- Symbol
- Profit %
- Age
- Trend
- Exit Strategy
- Exit Action
- Urgency
- Suggested Quantity
- Suggested Trigger
- Data Quality

Additional configured columns:

- CMP
- Average Price
- Allocation Utilization
- Trigger Gap %
- Estimated Proceeds
- Evaluated At

Additional columns are available through the shared UI configuration/column controls;
Data Quality remains visible by default so `PARTIAL` and `UNAVAILABLE` are visible.

Backend enum values are rendered with user-friendly labels. Urgency always includes text
and an icon, not color alone.

### Details

- Desktop: selecting the symbol or its info control opens a **Why this recommendation?**
  responsive dialog.
- Mobile: each card has an expandable **Why this recommendation?** section.
- Details show only backend reasons, metrics, supporting metrics, data-quality flags, and
  backend selectability. No frontend-generated exit reason is added.
- `PARTIAL` and `UNAVAILABLE` are explained explicitly. Selectability remains authoritative
  from `is_selectable`.

### Selection

- Only rows with `is_selectable = true` and `exit_action` of `FULL` or `PARTIAL` are
  selectable.
- Stable selection IDs are the backend `candidate_id` values.
- Selection survives sorting, column filters, category filters, and pagination.
- The contextual toolbar shows selected count and summed backend
  `estimated_proceeds`.
- The toolbar contains no `Review SELL Orders`, `Place Orders`, or equivalent action.
- Selection is cleared on session, broker connection, trading type, or result change.

---

## 4. Empty, error, and data-quality states

Covered states:

- No active broker session.
- No previously generated result.
- No candidates returned.
- No candidates in the active category.
- No actionable exits.
- All candidates requiring review.
- Generation failure.
- Latest-result failure.
- Missing or stale market/holding data.
- Broker/session errors already surfaced by the global shell.

Session/connection errors that the global shell normally handles are suppressed on this page
to avoid duplicate banners. Results are hidden when returned data no longer matches the
current session or broker connection.

---

## 5. UI Configuration

`exit_candidates` is registered in both:

- `ui/src/config/tradeTableRegistry.ts`
- `core/ui_config_registry.py`

Required fields:

- Symbol
- Exit Action
- Urgency

The page is configured with search disabled, selection enabled, compact density, a default
page size of 25, and a null default sort.

Administrator configuration can hide optional columns and change mobile fields. Required
columns cannot be hidden.

---

## 6. Responsive layout

- Mobile cards are used below the shared `sm` breakpoint.
- `MobileExitCandidateCard` shows symbol, action, urgency, trend, profit, suggested
  quantity, suggested trigger, and data quality, with comfortable checkbox and expand
  targets.
- Mobile details expand inline; desktop details use the responsive dialog.
- Category chips wrap; header actions stack at mobile widths.
- Desktop tables use the shared DataGrid container with internal horizontal scrolling only.
- Breakpoint review covered 390px, 600px, 768px, 1024px, 1366px, and 1920px. No browser
  automation/test runner is configured in `ui`, so this was a breakpoint-focused code and
  production-build review rather than an automated visual regression run.

---

## 7. Verification

- `cd ui && npm run build` — passed.
- `venv\Scripts\python.exe -m pytest tests/test_ui_config.py tests/test_exit_candidates_api.py -q`
  — **42 passed**.
- `venv\Scripts\python.exe -m ruff check core\ui_config_registry.py tests\test_ui_config.py`
  — passed.
- No UI test runner exists in `ui/package.json`; no frontend test files were added because
  the repository has no configured UI test infrastructure.
- No live broker order was placed or modified during verification.
