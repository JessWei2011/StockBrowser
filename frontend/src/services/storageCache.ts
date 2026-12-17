import type {
  WatchlistGroup,
  QuoteState,
  StockPosition,
  MarketIndexState,
  MarketCalendarStatus,
  StockAnnouncement,
  StockMaSummary,
  BootstrapResponse,
  GlobalIndicesResponse,
} from '../types';

const BOOTSTRAP_CACHE_KEY = 'stock_browser_bootstrap_cache_v1';
const GLOBAL_INDICES_CACHE_KEY = 'stock_browser_global_indices_cache_v1';

export interface BootstrapCacheData {
  timestamp: number;
  dateStr: string;
  groups: WatchlistGroup[];
  pausedCodes?: string[];
  quotes: Record<string, QuoteState>;
  positions?: StockPosition[];
  wealthSummary?: any;
  marketIndices?: Record<string, MarketIndexState> | null;
  marketCalendar?: MarketCalendarStatus | null;
  announcements?: Record<string, StockAnnouncement[]>;
  indicators?: Record<string, StockMaSummary>;
}

/** 取得當天日期字串 (YYYY-MM-DD) */
function getTodayDateStr(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** 讀取 Bootstrap 快取（0 秒立即冷開機呈現） */
export function loadBootstrapCache(): BootstrapCacheData | null {
  try {
    const raw = localStorage.getItem(BOOTSTRAP_CACHE_KEY);
    if (!raw) return null;
    const parsed: BootstrapCacheData = JSON.parse(raw);
    if (!parsed || !Array.isArray(parsed.groups) || parsed.groups.length === 0) {
      return null;
    }
    // 檢查快取是否為今天的資料；若為昨日快取，自動將昨日收盤價轉為今日昨收，並清空開高低累計數據
    const today = getTodayDateStr();
    if (parsed.dateStr && parsed.dateStr !== today && parsed.quotes) {
      const resetQuotes: Record<string, QuoteState> = {};
      for (const [code, q] of Object.entries(parsed.quotes)) {
        const yClose = q.last || q.previousClose;
        resetQuotes[code] = {
          ...q,
          previousClose: yClose,
          last: yClose,
          open: null,
          high: null,
          low: null,
          change: 0,
          changePercent: 0,
          totalVolume: 0,
        };
      }
      parsed.quotes = resetQuotes;
      if (parsed.marketIndices) {
        const resetIdx: Record<string, MarketIndexState> = {};
        for (const [k, idx] of Object.entries(parsed.marketIndices)) {
          resetIdx[k] = {
            ...idx,
            open: null,
            high: null,
            low: null,
            volumeText: null,
            volumeAmount: null,
            estimatedVolumeAmount: null,
            estimatedVolumeText: null,
            estimatedVolumeTooltip: null,
            points: [],
            pointTimestamps: [],
          };
        }
        parsed.marketIndices = resetIdx;
      }
    }
    return parsed;
  } catch (e) {
    console.warn('[Cache] Failed to load bootstrap cache:', e);
    return null;
  }
}

/** 儲存 Bootstrap 快取（供下次秒開） */
export function saveBootstrapCache(data: BootstrapResponse): void {
  try {
    const payload: BootstrapCacheData = {
      timestamp: Date.now(),
      dateStr: getTodayDateStr(),
      groups: data.groups,
      pausedCodes: data.pausedCodes,
      quotes: data.quotes,
      positions: data.positions,
      wealthSummary: data.wealthSummary,
      marketIndices: data.marketIndices,
      marketCalendar: data.marketCalendar,
      announcements: data.announcements,
      indicators: data.indicators,
    };
    localStorage.setItem(BOOTSTRAP_CACHE_KEY, JSON.stringify(payload));
  } catch (e) {
    console.warn('[Cache] Failed to save bootstrap cache:', e);
  }
}

/** 讀取國際指數快取 */
export function loadGlobalIndicesCache(): GlobalIndicesResponse | null {
  try {
    const raw = localStorage.getItem(GLOBAL_INDICES_CACHE_KEY);
    if (!raw) return null;
    const parsed: GlobalIndicesResponse = JSON.parse(raw);
    if (parsed && Array.isArray(parsed.us) && (parsed.us.length > 0 || (parsed.asia && parsed.asia.length > 0))) {
      parsed.us = parsed.us.filter((item) => item.symbol !== '^GSPC' && item.name !== '標普500');
      return parsed;
    }
  } catch (e) {
    console.warn('[Cache] Failed to load global indices cache:', e);
  }
  return null;
}

/** 儲存國際指數快取 */
export function saveGlobalIndicesCache(data: GlobalIndicesResponse): void {
  try {
    localStorage.setItem(GLOBAL_INDICES_CACHE_KEY, JSON.stringify(data));
  } catch (e) {
    console.warn('[Cache] Failed to save global indices cache:', e);
  }
}
