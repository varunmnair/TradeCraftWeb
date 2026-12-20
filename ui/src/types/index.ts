export interface AuthUser {
  id: number;
  tenant_id: number;
  email: string;
  role: string;
  first_name?: string;
  last_name?: string;
  is_premium?: boolean;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: AuthUser;
}

export interface MeResponse extends AuthUser {
  broker_connections: BrokerConnectionSummary[];
}

export interface BrokerConnectionSummary {
  id: number;
  broker_name: string;
  broker_user_id: string | null;
  created_at: string | null;
  token_updated_at: string | null;
}

export interface RegisterRequest {
  email: string;
  password: string;
  first_name?: string;
  last_name?: string;
  phone?: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface BrokerConnectionResponse {
  id: number;
  tenant_id: number;
  user_id: number;
  broker_name: string;
  created_at: string;
}

export interface BrokerConnectionCreate {
  broker_name: string;
  tokens: Record<string, unknown>;
  metadata: Record<string, unknown>;
  user_id?: number;
}

export interface ActiveConnectionResponse {
  broker_connection_id: number | null;
  broker_name: string | null;
  broker_user_id: string | null;
}

export interface ActiveConnectionSetRequest {
  broker_connection_id: number;
}

export interface SessionResponse {
  session_id: string;
  user_id: string;
  broker: string;
  expires_at?: string;
  tenant_id?: number;
}

export interface SessionStartRequest {
  session_user_id?: string;
  broker_name?: string;
  broker_config?: Record<string, string>;
  broker_connection_id?: number;
  market_data_connection_id?: number;
  warm_start?: boolean;
}

export type SessionReadiness =
  | 'CONNECTED'
  | 'INITIALIZING'
  | 'LOADING'
  | 'READY'
  | 'ERROR';

export interface BrokerAccountStatus {
  connection_id: number;
  broker_name: string;
  broker_user_id?: string | null;
  token_status: string;
  expires_at?: string | null;
}

export interface BrokerSessionBootstrapRequest {
  broker_name?: string | null;
  broker_connection_id?: number | null;
  warm_start?: boolean;
}

export interface BrokerSessionBootstrapResponse {
  status: SessionReadiness;
  broker_connected: boolean;
  requires_selection: boolean;
  broker_name?: string | null;
  connection_id?: number | null;
  broker_user_id?: string | null;
  session_id?: string | null;
  session?: SessionResponse | null;
  candidates: BrokerAccountStatus[];
  message?: string | null;
  data_status?: string;
}

export interface JobStatus {
  id: number;
  session_id: string;
  job_type: string;
  status: string;
  progress: number;
  log?: string;
  created_at: string;
  updated_at: string;
}

export interface JobStatusResponse {
  job: JobStatus;
}

export interface JobListResponse {
  jobs: JobStatus[];
}

export interface JobQueuedResponse {
  job_id: number;
  idempotency_key?: string;
  replayed?: boolean;
}

export interface HoldingsLatestResponse {
  items: Record<string, unknown>[];
}

export interface HoldingsAnalyzeRequest {
  session_id: string;
  filters?: Record<string, unknown>;
  sort_by?: string;
}

export interface OrderHistoryStatus {
  available: boolean;
  trade_count: number;
  symbol_count: number;
  fetched_at: string | null;
  source: string | null;
  date_from: string | null;
  date_to: string | null;
  skipped_symbols?: string[];
  errors?: string[];
  /** Phase 2 structured import results, populated by upload/fetch. */
  broker_account?: string | null;
  imported_at?: string | null;
  records_received?: number | null;
  records_valid?: number | null;
  records_inserted?: number | null;
  records_updated?: number | null;
  records_duplicate?: number | null;
  records_rejected?: number | null;
  records_ambiguous?: number | null;
  warnings?: string[];
}

export type ReconciliationStatus =
  | 'MATCHED'
  | 'MISMATCHED'
  | 'MISSING'
  | 'NOT_VERIFIED';

export type ReconciliationReliability =
  | 'VERIFIED'
  | 'NOT_VERIFIED'
  | 'REVIEW_REQUIRED';

export type ReconciliationOverallStatus =
  | 'COMPLETE'
  | 'PARTIAL'
  | 'EMPTY'
  | 'NOT_VERIFIED';

export interface ReconciliationSymbol {
  symbol: string;
  exchange: string;
  holding_quantity: number;
  settled_quantity: number;
  t1_quantity: number;
  historical_net_quantity: number;
  quantity_difference: number;
  trade_count: number;
  status: ReconciliationStatus;
  reason: string | null;
  reliability: ReconciliationReliability | null;
  warnings: string[];
}

export interface TradeHistoryReconciliation {
  session_id: string;
  broker: string;
  broker_account: string | null;
  reconciled_at: string;
  total_holdings: number;
  matched_holdings: number;
  mismatched_holdings: number;
  missing_holdings: number;
  not_verified_holdings: number;
  coverage_pct: number;
  overall_status: ReconciliationOverallStatus;
  reliability: ReconciliationReliability;
  warnings: string[];
  trade_count: number;
  symbols: ReconciliationSymbol[];
  extra_trade_symbols: string[];
}

export type AgeReason = 
  | "order_history_not_fetched"
  | "no_trades_for_symbol"
  | "no_buy_trades"
  | "buy_trades_beyond_400_days"
  | "trade_qty_mismatch"
  | null;

export interface HoldingsRow {
  symbol: string;
  exchange?: string | null;
  quantity: number;
  average_price: number;
  last_price: number | null;
  invested: number;
  profit: number;
  profit_pct: number;
  quality: string | null;
  age: number | null;
  age_reason: AgeReason;
  age_trade_qty?: number | null;
  age_holding_qty?: number | null;
  profit_per_day: number | null;
  weighted_roi: number | null;
  wroi_trend?: string;
  exit_score?: number | null;
  exit_action?: string | null;
  ema_score?: number | null;
  volume_score?: number | null;
  wroi_score?: number | null;
  thesis_broken?: boolean;
  thesis_break_price?: number | null;
  thesis_break_pct?: number | null;
  /** Display metadata mapped from the account-scoped reconciliation response. */
  history_status?: ReconciliationStatus | null;
  history_reason?: string | null;
  history_reliability?: ReconciliationReliability | null;
  history_warnings?: string[];
  history_quantity_difference?: number | null;
  history_trade_count?: number | null;
}

export interface WroiScore {
  exit_score: number | null;
  exit_action: string | null;
  ema_score: number | null;
  volume_score: number | null;
  wroi_score: number | null;
  wroi_trend: string;
}

export interface HoldingsResponse {
  session_id: string;
  broker: string;
  broker_user_id: string;
  holdings: HoldingsRow[];
  order_history: OrderHistoryStatus;
}

export interface Trade {
  symbol: string;
  trade_date: string | null;
  side: string;
  quantity: number;
  price: number;
  trade_id: string | null;
  source: string;
  isin?: string | null;
  exchange?: string | null;
  segment?: string | null;
  series?: string | null;
  order_id?: string | null;
  order_execution_time?: string | null;
  /** Phase 2 ownership/identity metadata returned by the account-scoped API. */
  broker_account?: string | null;
  execution_identity?: string | null;
  identity_confidence?: string | null;
  ownership_status?: string | null;
}

export interface TradesListResponse {
  trades: Trade[];
  total_count: number;
  symbol: string | null;
}

export interface PlanLatestResponse {
  strategy_type: 'multi_level' | 'dynamic_averaging';
  plan: Record<string, unknown>[];
  skipped: { symbol?: string; Symbol?: string; skip_reason?: string; reason?: string; [key: string]: unknown }[];
}

export interface PlanGenerateRequest {
  session_id: string;
  apply_risk?: boolean;
}

export interface RiskApplyRequest {
  session_id: string;
  plan: Record<string, unknown>[];
}

export interface GTTOrder {
  id?: number;
  [key: string]: unknown;
}

export interface GTTOrdersResponse {
  orders: GTTOrder[];
}

export interface GTTPreviewRequest {
  session_id: string;
  plan: Record<string, unknown>[];
}

export interface GTTConfirmRequest {
  session_id: string;
  plan: Record<string, unknown>[];
  idempotency_key?: string;
}

export interface GTTApplyRequest {
  session_id: string;
  plan: Record<string, unknown>[];
  confirmation_token: string;
  idempotency_key?: string;
}

export interface GTTConfirmResponse {
  token: string;
  expires_at: string;
}

export interface BrokerConnectResponse {
  authorize_url: string;
  state: string;
  connection_id: number;
}

export interface ConnectionStatus {
  connection_id: number;
  user_id: number;
  connected: boolean;
  broker_user_id: string | null;
  token_updated_at: string | null;
  expires_at: string | null;
  token_status: 'valid' | 'expired' | 'missing';
}

export interface BrokerStatusResponse {
  connections: ConnectionStatus[];
}

export interface UpstoxConnectionStatus extends ConnectionStatus {}

export interface UpstoxStatusResponse extends BrokerStatusResponse {}

export interface ZerodhaConnectResponse {
  authorize_url: string;
  state: string;
  connection_id: number;
}

export interface ZerodhaConnectionStatus extends ConnectionStatus {}

export interface ZerodhaStatusResponse {
  connections: ZerodhaConnectionStatus[];
}

export interface ServiceError {
  error_code: string;
  message: string;
  context: Record<string, unknown>;
  retryable: boolean;
}

export interface EntryLevelType {
  id?: number;
  level_no: number;
  price: number;
  is_active: boolean;
}

export interface EntryStrategySummary {
  symbol: string;
  allocated: number | null;
  quality: string | null;
  exchange: string | null;
  entry1: number | null;
  entry2: number | null;
  entry3: number | null;
  da_enabled: boolean;
  da_legs: number | null;
  da_e1_buyback: number | null;
  da_e2_buyback: number | null;
  da_e3_buyback: number | null;
  da_trigger_offset: number | null;
  levels_count: number;
  created_at: string;
  updated_at: string;
  swing_eligible: boolean | null;
  swing_avg_volume: number | null;
  swing_atr_percent: number | null;
  swing_range_percent: number | null;
  swing_reasons: string[] | null;
  thesis_break_price: number | null;
  review_status: string | null;
  last_evaluated_at: string | null;
  last_entry_revision_at: string | null;
  opportunity_state?: string;
  activated_at?: string | null;
  banked_at?: string | null;
  last_reviewed_at?: string | null;
  state_changed_at?: string | null;
  state_reason?: string | null;
  is_holding: boolean;
  holding_entry_level: string | null;
  review_due?: boolean;
  review_age_days?: number | null;
}

export interface EntryStrategyFull {
  id: number;
  symbol: string;
  allocated: number | null;
  quality: string | null;
  exchange: string | null;
  dynamic_averaging_enabled: boolean;
  averaging_rules_json: string | null;
  averaging_rules_summary: string | null;
  levels: EntryLevelType[];
  created_at: string;
  updated_at: string;
  swing_eligible: boolean | null;
  swing_avg_volume?: number | null;
  swing_atr_percent?: number | null;
  swing_range_percent?: number | null;
  swing_reasons?: string[] | null;
  thesis_break_price: number | null;
  review_status: string | null;
  last_evaluated_at: string | null;
  last_entry_revision_at: string | null;
  opportunity_state?: string;
  activated_at?: string | null;
  banked_at?: string | null;
  last_reviewed_at?: string | null;
  state_changed_at?: string | null;
  state_reason?: string | null;
  da_eligible: boolean | null;
  da_status: string | null;
  da_last_evaluated_at: string | null;
  da_confidence_score: number | null;
  da_notes: string | null;
  override_da_enabled: boolean | null;
  override_da_qty_pct: number | null;
  override_sell_offset: number | null;
  override_buyback_price: number | null;
  override_sell_price: number | null;
}

export interface EntryStrategyListResponse {
  strategies: EntryStrategySummary[];
}

export interface InlineUpdateFields {
  allocated?: number | null;
  entry1?: number | null;
  entry2?: number | null;
  entry3?: number | null;
}

export interface InlineUpdateResponse {
  symbol: string;
  updated_fields: string[];
  updated_at: string;
}

export type CellStatus = 'idle' | 'saving' | 'saved' | 'error';

export interface EntryStrategyUploadResponse {
  symbols_processed: number;
  created_count: number;
  updated_count: number;
  errors: Array<{ row?: number; error: string }>;
  updated_at: string;
}

export interface SuggestedRevision {
  level_no: number;
  original_price: number;
  suggested_price: number;
  rationale: string;
}

export interface SuggestRevisionResponse {
  symbol: string;
  cmp_price: number | null;
  revised_levels: SuggestedRevision[];
  swing_eligible: boolean | null;
  review_status: string | null;
  thesis_break_price: number | null;
  revision_reason: string | null;
  style: string | null;
}

export interface ApplyRevisionItem {
  level_no: number;
  new_price: number;
}

export interface ApplyRevisionRequest {
  levels: ApplyRevisionItem[];
  thesis_break_price?: number | null;
}

export interface ApplyRevisionResponse {
  symbol: string;
  updated_levels: number[];
  updated_at: string;
}

export interface BulkSuggestRevisionItem {
  symbol: string;
  cmp_price: number | null;
  revised_levels: SuggestedRevision[];
  swing_eligible: boolean | null;
  review_status: string | null;
  thesis_break_price: number | null;
  revision_reason: string | null;
  style: string | null;
}

export interface BulkSuggestRevisionResponse {
  suggestions: BulkSuggestRevisionItem[];
}

export interface BulkApplyRevisionItem {
  symbol: string;
  levels: ApplyRevisionItem[];
  thesis_break_price?: number | null;
}

export interface BulkApplyRevisionResult {
  symbol: string;
  success: boolean;
  updated_levels: number[];
  updated_at: string | null;
  error: string | null;
}

export interface BulkApplyRevisionResponse {
  results: BulkApplyRevisionResult[];
  total_updated: number;
  total_failed: number;
}

export interface UploadHistoryItem {
  id: number;
  filename: string;
  symbols: string[];
  created_at: string;
}

export interface UploadHistoryResponse {
  uploads: UploadHistoryItem[];
}

export interface VersionItem {
  id: number;
  version_no: number;
  action: string;
  levels: EntryLevelType[];
  changes_summary: string | null;
  created_at: string;
}

export interface VersionListResponse {
  versions: VersionItem[];
}

export interface RestoreVersionResponse {
  symbol: string;
  restored_to_version: number;
  updated_at: string;
}

export interface LifecycleTransitionResult {
  symbol: string;
  success: boolean;
  previous_state?: string | null;
  new_state?: string | null;
  reason_code?: string | null;
  message?: string | null;
  details?: Record<string, unknown> | null;
}

export interface BulkLifecycleResponse {
  results: LifecycleTransitionResult[];
  total_success: number;
  total_failed: number;
}

export interface ActivateStrategyRequest {
  trading_type: 'SWING' | 'LONG' | 'DAY';
  approve_entry_levels: boolean;
  reason?: string;
  review_notes?: string;
}

export interface BulkActivateItem extends ActivateStrategyRequest {
  symbol: string;
}

export interface EvaluateStrategyResponse {
  symbol: string;
  review_status: string;
  swing_eligible: boolean | null;
  swing_avg_volume: number | null;
  swing_atr_percent: number | null;
  swing_range_percent: number | null;
  swing_reasons: string[] | null;
  thesis_break_price: number | null;
  last_evaluated_at: string | null;
  reason: string | null;
}

export interface DAEvalResult {
  symbol: string;
  da_eligible: boolean;
  da_status: string | null;
  da_confidence_score: number | null;
  da_confidence_label: string | null;
  da_last_evaluated_at: string | null;
  da_notes: string | null;
  recommended_sell_trigger: number | null;
  recommended_sell_limit: number | null;
  recommended_buyback_price: number | null;
  recommended_da_qty: number;
  recommended_da_qty_pct: number;
  expected_sell_value: number | null;
  expected_buyback_value: number | null;
  expected_charges: number | null;
  expected_net_profit: number | null;
  position_risk_score: number | null;
  range_high: number | null;
  range_low: number | null;
  range_width: number | null;
  range_pct: number | null;
}

export interface DABulkEvalResponse {
  session_id: string;
  results: DAEvalResult[];
}

export interface DAOverrideRequest {
  override_da_enabled?: boolean | null;
  override_da_qty_pct?: number | null;
  override_sell_offset?: number | null;
  override_buyback_price?: number | null;
  override_sell_price?: number | null;
}

export interface DAConfig {
  minimum_da_net_profit: number;
  default_sell_offset: number;
  minimum_volume_threshold: number;
  da_range_analysis_days: number;
  high_confidence_qty_pct: number;
  medium_confidence_qty_pct: number;
  low_confidence_qty_pct: number;
  no_recommendation_min_score: number;
  confidence_high_threshold: number;
  confidence_medium_threshold: number;
  confidence_low_threshold: number;
}

// ── Entry Candidate Pipeline ──────────────────────────────────────────────────

export type StrategyType = 'MULTI_LEVEL' | 'DYNAMIC_AVERAGING' | 'SIP';
export type CandidateStatus = 'READY' | 'WARNING' | 'REVIEW' | 'SKIPPED';

export interface NormalizedCandidate {
  symbol: string;
  exchange: string | null;
  strategy_type: StrategyType;
  side: string;
  status: CandidateStatus;
  status_severity: number;
  signal: string | null;
  cmp: number | null;
  order_price: number | null;
  trigger_price: number | null;
  qty: number;
  amount: number;
  allocation: number | null;
  current_holding_qty: number;
  current_holding_value: number;
  allocation_used_percent: number;
  level_or_leg: string;
  strategy_reference: string | null;
  reason_code: string | null;
  reason_message: string | null;
  suggested_action: string | null;
  is_selectable: boolean;
  created_at: string | null;
  additional_details: Record<string, unknown>;
}

export interface SkippedCandidate {
  symbol: string;
  exchange: string | null;
  strategy_type: StrategyType;
  cmp: number | null;
  level_or_leg: string | null;
  reason_code: string;
  reason_message: string;
  suggested_action: string;
  technical_details: string | null;
}

export interface CandidateSummary {
  total: number;
  ready: number;
  warning: number;
  review: number;
  skipped: number;
  capital_required: number;
}

export interface CandidateGenerateResponse {
  strategy_type: string;
  candidates: NormalizedCandidate[];
  skipped: SkippedCandidate[];
  summary: CandidateSummary;
  generated_at: string | null;
}

export interface CandidateGenerateRequest {
  apply_risk_management?: boolean;
}

export interface PlaceOrderResult {
  symbol: string;
  strategy_type: string;
  qty: number;
  order_price: number | null;
  trigger_price: number | null;
  amount: number;
  status: string;
  remarks: string;
  order_id?: string | null;
  broker?: string | null;
  broker_connection_id?: number | null;
}

export interface CandidatePlaceResponse {
  placed: number;
  skipped: number;
  errors: string[];
  results: PlaceOrderResult[];
  uncertain?: number;
  idempotency_key?: string | null;
  replayed?: boolean;
}

// ── Swing Exit Candidates (Phase 1 API) ─────────────────────────────────────

export type ExitTradingType = 'SWING' | 'LONG' | 'DAY';
export type ExitTrend =
  | 'STRONG'
  | 'WEAKENING_UPTREND'
  | 'WEAKENING'
  | 'SIDEWAYS'
  | 'MIXED'
  | 'FALLING'
  | 'POTENTIAL_RECOVERY'
  | 'UNKNOWN';
export type ExitStrategy =
  | 'CAPITAL_PROTECTION'
  | 'PROFIT_BOOKING'
  | 'PROFIT_PROTECTION'
  | 'CAPITAL_RECOVERY'
  | 'CAPITAL_EFFICIENCY';
export type ExitAction = 'FULL' | 'PARTIAL' | 'HOLD_AND_PROTECT' | 'REVIEW' | 'NO_ACTION';
export type ExitUrgency = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
export type ExitDataQuality = 'COMPLETE' | 'PARTIAL' | 'UNAVAILABLE';

export interface ExitTrendMetrics {
  candles_available?: number | null;
  required_candles?: number | null;
  current_close?: number | null;
  ema_fast?: number | null;
  ema_slow?: number | null;
  ema_fast_slope_pct?: number | null;
  ema_slow_slope_pct?: number | null;
  atr?: number | null;
  atr_pct?: number | null;
  recent_high?: number | null;
  recent_low?: number | null;
  support?: number | null;
  resistance?: number | null;
  range_pct?: number | null;
  price_distance_from_ema_fast_pct?: number | null;
  volume_ratio?: number | null;
  classification_reason?: string | null;
  [key: string]: unknown;
}

export interface ExitSupportingMetrics {
  quantity?: number | null;
  average_price?: number | null;
  holding_cost_basis?: number | null;
  allocation?: number | null;
  allocation_band?: string | null;
  sellable_quantity?: number | null;
  sellable_quantity_verified?: boolean | null;
  reserved_sell_quantity?: number | null;
  available_sell_quantity?: number | null;
  existing_sell_trigger?: number | null;
  holding_age_reliable?: boolean | null;
  holding_age_reason?: string | null;
  age_review_intervals?: number | null;
  trend_metrics?: ExitTrendMetrics | null;
  trigger_calculation?: Record<string, unknown> | null;
  da?: Record<string, unknown> | null;
  data_quality_details?: Record<string, unknown> | null;
  sell_order_state?: Record<string, unknown> | null;
  reason_codes?: string[];
  candles_available?: number | null;
  [key: string]: unknown;
}

export interface ExitCandidate {
  candidate_id: string;
  symbol: string;
  exchange: string | null;
  broker_connection_id: number | null;
  trading_type: string;
  profit_pct: number | null;
  holding_age_days: number | null;
  allocation_utilization_pct: number | null;
  trend: ExitTrend;
  exit_strategy: ExitStrategy;
  exit_action: ExitAction;
  urgency: ExitUrgency;
  suggested_sell_quantity: number;
  cmp: number | null;
  suggested_trigger: number | null;
  trigger_gap_pct: number | null;
  trigger_method?: string | null;
  trigger_reason?: string | null;
  trigger_warnings?: string[];
  decision_trace?: Record<string, unknown> | null;
  estimated_proceeds: number;
  is_selectable: boolean;
  reasons: string[];
  supporting_metrics: ExitSupportingMetrics;
  data_quality: ExitDataQuality;
  evaluated_at: string;
}

export interface ExitCandidateSummary {
  total: number;
  executable: number;
  full_exit: number;
  partial_exit: number;
  hold_and_protect: number;
  review: number;
  no_action: number;
  critical: number;
  high: number;
  medium: number;
  low: number;
  estimated_proceeds: number;
}

export interface ExitCandidateResult {
  session_id: string | null;
  broker: string | null;
  broker_connection_id: number | null;
  trading_type: string;
  status: string;
  candidates: ExitCandidate[];
  summary: ExitCandidateSummary;
  data_quality: ExitDataQuality | null;
  evaluated_at: string;
  message: string | null;
}

export interface ExitCandidateGenerateRequest {
  session_id: string;
  trading_type: ExitTradingType;
  broker_connection_id?: number | null;
}

export interface ExitCandidateGenerateResponse {
  job_id: number;
  session_id: string;
  trading_type: ExitTradingType;
}

export interface ExitSellPlaceOrderRequest {
  candidate_id: string;
  quantity: number;
  trigger_price: number;
  limit_price?: number | null;
}

export interface ExitSellPlaceRequest {
  session_id: string;
  trading_type: ExitTradingType;
  broker_connection_id?: number | null;
  evaluated_at: string;
  orders: ExitSellPlaceOrderRequest[];
  idempotency_key?: string;
}

export interface ExitSellPlaceOrderResult {
  candidate_id: string | null;
  symbol: string;
  exchange: string | null;
  quantity: number;
  trigger_price: number;
  limit_price: number | null;
  cmp: number | null;
  estimated_proceeds: number | null;
  status: string;
  broker_order_id: string | null;
  message: string | null;
}

export interface ExitSellPlaceResponse {
  session_id: string;
  trading_type: ExitTradingType;
  evaluated_at: string | null;
  results: ExitSellPlaceOrderResult[];
  replayed: boolean;
  placement_status: string | null;
}

// ── SELL GTT Protection / Revision (Phase 4) ─────────────────────────────────

export type ExitProtectionStatus =
  | 'PROTECTED'
  | 'REVISION_AVAILABLE'
  | 'UNPROTECTED'
  | 'STATUS_UNKNOWN';

export type ExitRevisionMode = 'in_place' | 'cancel_replace' | 'unsupported';

export interface ExitSellProtectionRow {
  gtt_id: string | null;
  symbol: string;
  exchange: string | null;
  broker: string | null;
  quantity: number;
  cmp: number | null;
  current_trigger: number | null;
  trigger_gap_pct: number | null;
  suggested_trigger: number | null;
  suggested_gap_pct: number | null;
  suggested_limit_price: number | null;
  improvement_pct: number | null;
  atr: number | null;
  order_price: number | null;
  protection_status: ExitProtectionStatus;
  protected_quantity: number;
  holding_quantity: number;
  unprotected_quantity: number;
  sellable_quantity: number | null;
  revision_available: boolean;
  revision_mode: ExitRevisionMode;
  revision_reason: string | null;
  revision_reason_code: string | null;
  requires_explicit_approval: boolean;
  broker_status: string | null;
  last_revised_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ExitSellProtectionResponse {
  session_id: string;
  broker: string | null;
  broker_connection_id: number | null;
  generated_at: string;
  rows: ExitSellProtectionRow[];
  warnings: string[];
  data_quality: 'COMPLETE' | 'PARTIAL' | 'UNAVAILABLE';
}

export interface ExitRevisionReviewRequest {
  session_id: string;
  broker_connection_id?: number | null;
  gtt_id: string;
  proposed_trigger?: number | null;
  proposed_limit_price?: number | null;
  allow_cancel_replace?: boolean;
}

export interface ExitRevisionProposal {
  gtt_id: string | null;
  symbol: string;
  exchange: string | null;
  broker: string | null;
  quantity: number;
  cmp: number | null;
  current_trigger: number | null;
  current_limit_price: number | null;
  proposed_trigger: number | null;
  proposed_limit_price: number | null;
  suggested_trigger: number | null;
  atr: number | null;
  current_gap_pct: number | null;
  proposed_gap_pct: number | null;
  improvement_pct: number | null;
  tick_size: number | null;
  revision_mode: ExitRevisionMode;
  requires_explicit_approval: boolean;
  last_revised_at: string | null;
  holding_quantity: number;
  sellable_quantity: number | null;
  protected_quantity: number;
  unprotected_quantity: number;
  protection_status: ExitProtectionStatus;
}

export interface ExitRevisionReviewResponse {
  status: 'READY' | 'BLOCKED' | 'UNSUPPORTED' | 'STATUS_UNKNOWN' | string;
  proposal: ExitRevisionProposal;
  reasons: string[];
  reason_codes: string[];
}

export interface ExitRevisionConfirmRequest extends ExitRevisionReviewRequest {
  idempotency_key?: string;
}

export interface ExitRevisionConfirmResponse {
  status: 'SUCCESS' | 'FAILED' | 'UNCERTAIN' | 'UNSUPPORTED' | string;
  symbol: string;
  exchange: string | null;
  broker: string | null;
  gtt_id: string | null;
  quantity: number;
  cmp: number | null;
  previous_trigger: number | null;
  requested_trigger: number | null;
  confirmed_trigger: number | null;
  confirmed_quantity: number | null;
  previous_limit_price: number | null;
  requested_limit_price: number | null;
  suggested_trigger: number | null;
  atr: number | null;
  revision_mode: ExitRevisionMode;
  broker_order_id: string | null;
  broker_status: string | null;
  protection_status: ExitProtectionStatus;
  protection_lost: boolean;
  cancellation_status: string | null;
  replacement_status: string | null;
  cancelled_gtt_id: string | null;
  replacement_gtt_id: string | null;
  message: string;
  replayed: boolean;
  placement_status: string | null;
}

// ── UI Configuration (Phase 3) ──────────────────────────────────────────────

export type UiDensity = 'compact' | 'comfortable';
export type UiSortDirection = 'asc' | 'desc';

export interface UiConfigSort {
  field: string;
  direction: UiSortDirection;
}

export interface UiConfigColumn {
  id: string;
  label?: string;
  dataType?: 'text' | 'number' | 'date' | 'boolean' | 'categorical';
  visible: boolean;
  sortable: boolean;
  filterable: boolean;
  sortableSupported?: boolean;
  filterableSupported?: boolean;
  position: number;
  required?: boolean;
  mobilePrimary?: boolean;
  mobileDetail?: boolean;
  width?: number;
}

export interface UiPageConfig {
  pageId: string;
  searchEnabled: boolean;
  searchField?: string | null;
  defaultPageSize: number;
  allowedPageSizes: number[];
  density: UiDensity;
  selectionEnabled: boolean;
  defaultSort?: UiConfigSort | null;
  mobilePrimaryFields: string[];
  mobileDetailFields: string[];
  columns: UiConfigColumn[];
  _meta?: {
    source: 'default' | 'saved';
    schemaVersion: number;
    updatedAt: string | null;
    updatedBy: number | null;
  };
}

export interface UiConfigPageSummary {
  page_id: string;
  config_id?: string;
  label: string;
  page_group_id?: string;
  page_label?: string;
  tab_id?: string | null;
  tab_label?: string | null;
  table_id?: string;
  table_label?: string;
  search_supported: boolean;
  selection_supported: boolean;
  column_count: number;
}

export interface UiConfigPagesResponse {
  pages: UiConfigPageSummary[];
}

export interface UiPageConfigUpdatePayload {
  pageId?: string;
  searchEnabled?: boolean;
  searchField?: string | null;
  defaultPageSize?: number;
  allowedPageSizes?: number[];
  density?: UiDensity;
  selectionEnabled?: boolean;
  defaultSort?: UiConfigSort | null;
  mobilePrimaryFields?: string[];
  mobileDetailFields?: string[];
  columns?: Array<{
    id: string;
    visible?: boolean;
    sortable?: boolean;
    filterable?: boolean;
    position?: number;
  }>;
}

export interface UserTradingSettings {
  trading_capital: number | string;
  safety_reserve_pct: number | string;
  active_opportunity_review_days: number;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface TradingSuitabilityItem {
  symbol: string;
  exchange: string;
  trading_type: 'SWING' | 'LONG' | 'DAY' | string;
  suitability_status: 'SUITABLE' | 'NOT_SUITABLE' | 'REVIEW_REQUIRED' | 'NOT_EVALUATED' | string;
  evaluation_score?: number | null;
  reasons: string[];
  evaluated_at?: string | null;
}

export interface TradingSuitabilityListResponse {
  symbol: string;
  exchange: string;
  results: TradingSuitabilityItem[];
}


export type CapitalDataQuality = 'COMPLETE' | 'PARTIAL' | 'UNAVAILABLE';

export interface CapitalSummary {
  trading_capital: number | string;
  safety_reserve_pct: number | string;
  deployment_limit: number | string;
  holdings_invested: number | string;
  outstanding_buy_commitment: number | string;
  committed_capital: number | string;
  raw_headroom: number | string;
  deployment_headroom: number | string;
  data_quality: CapitalDataQuality;
  warnings: string[];
  missing_sources: string[];
  calculated_at: string;
  broker_connection_id?: number | null;
  broker_name?: string | null;
  breakdown?: Record<string, unknown>;
}

export type OpportunityScoreStatus = 'COMPLETE' | 'PARTIAL' | 'UNAVAILABLE';
export type EntryReadinessStatus = 'READY' | 'WATCH' | 'NOT_READY' | 'NOT_EVALUATED' | 'UNAVAILABLE';

export interface OpportunityComponentScores {
  trend_reversal?: number | null;
  entry_attractiveness?: number | null;
  swing_suitability?: number | null;
  investment_quality?: number | null;
}

export interface OpportunityEvaluation {
  symbol: string;
  exchange?: string | null;
  trading_type: string;
  opportunity_state?: string | null;
  opportunity_score?: number | null;
  score_status: OpportunityScoreStatus;
  entry_readiness: EntryReadinessStatus;
  component_scores: OpportunityComponentScores;
  quality_tier?: string | null;
  swing_suitability?: Record<string, unknown> | null;
  entry_levels_revision_required: boolean;
  reasons: string[];
  missing_inputs: string[];
  evaluated_at?: string | null;
  activation_review_required?: boolean;
  technical_screening_passed?: boolean;
  blocking_reasons?: string[];
}

export interface OpportunityBulkEvaluateRequest {
  symbols: string[];
  trading_type?: string;
}

export interface OpportunityBulkEvaluateResponse {
  results: OpportunityEvaluation[];
}

export interface OpportunityRankingResponse {
  trading_type: string;
  state: string;
  confirmed: OpportunityEvaluation[];
  provisional: OpportunityEvaluation[];
}
