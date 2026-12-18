export type DataStatus = 'live' | 'stale' | 'initializing' | 'closed' | 'error';

export interface QuickTrackedStock {
  code: string;
  name: string;
  exchange?: string;
}

export interface QuoteState {
  code: string;
  name: string;
  exchange: string;
  securityType: string;
  last: number | null;
  oddLotLast?: number | null;
  bid: number | null;
  ask: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  totalVolume: number | null;
  previousClose: number | null;
  change: number | null;
  changePercent: number | null;
  limitUp?: number | null;
  limitDown?: number | null;
  isSimulated?: boolean;
  isAttention?: boolean;
  dispositionLevel?: number;
  dispositionPeriod?: string | null;
  marketSession?: string | null;
  sourceTs: string | null;
  oddLotSourceTs?: string | null;
  receivedAt: string;
  dataStatus: DataStatus;
  revision: number;
}

export interface WatchlistItem {
  id: string;
  groupId: string;
  code: string;
  name: string;
  exchange: string;
  securityType: string;
  position: number;
}

export interface WatchlistGroup {
  id: string;
  name: string;
  position: number;
  createdAt: string;
  updatedAt: string;
  isSystemGroup?: boolean;
  items: WatchlistItem[];
}

export interface MarketCalendarStatus {
  isOpen: boolean;
  badgeLabel: string;
  badgeType: 'typhoon' | 'holiday' | 'weekend' | 'closed' | 'open' | string;
  reason?: string;
}

export interface UpstreamStatus {
  connected: boolean;
  loggedIn: boolean;
  lastQuoteTime: string | null;
  subscribedCount: number;
  maxAllowed: number;
  isMarketOpen?: boolean;
  isChartLiveWindow?: boolean;
  marketMode?: string;
}

export interface WealthSummary {
  totalPnl: number;
  totalCost: number;
  totalMarketValue: number;
  returnPercent: number;
}

export interface MarketIndexState {
  code: string;
  name: string;
  price: number;
  change: number;
  changePercent: number;
  reference?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  volumeText?: string | null;
  volumeAmount?: number | null;
  estimatedVolumeAmount?: number | null;
  estimatedVolumeText?: string | null;
  estimatedVolumeTooltip?: string | null;
  points?: number[];
  pointTimestamps?: number[];
  marketStatus?: string | null;
}

export interface GlobalIndexItem {
  symbol: string;
  name: string;
  englishName?: string;
  price: number;
  reference: number;
  open: number;
  high: number;
  low: number;
  change: number;
  changePercent: number;
  points: number[];
  marketStatus?: 'open' | 'closed' | 'weekend' | 'lunch' | 'pre' | 'post' | 'overnight' | string;
  statusLabel?: string;
  tradingHours?: string;
}

export interface MarketSummaryItem {
  isOpen: boolean;
  status: 'open' | 'closed' | 'weekend' | 'lunch' | 'pre' | 'post' | 'overnight' | string;
  label: string;
  hours?: string;
}

export interface GlobalIndicesResponse {
  tw?: Record<string, MarketIndexState>;
  us: GlobalIndexItem[];
  asia: GlobalIndexItem[];
  updatedAt: string;
  marketSummary?: {
    tw?: MarketSummaryItem;
    us?: MarketSummaryItem;
    asia?: MarketSummaryItem;
  };
}

export interface StockPosition {
  code: string;
  name: string;
  exchange?: string;
  quantity: number;
  ydQuantity?: number;
  costPrice: number;
  initialLast?: number;
  initialPnl?: number;
}

export interface StockAnnouncement {
  id: string;
  code: string;
  tag: string;
  title: string;
  date?: string | null;
  detail?: string | null;
  category: 'attention' | 'disposition' | 'news' | 'exdividend' | 'earnings' | 'revenue' | 'briefing';
  updatedAt?: string | null;
}

