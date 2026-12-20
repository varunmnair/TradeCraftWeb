import {
  AuthResponse,
  MeResponse,
  RegisterRequest,
  LoginRequest,
  BrokerConnectionResponse,
  BrokerConnectionCreate,
  SessionResponse,
  SessionStartRequest,
  BrokerSessionBootstrapRequest,
  BrokerSessionBootstrapResponse,
  JobStatusResponse,
  JobListResponse,
  JobQueuedResponse,
  HoldingsLatestResponse,
  HoldingsAnalyzeRequest,
  HoldingsRow,
  OrderHistoryStatus,
  PlanLatestResponse,
  PlanGenerateRequest,
  GTTOrdersResponse,
  GTTPreviewRequest,
  GTTConfirmRequest,
  GTTApplyRequest,
  GTTConfirmResponse,
  BrokerConnectResponse,
  BrokerStatusResponse,
  ZerodhaConnectResponse,
  ZerodhaStatusResponse,
  ServiceError,
  EntryStrategyListResponse,
  EntryStrategyFull,
  EntryStrategyUploadResponse,
  InlineUpdateFields,
  InlineUpdateResponse,
  SuggestRevisionResponse,
  ApplyRevisionResponse,
  UploadHistoryResponse,
  VersionListResponse,
  RestoreVersionResponse,
  BulkSuggestRevisionResponse,
  BulkApplyRevisionResponse,
  LifecycleTransitionResult,
  BulkLifecycleResponse,
  ActivateStrategyRequest,
  BulkActivateItem,
  EvaluateStrategyResponse,
  DAEvalResult,
  DABulkEvalResponse,
  DAOverrideRequest,
  DAConfig,
  ActiveConnectionResponse,
  TradesListResponse,
  TradeHistoryReconciliation,
  WroiScore,
  CandidateGenerateRequest,
  CandidateGenerateResponse,
  CandidatePlaceResponse,
  ExitCandidateGenerateRequest,
  ExitCandidateGenerateResponse,
  ExitCandidateResult,
  ExitRevisionConfirmRequest,
  ExitRevisionConfirmResponse,
  ExitRevisionReviewRequest,
  ExitRevisionReviewResponse,
  ExitSellPlaceRequest,
  ExitSellPlaceResponse,
  ExitSellProtectionResponse,
  ExitTradingType,
  UiPageConfig,
  UiConfigPagesResponse,
  UiPageConfigUpdatePayload,
  UserTradingSettings,
  TradingSuitabilityItem,
  TradingSuitabilityListResponse,
  CapitalSummary,
  OpportunityEvaluation,
  OpportunityBulkEvaluateRequest,
  OpportunityBulkEvaluateResponse,
  OpportunityRankingResponse,
} from '../types';
import { getDeviceId } from '../utils/deviceId';
import {
  SESSION_EXPIRED_EVENT,
  SESSION_RESTORE_REQUIRED_EVENT,
} from '../utils/sessionEvents';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

class ApiClient {
  private token: string | null = null;
  private isRefreshing = false;
  private refreshSubscribers: Array<{
    onSuccess: (token: string) => void;
    onFailure: (error: Error) => void;
  }> = [];

  constructor() {
    this.token = sessionStorage.getItem('access_token');
  }

  setToken(token: string | null) {
    this.token = token;
    if (token) {
      sessionStorage.setItem('access_token', token);
    } else {
      sessionStorage.removeItem('access_token');
    }
  }

  getToken(): string | null {
    return this.token;
  }

  private subscribeToRefresh(
    onSuccess: (token: string) => void,
    onFailure: (error: Error) => void
  ) {
    this.refreshSubscribers.push({ onSuccess, onFailure });
  }

  private onTokenRefreshed(token: string) {
    const subscribers = this.refreshSubscribers;
    this.refreshSubscribers = [];
    subscribers.forEach(subscriber => subscriber.onSuccess(token));
  }

  private onRefreshFailed(error: Error) {
    const subscribers = this.refreshSubscribers;
    this.refreshSubscribers = [];
    subscribers.forEach(subscriber => subscriber.onFailure(error));
  }

