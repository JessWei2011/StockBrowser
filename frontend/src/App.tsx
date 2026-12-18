import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import type { WatchlistGroup, WatchlistItem, QuoteState, UpstreamStatus, WebSocketMessage, StockPosition, StockAnnouncement, MarketIndexState, StockMaSummary, MarketCalendarStatus } from './types';
import {
  fetchBootstrap,
  createGroup,
  updateGroup,
  deleteGroup,
  reorderGroups,
  addItem,
  removeItem,
  reorderItems,
  refreshSystemQuotes,
  fetchAnnouncements,
  fetchStockIndicators,
  setActiveGroup,
  togglePauseSubscription,
  fetchSystemHealth,
} from './services/api';
import { wsClient } from './services/websocket';
import { Header } from './components/Header';
import { QuickTrackerBar, type QuickTrackedStock, type QuickTrackMode } from './components/QuickTrackerBar';
import { GroupTabs } from './components/GroupTabs';
import { QuoteTable } from './components/QuoteTable';
import { CompactCardList } from './components/CompactCardList';
import { AssistantSidebar } from './components/AssistantSidebar';
import { GroupModal } from './components/GroupModal';
import { VaultPasswordModal, isVaultAuthenticated, clearVaultAuthenticated } from './components/VaultPasswordModal';
import { StockChartDrawer } from './components/StockChartDrawer';
import { MarketIndexTrend } from './components/MarketIndexTrend';
import { InvestmentCalendarModal } from './components/InvestmentCalendarModal';
import { GlobalIndicesModal } from './components/GlobalIndicesModal';
import { FinancialNewsModal } from './components/FinancialNewsModal';
import { UsdTwdChartModal } from './components/UsdTwdChartModal';
import { StockTrendModal } from './components/StockTrendModal';
import { VaultDetailView } from './components/VaultDetailView';
import { MobileNavBar, type MobileNavTab } from './components/MobileNavBar';
import { DealToastContainer, type DealToastItem, type SmartToastItem } from './components/DealToastContainer';
import { fetchForexUsdTwd, fetchTsmcSpread, refreshTsmcSpread } from './services/api';
import type { ForexRateResponse, TsmcSpreadState } from './types';
import { TsmcSpreadModal } from './components/TsmcSpreadModal';
import { FibLevelsPill } from './components/FibLevelsPill';
import { loadBootstrapCache, saveBootstrapCache } from './services/storageCache';
import './App.css';

