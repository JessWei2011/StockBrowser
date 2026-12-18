import type { BootstrapResponse, InstrumentSearchResult, WatchlistGroup, WatchlistItem, StockAnnouncement, AccountBalanceState } from '../types';

const API_BASE = import.meta.env.VITE_API_BASE || '';

/**
 * Helper for fetch with timeout and error handling.
 */
async function fetchWithTimeout(url: string, options: RequestInit = {}, timeoutMs = 8000): Promise<Response> {
  const controller = new AbortController();
  let timeoutTriggered = false;
  const timer = setTimeout(() => {
    timeoutTriggered = true;
    controller.abort();
  }, timeoutMs);

  if (options.signal) {
    if (options.signal.aborted) {
      controller.abort();
    } else {
      options.signal.addEventListener('abort', () => controller.abort(), { once: true });
    }
  }

  try {
    const res = await fetch(url, {
      ...options,
      signal: controller.signal,
    });
    return res;
  } catch (err: any) {
    if (err.name === 'AbortError' || controller.signal.aborted) {
      if (timeoutTriggered) {
        throw new Error(`伺服器連線逾時（超過 ${Math.round(timeoutMs / 1000)} 秒），請稍後再試`);
      }
      throw err;
    }
    if (err instanceof TypeError && (err.message.includes('fetch') || err.message.includes('network') || err.message.includes('Failed to fetch'))) {
      throw new Error('無法連線至看盤伺服器，請檢查後端服務是否正常運行');
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

export async function fetchBootstrap(signal?: AbortSignal): Promise<BootstrapResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/bootstrap`, { signal }, 10000);
  if (!res.ok) throw new Error(`Bootstrap failed: ${res.statusText}`);
  return res.json();
}

export async function searchInstruments(query: string, signal?: AbortSignal): Promise<InstrumentSearchResult[]> {
  if (!query.trim()) return [];
  const res = await fetchWithTimeout(
    `${API_BASE}/api/v1/instruments/search?q=${encodeURIComponent(query.trim())}`,
    { signal },
    5000
  );
  if (!res.ok) throw new Error(`Search failed: ${res.statusText}`);
  return res.json();
}

export async function createGroup(name: string): Promise<WatchlistGroup> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'Failed to create group');
  }
  return res.json();
}

export async function updateGroup(groupId: string, data: { name?: string; position?: number }): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups/${groupId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error('Failed to update group');
}

export async function reorderGroups(groupIds: string[]): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups/order`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ group_ids: groupIds }),
  });
  if (!res.ok) throw new Error('Failed to reorder groups');
}

export async function setActiveGroup(groupId: string): Promise<void> {
  await fetchWithTimeout(`${API_BASE}/api/v1/active-group/${encodeURIComponent(groupId)}`, {
    method: 'POST',
  }, 3000).catch(() => {});
}

export async function setActiveOrderStock(code: string): Promise<void> {
  if (!code || !code.trim()) return;
  await fetchWithTimeout(`${API_BASE}/api/v1/active-order-stock/${encodeURIComponent(code.trim().toUpperCase())}`, {
    method: 'POST',
  }, 3000).catch(() => {});
}

export async function deleteGroup(groupId: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups/${groupId}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error('Failed to delete group');
}

export async function addItem(groupId: string, code: string, signal?: AbortSignal): Promise<WatchlistItem> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups/${groupId}/items`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code }),
    signal,
  }, 8000);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (res.status === 409) {
      throw new Error(err.detail || `商品 ${code} 已在目前自選組合中`);
    }
    if (res.status === 400) {
      throw new Error(err.detail || `無法新增個股 ${code}，代號可能無效`);
    }
    if (res.status === 404) {
      throw new Error(err.detail || '自選群組不存在');
    }
    throw new Error(err.detail || `新增失敗 (HTTP ${res.status})`);
  }
  return res.json();
}

export async function removeItem(groupId: string, code: string, signal?: AbortSignal): Promise<void> {
  const url = code.startsWith('/')
    ? `${API_BASE}/api/v1/groups/${groupId}/items/divider?code=${encodeURIComponent(code)}`
    : `${API_BASE}/api/v1/groups/${groupId}/items/${encodeURIComponent(code)}`;
  const res = await fetchWithTimeout(url, {
    method: 'DELETE',
    signal,
  }, 8000);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (res.status === 404) {
      throw new Error(err.detail || `自選群組或商品 ${code} 不存在`);
    }
    throw new Error(err.detail || `移除商品 ${code} 失敗`);
  }
}

export async function togglePauseSubscription(
  code: string
): Promise<{ code: string; paused: boolean; pausedCodes: string[] }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/api/v1/subscriptions/${encodeURIComponent(code.trim().toUpperCase())}/toggle-pause`,
    { method: 'POST' },
    8000
  );
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `切換 ${code} 訂閱狀態失敗`);
  }
  return res.json();
}