  private async request<T>(
    endpoint: string,
    options: RequestInit = {},
    retryRefresh = true
  ): Promise<T> {
    const headers: HeadersInit = {
      'Content-Type': 'application/json',
      'X-Device-Id': getDeviceId(),
      ...options.headers,
    };

    if (this.token) {
      (headers as Record<string, string>)['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      ...options,
      headers,
      credentials: 'include',
    });

    if (response.status === 401 && retryRefresh) {
      if (this.isRefreshing) {
        return new Promise<T>((resolve, reject) => {
          this.subscribeToRefresh(
            () => {
              // Third argument is the retry guard; options never carries it.
              this.request<T>(endpoint, options, false).then(resolve).catch(reject);
            },
            error => reject(error)
          );
        });
      }

      this.isRefreshing = true;
      let refreshedToken: string;
      try {
        const refreshResponse = await fetch(`${API_BASE_URL}/auth/refresh`, {
          method: 'POST',
          credentials: 'include',
        });
        if (!refreshResponse.ok) {
          throw new Error('Session expired');
        }
        const data: AuthResponse = await refreshResponse.json();
        refreshedToken = data.access_token;
      } catch (error) {
        const failure = error instanceof Error ? error : new Error('Session expired');
        this.isRefreshing = false;
        this.setToken(null);
        // Settle every queued request; otherwise their promises hang forever.
        this.onRefreshFailed(failure);
        if (window.location.pathname !== '/login') {
          window.location.href = '/login';
        }
        throw failure;
      }

      this.setToken(refreshedToken);
      this.isRefreshing = false;
      this.onTokenRefreshed(refreshedToken);
      return this.request<T>(endpoint, options, false);
    }

    if (!response.ok) {
      const error: ServiceError = await response.json().catch(() => ({
        error_code: 'unknown',
        message: 'An unknown error occurred',
        context: {},
        retryable: false,
      }));
      const message = error.message || 'Request failed';
      const code = String(error.error_code || '').toLowerCase();
      const sessionExpired =
        code === 'session_not_found'
        || code === 'session_expired'
        || code === 'invalid_session'
        || /session (not found|expired)/i.test(message);
      const restoreRequired =
        sessionExpired
        || code === 'no_active_connection'
        || code === 'connection_not_found'
        || code === 'session_restoration_required'
        || /no active broker connection|active broker connection not found/i.test(message);

      if (sessionExpired) {
        window.dispatchEvent(
          new CustomEvent(SESSION_EXPIRED_EVENT, { detail: { message } }),
        );
      }
      if (restoreRequired) {
        window.dispatchEvent(
          new CustomEvent(SESSION_RESTORE_REQUIRED_EVENT, {
            detail: { message, code, status: response.status },
          }),
        );
      }

      const errorWithCode = new Error(message) as Error & { code?: string; status?: number };
      errorWithCode.code = code;
      errorWithCode.status = response.status;
      throw errorWithCode;
    }

    if (response.status === 204) {
      return {} as T;
    }

    return response.json();
  }

