# Swing Exit Candidates — Phase 1 Implementation Report

**Status:** Phase 1 backend complete. No UI, no SELL order placement, no change to the
BUY candidate pipeline.

**Scope implemented**

- New independent SWING exit engine that evaluates every open SWING holding and returns
  exactly one primary recommendation per holding.
- `SWING`, `LONG`, and `DAY` are accepted trading types. Only `SWING` is evaluated;
  `LONG` and `DAY` return an explicit `NOT_EVALUATED` result with **no** placeholder
  candidates.
- Trend, allocation, capital protection, profit booking/protection, DA recovery, holding
  age, quantity, protective trigger, human-readable reasons, and machine-readable metrics
  are covered.
- Authenticated API endpoints, `JobRunner` execution, session ownership checks, and
  explicit broker-connection scope checks are in place.
- No write path exists in the exit code. The engine cannot place, modify, or cancel an
  order or GTT.

---

## 1. Architecture and data flow

```
POST /exit-candidates/generate
        │
        ▼
JobRunner  ── job type: exit_candidate_generate
        │
        ▼
ExitCandidateService.generate(context, trading_type, broker_connection_id)
        │
        ├── validate trading type (SWING | LONG | DAY)
        ├── validate broker connection scope against session
        ├── LONG / DAY → NOT_EVALUATED result, no broker reads
        │
        ├── session holdings (normalized, settled + T1)
        ├── approved entry allocations + thesis-break levels
        ├── persisted trade history (account-scoped)
        ├── stored OHLCV (candles_lookback_days)
        ├── CMP (holding last_price first, then CMP manager)
        ├── read-only GTT list + regular order book (once per run)
        │
        ▼
SwingExitEvaluationService.evaluate(ExitEvaluationInput)  ← one holding
        │
        ├── trend classification from OHLCV
        ├── allocation band
        ├── capital protection / profit / DA / age rules
        ├── trigger calculation
        ├── sellable + available quantity
        ├── selectability + data quality
        │
        ▼
ExitCandidateResult → JobRunner latest result → GET /exit-candidates/{session_id}/latest
```

`ExitCandidateService` sorts candidates by urgency, then action severity, then symbol, and
returns an aggregate summary plus an overall data-quality value.

---

## 2. Typed configuration and defaults

Configuration lives in `core/exit_config.py` (`ExitConfig`). It is intentionally separate
from `UiPageConfiguration`. Every field can be overridden with an `EXIT_`-prefixed
environment variable.

| Setting | Default | Purpose |
|---|---:|---|
| `profit_review_pct` | `5.0` | Profit % at which booking/protection rules activate |
| `partial_profit_booking_pct` | `50.0` | Share of sellable quantity booked on a partial profit exit |
| `full_allocation_tolerance_pct` | `10.0` | Utilization band around 100% treated as fully allocated |
| `light_allocation_max_pct` | `50.0` | Utilization below this is a light position |
| `holding_review_interval_days` | `15` | Holding age interval used for review and urgency |
| `da_recovery_tolerance_pct` | `1.0` | “Near cost” tolerance for DA capital recovery |
| `da_capital_release_pct` | `50.0` | Share of cost basis released on DA recovery |
| `da_cooling_period_days` | `5` | Trading sessions after a DA BUY/SELL before re-entry |
| `trigger_gap_method` | `ATR` | Trigger gap method |
| `atr_multiplier` | `1.5` | ATR multiplier for the protective trigger gap |
| `minimum_trigger_gap_pct` | `1.0` | Minimum trigger gap below CMP |
| `maximum_trigger_gap_pct` | `6.0` | Maximum trigger gap below CMP |
| `tick_size` | `None` | Optional tick size; when set, trigger is rounded down |
| `ema_fast_period` | `20` | Fast EMA |
| `ema_slow_period` | `50` | Slow EMA |
| `atr_period` | `14` | ATR period |
| `trend_slope_lookback` | `5` | EMA20 slope lookback in sessions |
| `trend_slope_threshold_pct` | `0.30` | Minimum EMA20 slope for STRONG/FALLING |
| `sideways_slope_threshold_pct` | `0.15` | Maximum EMA20 slope for SIDEWAYS |
| `sideways_range_max_pct` | `8.0` | Maximum recent high-low range for SIDEWAYS |
| `sideways_price_distance_pct` | `2.0` | Maximum distance from EMA20 for SIDEWAYS |
| `deep_loss_review_pct` | `15.0` | Unrealized loss requiring manual review |
| `structural_loss_pct` | `5.0` | Loss used by structural-review rules |
| `support_lookback_days` | `20` | Support/resistance lookback |
| `support_breakdown_tolerance_pct` | `1.0` | Confirmation margin below support |
| `candles_lookback_days` | `200` | OHLCV history requested per symbol |
| `minimum_upside_pct` | `2.0` | “Near resistance” upside threshold |