export async function reorderItems(groupId: string, codes: string[]): Promise<void> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/groups/${groupId}/items/order`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ codes }),
  });
  if (!res.ok) throw new Error('Failed to reorder items');
}

export async function fetchAnnouncements(): Promise<Record<string, StockAnnouncement[]>> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/announcements`);
  if (!res.ok) throw new Error('Failed to fetch announcements');
  return res.json();
}

export async function fetchStockChart(
  code: string,
  interval: '1d' | '60m' = '1d',
  signal?: AbortSignal
): Promise<any> {
  const qs = interval === '60m' ? '?interval=60m' : '';
  const res = await fetchWithTimeout(
    `${API_BASE}/api/v1/charts/${encodeURIComponent(code)}${qs}`,
    { signal },
    15000
  );
  if (!res.ok) throw new Error(`Chart data not found: ${res.statusText}`);
  return res.json();
}

export async function fetchStockIndicators(codes?: string[]): Promise<Record<string, any>> {
  const q = codes && codes.length > 0 ? `?codes=${encodeURIComponent(codes.join(','))}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/indicators${q}`);
  if (!res.ok) throw new Error('Failed to fetch stock indicators');
  return res.json();
}

export interface PlaceOrderParams {
  code: string;
  action: 'buy' | 'sell';
  quantity: number;
  unit: 'lot' | 'share';
  price_type: 'limit' | 'market';
  price: number;
  order_lot?: 'Common' | 'IntradayOdd' | 'Fixing' | 'Odd';
}

export interface PlaceOrderResult {
  success: boolean;
  message: string;
  orderId?: string;
  status?: string;
  statusCode?: string;
  detail?: string;
}

export async function submitOrder(params: PlaceOrderParams): Promise<PlaceOrderResult> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/orders/place`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '委託送出失敗');
  }
  return res.json();
}

export async function fetchOrders(): Promise<import('../types').OrderItem[]> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/orders`);
  if (!res.ok) {
    throw new Error('無法取得今日委託列表');
  }
  return res.json();
}

export async function clearOrders(): Promise<{ success: boolean; message: string; clearedAt?: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/orders/clear`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '清空委託單紀錄失敗');
  }
  return res.json();
}

export async function cancelOrder(orderId: string): Promise<{ success: boolean; message: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/orders/${encodeURIComponent(orderId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '撤單失敗');
  }
  return res.json();
}

export async function updateOrder(orderId: string, params: { newPrice?: number; newQty?: number }): Promise<{ success: boolean; message: string; orderId?: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/orders/${encodeURIComponent(orderId)}/update`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '修改委託失敗');
  }
  return res.json();
}

export async function refreshSystemQuotes(forceReconnect: boolean = false): Promise<void> {
  const url = `${API_BASE}/api/v1/system/refresh?force_reconnect=${forceReconnect ? 'true' : 'false'}`;
  const res = await fetchWithTimeout(url, {
    method: 'POST',
  });
  if (!res.ok) {
    throw new Error('Failed to refresh system quotes');
  }
}

export async function fetchSmartOrders(status?: string): Promise<import('../types').SmartOrderCondition[]> {
  const url = status ? `${API_BASE}/api/v1/smart-orders?status=${encodeURIComponent(status)}` : `${API_BASE}/api/v1/smart-orders`;
  const res = await fetchWithTimeout(url);
  if (!res.ok) {
    throw new Error('無法取得智慧條件單列表');
  }
  return res.json();
}

