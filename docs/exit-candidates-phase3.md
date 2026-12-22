# Swing Exit Candidates — Phase 3 Implementation Report

**Status:** Phase 3 SELL GTT placement and unified Orders page complete.
Placement is explicit and server-validated. Nothing is sold automatically, no trigger
is revised, and no existing SELL order is cancelled or replaced during placement.

---

## 1. Scope delivered

- SELL order review for selected executable exit candidates.
- Editable quantity, trigger, and broker-supported limit price with live estimates.
- Explicit confirmation before any broker call.
- Server-side revalidation of candidate, session, broker account, holdings, order state,
  sellable quantity, CMP, trigger, limit, and broker rules.
- Idempotent SELL placement with persisted outcomes and uncertain-result reconciliation.
- Per-order placement results with partial-success handling.
- Unified **Orders** page with **BUY Orders** and **SELL Orders** tabs.
- SELL GTT listing, details, and confirmed cancellation.
- Admin UI configuration for `orders_buy` and `orders_sell`.

Not implemented (Phase 4): suggested higher triggers, trigger-gap monitoring, manual
trigger revision, broker modify/replace, and protection reconciliation.

---

## 2. Placement API

`POST /exit-candidates/place`

Request (`ExitSellPlaceRequest`):

| Field | Purpose |
| --- | --- |
| `session_id` | Active broker session |
| `trading_type` | Must be `SWING` |
| `broker_connection_id` | Optional; must match the session |
| `evaluated_at` | Candidate generation/version reference |
| `orders[]` | `candidate_id`, `quantity`, `trigger_price`, `limit_price` |
| `idempotency_key` | Also accepted as the `Idempotency-Key` header |

The route requires an authenticated user, an owned session, a matching broker scope,
trading permission, a current candidate result, and at least one explicit order. It
never places orders during candidate generation and never retries an uncertain broker
response.

---

## 3. Server-side safeguards

- Candidate must exist in the latest result and match `evaluated_at`.
- Candidate must be `SWING`, `is_selectable = true`, and `FULL` or `PARTIAL`.
- Session, broker, and broker-connection scope must match the candidate result.
- Holdings and GTT state are refreshed before validation.
- Symbol must still be held; sellable quantity must be reliable.
- T+1, used, and collateral quantities are excluded from sellable quantity.
- Existing active SELL GTTs and open/partially filled regular SELL orders reserve quantity.
  Linked GTT order IDs are de-duplicated.
- Unknown order/GTT states fail closed.
- Trigger must be positive and below CMP; Upstox requires whole-rupee triggers.
- Zerodha prices must align to the 0.05 tick; limit cannot exceed trigger.
- Upstox SELL GTT is trigger-only; a requested limit returns `unsupported_broker_operation`.
- Unsupported brokers return `unsupported_broker_operation`.

---

## 4. Idempotency

Reuses `PlacementGuardService` and `OrderPlacement`:

- `replay_if_completed()` returns stored results for a repeated key before live
  revalidation, so the just-placed GTT is not seen as a conflicting existing order.
- A prior `in_flight` or `uncertain` placement in the session blocks new placement until
  the broker state is reconciled in a fresh session.
- `partial` outcomes are persisted and replayed without re-placing successful orders.
- Concurrent claims are enforced by the unique `(user_id, idempotency_key)` constraint.

---

## 5. UI behaviour

- Selection toolbar: selected count, estimated proceeds, **Review SELL Orders**.
- Mobile action bar stays above bottom navigation.
- Review dialog shows symbol, strategy, action, urgency, quantity, CMP, trigger, limit,
  trigger gap, estimated proceeds, and supporting reason per order, plus totals.
- Mobile review is a full-screen responsive dialog.
- Submit disables while in flight; the dialog stays open and shows per-order outcomes:
  placed, failed, uncertain, or skipped, with broker ID and message.
- After close, selections are cleared, candidates are refreshed, and the broker SELL GTT
  list is re-read. Failed results remain in the page notice.

---

## 6. Orders page

- Existing `/gtt` route is preserved; the navigation label is **Orders**.
- Tabs: **BUY Orders** and **SELL Orders**.
- SELL tab columns: symbol, CMP, sell quantity, trigger, limit, trigger gap, status,
  broker, and order/GTT ID, driven by `orders_sell`.
- SELL symbol opens a read-only broker-backed detail view (including creation/update time).
- Mobile SELL cards show symbol, quantity, trigger, status, CMP and expandable limit,
  trigger gap, broker ID, exit strategy, and creation time.
- Cancellation requires typed `CANCEL` confirmation, explains that protection is removed,
  and refreshes broker state before reporting success. No replacement order is placed.

---

## 7. Tests

Added in `tests/test_exit_sell_placement.py` and `tests/test_exit_order_state.py`, with
supporting coverage in `tests/test_exit_candidates_api.py`, `tests/test_gtt_trigger_price.py`,
and `tests/test_ui_config.py`. Coverage includes executable/non-executable candidates,
stale results, broker isolation, sellable quantity, T1, existing GTT/order reservations,
partial fills, duplicate/concurrent placement, idempotency replay, uncertain responses,
unsupported brokers, broker rejection, partial success, SELL tab filtering, and admin
configuration. Broker adapters are mocked; no real orders are placed.

---

## 8. Known limitations

- Desktop SELL details open from the symbol cell; there is no inline DataGrid expansion.
- "Related exit strategy" shows `Not linked` until the broker/backend exposes that link.
- Upstox GTT listing does not expose a separate limit price; limit is shown as trigger.
- Upgrade to Phase 4 is additive; placement contracts and reservations are ready for
  trigger revision once broker modify/replace support is implemented.