---

## 3. Trend classification (independent of WROI)

Trend is computed only from OHLCV and requires at least
`max(ema_slow_period, atr_period + 1, trend_slope_lookback + 1)` = **50 candles** with the
defaults. Invalid or missing candles produce `UNKNOWN`; no trend is fabricated.

| Trend | Rule |
|---|---|
| `FALLING` | close < EMA20 < EMA50 **and** EMA20 slope ≤ `-0.30%` over 5 sessions |
| `SIDEWAYS` | `|EMA20 slope| ≤ 0.15%`, price within `2%` of EMA20, recent range ≤ `8%` |
| `STRONG` | close > EMA20 > EMA50 **and** EMA20 slope ≥ `+0.30%` over 5 sessions |
| `WEAKENING` | any other valid OHLCV structure |
| `UNKNOWN` | insufficient/invalid OHLCV |

Support/resistance use the previous 20 sessions (latest candle excluded) and are stored in
`supporting_metrics.trend_metrics`.

---

## 4. Primary rule ladder

Rules are evaluated in this order; the first match wins. This guarantees exactly one
primary recommendation per holding.

1. **CMP unavailable** → `REVIEW`, capital protection, `MEDIUM`.
2. **Thesis break** (`CMP ≤ thesis_break_price`) → `FULL` if executable, otherwise
   `REVIEW`; capital protection, `CRITICAL`.
3. **Support breakdown + falling trend** → `FULL` if executable, otherwise `REVIEW`;
   capital protection, `HIGH`.
4. **Deep unrealized loss** (`profit_pct ≤ -15%`) → `REVIEW`; capital protection, `HIGH`.
5. **Falling trend**:
   - profit ≥ 5% and executable → `FULL`, capital protection, `HIGH`;
   - otherwise → `REVIEW`, capital protection, `MEDIUM`.
6. **Profit ≥ 5%**:
   - **WEAKENING** → `FULL`, profit booking, `MEDIUM`;
   - **SIDEWAYS** → `FULL` if light allocation, else `PARTIAL` (50%), profit booking,
     `MEDIUM`;
   - **STRONG**:
     - over-allocated → `PARTIAL`, profit protection, `MEDIUM`;
     - light allocation → `HOLD_AND_PROTECT`, profit protection, `LOW`;
     - near resistance (≤ 2% upside) → `PARTIAL`, profit protection, `LOW`;
     - otherwise → `HOLD_AND_PROTECT`, profit protection, `LOW`;
   - **UNKNOWN** → `REVIEW`, profit booking, `MEDIUM` (insufficient OHLCV).
7. **DA recovery eligible** (DA participation, near cost within 1%, weak/sideways trend,
   outside cooling) → `PARTIAL`, capital recovery, `MEDIUM`.
8. **DA cooling active** → `HOLD_AND_PROTECT`, capital recovery, `LOW`.
9. **DA history unavailable** (history unreliable, near cost, weak/sideways) → `REVIEW`,
   capital recovery, `MEDIUM`.
10. **Unknown trend** → `REVIEW`, capital protection, `MEDIUM`.
11. **Holding-age review + sideways** → `REVIEW`, capital efficiency, `LOW`.
12. **Structural loss** (`profit_pct ≤ -5%`) with weakening or sideways trend → `REVIEW`,
    capital protection, `MEDIUM`.