export async function createSmartOrder(params: import('../types').CreateSmartOrderParams): Promise<import('../types').SmartOrderCondition> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/smart-orders`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '建立智慧條件單失敗');
  }
  return res.json();
}

export async function deleteSmartOrder(orderId: string): Promise<{ status: string; message: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/smart-orders/${encodeURIComponent(orderId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '刪除條件單失敗');
  }
  return res.json();
}

export async function cancelSmartOrder(orderId: string): Promise<{ status: string; message: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/smart-orders/${encodeURIComponent(orderId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '暫停條件單失敗');
  }
  return res.json();
}

export async function resumeSmartOrder(orderId: string): Promise<{ status: string; message: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/smart-orders/${encodeURIComponent(orderId)}/resume`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '恢復盯盤失敗');
  }
  return res.json();
}


export async function fetchAccountBalance(): Promise<AccountBalanceState> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/account/balance`);
  if (!res.ok) throw new Error('Failed to fetch account balance');
  return res.json();
}

export async function updateAccountCapital(capitalWan: number, capitalMode: 'before_t0' | 'after_t0' = 'after_t0'): Promise<{ status: string; capitalWan: number; capitalMode: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/account/capital`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ capitalWan, capitalMode }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '更新本金失敗');
  }
  return res.json();
}

export async function adjustAccountCapital(deltaWan: number, note: string = ''): Promise<{ status: string; deltaWan: number; balanceAfterWan: number }> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/account/capital/adjust`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ deltaWan, note }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '業外存提記帳失敗');
  }
  return res.json();
}

export async function fetchCalendarMonth(year?: number, month?: number): Promise<import('../types').CalendarMonthData> {
  const query = [];
  if (year) query.push(`year=${year}`);
  if (month) query.push(`month=${month}`);
  const qStr = query.length > 0 ? `?${query.join('&')}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/calendar${qStr}`);
  if (!res.ok) throw new Error('無法取得投資日曆資料');
  return res.json();
}

export interface CalendarCalibrateResult {
  status: 'ok' | 'error';
  error?: string;
  updatedCount: number;
  checkedMonths?: string[];
  changes: Array<{
    eventKey: string;
    tag: string;
    oldDate: string;
    newDate: string;
    reason: string;
  }>;
  summary?: string;
  calibratedAt?: string;
}

export async function calibrateCalendarEvents(monthsAhead: number = 3): Promise<CalendarCalibrateResult> {
  const res = await fetchWithTimeout(
    `${API_BASE}/api/v1/calendar/calibrate?months_ahead=${monthsAhead}`,
    { method: 'POST' },
    60000
  );
  if (!res.ok) throw new Error('行事曆線上校正請求失敗');
  return res.json();
}

export async function fetchGlobalIndices(): Promise<import('../types').GlobalIndicesResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/global-indices`);
  if (!res.ok) throw new Error('無法取得國際股市行情');
  return res.json();
}

export async function fetchForexUsdTwd(force: boolean = false): Promise<import('../types').ForexRateResponse> {
  const qStr = force ? '?force=true' : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/forex/usdtwd${qStr}`);
  if (!res.ok) throw new Error('無法取得美元/台幣即時匯率');
  return res.json();
}


export async function fetchFinancialNews(date?: string): Promise<import('../types').FinancialNewsResponse> {
  const qStr = date ? `?date=${encodeURIComponent(date)}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/news${qStr}`);
  if (!res.ok) throw new Error('無法取得財經新聞');
  return res.json();
}

export async function refreshFinancialNews(): Promise<import('../types').FinancialNewsResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/news/refresh`, { method: 'POST' });
  if (!res.ok) throw new Error('重新整理財經新聞失敗');
  return res.json();
}