export interface CalendarEvent {
  id: string;
  date: string; // YYYY-MM-DD
  time?: string | null;
  type: 'futures' | 'macro' | 'stock' | 'exhibition';
  category: string;
  title: string;
  tag: string;
  code?: string | null;
  name?: string | null;
  detail?: string | null;
  forecast?: string | null;
  previous?: string | null;
  impact?: 'High' | 'Medium' | 'Low' | string | null;
}

export interface CalendarMonthData {
  year: number;
  month: number;
  events: CalendarEvent[];
  updatedAt: string;
}

export interface StockMaSummary {
  code: string;
  name?: string;
  ma5?: number | null;
  ma10?: number | null;
  ma20?: number | null;
  ma60?: number | null;
  lastClose?: number | null;
  recentCloses?: number[];
}

export interface SmartOrderCondition {
  id: string;
  code: string;
  name?: string;
  quantity: number;
  unit?: 'lot' | 'share';
  
  opt1_enabled: boolean;
  opt1_pct?: number | null;
  opt1_price?: number | null;
  
  opt2_enabled: boolean;
  opt2_pct?: number | null;
  opt2_price?: number | null;
  
  opt3_enabled: boolean;
  opt3_pct?: number | null;
  opt3_price?: number | null;
  opt3_trailing_pct?: number | null;
  
  opt4_enabled: boolean;
  opt4_ma_type?: '5MA' | '10MA' | '20MA' | null;
  
  status: 'PENDING' | 'TRIGGERED' | 'CANCELLED';
  created_at: string;
  updated_at: string;
  triggered_at?: string | null;
  trigger_reason?: string | null;
  peak_price?: number | null;
}

export interface CreateSmartOrderParams {
  code: string;
  quantity: number;
  unit?: 'lot' | 'share';
  
  opt1_enabled: boolean;
  opt1_pct?: number | null;
  opt1_price?: number | null;
  
  opt2_enabled: boolean;
  opt2_pct?: number | null;
  opt2_price?: number | null;
  
  opt3_enabled: boolean;
  opt3_pct?: number | null;
  opt3_price?: number | null;
  opt3_trailing_pct?: number | null;
  
  opt4_enabled: boolean;
  opt4_ma_type?: '5MA' | '10MA' | '20MA' | null;
}

export interface TsmcSpreadPoint {
  ts: number;
  time: string;
  spot: number;
  futures: number;
  spread: number;
}

export interface TsmcSpreadSideQuote {
  code?: string | null;
  symbol?: string;
  name: string;
  deliveryDate?: string | null;
  price: number | null;
  prevClose: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  bid: number | null;
  ask: number | null;
  updatedAt?: string | null;
}

export interface TsmcSpreadState {
  phase: 'PRE_OPEN' | 'INTRADAY' | 'LATE_SESSION' | 'AFTER_HOURS';
  phaseLabel: string;
  isWatchWindow: boolean;
  futuresSubscribed: boolean;
  countdownSeconds: number | null;
  spot: TsmcSpreadSideQuote;
  futures: TsmcSpreadSideQuote;
  spread: number | null;
  spreadPercent: number | null;
  spreadDelta: number | null;
  spreadTrend: 'WIDENING' | 'NARROWING' | 'SYNC';
  spreadTrendLabel: string;
  highLowSignal: 'FUTURES_NEW_HIGH' | 'SPOT_NEW_LOW' | 'NONE';
  highLowLabel: string;
  formulaText: string;
  leader: string;
  leaderCode: string;
  txfDirection: string;
  doNotDo: string;
  watchFocus: string;
  convergenceReminder?: string | null;
  pillBadge: string;
  signalTone: 'up' | 'down' | 'warn' | 'neutral';
  series: TsmcSpreadPoint[];
  generatedAt: string;
}

export interface BootstrapResponse {
  groups: WatchlistGroup[];
  pausedCodes?: string[];
  quotes: Record<string, QuoteState>;
  announcements?: Record<string, StockAnnouncement[]>;
  positions?: StockPosition[];
  wealthSummary?: WealthSummary;
  marketIndices?: Record<string, MarketIndexState>;
  tsmcSpread?: TsmcSpreadState;
  marketCalendar?: MarketCalendarStatus;
  indicators?: Record<string, StockMaSummary>;
  serverVersion: number;
  upstream: UpstreamStatus;
}