13. **Over-allocated** → `REVIEW`, capital efficiency, `MEDIUM`.
14. **Strong trend** → `HOLD_AND_PROTECT`, profit protection, `LOW`.
15. **No rule matched** → `NO_ACTION`, capital efficiency, `LOW`.

### Allocation bands

`utilization_pct = position_cost_basis / approved_allocation × 100`

| Band | Rule |
|---|---|
| `OVER_ALLOCATED` | `> 110%` |
| `FULL` | `90% – 110%` |
| `LIGHT` | `< 50%` |
| `PARTIAL` | `50% – 90%` |
| `UNKNOWN` | no approved allocation available |

### DA detection

A holding participates in Dynamic Averaging when its reliable trade history contains at
least two BUY trades. Cooling is measured in weekday sessions since the last BUY or SELL.
Trade history is only reliable when account-scoped trades were loaded successfully.

### Urgency

Base urgency is adjusted as follows:

- +1 level per complete `holding_review_interval_days` block, capped at +2;
- +1 level when over-allocated and the action is not `NO_ACTION`;
- `HOLD_AND_PROTECT` is capped at `HIGH`;
- `NO_ACTION` is capped at `MEDIUM`;
- final range is `LOW` → `CRITICAL`.

Age can raise urgency but never creates a SELL recommendation by itself.

---

## 5. Quantity, trigger, and execution safety

### Suggested quantity

- `FULL`: `min(sellable_quantity, available_quantity)`
- `PARTIAL` profit: `floor(sellable_quantity × 50%)`, capped by available quantity
- `PARTIAL` DA recovery: `floor(cost_basis × 50% / CMP)`, capped by available quantity
- Any other action: `0`

`available_quantity = max(sellable_quantity - reserved_sell_quantity, 0)`.

### Protective trigger

- Gap = `ATR × 1.5` when ATR is valid, otherwise the minimum percentage gap.
- Gap is clamped to `1% – 6%` of CMP.
- Trigger = `CMP - gap`, rounded **down** to the configured tick size when available.
- Trigger is always below CMP and never below `0.01`.
- The trigger is a suggestion only; no GTT or order is created or modified.

### Selectability (fail closed)

A `FULL` or `PARTIAL` recommendation is selectable only when **all** are true:

- verified positive CMP;
- verified positive sellable quantity;
- readable GTT **and** regular-order state;
- available quantity > 0 after reservations;
- data quality is not `UNAVAILABLE`;
- suggested quantity > 0.

Otherwise the proposed action is retained for explanation but `is_selectable = false` and
`suggested_sell_quantity = 0`. `estimated_proceeds = suggested_quantity × CMP` only for
selectable candidates.

### Sellable quantity

- Explicit broker `sellable_quantity` wins.
- Upstox: prefers `authorised_quantity`; subtracts `used_quantity` and
  `collateral_quantity`.
- Zerodha / generic: uses settled `quantity` and subtracts `used_quantity` and
  `collateral_quantity`; `t1_quantity` is not sellable.
- Missing quantity → unreliable, which blocks selectable exits.

### Read-only order state

`ExitOrderStateService` reads the GTT list and regular order book once per generation run.
Active/unknown GTT statuses and open/unknown order statuses reserve quantity. GTTs and
regular orders are de-duplicated by order ID. `OrderApi.get_order_book("v2")` is supported
for Upstox. If either read fails, the order state is unavailable and actionable exits
become non-selectable. No broker write method is called anywhere in the exit path.

---

## 6. APIs

Both endpoints require authentication and session ownership.

### `POST /exit-candidates/generate`

Request:

```json
{
  "session_id": "SESSION_1",
  "trading_type": "SWING",
  "broker_connection_id": 11
}
```

- `trading_type` is required and limited to `SWING`, `LONG`, `DAY`.
- `broker_connection_id` is optional; when supplied it must match the session’s
  `trading_broker_connection_id`, otherwise `403 BROKER_SCOPE_MISMATCH`.