  async register(data: RegisterRequest): Promise<MeResponse> {
    return this.request<MeResponse>('/auth/register', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async login(data: LoginRequest): Promise<AuthResponse> {
    const response = await this.request<AuthResponse>('/auth/login', {
      method: 'POST',
      body: JSON.stringify(data),
    }, false);
    this.setToken(response.access_token);
    return response;
  }

  async logout(): Promise<void> {
    try {
      await this.request('/auth/logout', { method: 'POST' }, false);
    } finally {
      this.setToken(null);
    }
  }

  async me(): Promise<MeResponse> {
    return this.request<MeResponse>('/auth/me');
  }

  async listBrokerConnections(userId?: number): Promise<BrokerConnectionResponse[]> {
    const params = userId ? `?user_id=${userId}` : '';
    return this.request<BrokerConnectionResponse[]>(`/broker-connections${params}`);
  }

  async createBrokerConnection(data: BrokerConnectionCreate): Promise<BrokerConnectionResponse> {
    return this.request<BrokerConnectionResponse>('/broker-connections', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async connectUpstox(connectionId?: number, flow: 'popup' | 'mobile' = 'popup'): Promise<BrokerConnectResponse> {
    const params = new URLSearchParams({ flow });
    if (connectionId) params.set('connection_id', String(connectionId));
    return this.request<BrokerConnectResponse>(`/brokers/upstox/connect?${params.toString()}`);
  }

  async getUpstoxStatus(connectionId?: number): Promise<BrokerStatusResponse> {
    const params = connectionId ? `?connection_id=${connectionId}` : '';
    return this.request<BrokerStatusResponse>(`/brokers/upstox/status${params}`);
  }

  async connectZerodha(connectionId?: number, flow: 'popup' | 'mobile' = 'popup'): Promise<ZerodhaConnectResponse> {
    const params = new URLSearchParams({ flow });
    if (connectionId) params.set('connection_id', String(connectionId));
    return this.request<ZerodhaConnectResponse>(`/brokers/zerodha/connect?${params.toString()}`);
  }

  async getZerodhaStatus(connectionId?: number): Promise<ZerodhaStatusResponse> {
    const params = connectionId ? `?connection_id=${connectionId}` : '';
    return this.request<ZerodhaStatusResponse>(`/brokers/zerodha/status${params}`);
  }

  async disconnectUpstox(): Promise<{ disconnected: boolean; broker: string }> {
    return this.request<{ disconnected: boolean; broker: string }>('/brokers/upstox/disconnect', {
      method: 'POST',
    });
  }

  async disconnectZerodha(): Promise<{ disconnected: boolean; broker: string }> {
    return this.request<{ disconnected: boolean; broker: string }>('/brokers/zerodha/disconnect', {
      method: 'POST',
    });
  }

  async startSession(data: SessionStartRequest): Promise<SessionResponse> {
    return this.request<SessionResponse>('/session/start', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async bootstrapSession(
    data: BrokerSessionBootstrapRequest = {},
  ): Promise<BrokerSessionBootstrapResponse> {
    return this.request<BrokerSessionBootstrapResponse>('/session/orchestrate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /** Explicitly activate one broker connection on this device. */
  async activateBroker(
    brokerConnectionId: number,
    brokerName?: string,
  ): Promise<BrokerSessionBootstrapResponse> {
    return this.bootstrapSession({
      broker_connection_id: brokerConnectionId,
      ...(brokerName ? { broker_name: brokerName } : {}),
    });
  }

  async getSession(sessionId: string): Promise<SessionResponse> {
    return this.request<SessionResponse>(`/session/${sessionId}`);
  }

  async refreshSession(sessionId: string): Promise<SessionResponse> {
    return this.request<SessionResponse>(`/session/${sessionId}/refresh`, {
      method: 'POST',
    });
  }

  async closeSession(sessionId: string): Promise<{ session_id: string; closed: boolean }> {
    return this.request<{ session_id: string; closed: boolean }>(`/session/${sessionId}`, {
      method: 'DELETE',
    });
  }

  async setActiveConnection(brokerConnectionId: number): Promise<ActiveConnectionResponse> {
    return this.request<ActiveConnectionResponse>('/session/active-connection', {
      method: 'POST',
      body: JSON.stringify({ broker_connection_id: brokerConnectionId }),
    });
  }

  async getActiveConnection(): Promise<ActiveConnectionResponse> {
    return this.request<ActiveConnectionResponse>('/session/active-connection');
  }

  async getJob(jobId: number): Promise<JobStatusResponse> {
    return this.request<JobStatusResponse>(`/jobs/${jobId}`);
  }

  async listJobs(sessionId?: string): Promise<JobListResponse> {
    const params = sessionId ? `?session_id=${sessionId}` : '';
    return this.request<JobListResponse>(`/jobs${params}`);
  }

  async analyzeHoldings(data: HoldingsAnalyzeRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/holdings/analyze', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async computeWroiTrend(sessionId: string): Promise<{ wroi_trends: Record<string, string>; scores: Record<string, WroiScore> }> {
    return this.request<{ wroi_trends: Record<string, string>; scores: Record<string, WroiScore> }>(`/holdings/${sessionId}/wroi-trend`, {
      method: 'POST',
    });
  }

  async getAnalyzedHoldings(sessionId: string): Promise<{ results: any[] }> {
    return this.request<{ results: any[] }>(`/holdings/${sessionId}/analyze`);
  }

  async getHoldingsLatest(sessionId: string): Promise<HoldingsLatestResponse> {
    return this.request<HoldingsLatestResponse>(`/holdings/${sessionId}/latest`);
  }

  async getHoldingsAnalyzeStatus(sessionId: string): Promise<{
    broker: string;
    market_data_ready: boolean;
    trades_ready: boolean;
    ready_to_analyze: boolean;
    blocking_reason: string | null;
    missing: { cmp: string[]; candles: string[]; trades: string[] };
  }> {
    return this.request<{
      broker: string;
      market_data_ready: boolean;
      trades_ready: boolean;
      ready_to_analyze: boolean;
      blocking_reason: string | null;
      missing: { cmp: string[]; candles: string[]; trades: string[] };
    }>(`/holdings/analyze/status?session_id=${sessionId}`);
  }

  async syncUpstoxTrades(days: number = 400): Promise<{ job_id: number }> {
    return this.request<{ job_id: number }>(`/brokers/upstox/trades/sync?days=${days}`, {
      method: 'POST',
    });
  }

  async uploadZerodhaTradebook(file: File): Promise<{
    rows_ingested: number;
    symbols_covered: number;
    errors: string[];
  }> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: HeadersInit = {
      'X-Device-Id': getDeviceId(),
    };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}/brokers/zerodha/tradebook/upload`, {
      method: 'POST',
      headers,
      body: formData,
      credentials: 'include',
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({ message: 'Upload failed' }));
      throw new Error(error.message || 'Upload failed');
    }

    return response.json();
  }

  // New Holdings API (session-scoped)
  async getHoldings(sessionId: string): Promise<{
    session_id: string;
    broker: string;
    broker_user_id: string;
    holdings: HoldingsRow[];
    order_history: OrderHistoryStatus;
  }> {
    return this.request<{
      session_id: string;
      broker: string;
      broker_user_id: string;
      holdings: HoldingsRow[];
      order_history: OrderHistoryStatus;
    }>(`/holdings/${sessionId}`);
  }

  async getOrderHistoryStatus(sessionId: string): Promise<OrderHistoryStatus> {
    return this.request<OrderHistoryStatus>(`/holdings/${sessionId}/order-history`);
  }

  async fetchOrderHistory(sessionId: string, days: number = 100): Promise<OrderHistoryStatus> {
    return this.request<OrderHistoryStatus>(`/holdings/${sessionId}/order-history/fetch`, {
      method: 'POST',
      body: JSON.stringify({ days }),
    });
  }

  async uploadOrderHistory(sessionId: string, file: File): Promise<OrderHistoryStatus> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: HeadersInit = {
      'X-Device-Id': getDeviceId(),
    };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}/holdings/${sessionId}/order-history/upload`, {
      method: 'POST',
      headers,
      body: formData,
      credentials: 'include',
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({ message: 'Upload failed' }));
      throw new Error(error.message || 'Upload failed');
    }

    return response.json();
  }

  async clearOrderHistory(sessionId: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(`/holdings/${sessionId}/order-history`, {
      method: 'DELETE',
    });
  }

  async getTrades(sessionId: string, symbol?: string): Promise<TradesListResponse> {
    const params = symbol ? `?symbol=${encodeURIComponent(symbol)}` : '';
    return this.request<TradesListResponse>(`/holdings/${sessionId}/trades${params}`);
  }

  async getTradeHistoryReconciliation(sessionId: string): Promise<TradeHistoryReconciliation> {
    return this.request<TradeHistoryReconciliation>(`/trade-history/${sessionId}/reconciliation`);
  }

  async generatePlan(data: PlanGenerateRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/plan/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getPlanLatest(sessionId: string): Promise<PlanLatestResponse> {
    return this.request<PlanLatestResponse>(`/plan/${sessionId}/latest`);
  }

  async generateMultiLevelPlan(data: PlanGenerateRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/entries/multi-level/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getMultiLevelPlanLatest(sessionId: string): Promise<PlanLatestResponse> {
    return this.request<PlanLatestResponse>(`/entries/multi-level/${sessionId}/latest`);
  }

  async generateDynamicAvgPlan(sessionId: string): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/dynamic-avg/generate', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId }),
    });
  }

  async getDynamicAvgLatest(sessionId: string): Promise<PlanLatestResponse> {
    return this.request<PlanLatestResponse>(`/dynamic-avg/${sessionId}/latest`);
  }

  async generateDynamicAveragingPlan(data: PlanGenerateRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/entries/dynamic-averaging/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getDynamicAveragingLatest(sessionId: string): Promise<PlanLatestResponse> {
    return this.request<PlanLatestResponse>(`/entries/dynamic-averaging/${sessionId}/latest`);
  }

  async purgeEntriesPlans(sessionId: string, strategyType?: 'multi_level' | 'dynamic_averaging'): Promise<{ purged_count: number; session_id: string }> {
    const params = strategyType ? `?strategy_type=${strategyType}` : '';
    return this.request<{ purged_count: number; session_id: string }>(`/entries/purge?session_id=${sessionId}${params}`, {
      method: 'DELETE',
    });
  }

  async applyRisk(sessionId: string, plan: Record<string, unknown>[]): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/risk/apply', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, plan }),
    });
  }

  async getRiskPlanLatest(sessionId: string): Promise<PlanLatestResponse> {
    return this.request<PlanLatestResponse>(`/risk/${sessionId}/latest`);
  }

  async getGTTOrders(sessionId: string, side: 'BUY' | 'SELL' | 'ALL' = 'BUY'): Promise<GTTOrdersResponse> {
    return this.request<GTTOrdersResponse>(
      `/gtt/${encodeURIComponent(sessionId)}?side=${encodeURIComponent(side)}`,
    );
  }

  async previewGTT(data: GTTPreviewRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/gtt/preview', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async confirmGTT(data: GTTConfirmRequest): Promise<GTTConfirmResponse> {
    return this.request<GTTConfirmResponse>('/gtt/confirm', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async applyGTT(data: GTTApplyRequest): Promise<JobQueuedResponse> {
    return this.request<JobQueuedResponse>('/gtt/apply', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async deleteGTTOrders(sessionId: string, orderIds: string[]): Promise<{ deleted: string[]; count: number }> {
    return this.request<{ deleted: string[]; count: number }>('/gtt/delete', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, order_ids: orderIds }),
    });
  }

  async adjustGTTOrders(sessionId: string, orderIds: string[], targetVariance: number, idempotencyKey?: string): Promise<{ adjusted: Array<{ GTT_ID: string; Symbol: string; old_trigger: number; new_trigger: number; old_variance: number; new_variance: number; status: string; reason?: string }>; failed: Array<{ GTT_ID: string; Symbol: string; status: string; reason: string }>; count: number; replayed?: boolean }> {
    return this.request<{ adjusted: any[]; failed: any[]; count: number; replayed?: boolean }>('/gtt/adjust', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        order_ids: orderIds,
        target_variance: targetVariance,
        idempotency_key: idempotencyKey,
      }),
    });
  }