export async function fetchAllStockAiNotes(): Promise<Record<string, import('../types').StockAiNote>> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/stocks/ai-notes`);
  if (!res.ok) throw new Error('無法取得個股 AI 筆記清單');
  return res.json();
}

export async function fetchStockAiNote(code: string, name?: string): Promise<import('../types').StockAiNote> {
  const query = name ? `?name=${encodeURIComponent(name)}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/stocks/${encodeURIComponent(code)}/ai-note${query}`);
  if (!res.ok) throw new Error(`無法取得 ${code} AI 筆記`);
  return res.json();
}

export async function regenerateStockAiNote(code: string, name?: string): Promise<import('../types').StockAiNote> {
  const query = name ? `?name=${encodeURIComponent(name)}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/stocks/${encodeURIComponent(code)}/ai-note/generate${query}`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error(`重新生成 ${code} AI 筆記失敗`);
  return res.json();
}

export async function updateStockAiNote(
  code: string,
  data: { business: string; customers: string; ai_relation: string; name?: string }
): Promise<import('../types').StockAiNote> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/stocks/${encodeURIComponent(code)}/ai-note`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(`更新 ${code} AI 筆記失敗`);
  return res.json();
}

export async function fetchStockIntraday(code: string): Promise<import('../types').StockIntradayResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/stocks/${encodeURIComponent(code)}/intraday`, {}, 10000);
  if (!res.ok) throw new Error(`無法取得 ${code} 當日分時走勢`);
  return res.json();
}

export interface BatchIntradaySparklinesResponse {
  date: string;
  sessionKey?: string;
  isTradingDay?: boolean;
  sparklines: Record<string, Array<{ r: number; p: number }>>;
}

export async function fetchBatchIntradaySparklines(codes: string[]): Promise<BatchIntradaySparklinesResponse> {
  const clean = codes.filter((c) => c && !c.startsWith('/'));
  if (clean.length === 0) return { date: '', sparklines: {} };
  const url = `${API_BASE}/api/v1/stocks/intraday-sparklines?codes=${encodeURIComponent(clean.join(','))}`;
  const res = await fetchWithTimeout(url, {}, 15000);
  if (!res.ok) throw new Error('無法取得批次分時走勢縮圖');
  return res.json();
}

export async function fetchTsmcSpread(refresh: boolean = false): Promise<import('../types').TsmcSpreadState> {
  const url = refresh ? `${API_BASE}/api/v1/tsmc-spread?refresh=true` : `${API_BASE}/api/v1/tsmc-spread`;
  const res = await fetchWithTimeout(url, {}, 10000);
  if (!res.ok) throw new Error('無法取得台積電期現價差數據');
  return res.json();
}

export interface SystemHealthResponse {
  status: string;
  kbarsDailyCount?: number;
  kbarsDailyBytes?: number;
  kbarsDailyBudgetBytes?: number;
  kbarsQuotaExhausted?: boolean;
  kbarsUsageSource?: 'shioaji_api' | 'local_estimate';
  backfillQueueDepth?: number;
  lastArchiveDate?: string | null;
}

export async function fetchSystemHealth(): Promise<SystemHealthResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/health`, {}, 8000);
  if (!res.ok) throw new Error('無法取得系統健康狀態');
  return res.json();
}

export async function refreshTsmcSpread(): Promise<import('../types').TsmcSpreadState> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/tsmc-spread/refresh`, { method: 'POST' }, 10000);
  if (!res.ok) throw new Error('刷新台積電期現價差失敗');
  return res.json();
}

export interface FibLevelItemDto {
  ratio: string;
  value: number;
}

export async function fetchFibLevels(): Promise<FibLevelItemDto[]> {
  const res = await fetchWithTimeout(`${API_BASE}/api/v1/fib-levels`, {}, 8000);
  if (!res.ok) throw new Error('無法取得費波納契設定');
  const data = await res.json();
  return Array.isArray(data?.levels) ? data.levels : [];
}

export async function saveFibLevels(levels: FibLevelItemDto[]): Promise<FibLevelItemDto[]> {
  const res = await fetchWithTimeout(
    `${API_BASE}/api/v1/fib-levels`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ levels }),
    },
    8000
  );
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || '儲存費波納契設定失敗');
  }
  const data = await res.json();
  return Array.isArray(data?.levels) ? data.levels : levels;
}