- Queues job type `exit_candidate_generate` and returns
  `{job_id, session_id, trading_type}`.

### `GET /exit-candidates/{session_id}/latest?trading_type=SWING`

- `trading_type` is required.
- Returns the latest persisted result for that session.
- A result generated for a different trading type returns `404 no_results`.
- `LONG`/`DAY` results are returned explicitly with `status = NOT_EVALUATED` and an empty
  candidate list.

### Job handler

`JOB_EXIT_CANDIDATE_GENERATE = "exit_candidate_generate"` is registered in
`api/dependencies.py`. The handler resolves the session, calls
`ExitCandidateService.generate`, serializes via `result_to_dict`, and maps invalid requests
to `JobExecutionError(error_code="invalid_exit_request")`. Missing/expired sessions raise
`session_not_found`.

### Result shape

```text
ExitCandidateResult
├── session_id / broker / broker_connection_id / trading_type / status
├── evaluated_at / message
├── data_quality: COMPLETE | PARTIAL | UNAVAILABLE
├── summary: total, executable, full_exit, partial_exit, hold_and_protect,
│            review, no_action, critical, high, medium, low, estimated_proceeds
└── candidates[]
    ├── candidate_id, symbol, exchange, broker_connection_id, trading_type
    ├── profit_pct, holding_age_days, allocation_utilization_pct
    ├── trend, exit_strategy, exit_action, urgency
    ├── suggested_sell_quantity, cmp, suggested_trigger, trigger_gap_pct
    ├── estimated_proceeds, is_selectable, data_quality, evaluated_at
    ├── reasons[]  (human-readable)
    └── supporting_metrics{}  (reason_codes, trend_metrics, DA details,
                               sellable/order state, trigger calculation, ...)
```

Candidate IDs are stable: `exit-` + first 16 hex chars of SHA1 over
`broker_connection_id | exchange | symbol | trading_type`. The same account, symbol, and
trading type therefore keep the same ID across runs.

---

## 7. Files

### Added (Phase 1 exit work)

- `core/exit_candidates.py` — enums, dataclasses, serialization, `NOT_EVALUATED` helper.
- `core/exit_config.py` — typed `ExitConfig` with `EXIT_` env overrides.
- `core/services/swing_exit_evaluation.py` — trend, rule ladder, trigger, quantity,
  urgency, data quality, stable IDs.
- `core/services/exit_order_state.py` — read-only sellable/order-state derivation.
- `core/services/exit_candidate_service.py` — orchestration, scope validation, summary,
  ranking, data quality.
- `api/schemas/exit_candidates.py` — request/response models.
- `api/routes/exit_candidates.py` — authenticated generate/latest endpoints.
- `tests/test_swing_exit_engine.py` — 29 rule/scenario tests.
- `tests/test_swing_exit_trend.py` — 6 trend tests.
- `tests/test_exit_order_state.py` — 15 order-state tests.
- `tests/test_exit_candidates_api.py` — 19 orchestration/API/no-write tests.

### Modified

- `api/dependencies.py` — job constant, service singleton, handler registration.
- `api/main.py` — router inclusion.

### Not modified

`core/candidates.py`, `core/candidate_service.py`, `core/evaluators/*`, holdings services,
trade-history ingestion, GTT management, `PlacementGuard`, and all UI files used by the
existing BUY/entry flow.

Note: the working tree also contains unrelated uncommitted files from other phases
(trade-history persistence, lifecycle/suitability, capital/opportunity, UI changes). Those
are not part of this Phase 1 exit implementation.

---

## 8. Verification

### Targeted exit tests

```text
pytest tests/test_swing_exit_engine.py tests/test_swing_exit_trend.py \
       tests/test_exit_order_state.py tests/test_exit_candidates_api.py
→ 69 passed
```

Coverage includes all 30 requested scenarios, including:

- thesis break full exit and thesis break blocked by unverified sellable quantity;
- support breakdown, falling trend, deep loss, weakening/sideways/strong profit paths;
- over-allocation, light allocation, near-resistance partial booking;
- DA recovery, DA cooling, unavailable DA history;
- holding-age review and urgency escalation;
- CMP unavailable, insufficient OHLCV, allocation unavailable;
- reserved sell quantity and partial-quantity capping;
- ATR trigger clamp and tick rounding;
- stable/scoped candidate IDs;
- LONG/DAY rejection at engine level and `NOT_EVALUATED` at service/API level;
- no broker writes during SWING evaluation;
- job-handler registration, scope mismatch, ownership, trading-type filtering.

### Targeted regression

```text
187 passed
```

Across candidate, holdings, placement, trade-history, entry-strategy, GTT, health, and
exit API test files.

### Full backend suite

```text
pytest tests/ → 617 passed, 1 failed, 1 skipped
```

The single failure is **pre-existing and unrelated**:

```text
tests/test_entry_plan_service.py::test_generate_plan_from_fixture_data
TypeError: EntryPlanService.generate_plan() missing 1 required positional argument: 'strategy_type'
```

`core/services/entry_plan_service.py` and `tests/test_entry_plan_service.py` are unchanged
relative to `HEAD` (`git diff` is empty), so this mismatch predates the exit work.

### Frontend gate

```text
cd ui && npm run build
→ tsc -b && vite build succeeded
→ 12,294 modules transformed, dist/ emitted
```

Vite reports the existing >500 kB chunk warning (main bundle ~1.36 MB, ~401 kB gzipped).
No new UI code was added for exits.

### Ruff

```text
ruff check  → All checks passed
ruff format --check → 11 files already formatted
```

Checked files: all new exit modules, schema, route, and all four exit test files.

---

## 9. Sample outputs

### Engine-level samples (one holding each)

#### FULL — thesis break

```json
{
  "candidate_id": "exit-59fd794faec3a4b5",
  "exit_action": "FULL",
  "exit_strategy": "CAPITAL_PROTECTION",
  "urgency": "CRITICAL",
  "trend": "WEAKENING",
  "suggested_sell_quantity": 100,
  "suggested_trigger": 92.0,
  "trigger_gap_pct": 3.16,
  "profit_pct": -5.0,
  "is_selectable": true,
  "reasons": [
    "Price is at or below the thesis-break level.",
    "Momentum has weakened from the prior trend."
  ],
  "reason_codes": ["THESIS_BREAK", "WEAKENING_TREND"]
}
```

#### PARTIAL — profit with sideways trend

```json
{
  "candidate_id": "exit-59fd794faec3a4b5",
  "exit_action": "PARTIAL",
  "exit_strategy": "PROFIT_BOOKING",
  "urgency": "MEDIUM",
  "trend": "SIDEWAYS",
  "suggested_sell_quantity": 50,
  "suggested_trigger": 107.0,
  "trigger_gap_pct": 2.73,
  "profit_pct": 10.0,
  "is_selectable": true,
  "reasons": ["Unrealized profit has reached the review threshold."],
  "reason_codes": ["PROFIT_REVIEW_REACHED"]
}
```

#### HOLD_AND_PROTECT — profit with strong trend and light allocation

```json
{
  "candidate_id": "exit-59fd794faec3a4b5",
  "exit_action": "HOLD_AND_PROTECT",
  "exit_strategy": "PROFIT_PROTECTION",
  "urgency": "LOW",
  "trend": "STRONG",
  "suggested_sell_quantity": 0,
  "suggested_trigger": 107.0,
  "trigger_gap_pct": 2.73,
  "profit_pct": 10.0,
  "is_selectable": false,
  "reasons": [
    "No immediate exit is required; protect the position with a trigger.",
    "Unrealized profit has reached the review threshold.",
    "Trend remains strong; capital can stay deployed with protection.",
    "Position is small relative to the approved allocation."
  ],
  "reason_codes": [
    "HOLD_AND_PROTECT",
    "PROFIT_REVIEW_REACHED",
    "STRONG_TREND",
    "LIGHT_ALLOCATION"
  ]
}
```

#### REVIEW — thesis break but sellable quantity unverified