export interface FinancialNewsItem {
  id: string;
  source: string;
  title: string;
  date: string;
  time: string;
  detail?: string;
  link?: string;
  category?: string;
}

export interface FinancialNewsResponse {
  dates: string[];
  selectedDate: string;
  totalCount: number;
  news: FinancialNewsItem[];
}

export interface InstrumentSearchResult {
  code: string;
  name: string;
  exchange: string;
  securityType: string;
  reference: number | null;
  isAttention?: boolean;
  dispositionLevel?: number;
  dispositionPeriod?: string | null;
}

export interface OrderDealNotification {
  code: string;
  name: string;
  action: 'Buy' | 'Sell';
  price: number;
  quantity: number;
  orderLot: string;
  unit: string;
  time: string;
  ordno?: string;
  tradeId?: string;
}

export interface SmartOrderTriggeredNotification {
  orderId: string;
  code: string;
  name: string;
  quantity: number;
  unit?: 'lot' | 'share';
  price: number;
  triggerReason: string;
  optType?: 'opt1' | 'opt2' | 'opt3' | 'opt4';
  time: string;
}

export type WebSocketMessage =
  | {
      type: 'snapshot';
      serverVersion: number;
      generatedAt: string;
      quotes: QuoteState[];
      positions?: StockPosition[];
      wealthSummary?: WealthSummary;
      marketIndices?: Record<string, MarketIndexState>;
      tsmcSpread?: TsmcSpreadState;
      upstream?: UpstreamStatus;
    }
  | {
      type: 'quote_delta';
      serverVersion: number;
      generatedAt: string;
      quotes: QuoteState[];
      wealthSummary?: WealthSummary;
      marketIndices?: Record<string, MarketIndexState>;
      tsmcSpread?: TsmcSpreadState;
      upstream?: UpstreamStatus;
    }
  | {
      type: 'order_deal';
      serverVersion: number;
      generatedAt: string;
      data: OrderDealNotification;
    }
  | {
      type: 'smart_order_triggered';
      serverVersion: number;
      generatedAt: string;
      data: SmartOrderTriggeredNotification;
    }
  | {
      type: 'watchlist_changed';
      serverVersion: number;
      generatedAt: string;
    }
  | {
      type: 'kline_backfilled';
      code: string;
      intervals: string[];
      generatedAt: string;
    }
  | {
      type: 'fib_levels_updated';
      levels: { ratio: string; value: number }[];
      generatedAt: string;
    }
  | {
      type: 'pong';
      ts: string;
    };

export interface KlineBar {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  ma5?: number | null;
  ma10?: number | null;
  ma20?: number | null;
  ma60?: number | null;
  ma120?: number | null;
  ma240?: number | null;
  boll_up?: number | null;
  boll_mid?: number | null;
  boll_down?: number | null;
  rsi?: number | null;
  rsi6?: number | null;
  rsi12?: number | null;
  macd_dif?: number | null;
  macd_dem?: number | null;
  macd_hist?: number | null;
  k?: number | null;
  d?: number | null;
  dmi_pdi?: number | null;
  dmi_ndi?: number | null;
  dmi_adx?: number | null;
}

export interface InstitutionalFlowItem {
  date: string;
  foreign: number;
  trust: number;
  dealer: number;
  total: number;
}

export interface MarginFlowItem {
  date: string;
  margin_balance: number;
  margin_change: number;
  short_balance: number;
  short_change: number;
  margin_utilization?: number | null;
  margin_maintenance?: number | null;
  margin_cost?: number | null;
  margin_limit?: number | null;
}

export interface HolderFlowItem {
  date: string;
  over400_pct: number;
  over600_pct: number;
  over800_pct: number;
  over1000_pct: number;
  retail_pct: number;
  total_holders: number;
}