  async listEntryStrategies(state?: 'ACTIVE' | 'BANKED'): Promise<EntryStrategyListResponse> {
    const qs = state ? `?state=${encodeURIComponent(state)}` : '';
    return this.request<EntryStrategyListResponse>(`/entry-strategies${qs}`);
  }

  async bankEntryStrategy(symbol: string, reason?: string): Promise<LifecycleTransitionResult> {
    return this.request<LifecycleTransitionResult>(`/entry-strategies/${encodeURIComponent(symbol)}/bank`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    });
  }

  async activateEntryStrategy(symbol: string, body: ActivateStrategyRequest): Promise<LifecycleTransitionResult> {
    return this.request<LifecycleTransitionResult>(`/entry-strategies/${encodeURIComponent(symbol)}/activate`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  async reviewEntryStrategy(symbol: string, notes?: string): Promise<LifecycleTransitionResult> {
    return this.request<LifecycleTransitionResult>(`/entry-strategies/${encodeURIComponent(symbol)}/review`, {
      method: 'POST',
      body: JSON.stringify({ notes }),
    });
  }

  async bulkBankEntryStrategies(symbols: string[], reason?: string): Promise<BulkLifecycleResponse> {
    return this.request<BulkLifecycleResponse>(`/entry-strategies/bulk-bank`, {
      method: 'POST',
      body: JSON.stringify({ symbols, reason }),
    });
  }

  async bulkActivateEntryStrategies(items: BulkActivateItem[]): Promise<BulkLifecycleResponse> {
    return this.request<BulkLifecycleResponse>(`/entry-strategies/bulk-activate`, {
      method: 'POST',
      body: JSON.stringify({ items }),
    });
  }

  async updateEntryStrategyField(
    symbol: string,
    fields: InlineUpdateFields
  ): Promise<InlineUpdateResponse> {
    return this.request<InlineUpdateResponse>(`/entry-strategies/${encodeURIComponent(symbol)}`, {
      method: 'PATCH',
      body: JSON.stringify(fields),
    });
  }

  async getEntryStrategy(symbol: string): Promise<EntryStrategyFull> {
    return this.request<EntryStrategyFull>(`/entry-strategies/${encodeURIComponent(symbol)}`);
  }

  async deleteEntryStrategy(symbol: string): Promise<{ deleted: string; success: boolean }> {
    return this.request<{ deleted: string; success: boolean }>(`/entry-strategies/${encodeURIComponent(symbol)}`, {
      method: 'DELETE',
    });
  }

  async bulkDeleteEntryStrategies(symbols: string[]): Promise<{ deleted_count: number; not_found: string[]; success: boolean }> {
    return this.request<{ deleted_count: number; not_found: string[]; success: boolean }>(`/entry-strategies/bulk-delete`, {
      method: 'POST',
      body: JSON.stringify(symbols),
    });
  }

  async uploadEntryStrategyCSV(file: File): Promise<EntryStrategyUploadResponse> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: HeadersInit = {
      'X-Device-Id': getDeviceId(),
    };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}/entry-strategies/upload-csv`, {
      method: 'POST',
      headers,
      body: formData,
      credentials: 'include',
    });

    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      const message = body.message || body.detail || 'Upload failed';
      throw new Error(message);
    }

    return response.json();
  }

  async getEntryStrategyTemplate(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('/entry-strategies/template.csv');
  }

  async downloadStrategiesCSV(): Promise<void> {
    const headers: HeadersInit = {
      'X-Device-Id': getDeviceId(),
    };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}/entry-strategies/download.csv`, {
      method: 'GET',
      headers,
      credentials: 'include',
    });

    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      const message = body.message || body.detail || 'Failed to download strategies';
      throw new Error(message);
    }

    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const contentDisposition = response.headers.get('Content-Disposition');
    let filename = 'entry_strategies.csv';
    if (contentDisposition) {
      const match = contentDisposition.match(/filename=(.+)/);
      if (match) {
        filename = match[1].trim().replace(/"/g, '');
      }
    }
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  }

  async suggestRevision(symbol: string, style?: string): Promise<SuggestRevisionResponse> {
    const params = new URLSearchParams();
    if (style) params.append('style', style);
    const query = params.toString();
    return this.request<SuggestRevisionResponse>(
      `/entry-strategies/${encodeURIComponent(symbol)}/suggest-revision${query ? '?' + query : ''}`
    );
  }

  async applyRevision(symbol: string, levels: Array<{ level_no: number; new_price: number }>, thesisBreakPrice?: number | null): Promise<ApplyRevisionResponse> {
    return this.request<ApplyRevisionResponse>(
      `/entry-strategies/${encodeURIComponent(symbol)}/apply-revision`,
      {
        method: 'PATCH',
        body: JSON.stringify({ levels, thesis_break_price: thesisBreakPrice ?? null }),
      }
    );
  }

  async suggestRevisionBulk(symbols: string[], style?: string): Promise<BulkSuggestRevisionResponse> {
    return this.request<BulkSuggestRevisionResponse>(
      `/entry-strategies/suggest-revision/bulk`,
      {
        method: 'POST',
        body: JSON.stringify({
          symbols,
          style: style || 'balanced',
        }),
      }
    );
  }

  async applyRevisionBulk(updates: Array<{ symbol: string; levels: Array<{ level_no: number; new_price: number }>; thesis_break_price?: number | null }>): Promise<BulkApplyRevisionResponse> {
    return this.request<BulkApplyRevisionResponse>(
      `/entry-strategies/apply-revision/bulk`,
      {
        method: 'PATCH',
        body: JSON.stringify({ updates }),
      }
    );
  }

  async getUploadHistory(limit?: number): Promise<UploadHistoryResponse> {
    const params = limit ? `?limit=${limit}` : '';
    return this.request<UploadHistoryResponse>(`/entry-strategies/uploads${params}`);
  }

  async getVersionHistory(symbol: string, limit?: number): Promise<VersionListResponse> {
    const params = limit ? `?limit=${limit}` : '';
    return this.request<VersionListResponse>(`/entry-strategies/${encodeURIComponent(symbol)}/versions${params}`);
  }

  async restoreVersion(symbol: string, versionId: number): Promise<RestoreVersionResponse> {
    return this.request<RestoreVersionResponse>(
      `/entry-strategies/${encodeURIComponent(symbol)}/restore/${versionId}`,
      {
        method: 'POST',
      }
    );
  }

  async evaluateStrategy(symbol: string): Promise<EvaluateStrategyResponse> {
    return this.request<EvaluateStrategyResponse>(
      `/entry-strategies/${encodeURIComponent(symbol)}/evaluate`,
      { method: 'POST' }
    );
  }

  async evaluateAllStrategies(): Promise<EvaluateStrategyResponse[]> {
    return this.request<EvaluateStrategyResponse[]>(
      `/entry-strategies/evaluate-all`,
      { method: 'POST' }
    );
  }

  async evaluateAllDA(sessionId: string): Promise<DABulkEvalResponse> {
    return this.request<DABulkEvalResponse>(
      `/entry-strategies/da/evaluate-all`,
      { method: 'POST', body: JSON.stringify({ session_id: sessionId }) }
    );
  }

  async evaluateDASymbol(symbol: string): Promise<DAEvalResult> {
    return this.request<DAEvalResult>(
      `/entry-strategies/${encodeURIComponent(symbol)}/da/evaluate`,
      { method: 'POST' }
    );
  }

  async updateDAOverrides(symbol: string, overrides: DAOverrideRequest): Promise<{ symbol: string; success: boolean }> {
    return this.request<{ symbol: string; success: boolean }>(
      `/entry-strategies/${encodeURIComponent(symbol)}/da/overrides`,
      { method: 'PUT', body: JSON.stringify(overrides) }
    );
  }

  async getDAConfig(): Promise<DAConfig> {
    return this.request<DAConfig>(`/entry-strategies/da/config`);
  }

  async updateDAConfig(config: Partial<DAConfig>): Promise<DAConfig> {
    return this.request<DAConfig>(`/entry-strategies/da/config`, {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  async getCmp(symbols: string[], tradeDate?: string): Promise<{
    prices: Record<string, number>;
    errors: Record<string, string>;
    fetched_at: string;
    exchange: string;
  }> {
    return this.request<{
      prices: Record<string, number>;
      errors: Record<string, string>;
      fetched_at: string;
      exchange: string;
    }>('/market/cmp', {
      method: 'POST',
      body: JSON.stringify({ symbols, trade_date: tradeDate }),
    });
  }

  async getCandles(symbols: string[], days: number = 400): Promise<{
    data: Record<string, Array<{
      trade_date: string;
      open: number;
      high: number;
      low: number;
      close: number;
      volume: number | null;
    }>>;
    missing_symbols: string[];
  }> {
    return this.request<{
      data: Record<string, Array<{
        trade_date: string;
        open: number;
        high: number;
        low: number;
        close: number;
        volume: number | null;
      }>>;
      missing_symbols: string[];
    }>('/market/candles', {
      method: 'POST',
      body: JSON.stringify({ symbols, days }),
    });
  }

  // Admin endpoints
  async getSymbolCatalogStatus(): Promise<{
    total_symbols: number;
    last_updated_at: string | null;
  }> {
    return this.request('/admin/symbol-catalog/status');
  }

  async importSymbolCatalog(file: File): Promise<{ job_id: number }> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: HeadersInit = {
      'X-Device-Id': getDeviceId(),
    };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }

    const response = await fetch(`${API_BASE_URL}/admin/symbol-catalog/import`, {
      method: 'POST',
      headers,
      body: formData,
      credentials: 'include',
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({ message: 'Upload failed' }));
      throw new Error(error.detail || error.message || 'Upload failed');
    }

    return response.json();
  }

  async getCMPStatus(): Promise<{
    cached_symbols: number;
    last_updated: string | null;
    ttl_seconds: number;
    has_analytics_token: boolean;
    note: string;
  }> {
    return this.request('/admin/market-data/cmp/status');
  }

  async refreshOHLCV(days: number = 200): Promise<{ job_id: number | null; symbols_count: number }> {
    return this.request(`/admin/market-data/ohlcv/refresh?days=${days}`, {
      method: 'POST',
    });
  }

  async getOHLCVStatus(): Promise<{
    config_days: number;
    total_symbols: number;
    date_from: string | null;
    date_to: string | null;
    total_candles: number;
    last_updated: string | null;
    last_ohlcv_job: {
      job_id: number;
      symbols_refreshed: number;
      symbols_skipped: number;
      symbols_failed: number;
      days: number;
      updated_at: string | null;
    } | null;
  }> {
    return this.request('/admin/market-data/ohlcv/status');
  }

  async getOHLCVConfig(): Promise<{ days: number }> {
    return this.request('/admin/market-data/ohlcv/config');
  }

  async updateOHLCVConfig(days: number): Promise<{ days: number }> {
    return this.request('/admin/market-data/ohlcv/config', {
      method: 'PUT',
      body: JSON.stringify({ days }),
      headers: { 'Content-Type': 'application/json' },
    });
  }

  async getLastOHLCVJob(): Promise<{
    job_id: number | null;
    status: string;
    progress?: number;
    result?: {
      operation?: string;
      total_symbols?: number;
      processed_symbols?: number;
      succeeded_symbols?: number;
      failed_symbols?: number;
      failure_count?: number;
      failures?: Array<{ symbol: string; excerpt: string }>;
    };
    created_at?: string;
    updated_at?: string;
  }> {
    return this.request('/admin/market-data/ohlcv/last-job');
  }

  async getJobFailures(jobId: number): Promise<{
    job_id: number;
    job_type: string;
    operation: string | null;
    total: number;
    succeeded: number;
    failed: number;
    failures: Array<{ symbol: string; excerpt: string }>;
  }> {
    return this.request(`/admin/jobs/${jobId}/failures`);
  }

  async purgeAllOHLCV(): Promise<{ operation: string; candles_deleted: number; metadata_deleted: number }> {
    return this.request('/admin/market-data/ohlcv/purge-all', { method: 'POST' });
  }

  async purgeOHLCVForSymbols(symbols: string[]): Promise<{ operation: string; symbols_purged: number; candles_deleted: number }> {
    return this.request('/admin/market-data/ohlcv/purge-symbols', {
      method: 'POST',
      body: JSON.stringify({ symbols }),
      headers: { 'Content-Type': 'application/json' },
    });
  }

  async inspectOHLCV(symbol: string, days: number = 100): Promise<{
    symbol: string;
    date_from: string | null;
    date_to: string | null;
    candles: Array<{ date: string; open: number; high: number; low: number; close: number; volume: number }>;
    error?: string;
  }> {
    return this.request(`/admin/market-data/ohlcv/inspect/${symbol.toUpperCase()}?days=${days}`);
  }

  // Admin user management
  async listUsers(): Promise<Array<{
    id: number;
    email: string;
    role: string;
    trading_enabled: boolean;
    is_premium: boolean;
  }>> {
    return this.request('/admin/users');
  }

  async setUserPremium(userId: number, enabled: boolean): Promise<{
    id: number;
    email: string;
    role: string;
    trading_enabled: boolean;
    is_premium: boolean;
  }> {
    return this.request(`/admin/users/${userId}/premium`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
      headers: { 'Content-Type': 'application/json' },
    });
  }

  async setUserTradingEnabled(userId: number, enabled: boolean): Promise<{
    id: number;
    email: string;
    role: string;
    trading_enabled: boolean;
    is_premium: boolean;
  }> {
    return this.request(`/admin/users/${userId}/trading-enabled`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
      headers: { 'Content-Type': 'application/json' },
    });
  }

  // ── UI Configuration (Phase 3) ──────────────────────────────────────────────

  async getUiConfigPages(): Promise<UiConfigPagesResponse> {
    return this.request<UiConfigPagesResponse>('/admin/ui-config/pages');
  }

  async getUiPageConfig(pageId: string): Promise<UiPageConfig> {
    return this.request<UiPageConfig>(`/ui-config/${encodeURIComponent(pageId)}`);
  }

  async saveUiPageConfig(pageId: string, config: UiPageConfigUpdatePayload): Promise<UiPageConfig> {
    return this.request<UiPageConfig>(`/admin/ui-config/${encodeURIComponent(pageId)}`, {
      method: 'PUT',
      body: JSON.stringify(config),
      headers: { 'Content-Type': 'application/json' },
    });
  }

  async resetUiPageConfig(pageId: string): Promise<UiPageConfig> {
    return this.request<UiPageConfig>(`/admin/ui-config/${encodeURIComponent(pageId)}/reset`, {
      method: 'POST',
    });
  }

  // ── Entry Candidate Pipeline ──────────────────────────────────────────────

  async generateCandidates(sessionId: string, data?: CandidateGenerateRequest): Promise<{ job_id: number }> {
    return this.request<{ job_id: number }>(`/candidates/generate?session_id=${sessionId}`, {
      method: 'POST',
      body: JSON.stringify(data ?? {}),
    });
  }

  async getLatestCandidates(sessionId: string): Promise<CandidateGenerateResponse> {
    return this.request<CandidateGenerateResponse>(`/candidates/${sessionId}/latest`);
  }

  async placeCandidates(
    sessionId: string,
    symbols: string[],
    idempotencyKey?: string,
    candidateKeys?: string[],
  ): Promise<CandidatePlaceResponse> {
    return this.request<CandidatePlaceResponse>(`/candidates/${sessionId}/place`, {
      method: 'POST',
      body: JSON.stringify({
        symbols,
        candidate_keys: candidateKeys ?? [],
        idempotency_key: idempotencyKey,
      }),
    });
  }

  // ── Swing Exit Candidates (Phase 1) ────────────────────────────────────────

  async generateExitCandidates(
    data: ExitCandidateGenerateRequest,
  ): Promise<ExitCandidateGenerateResponse> {
    return this.request<ExitCandidateGenerateResponse>('/exit-candidates/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getLatestExitCandidates(
    sessionId: string,
    tradingType: ExitTradingType,
  ): Promise<ExitCandidateResult> {
    return this.request<ExitCandidateResult>(
      `/exit-candidates/${encodeURIComponent(sessionId)}/latest?trading_type=${encodeURIComponent(tradingType)}`,
    );
  }

  async placeExitSellGtts(data: ExitSellPlaceRequest): Promise<ExitSellPlaceResponse> {
    return this.request<ExitSellPlaceResponse>('/exit-candidates/place', {
      method: 'POST',
      headers: data.idempotency_key ? { 'Idempotency-Key': data.idempotency_key } : undefined,
      body: JSON.stringify(data),
    });
  }

  async getSellProtection(
    sessionId: string,
    brokerConnectionId?: number | null,
  ): Promise<ExitSellProtectionResponse> {
    const params = new URLSearchParams({ session_id: sessionId });
    if (brokerConnectionId !== undefined && brokerConnectionId !== null) {
      params.set('broker_connection_id', String(brokerConnectionId));
    }
    return this.request<ExitSellProtectionResponse>(
      `/exit-candidates/sell-protection?${params.toString()}`,
    );
  }

  async reviewSellRevision(
    data: ExitRevisionReviewRequest,
  ): Promise<ExitRevisionReviewResponse> {
    return this.request<ExitRevisionReviewResponse>('/exit-candidates/review-revision', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async confirmSellRevision(
    data: ExitRevisionConfirmRequest,
  ): Promise<ExitRevisionConfirmResponse> {
    return this.request<ExitRevisionConfirmResponse>('/exit-candidates/revise', {
      method: 'POST',
      headers: data.idempotency_key ? { 'Idempotency-Key': data.idempotency_key } : undefined,
      body: JSON.stringify(data),
    });
  }

  // ── User Trading Settings ─────────────────────────────────────────────────

  async getUserTradingSettings(): Promise<UserTradingSettings> {
    return this.request<UserTradingSettings>('/user/trading-settings');
  }

  async updateUserTradingSettings(data: UserTradingSettings): Promise<UserTradingSettings> {
    return this.request<UserTradingSettings>('/user/trading-settings', {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  }

  // ── Trading Suitability ───────────────────────────────────────────────────

  async getTradingSuitability(symbol: string, exchange = 'NSE'): Promise<TradingSuitabilityListResponse> {
    return this.request<TradingSuitabilityListResponse>(
      `/trading-suitability/${encodeURIComponent(symbol)}?exchange=${encodeURIComponent(exchange)}`
    );
  }

  async getTradingSuitabilityForType(
    symbol: string,
    tradingType: string,
    exchange = 'NSE'
  ): Promise<TradingSuitabilityItem> {
    return this.request<TradingSuitabilityItem>(
      `/trading-suitability/${encodeURIComponent(symbol)}/${encodeURIComponent(tradingType)}?exchange=${encodeURIComponent(exchange)}`
    );
  }

  async evaluateSwingSuitability(symbol: string, exchange = 'NSE'): Promise<TradingSuitabilityItem> {
    return this.request<TradingSuitabilityItem>(
      `/trading-suitability/${encodeURIComponent(symbol)}/evaluate/swing?exchange=${encodeURIComponent(exchange)}`,
      { method: 'POST' }
    );
  }

  // ?? Trading Capital (Phase 3) ??????????????????????????????????????????

  async getCapitalSummary(sessionId: string): Promise<CapitalSummary> {
    return this.request<CapitalSummary>(
      `/trading-capital/summary?session_id=${encodeURIComponent(sessionId)}`
    );
  }

  // ?? Opportunities (Phase 3) ????????????????????????????????????????????

  async evaluateOpportunity(
    symbol: string,
    sessionId: string,
    exchange = 'NSE',
    tradingType = 'SWING'
  ): Promise<OpportunityEvaluation> {
    const params = new URLSearchParams({ session_id: sessionId, exchange, trading_type: tradingType });
    return this.request<OpportunityEvaluation>(
      `/opportunities/evaluate/${encodeURIComponent(symbol)}?${params.toString()}`
    );
  }

  async evaluateOpportunitiesBulk(
    payload: OpportunityBulkEvaluateRequest,
    sessionId: string,
    exchange = 'NSE'
  ): Promise<OpportunityBulkEvaluateResponse> {
    const params = new URLSearchParams({ session_id: sessionId, exchange });
    return this.request<OpportunityBulkEvaluateResponse>(
      `/opportunities/evaluate-bulk?${params.toString()}`,
      { method: 'POST', body: JSON.stringify(payload) }
    );
  }

  async rankOpportunities(
    sessionId: string,
    tradingType = 'SWING',
    state = 'BANKED',
    exchange?: string
  ): Promise<OpportunityRankingResponse> {
    const params = new URLSearchParams({ session_id: sessionId, trading_type: tradingType, state });
    if (exchange) params.set('exchange', exchange);
    return this.request<OpportunityRankingResponse>(`/opportunities/rank?${params.toString()}`);
  }
}

export const api = new ApiClient();