```json
{
  "candidate_id": "exit-59fd794faec3a4b5",
  "exit_action": "REVIEW",
  "exit_strategy": "CAPITAL_PROTECTION",
  "urgency": "CRITICAL",
  "trend": "WEAKENING",
  "suggested_sell_quantity": 0,
  "suggested_trigger": 92.0,
  "trigger_gap_pct": 3.16,
  "profit_pct": -5.0,
  "is_selectable": false,
  "reasons": [
    "Price is at or below the thesis-break level.",
    "Momentum has weakened from the prior trend.",
    "Confirmed sellable quantity could not be verified."
  ],
  "reason_codes": [
    "THESIS_BREAK",
    "WEAKENING_TREND",
    "SELLABLE_QUANTITY_UNVERIFIED"
  ]
}
```

#### NO_ACTION — weak trend, marginal profit, no rule matched

```json
{
  "candidate_id": "exit-59fd794faec3a4b5",
  "exit_action": "NO_ACTION",
  "exit_strategy": "CAPITAL_EFFICIENCY",
  "urgency": "LOW",
  "trend": "WEAKENING",
  "suggested_sell_quantity": 0,
  "suggested_trigger": 100.0,
  "trigger_gap_pct": 2.91,
  "profit_pct": 3.0,
  "is_selectable": false,
  "reasons": [
    "No exit condition is active.",
    "Momentum has weakened from the prior trend."
  ],
  "reason_codes": ["NO_ACTION", "WEAKENING_TREND"]
}
```

> Engine-level samples share the same candidate ID because the stable ID is derived from
> broker connection + exchange + symbol + trading type, which are identical in these
> isolated examples. In a real session, different symbols produce different IDs.

### Orchestrated SWING result (four holdings)

Inputs: INFY over-allocated with profit, TCS thesis break, LT light allocation with
profit, WIPRO deep loss.

```json
{
  "status": "SUCCESS",
  "trading_type": "SWING",
  "broker": "zerodha",
  "broker_connection_id": 11,
  "summary": {
    "total": 4,
    "executable": 2,
    "full_exit": 1,
    "partial_exit": 1,
    "hold_and_protect": 1,
    "review": 1,
    "no_action": 0,
    "critical": 2,
    "high": 1,
    "medium": 0,
    "low": 1,
    "estimated_proceeds": 10250.0
  },
  "data_quality": "PARTIAL",
  "candidates": [
    {
      "symbol": "TCS",
      "exit_action": "FULL",
      "exit_strategy": "CAPITAL_PROTECTION",
      "urgency": "CRITICAL",
      "trend": "STRONG",
      "qty": 50,
      "trigger": 93.4,
      "selectable": true,
      "reasons": [
        "Price is at or below the thesis-break level.",
        "Trend remains strong; capital can stay deployed with protection.",
        "Position is small relative to the approved allocation.",
        "Holding age has crossed a review interval."
      ]
    },
    {
      "symbol": "INFY",
      "exit_action": "PARTIAL",
      "exit_strategy": "PROFIT_PROTECTION",
      "urgency": "CRITICAL",
      "trend": "STRONG",
      "qty": 50,
      "trigger": 108.27,
      "selectable": true,
      "reasons": [
        "Position is above the approved allocation tolerance.",
        "Unrealized profit has reached the review threshold.",
        "Trend remains strong; capital can stay deployed with protection.",
        "Holding age has crossed a review interval."
      ]
    },
    {
      "symbol": "WIPRO",
      "exit_action": "REVIEW",
      "exit_strategy": "CAPITAL_PROTECTION",
      "urgency": "HIGH",
      "trend": "STRONG",
      "qty": 0,
      "trigger": 78.5,
      "selectable": false,
      "reasons": [
        "Unrealized loss is deep enough to require manual review.",
        "Trend remains strong; capital can stay deployed with protection."
      ]
    },
    {
      "symbol": "LT",
      "exit_action": "HOLD_AND_PROTECT",
      "exit_strategy": "PROFIT_PROTECTION",
      "urgency": "LOW",
      "trend": "STRONG",
      "qty": 0,
      "trigger": 108.27,
      "selectable": false,
      "reasons": [
        "No immediate exit is required; protect the position with a trigger.",
        "Unrealized profit has reached the review threshold.",
        "Trend remains strong; capital can stay deployed with protection.",
        "Position is small relative to the approved allocation."
      ]
    }
  ]
}
```