export const App: React.FC = () => {
  // 載入本地快取資料（實現 0 秒秒開、無需等待載入轉圈）
  const cachedBootstrap = useMemo(() => loadBootstrapCache(), []);

  const [groups, setGroups] = useState<WatchlistGroup[]>(() => cachedBootstrap?.groups || []);
  const [activeGroupId, setActiveGroupId] = useState<string | null>(() => {
    if (!cachedBootstrap?.groups || cachedBootstrap.groups.length === 0) return null;
    const firstWatchlist = cachedBootstrap.groups.find((g) => g.id !== 'g-vault' && g.name !== '財神庫' && g.name !== '財神金庫');
    return firstWatchlist?.id || cachedBootstrap.groups[0]?.id || null;
  });
  const [quotes, setQuotes] = useState<Record<string, QuoteState>>(() => cachedBootstrap?.quotes || {});
  const [pausedCodes, setPausedCodes] = useState<Set<string>>(() => new Set(cachedBootstrap?.pausedCodes || []));
  const [positions, setPositions] = useState<StockPosition[]>(() => cachedBootstrap?.positions || []);
  const [dirtyCodes, setDirtyCodes] = useState<Set<string>>(new Set());
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<'vault' | 'order' | 'balance'>('vault');
  const [isVaultPasswordModalOpen, setIsVaultPasswordModalOpen] = useState(false);
  const [isGlobalIndicesModalOpen, setIsGlobalIndicesModalOpen] = useState(false);
  const [marketModalTab, setMarketModalTab] = useState<'all' | 'tw' | 'us' | 'asia'>('all');
  const [isUsdTwdModalOpen, setIsUsdTwdModalOpen] = useState(false);
  const [isTsmcSpreadModalOpen, setIsTsmcSpreadModalOpen] = useState(false);
  const [tsmcSpread, setTsmcSpread] = useState<TsmcSpreadState | null>(null);
  const [isTsmcSpreadLoading, setIsTsmcSpreadLoading] = useState(false);
  const tsePillRef = useRef<HTMLDivElement | null>(null);
  const [tsePillWidth, setTsePillWidth] = useState<number | null>(null);
  const [selectedTrendStock, setSelectedTrendStock] = useState<{ code: string; name?: string } | null>(null);
  const [dealToasts, setDealToasts] = useState<DealToastItem[]>([]);
  const handleDismissDealToast = useCallback((id: string) => {
    setDealToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);
  const [smartToasts, setSmartToasts] = useState<SmartToastItem[]>([]);
  const handleDismissSmartToast = useCallback((id: string) => {
    setSmartToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);
  const [forexData, setForexData] = useState<ForexRateResponse | null>(null);
  const [isForexLoading, setIsForexLoading] = useState(false);
  const [orderTargetCode, setOrderTargetCode] = useState<string | null>(null);
  const [pendingOrderCode, setPendingOrderCode] = useState<string | null>(null);
  const [pendingOrderParams, setPendingOrderParams] = useState<{
    action?: 'buy' | 'sell';
    unit?: 'lot' | 'share';
    price?: number;
    qty?: number;
    clearQty?: boolean;
    useRealtimePrice?: boolean;
    focusForm?: boolean;
    focusOrders?: boolean;
    autoPromptConfirm?: boolean;
  } | null>(null);
  const [selectedChartCode, setSelectedChartCode] = useState<string | null>(null);
  const [defaultKlineInterval, setDefaultKlineInterval] = useState<'1d' | '60m'>(() => {
    return localStorage.getItem('stock_browser_default_kline_interval') === '60m' ? '60m' : '1d';
  });
  const [klineBackfillSeq, setKlineBackfillSeq] = useState(0);

  const handleToggleDefaultKlineInterval = () => {
    setDefaultKlineInterval((prev) => {
      const next = prev === '1d' ? '60m' : '1d';
      localStorage.setItem('stock_browser_default_kline_interval', next);
      return next;
    });
  };
  // 支援獨立新分頁直接開啟個股全螢幕技術分析走勢圖 (?chart=2330 或 ?stock=2330)
  const [standaloneChartCode, setStandaloneChartCode] = useState<string | null>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('chart') || params.get('stock') || null;
  });
  // 支援獨立新分頁直接開啟證券庫存損益試算表 (?view=vault-detail 或 ?vault=detail)
  const [isStandaloneVault, setIsStandaloneVault] = useState<boolean>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('view') === 'vault-detail' || params.get('vault') === 'detail';
  });

  useEffect(() => {
    const handlePopState = () => {
      const params = new URLSearchParams(window.location.search);
      setStandaloneChartCode(params.get('chart') || params.get('stock') || null);
      setIsStandaloneVault(params.get('view') === 'vault-detail' || params.get('vault') === 'detail');
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);
  const [isCalendarModalOpen, setIsCalendarModalOpen] = useState(false);
  const [isNewsModalOpen, setIsNewsModalOpen] = useState(false);
  const [upstream, setUpstream] = useState<UpstreamStatus>({
    connected: false,
    loggedIn: false,
    lastQuoteTime: null,
    subscribedCount: 0,
    maxAllowed: 96,
    isMarketOpen: false,
    marketMode: 'auto',
  });
  const [wsConnected, setWsConnected] = useState(false);
  const [modalState, setModalState] = useState<{ isOpen: boolean; mode: 'create' | 'edit' }>({
    isOpen: false,
    mode: 'create',
  });
  const [wealthSummary, setWealthSummary] = useState<{
    totalPnl: number;
    totalCost: number;
    totalMarketValue: number;
    returnPercent: number;
  } | null>(() => cachedBootstrap?.wealthSummary || null);
  const [marketIndices, setMarketIndices] = useState<Record<string, MarketIndexState> | null>(() => cachedBootstrap?.marketIndices || null);

  useEffect(() => {
    const el = tsePillRef.current;
    if (!el) return;
    const updateWidth = () => {
      const w = Math.round(el.getBoundingClientRect().width);
      if (w > 0) setTsePillWidth(w);
    };
    updateWidth();
    const ro = new ResizeObserver(updateWidth);
    ro.observe(el);
    return () => ro.disconnect();
  }, [marketIndices?.TSE?.price]);
  const [indicators, setIndicators] = useState<Record<string, StockMaSummary>>(() => cachedBootstrap?.indicators || {});
  const [marketCalendar, setMarketCalendar] = useState<MarketCalendarStatus | null>(() => cachedBootstrap?.marketCalendar || null);

  const [announcements, setAnnouncements] = useState<Record<string, StockAnnouncement[]>>(() => cachedBootstrap?.announcements || {});

  // 判斷台股現貨與期貨市場是否處於開盤狀態與膠囊標籤資訊 (依據 TW_MARKET_HOLIDAY_DETECTION_GUIDE.md 權威判定)
  const twMarketBadge = useMemo(() => {
    // 1. 若後端已提供權威 marketCalendar，優先採用
    if (marketCalendar) {
      return {
        isOpen: marketCalendar.isOpen,
        badgeLabel: marketCalendar.badgeLabel,
        badgeType: marketCalendar.badgeType,
      };
    }
    // 2. 備援前端判定
    const status = marketIndices?.TSE?.marketStatus;
    if (status === 'open') return { isOpen: true, badgeLabel: '開盤中', badgeType: 'open' };
    const now = new Date();
    const twDate = new Date(now.toLocaleString('en-US', { timeZone: 'Asia/Taipei' }));
    const day = twDate.getDay();
    if (day === 0 || day === 6) return { isOpen: false, badgeLabel: '週末休市', badgeType: 'weekend' };
    const mins = twDate.getHours() * 60 + twDate.getMinutes();
    if (status === 'close' && mins >= 540 && mins < 810) {
      return { isOpen: false, badgeLabel: '休市中', badgeType: 'closed' };
    }
    if (mins < 540) return { isOpen: false, badgeLabel: '未開盤', badgeType: 'closed' };
    if (mins >= 810) return { isOpen: false, badgeLabel: '已收盤', badgeType: 'closed' };
    return { isOpen: true, badgeLabel: '開盤中', badgeType: 'open' };
  }, [marketCalendar, marketIndices?.TSE?.marketStatus]);

  // 檢視模式：電腦預設為 'table' (完整表格)，手機預設為 'card' (兩行卡片)
  const [viewMode, setViewMode] = useState<'table' | 'card'>(() => {
    const saved = localStorage.getItem('stock_browser_view_mode');
    if (saved === 'table' || saved === 'card') return saved;
    return typeof window !== 'undefined' && window.innerWidth <= 768 ? 'card' : 'table';
  });

  // 主題模式：'light' (日間) 或 'dark' (夜間)
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    const saved = localStorage.getItem('stock_browser_theme');
    if (saved === 'light' || saved === 'dark') return saved;
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('stock_browser_theme', theme);
  }, [theme]);

  const handleToggleTheme = () => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
  };

  const handleToggleViewMode = (mode: 'table' | 'card') => {
    setViewMode(mode);
    localStorage.setItem('stock_browser_view_mode', mode);
  };

  // 卡片排序整理模式 (關閉時卡片純淨無箭頭，開啟時提供 ↑ ↓ ✕ 順序微調)
  const [isReorderMode, setIsReorderMode] = useState(false);

  // 手機底部導覽列狀態聯動
  const activeMobileTab: MobileNavTab = useMemo(() => {
    if (isDrawerOpen) {
      if (drawerTab === 'order') return 'order';
      return 'vault';
    }
    return 'watchlist';
  }, [isDrawerOpen, drawerTab]);

  const handleSelectMobileTab = (tab: MobileNavTab) => {
    if (tab === 'watchlist') {
      setIsDrawerOpen(false);
    } else if (tab === 'vault') {
      if (!isVaultAuthenticated()) {
        setIsVaultPasswordModalOpen(true);
        return;
      }
      setDrawerTab('vault');
      setIsDrawerOpen(true);
    } else if (tab === 'order') {
      if (!isVaultAuthenticated()) {
        setIsVaultPasswordModalOpen(true);
        return;
      }
      setDrawerTab('order');
      setIsDrawerOpen(true);
    } else if (tab === 'calendar') {
      setIsCalendarModalOpen(true);
    } else if (tab === 'news') {
      setIsNewsModalOpen(true);
    }
  };

  const flashTimerRef = useRef<number | null>(null);
  const inFlightBootstrapRef = useRef<Promise<void> | null>(null);
  const watchlistChangedTimerRef = useRef<number | null>(null);

  // 載入初始 Bootstrap（具備在途請求去重防禦）
  const loadBootstrap = useCallback(async () => {
    if (inFlightBootstrapRef.current) {
      return inFlightBootstrapRef.current;
    }
    const promise = (async () => {
      try {
        const data = await fetchBootstrap();
        saveBootstrapCache(data);
        setGroups(data.groups);
        setPausedCodes(new Set(data.pausedCodes || []));
        setQuotes((prev) => ({ ...prev, ...data.quotes }));
        if (data.announcements) {
          setAnnouncements(data.announcements);
        }
        if (data.positions) {
          setPositions(data.positions);
        }
        setUpstream(data.upstream);
        if (data.wealthSummary) {
          setWealthSummary(data.wealthSummary);
        }
        if (data.marketIndices) {
          setMarketIndices(data.marketIndices);
        }
        if (data.tsmcSpread) {
          setTsmcSpread(data.tsmcSpread);
        }
        if (data.marketCalendar) {
          setMarketCalendar(data.marketCalendar);
        }
        if (data.indicators) {
          setIndicators(data.indicators);
        }
        setActiveGroupId((prev) => {
          if (prev && prev !== 'g-vault' && data.groups.some((g) => g.id === prev && g.name !== '財神庫' && g.name !== '財神金庫')) return prev;
          const firstWatchlist = data.groups.find((g) => g.id !== 'g-vault' && g.name !== '財神庫' && g.name !== '財神金庫');
          return firstWatchlist?.id || data.groups[0]?.id || null;
        });
      } catch (e) {
        console.error('Failed to load bootstrap data:', e);
      } finally {
        inFlightBootstrapRef.current = null;
      }
    })();
    inFlightBootstrapRef.current = promise;
    return promise;
  }, []);

  useEffect(() => {
    if (activeGroupId) {
      setActiveGroup(activeGroupId);
    }
  }, [activeGroupId]);

  useEffect(() => {
    loadBootstrap();

    // 註冊 WebSocket 連線與訊息監聽
    wsClient.connect();
    const unsubStatus = wsClient.onStatus((connected) => {
      setWsConnected(connected);
    });

    const unsubMsg = wsClient.onMessage((msg: WebSocketMessage) => {
      if (msg.type === 'snapshot') {
        const nextQuotes: Record<string, QuoteState> = {};
        for (const q of msg.quotes) {
          nextQuotes[q.code] = q;
        }
        setQuotes((prev) => ({ ...prev, ...nextQuotes }));
        if (msg.positions) setPositions(msg.positions);
        if (msg.wealthSummary) setWealthSummary(msg.wealthSummary);
        if (msg.marketIndices) setMarketIndices(msg.marketIndices);
        if (msg.tsmcSpread) setTsmcSpread(msg.tsmcSpread);
        if (msg.upstream) setUpstream((prev) => ({ ...prev, ...msg.upstream }));
      } else if (msg.type === 'quote_delta') {
        if (msg.wealthSummary) setWealthSummary(msg.wealthSummary);
        if (msg.marketIndices) setMarketIndices(msg.marketIndices);
        if (msg.tsmcSpread) setTsmcSpread(msg.tsmcSpread);
        if (msg.upstream) setUpstream((prev) => ({ ...prev, ...msg.upstream }));

        if (msg.quotes && msg.quotes.length > 0) {
          const changedCodes = new Set<string>();
          setQuotes((prev) => {
            const next = { ...prev };
            for (const q of msg.quotes) {
              next[q.code] = q;
              changedCodes.add(q.code);
            }
            return next;
          });

          // 觸發閃爍效果
          setDirtyCodes(changedCodes);
          if (flashTimerRef.current) window.clearTimeout(flashTimerRef.current);
          flashTimerRef.current = window.setTimeout(() => {
            setDirtyCodes(new Set());
          }, 700);
        }
      } else if (msg.type === 'kline_backfilled') {
        setKlineBackfillSeq((s) => s + 1);
        if (msg.code) {
          fetchStockIndicators([msg.code])
            .then((res) => {
              if (res && Object.keys(res).length > 0) {
                setIndicators((prev) => ({ ...prev, ...res }));
              }
            })
            .catch(() => {});
        }
      } else if (msg.type === 'fib_levels_updated') {
        if (Array.isArray(msg.levels) && msg.levels.length === 5) {
          window.dispatchEvent(new CustomEvent('stockbrowser:fib_levels_updated', { detail: msg.levels }));
        }
      } else if (msg.type === 'watchlist_changed') {
        // 自選清單異動：防抖 400ms 避免短時間並發請求風暴
        if (watchlistChangedTimerRef.current) {
          window.clearTimeout(watchlistChangedTimerRef.current);
        }
        watchlistChangedTimerRef.current = window.setTimeout(() => {
          loadBootstrap();
          watchlistChangedTimerRef.current = null;
        }, 400);
      } else if (msg.type === 'order_deal') {
        const deal = msg.data;
        const newToastId = `${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
        setDealToasts((prev) => [{ ...deal, id: newToastId }, ...prev].slice(0, 5));

        // 觸發全域自訂事件，讓下單側欄自動即時重新載入最新委託與成交狀態
        window.dispatchEvent(new CustomEvent('stockbrowser:order_deal', { detail: deal }));

        // 桌面原生 Notification (若在背景或最小化視窗)
        if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
          try {
            new Notification(`委託成交：${deal.name} (${deal.code})`, {
              body: `${deal.action === 'Buy' ? '🔴 買進' : '🟢 賣出'} ${deal.quantity.toLocaleString()} ${deal.unit} @ $${deal.price}`,
              icon: '/favicon.ico',
            });
          } catch (e) {
            console.debug('Notification error:', e);
          }
        }
      } else if (msg.type === 'smart_order_triggered') {
        const alert = msg.data;
        const newToastId = `smart_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
        setSmartToasts((prev) => {
          if (prev.some((t) => t.orderId === alert.orderId)) {
            return prev;
          }
          return [{ ...alert, id: newToastId }, ...prev].slice(0, 5);
        });

        window.dispatchEvent(new CustomEvent('stockbrowser:smart_order_triggered', { detail: alert }));

        if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
          try {
            new Notification(`智慧預約單達標：${alert.name} (${alert.code})`, {
              body: alert.triggerReason,
              icon: '/favicon.ico',
            });
          } catch (e) {
            console.debug('Notification error:', e);
          }
        }
      }
    });

    // 處理頁面從休眠 / 背景返回前景
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        loadBootstrap();
        if (!wsClient.isConnected) {
          wsClient.connect();
        }
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      unsubStatus();
      unsubMsg();
      wsClient.disconnect();
      document.removeEventListener('visibilitychange', handleVisibility);
      if (flashTimerRef.current) window.clearTimeout(flashTimerRef.current);
      if (watchlistChangedTimerRef.current) window.clearTimeout(watchlistChangedTimerRef.current);
    };
  }, [loadBootstrap]);

  // 處理來自外部 Deep Link（如 Discord 警報通知連結）直達下單
  useEffect(() => {
    try {
      const urlParams = new URLSearchParams(window.location.search);
      const action = urlParams.get('action');
      const code = urlParams.get('code');
      if (action === 'confirm_smart_order' || action === 'order') {
        const targetCode = code ? code.trim().toUpperCase() : '2330';
        const rawQty = urlParams.get('qty');
        const rawPrice = urlParams.get('price');
        const rawUnit = urlParams.get('unit'); // 'share' | 'lot'
        const rawAction = urlParams.get('order_action'); // 'sell' | 'buy'

        const params = {
          action: (rawAction === 'buy' ? 'buy' : 'sell') as 'buy' | 'sell',
          unit: (rawUnit === 'lot' ? 'lot' : 'share') as 'lot' | 'share',
          price: rawPrice ? parseFloat(rawPrice) : undefined,
          qty: rawQty ? parseInt(rawQty, 10) : undefined,
          autoPromptConfirm: true,
        };

        setPendingOrderCode(targetCode);
        setPendingOrderParams(params);

        // 依使用者要求方式 B：仍需先經過安全密碼驗證
        if (!isVaultAuthenticated()) {
          setIsVaultPasswordModalOpen(true);
        } else {
          setOrderTargetCode(targetCode);
          setDrawerTab('order');
          setIsDrawerOpen(true);
        }

        // 清理網址 query 參數，避免重整頁面時重複彈出
        window.history.replaceState({}, '', window.location.pathname);
      }
    } catch (e) {
      console.error('Failed to parse URL query params:', e);
    }
  }, []);

  // 目前選取的群組 (排除財神金庫，財神金庫由左側輔助視窗獨立呈現)
  const watchlistGroups = groups.filter((g) => g.id !== 'g-vault' && g.name !== '財神庫' && g.name !== '財神金庫');
  const activeGroup = watchlistGroups.find((g) => g.id === activeGroupId) || watchlistGroups[0] || null;

  // 新增個股 (樂觀更新，立即在 < 16ms 內更新 UI，消除重載全量 bootstrap)
  const handleAddStock = async (
    code: string,
    meta?: { name?: string; exchange?: string; securityType?: string }
  ) => {
    if (!activeGroup) return;
    const rawCode = code.trim();
    const isDivider = rawCode.startsWith('/') || meta?.securityType === 'DIVIDER';
    const cleanCode = isDivider ? `/${rawCode.replace(/^\/+/, '').trim()}` : rawCode.toUpperCase();

    // 1. 本地防呆檢查：系統群組保護（財神金庫與財神簿為券商自動同步持股，不可手動新增；選手區則開放手動與星號新增）
    if (activeGroup.id === 'g-wealth' || activeGroup.id === 'g-vault' || activeGroup.name === '財神簿' || activeGroup.name === '財神庫' || activeGroup.name === '財神金庫') {
      throw new Error('『財神簿』由永豐證券庫存自動同步，請切換至自選組合或選手區以新增個股');
    }

    // 2. 本地重複檢查
    if (activeGroup.items.some((it) => it.code === cleanCode)) {
      throw new Error(`${isDivider ? '分隔標籤' : '商品'} ${cleanCode} 已在此自選組合「${activeGroup.name}」中`);
    }

    // 3. 訂閱配額檢查（產業分隔標籤不佔用永豐 API 訂閱額度）
    if (!isDivider) {
      const allCurrentCodes = new Set(groups.flatMap((g) => g.items.map((i) => i.code)));
      if (!allCurrentCodes.has(cleanCode) && upstream.subscribedCount >= upstream.maxAllowed) {
        throw new Error(`已達到自選股上限 (${upstream.maxAllowed} 檔)，無法再訂閱新商品`);
      }
    }

    // 4. 建立暫時性樂觀項目
    const tempId = `temp-${Date.now()}-${cleanCode}`;
    const optimisticItem: WatchlistItem = {
      id: tempId,
      groupId: activeGroup.id,
      code: cleanCode,
      name: meta?.name || cleanCode,
      exchange: meta?.exchange || 'TSE',
      securityType: meta?.securityType || 'STOCK',
      position: activeGroup.items.length,
    };

    // 5. 立即更新 UI (樂觀更新，< 16ms 呈現)
    setGroups((prev) =>
      prev.map((g) => {
        if (g.id === activeGroup.id) {
          return { ...g, items: [...g.items, optimisticItem] };
        }
        return g;
      })
    );

    try {
      // 6. 背景呼叫 API 新增
      const realItem = await addItem(activeGroup.id, cleanCode);

      // 7. 將暫時項目替換為後端確認之完整項目，消除 loadBootstrap 重載
      setGroups((prev) =>
        prev.map((g) => {
          if (g.id === activeGroup.id) {
            return {
              ...g,
              items: g.items.map((it) => (it.id === tempId ? realItem : it)),
            };
          }
          return g;
        })
      );

      // 8. 補充獲取該新增股票的 MA 指標與近 19 日歷史收盤價，供即時均線計算
      fetchStockIndicators([cleanCode])
        .then((newInd) => {
          if (newInd && newInd[cleanCode]) {
            setIndicators((prev) => ({ ...prev, [cleanCode]: newInd[cleanCode] }));
          }
        })
        .catch(() => {});
    } catch (err: any) {
      // 8. 失敗時回滾樂觀更新
      setGroups((prev) =>
        prev.map((g) => {
          if (g.id === activeGroup.id) {
            return {
              ...g,
              items: g.items.filter((it) => it.id !== tempId),
            };
          }
          return g;
        })
      );
      throw err;
    }
  };

  // 移除個股 (樂觀更新，消除 loadBootstrap 重載)
  const handleRemoveStock = async (code: string) => {
    if (!activeGroup) return;
    const removedItem = activeGroup.items.find((it) => it.code === code);
    if (!removedItem) return;

    // 立即從 UI 移除
    setGroups((prev) =>
      prev.map((g) => {
        if (g.id === activeGroup.id) {
          return {
            ...g,
            items: g.items.filter((it) => it.code !== code),
          };
        }
        return g;
      })
    );

    try {
      await removeItem(activeGroup.id, code);
    } catch (err: any) {
      // 失敗時回滾還原
      setGroups((prev) =>
        prev.map((g) => {
          if (g.id === activeGroup.id) {
            return {
              ...g,
              items: [...g.items, removedItem].sort((a, b) => a.position - b.position),
            };
          }
          return g;
        })
      );
      throw err;
    }
  };

  // 全域切換個股即時報價訂閱狀態（停止訂閱 / 恢復訂閱）
  const handleTogglePauseSubscription = async (code: string) => {
    const norm = code.trim().toUpperCase();
    const wasPaused = pausedCodes.has(norm);

    // 樂觀更新 UI
    setPausedCodes((prev) => {
      const next = new Set(prev);
      if (wasPaused) {
        next.delete(norm);
      } else {
        next.add(norm);
      }
      return next;
    });

    try {
      const res = await togglePauseSubscription(norm);
      setPausedCodes(new Set(res.pausedCodes || []));
    } catch (err) {
      // 失敗時回滾
      setPausedCodes((prev) => {
        const next = new Set(prev);
        if (wasPaused) {
          next.add(norm);
        } else {
          next.delete(norm);
        }
        return next;
      });
      console.error('Failed to toggle subscription pause:', err);
    }
  };

  // 選手區快速觀察名單快取與切換
  const candidateGroup = groups.find((g) => g.id === 'g-candidate' || g.name === '選手區');
  const candidateCodes = useMemo(
    () => new Set(candidateGroup?.items.map((it) => it.code) || []),
    [candidateGroup]
  );

  const handleToggleCandidate = async (code: string) => {
    const cleanCode = code.trim().toUpperCase();
    const candGroup = groups.find((g) => g.id === 'g-candidate' || g.name === '選手區');
    if (!candGroup) return;

    const isStarred = candidateCodes.has(cleanCode);
    if (isStarred) {
      // 1. 取消星號：從選手區移除（原群組不受影響）
      setGroups((prev) =>
        prev.map((g) => {
          if (g.id === candGroup.id) {
            return {
              ...g,
              items: g.items.filter((it) => it.code !== cleanCode),
            };
          }
          return g;
        })
      );

      try {
        await removeItem(candGroup.id, cleanCode);
      } catch (err: any) {
        console.error('Failed to remove from candidate group:', err);
        await loadBootstrap();
      }
    } else {
      // 2. 按下星號：將該股純複製到選手區內（原群組保留，單純複製不增加重複訂閱）
      const q = quotes[cleanCode];
      let name = q?.name || cleanCode;
      let exchange = q?.exchange || 'TSE';
      let securityType = q?.securityType || 'STOCK';
      for (const g of groups) {
        const found = g.items.find((it) => it.code === cleanCode);
        if (found) {
          name = found.name || name;
          exchange = found.exchange || exchange;
          securityType = found.securityType || securityType;
          break;
        }
      }

      const tempId = `temp-${Date.now()}-${cleanCode}`;
      const optimisticItem: WatchlistItem = {
        id: tempId,
        groupId: candGroup.id,
        code: cleanCode,
        name,
        exchange,
        securityType,
        position: candGroup.items.length,
      };

      setGroups((prev) =>
        prev.map((g) => {
          if (g.id === candGroup.id) {
            return {
              ...g,
              items: [...g.items, optimisticItem],
            };
          }
          return g;
        })
      );

      try {
        const realItem = await addItem(candGroup.id, cleanCode);
        setGroups((prev) =>
          prev.map((g) => {
            if (g.id === candGroup.id) {
              return {
                ...g,
                items: g.items.map((it) => (it.id === tempId ? realItem : it)),
              };
            }
            return g;
          })
        );
      } catch (err: any) {
        console.error('Failed to add to candidate group:', err);
        if (!err.message?.includes('已存在')) {
          alert(err.message || '加入選手區失敗');
        }
        await loadBootstrap();
      }
    }
  };

  // 快速追蹤區（1~8 號熱門個股固定槽位，LocalStorage 本地記憶保存）
  const [quickTrackedStocks, setQuickTrackedStocks] = useState<QuickTrackedStock[]>(() => {
    try {
      const saved = localStorage.getItem('stock_browser_quick_tracker');
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed)) return parsed.slice(0, 8);
      }
    } catch (e) {
      console.error('Failed to load quick tracker from localStorage:', e);
    }
    return [];
  });
  const [quickTrackToast, setQuickTrackToast] = useState<string | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem('stock_browser_quick_tracker', JSON.stringify(quickTrackedStocks));
    } catch (e) {
      console.error('Failed to save quick tracker to localStorage:', e);
    }
  }, [quickTrackedStocks]);

  useEffect(() => {
    if (quickTrackToast) {
      const timer = window.setTimeout(() => setQuickTrackToast(null), 3500);
      return () => window.clearTimeout(timer);
    }
  }, [quickTrackToast]);

  const quickTrackedCodes = useMemo(
    () => new Set(quickTrackedStocks.filter((s) => (s.mode || 'quote') === 'quote').map((s) => s.code)),
    [quickTrackedStocks]
  );

  const quickTrackedVaultCodes = useMemo(
    () => new Set(quickTrackedStocks.filter((s) => s.mode === 'vault').map((s) => s.code)),
    [quickTrackedStocks]
  );

  const handleToggleQuickTrack = useCallback((code: string, name?: string, exchange?: string, mode: QuickTrackMode = 'quote') => {
    const cleanCode = code.trim().toUpperCase();
    setQuickTrackedStocks((prev) => {
      const exists = prev.some((s) => s.code === cleanCode && (s.mode || 'quote') === mode);
      if (exists) {
        // 取消追蹤：自快速追蹤區移除並自動遞補
        return prev.filter((s) => !(s.code === cleanCode && (s.mode || 'quote') === mode));
      } else {
        // 新增追蹤：防呆檢查是否已達 8 檔上限
        if (prev.length >= 8) {
          setQuickTrackToast('快速追蹤區已滿 8 檔，請先移除其他個股');
          return prev;
        }
        const stockName = name || quotes[cleanCode]?.name || cleanCode;
        const stockExchange = exchange || quotes[cleanCode]?.exchange || 'TSE';
        return [...prev, { code: cleanCode, name: stockName, exchange: stockExchange, mode }];
      }
    });
  }, [quotes]);

  const handleRemoveQuickTrack = useCallback((code: string, mode: QuickTrackMode = 'quote') => {
    const cleanCode = code.trim().toUpperCase();
    setQuickTrackedStocks((prev) => prev.filter((s) => !(s.code === cleanCode && (s.mode || 'quote') === mode)));
  }, []);

  const handleReorderQuickTrack = useCallback((fromIndex: number, toIndex: number) => {
    setQuickTrackedStocks((prev) => {
      if (fromIndex < 0 || fromIndex >= prev.length) return prev;
      const targetIndex = Math.max(0, Math.min(prev.length - 1, toIndex));
      if (fromIndex === targetIndex) return prev;
      const next = [...prev];
      const [moved] = next.splice(fromIndex, 1);
      next.splice(targetIndex, 0, moved);
      return next;
    });
  }, []);

  // 移動排序
  const handleMoveStock = async (index: number, direction: 'up' | 'down') => {
    if (!activeGroup) return;
    const targetIdx = direction === 'up' ? index - 1 : index + 1;
    if (targetIdx < 0 || targetIdx >= activeGroup.items.length) return;

    const newItems = [...activeGroup.items];
    const temp = newItems[index];
    newItems[index] = newItems[targetIdx];
    newItems[targetIdx] = temp;

    // 樂觀更新
    const nextCodes = newItems.map((i) => i.code);
    setGroups((prev) =>
      prev.map((g) => {
        if (g.id === activeGroup.id || ((activeGroup.id === 'g-wealth' || activeGroup.id === 'g-vault') && (g.id === 'g-wealth' || g.id === 'g-vault'))) {
          const itemMap = new Map(g.items.map((it) => [it.code, it]));
          const reordered = nextCodes.map((c) => itemMap.get(c)).filter(Boolean);
          const remaining = g.items.filter((it) => !nextCodes.includes(it.code));
          return { ...g, items: [...reordered, ...remaining] as typeof g.items };
        }
        return g;
      })
    );
    await reorderItems(activeGroup.id, nextCodes);
  };

  // 拖曳任意位置排序
  const handleReorderItems = async (fromIndex: number, toIndex: number) => {
    if (!activeGroup) return;
    const newItems = [...activeGroup.items];
    const [moved] = newItems.splice(fromIndex, 1);
    newItems.splice(toIndex, 0, moved);

    const nextCodes = newItems.map((i) => i.code);
    setGroups((prev) =>
      prev.map((g) => {
        if (g.id === activeGroup.id || ((activeGroup.id === 'g-wealth' || activeGroup.id === 'g-vault') && (g.id === 'g-wealth' || g.id === 'g-vault'))) {
          const itemMap = new Map(g.items.map((it) => [it.code, it]));
          const reordered = nextCodes.map((c) => itemMap.get(c)).filter(Boolean);
          const remaining = g.items.filter((it) => !nextCodes.includes(it.code));
          return { ...g, items: [...reordered, ...remaining] as typeof g.items };
        }
        return g;
      })
    );
    await reorderItems(activeGroup.id, nextCodes);
  };

  // 側邊欄持股自訂排序 (財神金庫 / 財神簿，雙向同步財神簿與財神金庫組合)
  const handleReorderPositions = async (nextCodes: string[]) => {
    setGroups((prev) =>
      prev.map((g) => {
        if (g.id === 'g-wealth' || g.id === 'g-vault' || g.name === '財神簿' || g.name === '財神庫' || g.name === '財神金庫') {
          const itemMap = new Map(g.items.map((it) => [it.code, it]));
          const reordered = nextCodes
            .map((c) => itemMap.get(c))
            .filter((it): it is typeof g.items[0] => Boolean(it));
          const remaining = g.items.filter((it) => !nextCodes.includes(it.code));
          return { ...g, items: [...reordered, ...remaining] };
        }
        return g;
      })
    );
    await reorderItems('g-wealth', nextCodes);
  };

  // 組合管理
  const handleCreateGroup = async (name: string) => {
    const created = await createGroup(name);
    await loadBootstrap();
    setActiveGroupId(created.id);
  };

  const handleRenameGroup = async (id: string, name: string) => {
    await updateGroup(id, { name });
    await loadBootstrap();
  };

  const handleDeleteGroup = async (id: string) => {
    await deleteGroup(id);
    await loadBootstrap();
  };

  const handleReorderGroups = async (nextGroupIds: string[]) => {
    // 樂觀更新
    setGroups((prev) => {
      const groupMap = new Map(prev.map((g) => [g.id, g]));
      const systemGroups = prev.filter((g) => g.id === 'g-vault' || g.id === 'g-wealth' || g.id === 'g-candidate' || g.name === '財神庫' || g.name === '財神金庫' || g.name === '財神簿' || g.name === '選手區' || g.isSystemGroup);
      const customReordered = nextGroupIds.map((id) => groupMap.get(id)).filter(Boolean) as typeof prev;
      const remaining = prev.filter((g) => !systemGroups.some((sg) => sg.id === g.id) && !nextGroupIds.includes(g.id));
      return [...systemGroups, ...customReordered, ...remaining];
    });
    try {
      await reorderGroups(nextGroupIds);
    } catch (e: any) {
      console.error('Failed to reorder groups:', e);
    }
  };

  // 點選任一個股最右側下單按鈕：需財神金庫密碼通過後方可開啟財神筆
  const handleOpenOrder = (code: string) => {
    if (!isVaultAuthenticated()) {
      setPendingOrderCode(code);
      setIsVaultPasswordModalOpen(true);
      return;
    }
    setOrderTargetCode(code);
    setDrawerTab('order');
    setIsDrawerOpen(true);
  };

  // 點擊智慧預約單警報 Toast：開啟財神筆下單抽屜並自動帶入該檔股號、數量與觸發價
  const handleClickSmartToast = useCallback((toast: SmartToastItem) => {
    setPendingOrderParams({
      action: 'sell',
      unit: toast.unit === 'lot' ? 'lot' : 'share',
      qty: toast.quantity,
      price: toast.price,
    });
    if (!isVaultAuthenticated()) {
      setPendingOrderCode(toast.code);
      setIsVaultPasswordModalOpen(true);
      return;
    }
    setOrderTargetCode(toast.code);
    setDrawerTab('order');
    setIsDrawerOpen(true);
  }, []);

  // 全域快捷鍵：Alt (Option) + 1/2 開啟財神筆快速下單區 (買進整股/賣出整股)，Alt + 3 開啟今日交易單
  useEffect(() => {
    const handleGlobalOrderShortcut = (e: KeyboardEvent) => {
      if (standaloneChartCode || isStandaloneVault || isVaultPasswordModalOpen) return;
      if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;

      if (e.code === 'Digit3') {
        e.preventDefault();
        e.stopPropagation();

        setPendingOrderParams({ focusOrders: true });
        if (!isVaultAuthenticated()) {
          setIsVaultPasswordModalOpen(true);
          return;
        }
        setDrawerTab('order');
        setIsDrawerOpen(true);
        return;
      }

      const shortcutMap: Record<string, { action: 'buy' | 'sell'; unit: 'lot' | 'share' }> = {
        Digit1: { action: 'buy', unit: 'lot' },
        Digit2: { action: 'sell', unit: 'lot' },
      };
      const matched = shortcutMap[e.code];
      if (!matched) return;

      e.preventDefault();
      e.stopPropagation();

      setPendingOrderParams({
        action: matched.action,
        unit: matched.unit,
        clearQty: true,
        useRealtimePrice: true,
        focusForm: true,
      });

      if (!isVaultAuthenticated()) {
        setIsVaultPasswordModalOpen(true);
        return;
      }

      setDrawerTab('order');
      setIsDrawerOpen(true);
    };

    window.addEventListener('keydown', handleGlobalOrderShortcut);
    return () => window.removeEventListener('keydown', handleGlobalOrderShortcut);
  }, [standaloneChartCode, isStandaloneVault, isVaultPasswordModalOpen]);

  const [kbarsQuotaInfo, setKbarsQuotaInfo] = useState<{
    exhausted: boolean;
    dailyBytes: number;
    budgetBytes: number;
    dailyCount: number;
    usageSource: 'shioaji_api' | 'local_estimate';
  }>({
    exhausted: false,
    dailyBytes: 0,
    budgetBytes: 500 * 1024 * 1024,
    dailyCount: 0,
    usageSource: 'local_estimate',
  });

  useEffect(() => {
    if (standaloneChartCode || isStandaloneVault) return;
    let cancelled = false;
    const pollHealth = async () => {
      try {
        const h = await fetchSystemHealth();
        if (!cancelled && h) {
          setKbarsQuotaInfo({
            exhausted: Boolean(h.kbarsQuotaExhausted),
            dailyBytes: typeof h.kbarsDailyBytes === 'number' ? h.kbarsDailyBytes : 0,
            budgetBytes: typeof h.kbarsDailyBudgetBytes === 'number' ? h.kbarsDailyBudgetBytes : 500 * 1024 * 1024,
            dailyCount: typeof h.kbarsDailyCount === 'number' ? h.kbarsDailyCount : 0,
            usageSource: h.kbarsUsageSource === 'shioaji_api' ? 'shioaji_api' : 'local_estimate',
          });
        }
      } catch {
        // 忽略偶發健康檢查失敗，避免干擾主畫面
      }
    };
    pollHealth();
    const timer = window.setInterval(pollHealth, 30000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [standaloneChartCode, isStandaloneVault]);

  // 定時載入 USD/TWD 即時匯率 (初始載入 + 每 30 秒輪詢)
  const loadForex = useCallback(async (force: boolean = false) => {
    try {
      setIsForexLoading(true);
      const data = await fetchForexUsdTwd(force);
      setForexData(data);
    } catch (e) {
      console.error('Failed to load forex data:', e);
    } finally {
      setIsForexLoading(false);
    }
  }, []);

  useEffect(() => {
    loadForex();
    const interval = setInterval(() => {
      loadForex();
    }, 30000);
    return () => clearInterval(interval);
  }, [loadForex]);

  useEffect(() => {
    // 定期輪詢最新公告與即時自結營收 (每 60 秒)，並在視窗重新聚焦時立即刷新
    const refreshAnns = async () => {
      try {
        const fresh = await fetchAnnouncements();
        if (fresh && Object.keys(fresh).length > 0) {
          setAnnouncements(fresh);
        }
      } catch (e) {
        // silent background poll error
      }
    };

    const interval = setInterval(refreshAnns, 60000);
    const handleFocus = () => {
      refreshAnns();
    };
    window.addEventListener('focus', handleFocus);

    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', handleFocus);
    };
  }, []);

  const isVaultGroup = activeGroup?.id === 'g-vault' || activeGroup?.name === '財神庫' || activeGroup?.name === '財神金庫';
  const isWealthGroup = activeGroup?.id === 'g-wealth' || activeGroup?.name === '財神簿';
  const isCandidateGroup = activeGroup?.id === 'g-candidate' || activeGroup?.name === '選手區';
  const isHoldingGroup = isVaultGroup || isWealthGroup;
  const isSystemGroup = isHoldingGroup || isCandidateGroup || Boolean(activeGroup?.isSystemGroup);

  // 獨立新分頁全螢幕個股技術分析圖渲染
  if (standaloneChartCode) {
    const urlParams = new URLSearchParams(window.location.search);
    const initialTab = (urlParams.get('tab') as any) || 'kd';
    const quote = quotes[standaloneChartCode];
    const currentPrice = quote?.last ?? null;
    const changePercent = quote?.changePercent ?? null;
    const oddLotPrice = quote?.oddLotLast ?? null;
    const previousClose = quote?.previousClose ?? null;

    return (
      <div className="standalone-chart-app" data-theme={theme}>
        <StockChartDrawer
          code={standaloneChartCode}
          isOpen={true}
          isStandalone={true}
          onClose={() => {
            // 1. 若為 script 開啟，優先將焦點切換回原分頁並關閉當前獨立分頁
            try {
              if (window.opener && !window.opener.closed) {
                window.opener.focus();
                window.close();
                return;
              }
            } catch (e) {
              console.warn('Failed to focus opener:', e);
            }

            // 2. 嘗試關閉此獨立分頁
            window.close();

            // 3. 備援機制：若非 script 開啟 (例如直接貼上網址)，瀏覽器可能會阻止 window.close()
            // 此時清除 query param 倒回本分頁的總覽清單
            setTimeout(() => {
              const url = new URL(window.location.href);
              url.searchParams.delete('chart');
              url.searchParams.delete('stock');
              url.searchParams.delete('tab');
              window.history.pushState({}, '', url.pathname + (url.search ? url.search : ''));
              setStandaloneChartCode(null);
            }, 100);
          }}
          theme={theme}
          onToggleTheme={handleToggleTheme}
          currentPrice={currentPrice}
          changePercent={changePercent}
          oddLotPrice={oddLotPrice}
          previousClose={previousClose}
          open={quote?.open ?? null}
          high={quote?.high ?? null}
          low={quote?.low ?? null}
          totalVolume={quote?.totalVolume ?? null}
          isSimulated={quote?.isSimulated ?? false}
          dataStatus={quote?.dataStatus}
          isChartLiveWindow={upstream.isChartLiveWindow}
          twMarketCalendar={marketCalendar}
          backfillTrigger={klineBackfillSeq}
          initialTab={initialTab}
          defaultInterval={defaultKlineInterval}
        />
      </div>
    );
  }

  // 獨立新分頁全螢幕證券庫存損益試算表渲染 (對齊 1.png)
  if (isStandaloneVault) {
    return (
      <div className="standalone-vault-app" data-theme={theme}>
        <VaultDetailView
          positions={positions}
          quotes={quotes}
          wealthSummary={wealthSummary}
          dirtyCodes={dirtyCodes}
          theme={theme}
          onToggleTheme={handleToggleTheme}
          onRefresh={loadBootstrap}
          onOpenChart={(code) => {
            window.open(`?chart=${code}`, '_blank');
          }}
        />
      </div>
    );
  }

  return (
    <div className="stock-browser-app">
      {viewMode === 'table' && (
        <QuickTrackerBar
          trackedStocks={quickTrackedStocks}
          quotes={quotes}
          positions={positions}
          toastMessage={quickTrackToast}
          onDismissToast={() => setQuickTrackToast(null)}
          onRemoveTrack={handleRemoveQuickTrack}
          onReorderTrack={handleReorderQuickTrack}
          onOpenOrder={handleOpenOrder}
        />
      )}

      <Header
        currentGroupId={activeGroup?.id || null}
        isWealthGroup={isSystemGroup}
        subscribedCount={upstream.subscribedCount}
        maxSubscribed={upstream.maxAllowed}
        wsConnected={wsConnected}
        upstreamConnected={upstream.connected}
        isMarketOpen={upstream.isMarketOpen}
        lastQuoteTime={upstream.lastQuoteTime}
        theme={theme}
        onToggleTheme={handleToggleTheme}
        onRefresh={loadBootstrap}
        onForceReconnect={async () => {
          try {
            await refreshSystemQuotes(true);
            await loadBootstrap();
          } catch (e) {
            console.error('Failed to force reconnect:', e);
          }
        }}
        onAddStock={handleAddStock}
        onOpenCreateGroup={() => setModalState({ isOpen: true, mode: 'create' })}
        onOpenEditGroup={() => setModalState({ isOpen: true, mode: 'edit' })}
        onOpenCalendar={() => setIsCalendarModalOpen(true)}
        onOpenNews={() => setIsNewsModalOpen(true)}
        defaultKlineInterval={defaultKlineInterval}
        onToggleDefaultKlineInterval={handleToggleDefaultKlineInterval}
        kbarsQuotaExhausted={kbarsQuotaInfo.exhausted}
        kbarsDailyBytes={kbarsQuotaInfo.dailyBytes}
        kbarsDailyBudgetBytes={kbarsQuotaInfo.budgetBytes}
        kbarsDailyCount={kbarsQuotaInfo.dailyCount}
        kbarsUsageSource={kbarsQuotaInfo.usageSource}
      />

      <GroupTabs
        groups={groups}
        activeGroupId={activeGroup?.id || null}
        onSelectGroup={(id) => setActiveGroupId(id)}
        onOpenDrawer={() => {
          if (isDrawerOpen) {
            // 已開啟時直接關閉
            setIsDrawerOpen(false);
            return;
          }
          // 未開啟時，開啟財神庫前需驗證密碼
          if (!isVaultAuthenticated()) {
            setIsVaultPasswordModalOpen(true);
            return;
          }
          setDrawerTab('vault');
          setIsDrawerOpen(true);
        }}
        isDrawerOpen={isDrawerOpen}
      />

      {/* 工作區：支援左側並排推擠輔助視窗 (財神庫/財神筆) 與右側自選股行情同時對照 */}
      <div className={`app-workspace ${isDrawerOpen ? 'sidebar-open' : 'sidebar-closed'}`}>
        {isDrawerOpen && (
          <AssistantSidebar
            isOpen={isDrawerOpen}
            onClose={() => {
              setIsDrawerOpen(false);
              setPendingOrderParams(null);
            }}
            activeTab={drawerTab}
            onChangeTab={(tab) => {
              if (tab === 'vault' && !isVaultAuthenticated()) {
                setIsVaultPasswordModalOpen(true);
                return;
              }
              setDrawerTab(tab);
            }}
            positions={positions}
            quotes={quotes}
            wealthSummary={wealthSummary}
            dirtyCodes={dirtyCodes}
            initialOrderCode={orderTargetCode || undefined}
            initialOrderParams={pendingOrderParams || undefined}
            onOrderTargetCodeChange={(code) => setOrderTargetCode(code)}
            orderedCodes={
              groups.find((g) => g.id === 'g-wealth' || g.name === '財神簿')?.items.map((i) => i.code) ||
              groups.find((g) => g.id === 'g-vault' || g.name === '財神庫' || g.name === '財神金庫')?.items.map((i) => i.code) ||
              []
            }
            onLock={() => {
              clearVaultAuthenticated();
              setIsDrawerOpen(false);
            }}
            onRefreshPositions={loadBootstrap}
            onReorderPositions={handleReorderPositions}
            quickTrackedVaultCodes={quickTrackedVaultCodes}
            onToggleQuickTrack={handleToggleQuickTrack}
            onSelectStock={(code) => setSelectedChartCode(code)}
          />
        )}

        <div className="workspace-main">
          {/* 視圖切換列與市場損益資訊列 */}
          <div className={`view-mode-bar ${viewMode === 'card' ? 'view-mode-card' : 'view-mode-table'}`}>
            <div className="view-mode-header-actions">
              {viewMode === 'card' && (
                <button
                  type="button"
                  className={`btn-reorder-toggle ${isReorderMode ? 'active' : ''}`}
                  onClick={() => setIsReorderMode((prev) => !prev)}
                  title={isReorderMode ? '完成排序並返回簡潔模式' : '切換排序整理模式'}
                >
                  {isReorderMode ? '✓ 完成' : '⇅ 排序'}
                </button>
              )}
              <div className="view-mode-toggle">
                <span className="view-toggle-label">檢視模式：</span>
                <div className="toggle-pill-group">
                  <button
                    className={`toggle-pill ${viewMode === 'table' ? 'active' : ''}`}
                    onClick={() => handleToggleViewMode('table')}
                    title="橫向滑動完整表格 (固定商品欄位)"
                  >
                    ⊞ 完整表格
                  </button>
                  <button
                    className={`toggle-pill ${viewMode === 'card' ? 'active' : ''}`}
                    onClick={() => handleToggleViewMode('card')}
                    title="手機兩行式精簡卡片 (無需左右滑動)"
                  >
                    ▤ 兩行卡片
                  </button>
                </div>
              </div>
            </div>

            {marketIndices && (
              <div className="market-indices-summary">
                {marketIndices.TSE && (
                  <div
                    ref={tsePillRef}
                    className="index-pill index-pill-clickable index-pill-primary"
                    onClick={() => {
                      setMarketModalTab('tw');
                      setIsGlobalIndicesModalOpen(true);
                    }}
                    title="點擊放大查看加權指數走勢圖與完整行情"
                  >
                    <span className="index-label">加權</span>
                    <span
                      className={`index-val ${
                        marketIndices.TSE.change > 0
                           ? 'color-up'
                          : marketIndices.TSE.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.TSE.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    </span>
                    <span
                      className={`index-chg ${
                        marketIndices.TSE.change > 0
                          ? 'color-up'
                          : marketIndices.TSE.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.TSE.change > 0
                        ? `▲${marketIndices.TSE.change.toFixed(2)}`
                        : marketIndices.TSE.change < 0
                        ? `▼${Math.abs(marketIndices.TSE.change).toFixed(2)}`
                        : '0.00'}
                      {' '}
                      ({marketIndices.TSE.changePercent > 0 ? '+' : ''}
                      {marketIndices.TSE.changePercent.toFixed(2)}%)
                    </span>
                    {marketIndices.TSE.volumeText && (
                      <span className="index-vol" title="加權指數累積成交金額">
                        成交量 {marketIndices.TSE.volumeText}
                      </span>
                    )}
                    <MarketIndexTrend quote={marketIndices.TSE} />
                  </div>
                )}
                {marketIndices.OTC && (
                  <div
                    className="index-pill index-pill-clickable index-pill-primary"
                    onClick={() => {
                      setMarketModalTab('tw');
                      setIsGlobalIndicesModalOpen(true);
                    }}
                    title="點擊放大查看櫃買指數走勢圖與完整行情"
                  >
                    <span className="index-label">櫃買</span>
                    <span
                      className={`index-val ${
                        marketIndices.OTC.change > 0
                          ? 'color-up'
                          : marketIndices.OTC.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.OTC.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    </span>
                    <span
                      className={`index-chg ${
                        marketIndices.OTC.change > 0
                          ? 'color-up'
                          : marketIndices.OTC.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.OTC.change > 0
                        ? `▲${marketIndices.OTC.change.toFixed(2)}`
                        : marketIndices.OTC.change < 0
                        ? `▼${Math.abs(marketIndices.OTC.change).toFixed(2)}`
                        : '0.00'}
                      {' '}
                      ({marketIndices.OTC.changePercent > 0 ? '+' : ''}
                      {marketIndices.OTC.changePercent.toFixed(2)}%)
                    </span>
                    {marketIndices.OTC.volumeText && (
                      <span className="index-vol" title="櫃買指數累積成交金額">
                        成交量 {marketIndices.OTC.volumeText}
                      </span>
                    )}
                    <MarketIndexTrend quote={marketIndices.OTC} />
                  </div>
                )}
                <div className="market-indices-row-break" aria-hidden="true" />
                {marketIndices.TXF && marketIndices.TXF.price > 0 && (
                  <div
                    className="index-pill index-pill-clickable index-pill-primary"
                    onClick={() => {
                      setMarketModalTab('tw');
                      setIsGlobalIndicesModalOpen(true);
                    }}
                    title="點擊放大查看台指近（全）走勢圖與完整行情"
                  >
                    <span className="index-label">台指近(全)</span>
                    <span
                      className={`index-val ${
                        marketIndices.TXF.change > 0
                          ? 'color-up'
                          : marketIndices.TXF.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.TXF.price.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 })}
                    </span>
                    <span
                      className={`index-chg ${
                        marketIndices.TXF.change > 0
                          ? 'color-up'
                          : marketIndices.TXF.change < 0
                          ? 'color-down'
                          : 'color-neutral'
                      }`}
                    >
                      {marketIndices.TXF.change > 0
                        ? `▲${marketIndices.TXF.change.toFixed(0)}`
                        : marketIndices.TXF.change < 0
                        ? `▼${Math.abs(marketIndices.TXF.change).toFixed(0)}`
                        : '0'}
                      {' '}
                      ({marketIndices.TXF.changePercent > 0 ? '+' : ''}
                      {marketIndices.TXF.changePercent.toFixed(2)}%)
                    </span>
                    {marketIndices.TXF.volumeText && (
                      <span className="index-vol" title="台指近(全)累積成交口數">
                        口數 {marketIndices.TXF.volumeText}
                      </span>
                    )}
                    <MarketIndexTrend quote={marketIndices.TXF} />
                  </div>
                )}
                {/* 費波納契黃金數字動態膠囊（第二排最左側對齊，寬度同步加權膠囊） */}
                <FibLevelsPill tse={marketIndices.TSE} txf={marketIndices.TXF} matchWidth={tsePillWidth} />
                <button
                  className="index-pill btn-tsmc-spread"
                  onClick={async () => {
                    setIsTsmcSpreadModalOpen(true);
                    if (!tsmcSpread || tsmcSpread.spread === null) {
                      setIsTsmcSpreadLoading(true);
                      try {
                        const fresh = await fetchTsmcSpread(true);
                        setTsmcSpread(fresh);
                      } catch (e) {
                        console.error('Failed to fetch TSMC spread:', e);
                      } finally {
                        setIsTsmcSpreadLoading(false);
                      }
                    }
                  }}
                  title="點擊查看台積電現貨(2330) vs 期貨(CDFR1) 價差分析與走勢"
                >
                  <span className="global-pill-icon">⚡</span>
                  <span className="global-pill-title">
                    台積期現{' '}
                    {tsmcSpread?.spread !== null && tsmcSpread?.spread !== undefined ? (
                      <span
                        style={{
                          fontWeight: 700,
                          color:
                            tsmcSpread.spread > 0
                              ? 'var(--color-up, #dc2626)'
                              : tsmcSpread.spread < 0
                              ? 'var(--color-down, #16a34a)'
                              : 'inherit',
                        }}
                      >
                        {tsmcSpread.spread > 0 ? `+${tsmcSpread.spread.toFixed(1)}元` : `${tsmcSpread.spread.toFixed(1)}元`}
                      </span>
                    ) : (
                      '--'
                    )}
                  </span>
                  {tsmcSpread?.pillBadge && (
                    <span
                      style={{
                        marginLeft: '4px',
                        fontSize: '10px',
                        fontWeight: 700,
                        padding: '1px 6px',
                        borderRadius: '999px',
                        background:
                          tsmcSpread.signalTone === 'up'
                            ? 'rgba(220, 38, 38, 0.14)'
                            : tsmcSpread.signalTone === 'down'
                            ? 'rgba(22, 163, 74, 0.14)'
                            : tsmcSpread.signalTone === 'warn'
                            ? 'rgba(180, 83, 9, 0.15)'
                            : 'rgba(148, 163, 184, 0.18)',
                        color:
                          tsmcSpread.signalTone === 'up'
                            ? 'var(--color-up, #dc2626)'
                            : tsmcSpread.signalTone === 'down'
                            ? 'var(--color-down, #16a34a)'
                            : tsmcSpread.signalTone === 'warn'
                            ? 'var(--color-orange, #b45309)'
                            : 'var(--text-muted)',
                      }}
                    >
                      {tsmcSpread.pillBadge}
                    </span>
                  )}
                  <span className="global-pill-arrow">›</span>
                </button>
                <button
                  className="index-pill btn-global-indices"
                  onClick={() => {
                    setMarketModalTab('all');
                    setIsGlobalIndicesModalOpen(true);
                  }}
                  title="查看國際股市（美股主要指數、亞股日韓）與台股大盤走勢"
                >
                  <span className="global-pill-icon">🌐</span>
                  <span className="global-pill-title">美股 / 亞股</span>
                  <span className="global-pill-arrow">›</span>
                </button>
                <button
                  className="index-pill btn-forex-usdtwd"
                  onClick={() => {
                    setIsUsdTwdModalOpen(true);
                    loadForex(true);
                  }}
                  title="點擊查看美元/台幣即時走勢圖（資料來源：鉅亨網 cnyes）"
                >
                  <span className="global-pill-icon">💵</span>
                  <span className="global-pill-title">
                    美元 {forexData?.price ? forexData.price.toFixed(2) : '--'}
                  </span>
                  {forexData && (
                    <span
                      style={{
                        marginLeft: '3px',
                        fontSize: '11px',
                        fontWeight: 600,
                        color:
                          forexData.change > 0
                            ? '#ef4444'
                            : forexData.change < 0
                            ? '#22c55e'
                            : 'inherit',
                      }}
                    >
                      {forexData.change > 0 ? '▲' : forexData.change < 0 ? '▼' : ''}
                      {Math.abs(forexData.change).toFixed(2)}
                    </span>
                  )}
                  <span className="global-pill-arrow">›</span>
                </button>
                {marketIndices.TSE?.estimatedVolumeText && (
                  <div
                    className="index-pill tse-est-vol-pill"
                    title={marketIndices.TSE.estimatedVolumeTooltip || '加權指數盤中預估成交金額'}
                  >
                    <span className="global-pill-icon">📊</span>
                    <span className="global-pill-title">
                      預估量{' '}
                      <span className="tse-est-vol-value">{marketIndices.TSE.estimatedVolumeText}</span>
                    </span>
                  </div>
                )}
              </div>
            )}
          </div>

          <main className="main-content">
            {viewMode === 'table' ? (
              <QuoteTable
                items={activeGroup?.items || []}
                isWealthGroup={isHoldingGroup}
                quotes={quotes}
                announcements={announcements}
                indicators={indicators}
                dirtyCodes={dirtyCodes}
                candidateCodes={candidateCodes}
                onToggleCandidate={handleToggleCandidate}
                quickTrackedCodes={quickTrackedCodes}
                onToggleQuickTrack={handleToggleQuickTrack}
                pausedCodes={pausedCodes}
                onTogglePauseSubscription={handleTogglePauseSubscription}
                onRemoveItem={handleRemoveStock}
                onMoveItem={handleMoveStock}
                onReorderItems={handleReorderItems}
                onSelectStock={(code) => setSelectedChartCode(code)}
                onOpenTrendModal={(code) => setSelectedTrendStock({ code, name: quotes[code]?.name || activeGroup?.items.find((it) => it.code === code)?.name })}
                onOpenOrder={handleOpenOrder}
              />
            ) : (
              <CompactCardList
                items={activeGroup?.items || []}
                isWealthGroup={isHoldingGroup}
                quotes={quotes}
                announcements={announcements}
                indicators={indicators}
                dirtyCodes={dirtyCodes}
                candidateCodes={candidateCodes}
                onToggleCandidate={handleToggleCandidate}
                pausedCodes={pausedCodes}
                onTogglePauseSubscription={handleTogglePauseSubscription}
                onRemoveItem={handleRemoveStock}
                onMoveItem={handleMoveStock}
                onSelectStock={(code) => setSelectedChartCode(code)}
                onOpenOrder={handleOpenOrder}
                isReorderMode={isReorderMode}
              />
            )}
          </main>
        </div>
      </div>

      <footer className="app-footer">
        <div className="footer-status">
          <span>券商：{upstream.connected ? '已連線' : '連線中'}</span>
          <span>•</span>
          <span>推播：{wsConnected ? 'WebSocket 1Hz 即時' : '重連中'}</span>
          <span>•</span>
          <span className={`market-mode-badge ${upstream.isMarketOpen ? 'market-open' : 'market-closed'}`}>
            <span
              className={`status-dot ${upstream.isMarketOpen ? 'live' : 'warning'}`}
              style={{ display: 'inline-block', marginRight: 6, verticalAlign: 'middle' }}
            />
            {upstream.isMarketOpen ? '台股盤中即時 (09:00~13:30)' : '非盤中 (自動模擬跳動測試中)'}
          </span>
          {upstream.lastQuoteTime && (
            <>
              <span>•</span>
              <span>最後更新：{new Date(upstream.lastQuoteTime).toLocaleTimeString()}</span>
            </>
          )}
        </div>
        <div className="footer-info">Mac mini 私人看盤系統 (Tailscale 內網專用)</div>
      </footer>

      <GroupModal
        mode={modalState.mode}
        groups={groups}
        isOpen={modalState.isOpen}
        onClose={() => setModalState({ isOpen: false, mode: 'create' })}
        onCreateGroup={handleCreateGroup}
        onRenameGroup={handleRenameGroup}
        onDeleteGroup={handleDeleteGroup}
        onReorderGroups={handleReorderGroups}
      />

      <VaultPasswordModal
        isOpen={isVaultPasswordModalOpen}
        onClose={() => {
          setIsVaultPasswordModalOpen(false);
          setPendingOrderCode(null);
          setPendingOrderParams(null);
        }}
        onSuccess={() => {
          setIsVaultPasswordModalOpen(false);
          if (pendingOrderCode || pendingOrderParams) {
            if (pendingOrderCode) {
              setOrderTargetCode(pendingOrderCode);
              setPendingOrderCode(null);
            }
            setDrawerTab('order');
            setIsDrawerOpen(true);
          } else {
            setDrawerTab('vault');
            setIsDrawerOpen(true);
          }
        }}
      />

      <StockChartDrawer
        code={selectedChartCode}
        isOpen={Boolean(selectedChartCode)}
        onClose={() => setSelectedChartCode(null)}
        theme={theme}
        currentPrice={selectedChartCode && quotes[selectedChartCode]?.last ? quotes[selectedChartCode].last : null}
        changePercent={selectedChartCode && quotes[selectedChartCode]?.changePercent ? quotes[selectedChartCode].changePercent : null}
        oddLotPrice={selectedChartCode && quotes[selectedChartCode]?.oddLotLast ? quotes[selectedChartCode].oddLotLast : null}
        previousClose={selectedChartCode && quotes[selectedChartCode]?.previousClose ? quotes[selectedChartCode].previousClose : null}
        open={selectedChartCode ? (quotes[selectedChartCode]?.open ?? null) : null}
        high={selectedChartCode ? (quotes[selectedChartCode]?.high ?? null) : null}
        low={selectedChartCode ? (quotes[selectedChartCode]?.low ?? null) : null}
        totalVolume={selectedChartCode ? (quotes[selectedChartCode]?.totalVolume ?? null) : null}
        isSimulated={selectedChartCode ? (quotes[selectedChartCode]?.isSimulated ?? false) : false}
        dataStatus={selectedChartCode ? quotes[selectedChartCode]?.dataStatus : undefined}
        isChartLiveWindow={upstream.isChartLiveWindow}
        twMarketCalendar={marketCalendar}
        backfillTrigger={klineBackfillSeq}
        defaultInterval={defaultKlineInterval}
      />

      <InvestmentCalendarModal
        isOpen={isCalendarModalOpen}
        onClose={() => setIsCalendarModalOpen(false)}
        onSelectStock={(code) => setSelectedChartCode(code)}
      />

      <GlobalIndicesModal
        isOpen={isGlobalIndicesModalOpen}
        onClose={() => setIsGlobalIndicesModalOpen(false)}
        initialTab={marketModalTab}
        twIndices={marketIndices}
        twMarketStatus={twMarketBadge}
        isChartLiveWindow={upstream.isChartLiveWindow}
        theme={theme}
      />

      <FinancialNewsModal
        isOpen={isNewsModalOpen}
        onClose={() => setIsNewsModalOpen(false)}
      />

      <UsdTwdChartModal
        isOpen={isUsdTwdModalOpen}
        onClose={() => setIsUsdTwdModalOpen(false)}
        data={forexData}
        isLoading={isForexLoading}
        onRefresh={() => loadForex(true)}
      />

      <TsmcSpreadModal
        isOpen={isTsmcSpreadModalOpen}
        onClose={() => setIsTsmcSpreadModalOpen(false)}
        data={tsmcSpread}
        isLoading={isTsmcSpreadLoading}
        onRefresh={async () => {
          setIsTsmcSpreadLoading(true);
          try {
            const fresh = await refreshTsmcSpread();
            setTsmcSpread(fresh);
          } catch (e) {
            console.error('Failed to refresh TSMC spread:', e);
          } finally {
            setIsTsmcSpreadLoading(false);
          }
        }}
      />

      <StockTrendModal
        isOpen={Boolean(selectedTrendStock)}
        onClose={() => setSelectedTrendStock(null)}
        code={selectedTrendStock?.code || ''}
        name={selectedTrendStock?.name || (selectedTrendStock ? quotes[selectedTrendStock.code]?.name : '')}
        quote={selectedTrendStock ? quotes[selectedTrendStock.code] : undefined}
        onSelectStock={(code) => {
          setSelectedTrendStock(null);
          setSelectedChartCode(code);
        }}
        onOpenOrder={handleOpenOrder}
      />

      <MobileNavBar
        activeTab={activeMobileTab}
        onSelectTab={handleSelectMobileTab}
        positionsCount={positions.length}
      />

      {/* 全域成交通知與智慧警報 Toast (支援 Tailscale 遠端電腦同步推播) */}
      <DealToastContainer
        toasts={dealToasts}
        onDismiss={handleDismissDealToast}
        smartToasts={smartToasts}
        onDismissSmartToast={handleDismissSmartToast}
        onClickSmartToast={handleClickSmartToast}
      />
    </div>
  );
};
export default App;