export interface StockChartData {
  code: string;
  name: string;
  title: string;
  lastUpdate: string;
  kline: KlineBar[];
  institutional: InstitutionalFlowItem[];
  margin: MarginFlowItem[];
  holders: HolderFlowItem[];
  isAppendedToday: boolean;
  source?: string;
  backfillStatus?: 'ready' | 'queued' | 'backfilling' | 'partial' | 'error';
  barCount?: number;
}

export interface OrderItem {
  id: string;
  ordno: string;
  code: string;
  name: string;
  action: 'Buy' | 'Sell' | string;
  price: number;
  originalPrice: number;
  modifiedPrice: number;
  priceType: string;
  qty: number;
  originalQty: number;
  dealQty: number;
  cancelQty: number;
  orderLot: 'Common' | 'IntradayOdd' | string;
  status: string;
  statusCode: string;
  msg: string;
  time: string;
  canCancel: boolean;
  canUpdatePrice: boolean;
  canUpdateQty: boolean;
}

export interface UpdateOrderParams {
  newPrice?: number;
  newQty?: number;
}

export interface SettlementItem {
  t: number;
  date: string;
  amount: number;
  amountWan: number;
  stockSummary?: string;
  details?: SettlementTradeDetail[];
}

export interface SettlementTradeDetail {
  code: string;
  name: string;
  action: 'Buy' | 'Sell' | string;
  qty: number;
  price: number;
  totalPrice: number;
  fee: number;
  tax: number;
  netAmount: number;
  netAmountWan: number;
}

export interface PocketLedgerEntry {
  id: number;
  eventType: 'INIT' | 'DEPOSIT' | 'WITHDRAW' | 'SETTLEMENT' | string;
  amountTwd: number;
  amountWan: number;
  balanceAfterWan: number;
  settlementDate?: string | null;
  note: string;
  details?: SettlementTradeDetail[];
  createdAt: string;
}

export interface PendingBuyOrderDetail {
  code: string;
  name: string;
  qty: number;
  price: number;
  estimatedCostTwd: number;
  estimatedCostWan: number;
}

export interface AccountBalanceState {
  hasConfigured: boolean;
  baseCapitalWan: number | null;
  capitalMode: 'before_t0' | 'after_t0';
  todaySettled: boolean;
  configuredAt?: string;
  t0Date: string;
  t0Amount: number;
  t0RemainingWan: number | null;
  t0Formula?: string;
  t0Details?: SettlementTradeDetail[];
  t1Date: string;
  t1Amount: number;
  t1RemainingWan: number | null;
  t1Formula?: string;
  t1Details?: SettlementTradeDetail[];
  t2Date: string;
  t2Amount: number;
  t2RemainingWan: number | null;
  t2Formula?: string;
  t2Details?: SettlementTradeDetail[];
  pendingBuyAmountTwd: number;
  pendingBuyAmountWan: number;
  t2WithPendingRemainingWan: number | null;
  pendingBuyDetails?: PendingBuyOrderDetail[];
  settlements: SettlementItem[];
  ledger?: PocketLedgerEntry[];
  updatedAt: string;
}

export interface ForexPoint {
  time: number;
  price: number;
}

export interface ForexRateResponse {
  symbol: string;
  name: string;
  price: number;
  change: number;
  changePercent: number;
  high: number;
  low: number;
  open: number;
  prevClose: number;
  points: ForexPoint[];
  source: string;
  updateTime: string;
}

export interface StockAiNote {
  code: string;
  name: string;
  business: string;
  customers: string;
  ai_relation: string;
  raw_text?: string;
  updated_at?: string;
  error?: string;
}

export interface StockIntradayPoint {
  time: string;
  price: number;
  volume: number;
  high?: number;
  low?: number;
  open?: number;
}

export interface StockIntradayResponse {
  code: string;
  name: string;
  exchange?: string;
  prevClose?: number | null;
  currPrice?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  totalVolume?: number | null;
  points: StockIntradayPoint[];
  updatedAt: string;
}