### LONG and DAY

```json
{
  "status": "NOT_EVALUATED",
  "trading_type": "LONG",
  "candidates": [],
  "message": "LONG exit evaluation is not implemented in Phase 1. Select SWING to evaluate exit candidates."
}
```

```json
{
  "status": "NOT_EVALUATED",
  "trading_type": "DAY",
  "candidates": [],
  "message": "DAY exit evaluation is not implemented in Phase 1. Select SWING to evaluate exit candidates."
}
```

---

## 10. Limitations

- **No UI.** Exit candidates are backend-only in Phase 1.
- **No order placement.** The engine never places, modifies, or cancels SELL orders or
  GTTs. Turning a suggestion into an action is deliberately Phase 2.
- **LONG and DAY are not evaluated.** They return `NOT_EVALUATED` with no candidates.
- **Data quality depends on persisted trade history.** Without matching trade history,
  holding age and DA context become unavailable; recommendations can still be produced but
  may be `REVIEW` or non-selectable.
- **Thesis break requires an approved entry strategy snapshot.** If no
  `thesis_break_price` was persisted, the thesis rule cannot fire.
- **DA is inferred from trade history** (≥ 2 BUY trades). There is no explicit DA strategy
  tag in the input.
- **OHLCV is required.** Fewer than 50 valid candles yields `UNKNOWN` trend and usually a
  `REVIEW`.
- **CMP prefers the holding’s `last_price`.** The CMP manager is a fallback. Freshness is
  represented by `holdings_fresh` / `cmp_fresh`, not by a timestamp-based staleness check.
- **Support/resistance are simple 20-session levels** derived from prior candles, not a
  full market-structure model.
- **No explicit protective-trigger dedupe against existing GTTs beyond quantity and
  highest trigger reporting.** The suggested trigger may differ from an existing GTT; the
  existing trigger is reported in metrics but not reused.
- **Tick size is only applied when configured** via `EXIT_TICK_SIZE`; otherwise triggers are
  rounded to 2 decimals.
- **Estimated proceeds are gross** and do not include brokerage, STT, GST, stamp duty, or
  slippage.
- **Candidate IDs are stable per account + symbol + trading type**, not globally unique per
  generation run. This is intentional for future acknowledgement/re-evaluation.
- **Order-state reads are one snapshot per run**; concurrent order changes after the read
  are not reflected until the next generation.

---

## 11. Phase 2 readiness

Phase 1 provides the stable backend contract Phase 2 needs:

- deterministic, explainable recommendations with reason codes and supporting metrics;
- stable candidate IDs suitable for acknowledgement and audit trails;
- explicit selectability and data-quality gating;
- read-only order-state awareness (sellable quantity, reservations, existing triggers);
- authenticated, session-scoped, broker-scoped APIs and `JobRunner` integration;
- no coupling to BUY candidates, MLE/DA evaluation, holdings, GTT management, or
  `PlacementGuard`.

Recommended Phase 2 entry points:

1. **Exit Candidates UI** — read-only list with action, urgency, reasons, quantity,
   trigger, and data-quality badges.
2. **SELL placement** — behind explicit user confirmation, `require_trading_enabled`, and
   `PlacementGuard`, re-checking live sellable quantity and order state immediately before
   placement.
3. **GTT creation** — for `HOLD_AND_PROTECT`, with confirm-token flow consistent with
   existing GTT management.
4. **Acknowledgement / dismissal** — persist per-candidate state using stable candidate
   IDs.
5. **Re-evaluation triggers** — after holdings, prices, GTTs, or orders change; reuse the
   existing job infrastructure.
6. **LONG and DAY strategies** — add separate evaluators behind the existing
   `NOT_EVALUATED` boundary rather than overloading SWING rules.
7. **Staleness timestamps** — replace boolean freshness flags with source timestamps and
   explicit thresholds.
