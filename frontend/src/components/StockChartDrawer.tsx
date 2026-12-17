import React, { useEffect, useMemo, useRef, useState } from 'react';
import * as echarts from 'echarts';
import type { StockChartData, KlineBar, MarketCalendarStatus } from '../types';
import { fetchStockChart } from '../services/api';
import { getCalculatedKD, getCalculatedVolumeMA, type KdPeriod } from '../utils/kdIndicator';
import {
  formatChartAxisDate,
  mergeLiveQuoteToKlineBars,
  resolveIsChartLiveWindow,
} from '../utils/liveKlineUtils';

interface StockChartDrawerProps {
  code: string | null;
  isOpen: boolean;
  onClose: () => void;
  theme: 'dark' | 'light';
  currentPrice?: number | null;
  changePercent?: number | null;
  oddLotPrice?: number | null;
  previousClose?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  totalVolume?: number | null;
  volumeAmount?: number | null;
  isSimulated?: boolean;
  dataStatus?: string;
  isChartLiveWindow?: boolean;
  twMarketCalendar?: MarketCalendarStatus | null;
  backfillTrigger?: number;
  isStandalone?: boolean;
  initialTab?: TabKey;
  defaultInterval?: '1d' | '60m';
  onToggleTheme?: () => void;
}

type TabKey = 'chips' | 'margin' | 'holders' | 'kd' | 'rsi' | 'dmi';
type DailyChartStyle = 'candlestick' | 'line';

const DAILY_CHART_STYLE_STORAGE_KEY = 'stock_browser_daily_chart_style';

function loadSavedDailyChartStyle(): DailyChartStyle {
  try {
    return localStorage.getItem(DAILY_CHART_STYLE_STORAGE_KEY) === 'line' ? 'line' : 'candlestick';
  } catch {
    return 'candlestick';
  }
}

/** 計算標準 DMI(14) 趨向指標 (+DI, -DI, ADX) */
function getCalculatedDMI(kline: KlineBar[], period = 14) {
  const n = kline.length;
  const pdiVals: (number | null)[] = new Array(n).fill(null);
  const ndiVals: (number | null)[] = new Array(n).fill(null);
  const adxVals: (number | null)[] = new Array(n).fill(null);

  const hasBackend = kline.filter((k) => k.dmi_pdi != null).length > n * 0.7;
  if (hasBackend) {
    kline.forEach((k, i) => {
      pdiVals[i] = k.dmi_pdi ?? null;
      ndiVals[i] = k.dmi_ndi ?? null;
      adxVals[i] = k.dmi_adx ?? null;
    });
    return { pdiVals, ndiVals, adxVals };
  }

  if (n < period + 1) return { pdiVals, ndiVals, adxVals };
  const trList = [0];
  const pdmList = [0];
  const ndmList = [0];

  for (let i = 1; i < n; i++) {
    const h = kline[i].high;
    const l = kline[i].low;
    const prevH = kline[i - 1].high;
    const prevL = kline[i - 1].low;
    const prevC = kline[i - 1].close;

    const tr = Math.max(h - l, Math.abs(h - prevC), Math.abs(l - prevC));
    const up = h - prevH;
    const down = prevL - l;

    trList.push(tr);
    pdmList.push(up > down && up > 0 ? up : 0);
    ndmList.push(down > up && down > 0 ? down : 0);
  }

  let tr14 = trList.slice(1, period + 1).reduce((a, b) => a + b, 0);
  let pdm14 = pdmList.slice(1, period + 1).reduce((a, b) => a + b, 0);
  let ndm14 = ndmList.slice(1, period + 1).reduce((a, b) => a + b, 0);

  const dx: (number | null)[] = new Array(n).fill(null);

  pdiVals[period] = tr14 > 0 ? Math.round((pdm14 / tr14) * 10000) / 100 : 0;
  ndiVals[period] = tr14 > 0 ? Math.round((ndm14 / tr14) * 10000) / 100 : 0;
  const s0 = (pdiVals[period] || 0) + (ndiVals[period] || 0);
  dx[period] = s0 > 0 ? Math.round((Math.abs((pdiVals[period] || 0) - (ndiVals[period] || 0)) / s0) * 10000) / 100 : 0;

  for (let i = period + 1; i < n; i++) {
    tr14 = tr14 - tr14 / period + trList[i];
    pdm14 = pdm14 - pdm14 / period + pdmList[i];
    ndm14 = ndm14 - ndm14 / period + ndmList[i];

    const p = tr14 > 0 ? Math.round((pdm14 / tr14) * 10000) / 100 : 0;
    const nd = tr14 > 0 ? Math.round((ndm14 / tr14) * 10000) / 100 : 0;
    pdiVals[i] = p;
    ndiVals[i] = nd;
    const s = p + nd;
    dx[i] = s > 0 ? Math.round((Math.abs(p - nd) / s) * 10000) / 100 : 0;
  }

  const firstAdxIdx = period * 2 - 1;
  if (n > firstAdxIdx) {
    const validDx = dx.slice(period, firstAdxIdx + 1).filter((x): x is number => x != null);
    if (validDx.length === period) {
      let currAdx = validDx.reduce((a, b) => a + b, 0) / period;
      adxVals[firstAdxIdx] = Math.round(currAdx * 100) / 100;
      for (let i = firstAdxIdx + 1; i < n; i++) {
        currAdx = (currAdx * (period - 1) + (dx[i] ?? 0)) / period;
        adxVals[i] = Math.round(currAdx * 100) / 100;
      }
    }
  }

  return { pdiVals, ndiVals, adxVals };
}

/** 確保 RSI(6) 與 RSI(12) 數據齊全 */
function getCalculatedRSI(kline: KlineBar[]) {
  const count = kline.length;
  const rsi6Vals: (number | null)[] = new Array(count).fill(null);
  const rsi12Vals: (number | null)[] = new Array(count).fill(null);

  const validBackendRsi = kline.filter((b) => b.rsi6 != null && !isNaN(b.rsi6));
  if (validBackendRsi.length > count * 0.7) {
    for (let i = 0; i < count; i++) {
      rsi6Vals[i] = kline[i].rsi6 ?? null;
      rsi12Vals[i] = kline[i].rsi12 ?? null;
    }
    return { rsi6Vals, rsi12Vals };
  }

  if (count >= 2) {
    const calcWilder = (period: number) => {
      const res: (number | null)[] = new Array(count).fill(null);
      if (count < period + 1) return res;

      let sumGain = 0;
      let sumLoss = 0;
      for (let i = 1; i <= period; i++) {
        const diff = kline[i].close - kline[i - 1].close;
        if (diff > 0) sumGain += diff;
        else sumLoss -= diff;
      }
      let avgGain = sumGain / period;
      let avgLoss = sumLoss / period;
      res[period] = avgLoss === 0 ? 100 : Math.round((100 - (100 / (1 + avgGain / avgLoss))) * 10) / 10;

      for (let i = period + 1; i < count; i++) {
        const diff = kline[i].close - kline[i - 1].close;
        const gain = diff > 0 ? diff : 0;
        const loss = diff < 0 ? -diff : 0;
        avgGain = (avgGain * (period - 1) + gain) / period;
        avgLoss = (avgLoss * (period - 1) + loss) / period;
        res[i] = avgLoss === 0 ? 100 : Math.round((100 - (100 / (1 + avgGain / avgLoss))) * 10) / 10;
      }
      return res;
    };

    const r6 = calcWilder(6);
    const r12 = calcWilder(12);
    for (let i = 0; i < count; i++) {
      rsi6Vals[i] = r6[i];
      rsi12Vals[i] = r12[i];
    }
  }

  return { rsi6Vals, rsi12Vals };
}


const BUFFER_DAYS = 20;
const MIN_VISIBLE_BARS = 4; // 允許放大至僅 4 根 K 棒，細看型態與巨大 K 棒細節
const DEFAULT_VISIBLE_BARS = 20; // 預設顯示近 20 根 K 棒與指標 (對齊 20 天三大法人籌碼)

/**
 * 依據欲呈現之真實 K 棒數量與未來留白緩衝槽位，計算錨定於最新 K 棒的 dataZoom 範圍
 * 放大時最新 K 棒漸進置中至約 62%~65%（右側留約 35%~38% 視野空間）；縮小時慢慢往右回復至 100%
 */
function calcZoomFromVisibleBars(visibleBars: number, realTotal: number, bufferDays = BUFFER_DAYS) {
  const totalSlots = realTotal + bufferDays;
  const lastRealIndex = realTotal - 1;
  const minBars = MIN_VISIBLE_BARS;
  const maxBars = realTotal;
  const zoomProgress = Math.max(0, Math.min(1, (maxBars - visibleBars) / Math.max(1, maxBars - minBars)));
  // 當縮到最小 (看全部) 時：1.0 (最右邊界)
  // 當放大到最大時：0.64 (約 64% 中偏右位置，右側留 36% 充足視野)
  const targetRatio = 1.0 - zoomProgress * 0.36;
  const totalVisibleSlots = visibleBars / targetRatio;
  const rightBufferSlots = Math.round(totalVisibleSlots * (1 - targetRatio));
  const endIndex = Math.min(totalSlots - 1, lastRealIndex + rightBufferSlots);
  const startIndex = Math.max(0, Math.round(endIndex - totalVisibleSlots));
  const start = Math.max(0, (startIndex / (totalSlots - 1)) * 100);
  const end = Math.min(100, (endIndex / (totalSlots - 1)) * 100);
  return { start, end };
}

interface PriceBadgeItem {
  key: string;
  tag: string;
  val: number;
  color: string;
  text: string;
  isBold?: boolean;
  rawY?: number;
}

/**
 * TradingView / StockCenter 風格右側 Y 軸防重疊彩色數值膠囊標籤 (Price Scale Badges)
 * 標示最新現價/收盤價 (紅漲/綠跌)、MA (5/10/20/60) 及 BOLL (上/下軌)，上下排列且防數值重疊
 */
function updateRightPriceBadges(
  chart: echarts.ECharts | null,
  dom: HTMLDivElement | null,
  kline: KlineBar[],
  currentPrice?: number | null,
) {
  if (!chart || chart.isDisposed() || !dom || !kline || kline.length === 0) return;

  let container = dom.querySelector<HTMLDivElement>('.echart-right-price-badges');
  if (!container) {
    container = document.createElement('div');
    container.className = 'echart-right-price-badges';
    dom.appendChild(container);
  }

  const lastIdx = kline.length - 1;
  const lastK = kline[lastIdx];
  const prevK = lastIdx > 0 ? kline[lastIdx - 1] : lastK;

  const closePrice = currentPrice && currentPrice > 0 ? currentPrice : lastK.close;
  const prevClose = prevK.close || lastK.open;
  const isUp = closePrice >= prevClose;
  const priceColor = isUp ? '#ef4444' : '#10b981';

  const formatPriceText = (v: number) => {
    if (v >= 1000) return v.toFixed(1);
    return v.toFixed(2);
  };

  const items: PriceBadgeItem[] = [];

  // 1. 現價 (收盤價)
  items.push({
    key: 'close',
    tag: '現',
    val: closePrice,
    color: priceColor,
    text: formatPriceText(closePrice),
    isBold: true,
  });

  // 2. 均線系列
  if (lastK.ma5 != null) {
    items.push({ key: 'ma5', tag: '5', val: lastK.ma5, color: '#eab308', text: formatPriceText(lastK.ma5) });
  }
  if (lastK.ma10 != null) {
    items.push({ key: 'ma10', tag: '10', val: lastK.ma10, color: '#38bdf8', text: formatPriceText(lastK.ma10) });
  }
  if (lastK.ma20 != null) {
    items.push({ key: 'ma20', tag: '20', val: lastK.ma20, color: '#c084fc', text: formatPriceText(lastK.ma20) });
  }
  if (lastK.ma60 != null) {
    items.push({ key: 'ma60', tag: '60', val: lastK.ma60, color: '#94a3b8', text: formatPriceText(lastK.ma60) });
  }

  // 3. 布林通道
  if (lastK.boll_up != null) {
    items.push({ key: 'boll_up', tag: 'UB', val: lastK.boll_up, color: '#60a5fa', text: formatPriceText(lastK.boll_up) });
  }
  if (lastK.boll_down != null) {
    items.push({ key: 'boll_down', tag: 'LB', val: lastK.boll_down, color: '#60a5fa', text: formatPriceText(lastK.boll_down) });
  }

  // 計算在主圖 Y 軸的實際像素座標
  const validItems: PriceBadgeItem[] = [];
  items.forEach((it) => {
    try {
      const pixel = chart.convertToPixel({ yAxisIndex: 0 }, it.val);
      if (pixel != null && !isNaN(pixel)) {
        it.rawY = pixel;
        validItems.push(it);
      }
    } catch (_) {}
  });

  if (validItems.length === 0) {
    container.innerHTML = '';
    return;
  }

  // 主圖 Y 軸顯示邊界範圍 (top: 30px, height: 55%)
  const domHeight = dom.clientHeight || 450;
  const minY = 34;
  const maxY = Math.round(30 + domHeight * 0.55 - 12);

  // 依 Y 座標從小到大排列 (即價格由高到低)
  validItems.sort((a, b) => (a.rawY ?? 0) - (b.rawY ?? 0));

  // 防重疊演算法 (Two-pass Relaxation with boundary clamping)
  const minGap = 19;
  const count = validItems.length;
  const adjustedY = validItems.map((it) => it.rawY ?? 0);

  // 第一階段：由上至下依序推開
  for (let i = 1; i < count; i++) {
    if (adjustedY[i] < adjustedY[i - 1] + minGap) {
      adjustedY[i] = adjustedY[i - 1] + minGap;
    }
  }

  // 第二階段：若底部超出 maxY，由下至上回推
  if (adjustedY[count - 1] > maxY) {
    adjustedY[count - 1] = maxY;
    for (let i = count - 2; i >= 0; i--) {
      if (adjustedY[i] > adjustedY[i + 1] - minGap) {
        adjustedY[i] = adjustedY[i + 1] - minGap;
      }
    }
  }

  // 第三階段：若頂部被推擠出 minY，再次由上至下修正
  if (adjustedY[0] < minY) {
    adjustedY[0] = minY;
    for (let i = 1; i < count; i++) {
      if (adjustedY[i] < adjustedY[i - 1] + minGap) {
        adjustedY[i] = adjustedY[i - 1] + minGap;
      }
    }
  }

  // 計算最新 K 棒的 X 軸像素位置與單根寬度間距，讓標籤緊鄰當日 K 棒右側且放大時也不遮住 K 棒
  const domWidth = dom.clientWidth || 760;
  const maxLeft = Math.max(48, domWidth - 78 - 78);
  let leftPx = maxLeft;
  try {
    const lastBarX = chart.convertToPixel({ xAxisIndex: 0 }, kline.length - 1);
    if (lastBarX != null && !isNaN(lastBarX)) {
      let barStep = 0;
      if (kline.length >= 2) {
        const prevBarX = chart.convertToPixel({ xAxisIndex: 0 }, kline.length - 2);
        if (prevBarX != null && !isNaN(prevBarX)) {
          barStep = Math.abs(lastBarX - prevBarX);
        }
      }
      const offset = Math.max(26, Math.round(barStep * 0.5 + 10));
      leftPx = Math.max(48, Math.min(maxLeft, Math.round(lastBarX + offset)));
    }
  } catch (_) {}

  let html = '';
  for (let i = 0; i < count; i++) {
    const it = validItems[i];
    const y = adjustedY[i];
    const topPx = Math.round(y - 9);
    const tagHtml = it.tag ? `<span class="badge-tag">${it.tag}</span>` : '';
    const fontWeight = it.isBold ? '800' : '700';

    html += `<div class="echart-price-badge-item" style="top:${topPx}px; left:${leftPx}px; background-color:${it.color}; font-weight:${fontWeight};">` +
      tagHtml +
      `<span class="badge-text">${it.text}</span>` +
      `</div>`;
  }

  container.innerHTML = html;
}

const StockChartDrawerInner: React.FC<StockChartDrawerProps> = ({
  code,
  isOpen,
  onClose,
  theme,
  currentPrice,
  changePercent,
  oddLotPrice,
  previousClose,
  open,
  high,
  low,
  totalVolume,
  volumeAmount,
  isSimulated,
  dataStatus,
  isChartLiveWindow,
  twMarketCalendar,
  backfillTrigger = 0,
  isStandalone = false,
  initialTab = 'kd',
  defaultInterval = '1d',
  onToggleTheme,
}) => {
  const [data, setData] = useState<StockChartData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<TabKey>(initialTab);
  const [marginSubMode, setMarginSubMode] = useState<'maintenance' | 'balance'>('balance');
  const [kdPeriod, setKdPeriod] = useState<KdPeriod>('daily');
  const [klineInterval, setKlineInterval] = useState<'1d' | '60m'>(defaultInterval);
  const [dailyChartStyle, setDailyChartStyle] = useState<DailyChartStyle>(loadSavedDailyChartStyle);
  const [intervalNotice, setIntervalNotice] = useState<string | null>(null);
  const handleSelectDailyChartStyle = (style: DailyChartStyle) => {
    setDailyChartStyle(style);
    try {
      localStorage.setItem(DAILY_CHART_STYLE_STORAGE_KEY, style);
    } catch {
      // ignore storage errors
    }
  };
  const supports60m = Boolean(code);
  const canLiveUpdate = resolveIsChartLiveWindow(isChartLiveWindow, twMarketCalendar);
  const isTwIndex = Boolean(
    code && ['IX0001', 'TSE', '^TWII', 'MKT01', 'IX0043', 'OTC', '^TWOII', 'MKT02'].includes(code.toUpperCase())
  );
  const mainStructKeyRef = useRef<string>('');
  const subStructKeyRef = useRef<string>('');

  // 若外部指定 initialTab 變更，同步更新
  useEffect(() => {
    if (initialTab) {
      setActiveTab(initialTab);
    }
  }, [code, initialTab]);

  // ETF / 指數無三大法人、資券或大戶資料時，預設自動切到 KD 技術指標分頁
  useEffect(() => {
    if (
      data &&
      data.code === code &&
      (data.institutional?.length ?? 0) === 0 &&
      (data.margin?.length ?? 0) === 0 &&
      (data.holders?.length ?? 0) === 0
    ) {
      setActiveTab((prev) => (prev === 'chips' || prev === 'margin' || prev === 'holders' ? 'kd' : prev));
    }
  }, [code, data]);

  const latestMargin = data?.margin && data.margin.length > 0 ? data.margin[0] : null;
  const hasMarginMetrics = Boolean(
    latestMargin &&
      (latestMargin.margin_utilization != null || latestMargin.margin_maintenance != null)
  );

  const mainChartRef = useRef<HTMLDivElement | null>(null);
  const subChartRef = useRef<HTMLDivElement | null>(null);
  const mainInstanceRef = useRef<echarts.ECharts | null>(null);
  const subInstanceRef = useRef<echarts.ECharts | null>(null);
  const zoomRangeRef = useRef<{ start: number; end: number } | null>(null);

  // 當 code 或預設週期變更時重設縮放記憶與初始週期（進入後右上角仍可動態切換）
  useEffect(() => {
    zoomRangeRef.current = null;
    setIntervalNotice(null);
    setKlineInterval(supports60m ? defaultInterval : '1d');
  }, [code, supports60m, defaultInterval]);

  // 當抽屜關閉或進入 loading（DOM 即將卸載）時，徹底銷毀 ECharts instance 以釋放記憶體與避免持有無效 DOM
  useEffect(() => {
    if (!isOpen || loading) {
      echarts.disconnect('stock_chart_sync_group');
      if (mainInstanceRef.current && !mainInstanceRef.current.isDisposed()) {
        mainInstanceRef.current.dispose();
      }
      if (subInstanceRef.current && !subInstanceRef.current.isDisposed()) {
        subInstanceRef.current.dispose();
      }
      mainInstanceRef.current = null;
      subInstanceRef.current = null;
      mainStructKeyRef.current = '';
      subStructKeyRef.current = '';
    }
    if (!isOpen) {
      setData(null);
      setError(null);
      zoomRangeRef.current = null;
    }
  }, [isOpen, loading]);

  // 1. 載入資料（支援 AbortController 取消舊請求與 WS kline_backfilled 自動刷新）
  useEffect(() => {
    if (!isOpen || !code) return;

    let isMounted = true;
    const controller = new AbortController();
    zoomRangeRef.current = null;
    setLoading(true);
    setError(null);

    const applyData = (res: StockChartData) => {
      setData((prev) => {
        if (klineInterval === '60m' && prev && prev.code === res.code) {
          return {
            ...res,
            institutional: res.institutional?.length ? res.institutional : prev.institutional,
            margin: res.margin?.length ? res.margin : prev.margin,
            holders: res.holders?.length ? res.holders : prev.holders,
          };
        }
        return res;
      });
    };

    // 首次載入顯示 Loading
    fetchStockChart(code, klineInterval, controller.signal)
      .then((res: StockChartData) => {
        if (!isMounted || controller.signal.aborted) return;
        if (res.backfillStatus === 'error' && (!res.kline || res.kline.length === 0)) {
          setError('K 線歷史資料暫時無法取得，請稍後重試');
          setLoading(false);
          return;
        }
        if (klineInterval === '60m' && (!res.kline || res.kline.length === 0)) {
          setIntervalNotice('此標的暫無 60 分 K 資料，已自動退回日 K');
          setKlineInterval('1d');
          setLoading(false);
          return;
        }
        if (klineInterval === '1d') {
          setIntervalNotice(null);
        }
        applyData(res);
        setLoading(false);
      })
      .catch((err) => {
        if (!isMounted || controller.signal.aborted || err?.name === 'AbortError') return;
        if (klineInterval === '60m') {
          setIntervalNotice('此標的暫無 60 分 K 資料，已自動退回日 K');
          setKlineInterval('1d');
          setLoading(false);
          return;
        }
        setError(err.message || 'K 線歷史資料暫時無法取得，請稍後重試');
        setLoading(false);
      });

    return () => {
      isMounted = false;
      controller.abort();
    };
  }, [code, isOpen, klineInterval, backfillTrigger]);

  // 1b. 1Hz WS 即時報價合併至最新 1D / 60m K 棒與末棒全指標重算
  const liveMergedData = useMemo<StockChartData | null>(() => {
    if (!data) return null;
    const effectiveVol = isTwIndex ? (volumeAmount ?? totalVolume) : totalVolume;
    const mergedBars = mergeLiveQuoteToKlineBars(
      data.kline || [],
      {
        last: currentPrice,
        open,
        high,
        low,
        totalVolume: effectiveVol,
        isSimulated: Boolean(isSimulated) || dataStatus === 'simulated',
      },
      klineInterval,
      canLiveUpdate
    );
    if (mergedBars === data.kline) return data;
    return { ...data, kline: mergedBars, isAppendedToday: true };
  }, [data, currentPrice, open, high, low, totalVolume, volumeAmount, isSimulated, dataStatus, klineInterval, canLiveUpdate, isTwIndex]);

  // 2. 主圖 (K線 + MA均線 + 布林通道 + 成交量 Vol + VMA)
  useEffect(() => {
    if (!liveMergedData || !mainChartRef.current || !isOpen) return;
    const data = liveMergedData;

    if (
      mainInstanceRef.current &&
      (mainInstanceRef.current.isDisposed() || mainInstanceRef.current.getDom() !== mainChartRef.current)
    ) {
      if (!mainInstanceRef.current.isDisposed()) {
        mainInstanceRef.current.dispose();
      }
      mainInstanceRef.current = null;
    }
    if (!mainInstanceRef.current) {
      mainInstanceRef.current = echarts.init(mainChartRef.current);
    }
    const chart = mainInstanceRef.current;

    const isDark = theme === 'dark';
    const textColor = isDark ? '#94a3b8' : '#64748b';
    const dateBaseLine = isDark ? 'rgba(148, 163, 184, 0.35)' : '#cbd5e1'; // 日期基礎軸線 (淺灰色)
    const gridSplitLine = isDark ? 'rgba(148, 163, 184, 0.15)' : '#e2e8f0'; // 日期縱向格線 (柔和淺灰色)
    const upColor = '#ef4444'; // 紅漲
    const downColor = '#10b981'; // 綠跌

    // 嚴格過濾休市日或無成交量平盤假 K 棒（Volume <= 0 且開高低收一致）
    const kline = (data.kline || []).filter(
      (k) => k.volume > 0 || k.open !== k.close || k.high !== k.low
    );
    const realTotal = kline.length;
    if (realTotal === 0) return;
    // 擴充 X 軸日期並增加 35 根未來緩衝留白槽位，以實現放大置中與右側邊界舒適視野
    const expandedDates = kline.map((k) => k.date).concat(new Array(BUFFER_DAYS).fill(''));

    // ECharts K線格式: [open, close, lowest, highest]
    const isDailyCloseLine = klineInterval === '1d' && dailyChartStyle === 'line';
    const candles = kline.map((k) => [k.open, k.close, k.low, k.high]);
    const closeLine = kline.map((k) => k.close);
    const volumes = kline.map((k) => ({
      value: k.volume,
      itemStyle: {
        color: k.close >= k.open ? upColor : downColor,
      },
    }));

    const ma5 = kline.map((k) => k.ma5 ?? null);
    const ma10 = kline.map((k) => k.ma10 ?? null);
    const ma20 = kline.map((k) => k.ma20 ?? null);
    const ma60 = kline.map((k) => k.ma60 ?? null);

    const bollUp = kline.map((k) => k.boll_up ?? null);
    const bollMid = kline.map((k) => k.boll_mid ?? null);
    const bollDown = kline.map((k) => k.boll_down ?? null);
    const volMa5 = getCalculatedVolumeMA(kline, 5);

    // 計算預設顯示範圍：近 30 根或全部，保留使用者手動縮放視野
    const initBars = Math.min(DEFAULT_VISIBLE_BARS, realTotal);
    const calculatedInit = calcZoomFromVisibleBars(initBars, realTotal, BUFFER_DAYS);
    if (!zoomRangeRef.current) {
      zoomRangeRef.current = calculatedInit;
    }
    const initStart = zoomRangeRef.current.start;
    const initEnd = zoomRangeRef.current.end;

    const is60m = klineInterval === '60m';
    const is60mDayStart = (index: number, value: string) => {
      if (!value) return false;
      const curDay = value.split(' ')[0];
      if (index === 0) return true;
      const prevVal = expandedDates[index - 1];
      if (!prevVal) return false;
      return prevVal.split(' ')[0] !== curDay;
    };
    const xAxisInterval = is60m ? is60mDayStart : undefined;

    const option: any = {
      animation: false,
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: 'cross',
          link: [{ xAxisIndex: 'all' }],
        },
        backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
        borderColor: isDark ? '#334155' : '#cbd5e1',
        textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
        formatter: (params: any) => {
          if (!Array.isArray(params) || params.length === 0) return '';
          const p0 = params[0];
          const idx = p0.dataIndex;
          if (idx >= realTotal) return '';
          const k = kline[idx];
          if (!k) return '';

          const chg = k.close - k.open;
          const chgPct = k.open > 0 ? (chg / k.open) * 100 : 0;
          const isUp = k.close >= k.open;
          const colorHex = isUp ? upColor : downColor;

          let html = `<div style="font-weight:700;margin-bottom:4px;">${k.date} ${data.code} ${data.name}</div>`;
          html += `<div style="color:${colorHex};font-weight:600;">收盤: ${k.close} (${isUp ? '+' : ''}${chg.toFixed(2)}, ${chgPct.toFixed(2)}%)</div>`;
          html += `<div>開: ${k.open} | 高: ${k.high} | 低: ${k.low}</div>`;
          const vMa5 = volMa5[idx];
          const volUnit = isTwIndex ? '億元' : '張';
          const volStr = isTwIndex ? Number(k.volume).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : Math.round(k.volume).toLocaleString();
          const vMaStr = vMa5 != null ? (isTwIndex ? Number(vMa5).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : Math.round(vMa5).toLocaleString()) : '';
          html += `<div>成交量: ${volStr} ${volUnit}${vMa5 != null ? ` <span style="color:#eab308;">| 5MA: ${vMaStr}</span>` : ''}</div>`;
          html += `<div style="color:#eab308;margin-top:2px;">MA5: ${k.ma5 || '-'} | MA10: ${k.ma10 || '-'} | MA20: ${k.ma20 || '-'}</div>`;
          if (k.boll_up) {
            html += `<div style="color:#60a5fa;">BOLL上: ${k.boll_up} | 中: ${k.boll_mid} | 下: ${k.boll_down}</div>`;
          }
          return html;
        },
      },
      axisPointer: {
        link: [{ xAxisIndex: 'all' }],
      },
      grid: [
        { left: '45px', right: '78px', top: '30px', height: '55%' }, // K線主窗格，留出 78px 供右側價格徽章對齊
        { left: '45px', right: '78px', top: '70%', height: '22%' }, // 成交量窗格
      ],
      xAxis: [
        {
          type: 'category',
          data: expandedDates,
          gridIndex: 0,
          boundaryGap: false,
          axisLine: { lineStyle: { color: dateBaseLine } },
          axisLabel: { show: false },
          splitLine: { show: true, interval: xAxisInterval, lineStyle: { color: gridSplitLine } },
        },
        {
          type: 'category',
          data: expandedDates,
          gridIndex: 1,
          boundaryGap: false,
          axisLine: { lineStyle: { color: dateBaseLine } },
          axisLabel: { color: textColor, fontSize: 11, interval: xAxisInterval, hideOverlap: is60m, formatter: formatChartAxisDate },
          splitLine: { show: true, interval: xAxisInterval, lineStyle: { color: gridSplitLine } },
        },
      ],
      yAxis: [
        {
          scale: true,
          gridIndex: 0,
          position: 'right',
          splitArea: { show: false },
          axisLabel: { color: textColor, fontSize: 11 },
          splitLine: { show: true, lineStyle: { color: gridSplitLine } },
        },
        {
          scale: true,
          gridIndex: 1,
          position: 'right',
          splitNumber: 2,
          axisLabel: { color: textColor, fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      dataZoom: [
        {
          type: 'inside',
          xAxisIndex: [0, 1],
          zoomOnMouseWheel: true,
          moveOnMouseMove: true,
          moveOnMouseWheel: false,
          minSpan: ((MIN_VISIBLE_BARS) / (realTotal + BUFFER_DAYS)) * 100,
          maxSpan: 100,
          start: initStart,
          end: initEnd,
        },
        {
          type: 'slider',
          xAxisIndex: [0, 1],
          bottom: '2px',
          height: '14px',
          start: initStart,
          end: initEnd,
          minSpan: ((MIN_VISIBLE_BARS) / (realTotal + BUFFER_DAYS)) * 100,
          maxSpan: 100,
          borderColor: 'transparent',
          backgroundColor: isDark ? 'rgba(30, 41, 59, 0.4)' : 'rgba(226, 232, 240, 0.5)',
          fillerColor: isDark ? 'rgba(56, 189, 248, 0.2)' : 'rgba(14, 165, 233, 0.2)',
          handleStyle: { color: '#0284c7' },
          textStyle: { show: false },
        },
      ],
      series: [
        isDailyCloseLine
          ? {
              name: '收盤線',
              type: 'line',
              data: closeLine,
              smooth: false,
              showSymbol: false,
              symbol: 'circle',
              symbolSize: 5,
              z: 5,
              lineStyle: {
                width: 2.2,
                color: isDark ? '#f8fafc' : '#1d4ed8',
              },
              itemStyle: {
                color: isDark ? '#f8fafc' : '#1d4ed8',
              },
              areaStyle: {
                origin: 'start',
                color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                  { offset: 0, color: isDark ? 'rgba(56, 189, 248, 0.24)' : 'rgba(37, 99, 235, 0.18)' },
                  { offset: 1, color: isDark ? 'rgba(56, 189, 248, 0.01)' : 'rgba(37, 99, 235, 0.01)' },
                ]),
              },
            }
          : {
              name: 'K線',
              type: 'candlestick',
              data: candles,
              z: 3, // 確保 K 棒實體與上下影線圖層置於背景格線與軸線之上，清晰無任何遮蔽
              barMaxWidth: 45, // 放大時單根 K 棒最大寬度，呈現超清晰粗厚實體與影線
              itemStyle: {
                color: upColor,
                color0: downColor,
                borderColor: upColor,
                borderColor0: downColor,
              },
            },
        {
          name: 'MA5',
          type: 'line',
          data: ma5,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.2, color: '#eab308' },
        },
        {
          name: 'MA10',
          type: 'line',
          data: ma10,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.2, color: '#38bdf8' },
        },
        {
          name: 'MA20',
          type: 'line',
          data: ma20,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.2, color: '#c084fc' },
        },
        {
          name: 'MA60',
          type: 'line',
          data: ma60,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.2, color: '#94a3b8' },
        },
        {
          name: 'BOLL上軌',
          type: 'line',
          data: bollUp,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1, type: 'dashed', color: '#60a5fa' },
        },
        {
          name: 'BOLL中軌',
          type: 'line',
          data: bollMid,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1, type: 'dashed', color: '#818cf8' },
        },
        {
          name: 'BOLL下軌',
          type: 'line',
          data: bollDown,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1, type: 'dashed', color: '#60a5fa' },
        },
        {
          name: '成交量',
          type: 'bar',
          xAxisIndex: 1,
          yAxisIndex: 1,
          barMaxWidth: 45,
          data: volumes,
        },
        {
          name: '成交量5MA',
          type: 'line',
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: volMa5,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.3, color: '#eab308' },
          z: 4,
        },
      ],
    };

    const structKey = `${data.code}|${klineInterval}|${isDailyCloseLine ? 'line' : 'candlestick'}|${theme}|${kline.length}`;
    const shouldReplace = mainStructKeyRef.current !== structKey;
    mainStructKeyRef.current = structKey;
    try {
      if (shouldReplace) {
        chart.setOption({ ...option, animation: false }, true);
      } else {
        chart.setOption({ animation: false, xAxis: option.xAxis, series: option.series }, false);
      }
    } catch (e) {
      console.error('[StockChartDrawer] main chart setOption error:', e);
    }

    const dom = mainChartRef.current;

    // 透過 requestAnimationFrame 節流更新右側價格徽章，避免高頻滾輪引發連續 Forced Reflow 與 DOM 渲染卡死
    let badgeRafId: number | null = null;
    const scheduleRefreshBadges = () => {
      if (badgeRafId !== null) return;
      badgeRafId = requestAnimationFrame(() => {
        badgeRafId = null;
        if (mainInstanceRef.current && !mainInstanceRef.current.isDisposed()) {
          updateRightPriceBadges(mainInstanceRef.current, dom, kline, currentPrice);
        }
      });
    };

    scheduleRefreshBadges();
    const badgeTimer = setTimeout(scheduleRefreshBadges, 80);

    // 監聽縮放與平移操作，將當前視角記錄在 ref 中、節流更新右側徽章（跨圖同步由 ECharts connect 原生處理）
    const handleDataZoom = (e?: any) => {
      let start: number | undefined;
      let end: number | undefined;
      if (e?.batch && e.batch.length > 0) {
        start = e.batch[0].start;
        end = e.batch[0].end;
      } else if (e?.start !== undefined && e?.end !== undefined) {
        start = e.start;
        end = e.end;
      }

      if (start !== undefined && end !== undefined) {
        zoomRangeRef.current = { start, end };
      }
      scheduleRefreshBadges();
    };
    chart.on('datazoom', handleDataZoom);

    const handleResize = () => {
      chart.resize();
      scheduleRefreshBadges();
    };
    window.addEventListener('resize', handleResize);
    return () => {
      clearTimeout(badgeTimer);
      if (badgeRafId !== null) {
        cancelAnimationFrame(badgeRafId);
      }
      chart.off('datazoom', handleDataZoom);
      window.removeEventListener('resize', handleResize);
    };
  }, [liveMergedData, theme, isOpen, klineInterval, dailyChartStyle]);

  // 3. 次圖（Tab 切換：三大法人籌碼 / 融資融券主力 / 大戶持股比例）
  useEffect(() => {
    if (!liveMergedData || !subChartRef.current || !isOpen) return;
    const data = liveMergedData;

    if (
      subInstanceRef.current &&
      (subInstanceRef.current.isDisposed() || subInstanceRef.current.getDom() !== subChartRef.current)
    ) {
      if (!subInstanceRef.current.isDisposed()) {
        subInstanceRef.current.dispose();
      }
      subInstanceRef.current = null;
    }
    if (!subInstanceRef.current) {
      subInstanceRef.current = echarts.init(subChartRef.current);
    }
    const chart = subInstanceRef.current;

    const isDark = theme === 'dark';
    const textColor = isDark ? '#94a3b8' : '#64748b';
    const gridBorder = isDark ? '#334155' : '#e2e8f0';

    let subOption: echarts.EChartsOption = {};

    const kline = data.kline;
    const klineDates = kline.map((k) => k.date);
    const totalDates = [...klineDates, ...Array(BUFFER_DAYS).fill('')];
    const defaultZoom = calcZoomFromVisibleBars(Math.min(DEFAULT_VISIBLE_BARS, kline.length), kline.length, BUFFER_DAYS);
    const curStart = zoomRangeRef.current?.start ?? defaultZoom.start;
    const curEnd = zoomRangeRef.current?.end ?? defaultZoom.end;

    // 將 YYYY-MM-DD 資料對齊至 K 線日期軸 (同時相容 YYYY-MM-DD 跨年精確比對與舊格式 MM/DD 回滾)
    const alignSeriesByDate = <T extends { date: string }>(items: T[]): (T | null)[] => {
      const byIso = new Map<string, T>();
      const byMd = new Map<string, T>();
      for (const it of items) {
        if (it.date.length >= 10 && it.date[4] === '-') {
          byIso.set(it.date.slice(0, 10), it);
        }
        const md = it.date.length >= 10 && it.date[4] === '-' ? it.date.slice(5, 10).replace('-', '/') : it.date.slice(0, 5);
        byMd.set(md, it);
      }
      const keyOf = (d: string) =>
        d.length >= 10 && d[4] === '-' ? d.slice(0, 10) : formatChartAxisDate(d).slice(0, 5);
      const lastIdxByKey = new Map<string, number>();
      klineDates.forEach((d, idx) => {
        lastIdxByKey.set(keyOf(d), idx);
      });
      const aligned: (T | null)[] = Array(totalDates.length).fill(null);
      klineDates.forEach((d, idx) => {
        const k = keyOf(d);
        if (lastIdxByKey.get(k) === idx) {
          const mdFallback = formatChartAxisDate(d).slice(0, 5);
          aligned[idx] = byIso.get(k) ?? byMd.get(mdFallback) ?? null;
        }
      });
      return aligned;
    };

    const sharedSubDataZoom = [
      {
        type: 'inside' as const,
        xAxisIndex: 0,
        start: curStart,
        end: curEnd,
        minSpan: 1,
        zoomOnMouseWheel: true,
        moveOnMouseMove: true,
      },
    ];

    // 60分K模式下，三大法人/資券主力/大戶散戶維持獨立的日線(週線)日期軸，不隨60分K小時刻度變動
    const prepareDailySubSeries = <T extends { date: string }>(items: T[]) => {
      if (klineInterval !== '60m') {
        return {
          dates: totalDates,
          aligned: alignSeriesByDate(items),
          dataZoom: sharedSubDataZoom,
        };
      }
      const sorted = [...items].sort((a, b) => a.date.localeCompare(b.date));
      const dates = sorted.map((it) => (it.date.length >= 10 ? it.date.slice(5).replace('-', '/') : it.date));
      const len = sorted.length;
      const start = len > 30 ? ((len - 30) / Math.max(1, len - 1)) * 100 : 0;
      return {
        dates,
        aligned: sorted as (T | null)[],
        dataZoom: [
          {
            type: 'inside' as const,
            xAxisIndex: 0,
            start,
            end: 100,
            minSpan: 1,
            zoomOnMouseWheel: true,
            moveOnMouseMove: true,
          },
        ],
      };
    };

    if (activeTab === 'chips') {
      // 籌碼：三大法人買賣超 (外資/投信/自營商)
      const { dates: subDates, aligned, dataZoom: subZoom } = prepareDailySubSeries(data.institutional);
      const foreign = aligned.map((i) => (i ? i.foreign : null));
      const trust = aligned.map((i) => (i ? i.trust : null));
      const dealer = aligned.map((i) => (i ? i.dealer : null));

      subOption = {
        animation: false,
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'shadow' },
        },
        legend: {
          data: ['外資', '投信', '自營商'],
          textStyle: { color: textColor, fontSize: 11 },
          top: 0,
        },
        grid: { left: '45px', right: '78px', top: '28px', bottom: '20px' },
        dataZoom: subZoom,
        xAxis: {
          type: 'category',
          data: subDates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: gridBorder } },
          axisLabel: { color: textColor, fontSize: 11, formatter: formatChartAxisDate },
          axisTick: {
            show: true,
            alignWithLabel: true,
            lineStyle: { color: isDark ? 'rgba(148, 163, 184, 0.25)' : 'rgba(148, 163, 184, 0.4)' },
          },
          splitLine: {
            show: true,
            lineStyle: { color: isDark ? 'rgba(148, 163, 184, 0.15)' : '#e2e8f0' },
          },
        },
        yAxis: {
          type: 'value',
          position: 'right',
          axisLabel: { color: textColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
        },
        series: [
          {
            name: '外資',
            type: 'bar',
            data: foreign,
            barGap: '8%',
            barCategoryGap: '28%',
            itemStyle: { color: '#ef4444' },
          },
          {
            name: '投信',
            type: 'bar',
            data: trust,
            itemStyle: { color: '#f59e0b' },
          },
          {
            name: '自營商',
            type: 'bar',
            data: dealer,
            itemStyle: { color: '#38bdf8' },
          },
        ],
      };
    } else if (activeTab === 'margin') {
      // 主力：融資融券與信用維持率/使用率
      const { dates: subDates, aligned, dataZoom: subZoom } = prepareDailySubSeries(data.margin);
      const marginChange = aligned.map((m) => (m ? m.margin_change : null));
      const marginBalance = aligned.map((m) => (m ? m.margin_balance : null));
      const marginMaint = aligned.map((m) => (m ? (m.margin_maintenance ?? null) : null));
      const marginUtil = aligned.map((m) => (m ? (m.margin_utilization ?? null) : null));

      const hasMaintData = aligned.some((m) => m && m.margin_maintenance != null);

      // 共用 Tooltip 格式化工具：完整顯示維持率、使用率、餘額與增減
      const tooltipFormatter = (params: any) => {
        if (!Array.isArray(params) || params.length === 0) return '';
        const idx = params[0].dataIndex;
        const m = aligned[idx];
        if (!m) return '';
        const maintStr = m.margin_maintenance != null ? `${m.margin_maintenance.toFixed(1)}%` : '--';
        const utilStr = m.margin_utilization != null ? `${m.margin_utilization.toFixed(2)}%` : '--';
        const costStr = m.margin_cost != null ? `NT$ ${m.margin_cost.toFixed(1)}` : '--';
        const diff130 = m.margin_maintenance != null ? (m.margin_maintenance - 130).toFixed(1) : null;
        const safetyText =
          diff130 != null
            ? Number(diff130) < 0
              ? `低於追繳門檻 ${diff130}%`
              : `距130%追繳線 +${diff130}%`
            : '';
        const safetyColor =
          m.margin_maintenance != null
            ? m.margin_maintenance < 130
              ? '#ef4444'
              : m.margin_maintenance < 145
              ? '#f59e0b'
              : '#10b981'
            : textColor;

        let res = `<div style="font-weight:700;margin-bottom:4px;">${m.date} 資券信用分析</div>`;
        if (m.margin_maintenance != null) {
          res += `<div><span style="color:#a855f7;font-weight:700;">◆ 融資維持率:</span> <b>${maintStr}</b> <span style="color:${safetyColor};font-size:11px;">(${safetyText})</span></div>`;
        }
        if (m.margin_utilization != null) {
          res += `<div><span style="color:#06b6d4;font-weight:700;">◆ 融資使用率:</span> <b>${utilStr}</b> ${
            m.margin_limit ? `<span style="font-size:11px;color:${textColor};">(限額: ${m.margin_limit.toLocaleString()}張)</span>` : ''
          }</div>`;
        }
        if (m.margin_cost != null) {
          res += `<div style="font-size:11px;color:${textColor};margin-top:2px;">估算融資成本: ${costStr}</div>`;
        }
        res += `<div style="font-size:11px;color:${textColor};">融資餘額: ${m.margin_balance.toLocaleString()} 張 (${
          m.margin_change >= 0 ? '+' : ''
        }${m.margin_change.toLocaleString()})</div>`;
        return res;
      };

      if (marginSubMode === 'maintenance' && hasMaintData) {
        // 子視圖 1：融資維持率 & 融資使用率走勢
        subOption = {
          animation: false,
          tooltip: {
            trigger: 'axis',
            axisPointer: { type: 'cross' },
            backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
            borderColor: isDark ? '#334155' : '#cbd5e1',
            textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
            formatter: tooltipFormatter,
          },
          legend: {
            data: ['融資維持率', '融資使用率'],
            textStyle: { color: textColor, fontSize: 11 },
            top: 0,
          },
          grid: { left: '45px', right: '78px', top: '22px', bottom: '18px' },
          dataZoom: subZoom,
          xAxis: {
            type: 'category',
            data: subDates,
            axisLine: { lineStyle: { color: gridBorder } },
            axisLabel: { color: textColor, fontSize: 11, formatter: formatChartAxisDate },
          },
          yAxis: [
            {
              type: 'value',
              name: '維持率',
              nameTextStyle: { color: textColor, fontSize: 10, padding: [0, 0, 0, 2] },
              position: 'left',
              axisLabel: { formatter: '{value}%', color: textColor, fontSize: 10 },
              min: (value: any) => Math.max(100, Math.floor((value.min - 10) / 10) * 10),
              splitNumber: 4,
              splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
            },
            {
              type: 'value',
              name: '使用率',
              nameTextStyle: { color: textColor, fontSize: 10, padding: [0, 2, 0, 0] },
              position: 'right',
              axisLabel: { formatter: '{value}%', color: textColor, fontSize: 10 },
              min: 0,
              max: (value: any) => Math.max(10, Math.min(100, Math.ceil((value.max + 5) / 5) * 5)),
              splitNumber: 4,
              splitLine: { show: false },
            },
          ],
          series: [
            {
              name: '融資維持率',
              type: 'line',
              data: marginMaint,
              smooth: true,
              showSymbol: false,
              lineStyle: { color: '#a855f7', width: 2.2 },
              markLine: {
                silent: true,
                symbol: 'none',
                data: [
                  {
                    yAxis: 130,
                    lineStyle: { color: '#ef4444', type: 'dashed', width: 1.5 },
                    label: {
                      formatter: '130% 追繳警戒',
                      position: 'insideEndTop',
                      color: '#ef4444',
                      fontSize: 10,
                    },
                  },
                  {
                    yAxis: 160,
                    lineStyle: { color: '#10b981', type: 'dotted', width: 1.2 },
                    label: {
                      formatter: '160% 安全線',
                      position: 'insideEndTop',
                      color: '#10b981',
                      fontSize: 10,
                    },
                  },
                ],
              },
            },
            {
              name: '融資使用率',
              type: 'line',
              yAxisIndex: 1,
              data: marginUtil,
              smooth: true,
              showSymbol: false,
              lineStyle: { color: '#06b6d4', width: 2 },
            },
          ],
        };
      } else {
        // 子視圖 2：融資增減柱狀圖 & 融資餘額折線圖
        subOption = {
          animation: false,
          tooltip: {
            trigger: 'axis',
            backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
            borderColor: isDark ? '#334155' : '#cbd5e1',
            textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
            formatter: tooltipFormatter,
          },
          legend: {
            data: ['融資增減', '融資餘額'],
            textStyle: { color: textColor, fontSize: 11 },
            top: 0,
          },
          grid: { left: '45px', right: '78px', top: '22px', bottom: '18px' },
          dataZoom: subZoom,
          xAxis: {
            type: 'category',
            data: subDates,
            axisLine: { lineStyle: { color: gridBorder } },
            axisLabel: { color: textColor, fontSize: 11, formatter: formatChartAxisDate },
          },
          yAxis: [
            {
              type: 'value',
              name: '增減',
              position: 'right',
              axisLabel: { color: textColor, fontSize: 10 },
              splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
            },
            {
              type: 'value',
              name: '餘額',
              position: 'left',
              axisLabel: { color: textColor, fontSize: 10 },
              splitLine: { show: false },
            },
          ],
          series: [
            {
              name: '融資增減',
              type: 'bar',
              data: marginChange,
              itemStyle: {
                color: (p: any) => (p.value >= 0 ? '#ef4444' : '#10b981'),
              },
            },
            {
              name: '融資餘額',
              type: 'line',
              yAxisIndex: 1,
              data: marginBalance,
              lineStyle: { color: '#f59e0b', width: 2 },
            },
          ],
        };
      }
    } else if (activeTab === 'holders') {
      // 大戶：集保週報 400張 / 1000張大戶比例
      const { dates: subDates, aligned, dataZoom: subZoom } = prepareDailySubSeries(data.holders);
      const over400 = aligned.map((h) => (h ? h.over400_pct : null));
      const over1000 = aligned.map((h) => (h ? h.over1000_pct : null));
      const retail = aligned.map((h) => (h ? h.retail_pct : null));

      subOption = {
        animation: false,
        tooltip: { trigger: 'axis' },
        legend: {
          data: ['400張以上大戶', '1000張以上大戶', '散戶(<400張)'],
          textStyle: { color: textColor, fontSize: 11 },
          top: 0,
        },
        grid: { left: '45px', right: '78px', top: '28px', bottom: '20px' },
        dataZoom: subZoom,
        xAxis: {
          type: 'category',
          data: subDates,
          axisLine: { lineStyle: { color: gridBorder } },
          axisLabel: { color: textColor, fontSize: 11, formatter: formatChartAxisDate },
        },
        yAxis: {
          type: 'value',
          position: 'right',
          axisLabel: { formatter: '{value}%', color: textColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
        },
        series: [
          {
            name: '400張以上大戶',
            type: 'line',
            data: over400,
            connectNulls: true,
            symbolSize: 5,
            lineStyle: { color: '#ef4444', width: 2 },
          },
          {
            name: '1000張以上大戶',
            type: 'line',
            data: over1000,
            connectNulls: true,
            symbolSize: 5,
            lineStyle: { color: '#ec4899', width: 2 },
          },
          {
            name: '散戶(<400張)',
            type: 'line',
            data: retail,
            connectNulls: true,
            symbolSize: 5,
            lineStyle: { color: '#10b981', width: 2 },
          },
        ],
      };
    } else if (activeTab === 'kd') {
      // 技術指標：KD 指標 (日K 支援日KD/週KD切換，60分K 則顯示 60分KD；與上方主圖時間軸 100% 同步縮放)
      const kline = (data.kline || []).filter(
        (k) => k.volume > 0 || k.open !== k.close || k.high !== k.low
      );
      const expandedDates = kline.map((k) => k.date).concat(new Array(BUFFER_DAYS).fill(''));
      const effectiveKdPeriod: KdPeriod = klineInterval === '60m' ? 'daily' : kdPeriod;
      const { kVals, dVals } = getCalculatedKD(kline, effectiveKdPeriod);
      const kdLabelPrefix = klineInterval === '60m' ? '60分' : kdPeriod === 'weekly' ? '週' : '日';
      const kSeriesName = `${kdLabelPrefix}K(9)`;
      const dSeriesName = `${kdLabelPrefix}D(9)`;
      // 超買 (>80) 與超賣 (<20) 填色輔助數據
      const kOver80 = kVals.map((v) => (v != null ? (v > 80 ? v : 80) : null));
      const kUnder20 = kVals.map((v) => (v != null ? (v < 20 ? v : 20) : null));

      // 取得主圖目前的 dataZoom 狀態（若尚未縮放過則與主圖預設近 30 根範圍同步）
      const defaultZoom = calcZoomFromVisibleBars(Math.min(DEFAULT_VISIBLE_BARS, kline.length), kline.length, BUFFER_DAYS);
      const curStart = zoomRangeRef.current?.start ?? defaultZoom.start;
      const curEnd = zoomRangeRef.current?.end ?? defaultZoom.end;

      subOption = {
        animation: false,
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'cross' },
          backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
          borderColor: isDark ? '#334155' : '#cbd5e1',
          textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
          formatter: (params: any) => {
            if (!Array.isArray(params) || params.length === 0) return '';
            const idx = params[0].dataIndex;
            if (idx >= kline.length) return '';
            const kItem = kline[idx];
            if (!kItem) return '';
            const kVal = kVals[idx];
            const dVal = dVals[idx];
            const kStr = kVal != null ? kVal.toFixed(1) : '-';
            const dStr = dVal != null ? dVal.toFixed(1) : '-';
            return `<div style="font-weight:700;margin-bottom:3px;">${kItem.date} ${kdLabelPrefix}KD指標</div>` +
              `<div><span style="color:#0ea5e9;font-weight:700;">◆ ${kSeriesName}:</span> ${kStr}</div>` +
              `<div><span style="color:#f97316;font-weight:700;">◆ ${dSeriesName}:</span> ${dStr}</div>`;
          },
        },
        legend: {
          data: [
            kSeriesName,
            dSeriesName,
            { name: '>80 超買', icon: 'rect', itemStyle: { color: 'rgba(239, 68, 68, 0.7)' } },
            { name: '<20 超賣', icon: 'rect', itemStyle: { color: 'rgba(16, 185, 129, 0.7)' } },
          ],
          textStyle: { color: textColor, fontSize: 11 },
          top: 0,
        },
        grid: { left: '45px', right: '78px', top: '26px', bottom: '22px' },
        xAxis: {
          type: 'category',
          data: expandedDates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: gridBorder } },
          axisLabel: {
            color: textColor,
            fontSize: 11,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            hideOverlap: klineInterval === '60m',
            formatter: formatChartAxisDate,
          },
          splitLine: {
            show: true,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' },
          },
        },
        yAxis: {
          type: 'value',
          min: 0,
          max: 100,
          position: 'right',
          splitNumber: 2,
          axisLabel: { color: textColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
        },
        dataZoom: [
          {
            type: 'inside',
            start: curStart,
            end: curEnd,
            zoomOnMouseWheel: true,
            moveOnMouseMove: true,
            moveOnMouseWheel: false,
            minSpan: ((MIN_VISIBLE_BARS) / (kline.length + BUFFER_DAYS)) * 100,
            maxSpan: 100,
          },
        ],
        series: [
          // 超買區 (>80) 塗紅填充 (如看盤軟體)
          {
            name: '>80 超買',
            type: 'line',
            data: kOver80,
            smooth: true,
            showSymbol: false,
            lineStyle: { opacity: 0 },
            areaStyle: {
              origin: 80,
              color: 'rgba(239, 68, 68, 0.4)',
            },
            silent: true,
            tooltip: { show: false },
            z: 1,
          },
          // 超賣區 (<20) 塗綠填充 (如看盤軟體)
          {
            name: '<20 超賣',
            type: 'line',
            data: kUnder20,
            smooth: true,
            showSymbol: false,
            lineStyle: { opacity: 0 },
            areaStyle: {
              origin: 20,
              color: 'rgba(16, 185, 129, 0.4)',
            },
            silent: true,
            tooltip: { show: false },
            z: 1,
          },
          {
            name: kSeriesName,
            type: 'line',
            data: kVals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#0ea5e9', width: 1.8 },
            markLine: {
              symbol: 'none',
              silent: true,
              data: [
                { yAxis: 80, lineStyle: { color: '#ef4444', type: 'dashed', width: 0.8 }, label: { formatter: '超買 80', position: 'insideStartTop', fontSize: 9, color: '#ef4444' } },
                { yAxis: 20, lineStyle: { color: '#10b981', type: 'dashed', width: 0.8 }, label: { formatter: '超賣 20', position: 'insideStartBottom', fontSize: 9, color: '#10b981' } },
              ],
            },
            z: 2,
          },
          {
            name: dSeriesName,
            type: 'line',
            data: dVals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#f97316', width: 1.8 },
            z: 2,
          },
        ],
      };
    } else if (activeTab === 'rsi') {
      // 技術指標：RSI 指標 (RSI 6 藍、RSI 12 橘)
      const kline = (data.kline || []).filter(
        (k) => k.volume > 0 || k.open !== k.close || k.high !== k.low
      );
      const expandedDates = kline.map((k) => k.date).concat(new Array(BUFFER_DAYS).fill(''));
      const { rsi6Vals, rsi12Vals } = getCalculatedRSI(kline);
      // 超買 (>80) 與超賣 (<20) 填色輔助數據 (依據短週期 RSI 6)
      const rsi6Over80 = rsi6Vals.map((v) => (v != null ? (v > 80 ? v : 80) : null));
      const rsi6Under20 = rsi6Vals.map((v) => (v != null ? (v < 20 ? v : 20) : null));

      // 取得主圖目前的 dataZoom 狀態（若尚未縮放過則與主圖預設近 30 根範圍同步）
      const defaultZoom = calcZoomFromVisibleBars(Math.min(DEFAULT_VISIBLE_BARS, kline.length), kline.length, BUFFER_DAYS);
      const curStart = zoomRangeRef.current?.start ?? defaultZoom.start;
      const curEnd = zoomRangeRef.current?.end ?? defaultZoom.end;

      subOption = {
        animation: false,
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'cross' },
          backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
          borderColor: isDark ? '#334155' : '#cbd5e1',
          textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
          formatter: (params: any) => {
            if (!Array.isArray(params) || params.length === 0) return '';
            const idx = params[0].dataIndex;
            if (idx >= kline.length) return '';
            const kItem = kline[idx];
            if (!kItem) return '';
            const r6Val = rsi6Vals[idx];
            const r12Val = rsi12Vals[idx];
            const r6Str = r6Val != null ? r6Val.toFixed(1) : '-';
            const r12Str = r12Val != null ? r12Val.toFixed(1) : '-';
            return `<div style="font-weight:700;margin-bottom:3px;">${kItem.date} RSI指標</div>` +
              `<div><span style="color:#0ea5e9;font-weight:700;">◆ RSI(6):</span> ${r6Str}</div>` +
              `<div><span style="color:#f97316;font-weight:700;">◆ RSI(12):</span> ${r12Str}</div>`;
          },
        },
        legend: {
          data: [
            'RSI(6)',
            'RSI(12)',
            { name: '>80 超買', icon: 'rect', itemStyle: { color: 'rgba(239, 68, 68, 0.7)' } },
            { name: '<20 超賣', icon: 'rect', itemStyle: { color: 'rgba(16, 185, 129, 0.7)' } },
          ],
          textStyle: { color: textColor, fontSize: 11 },
          top: 0,
        },
        grid: { left: '45px', right: '78px', top: '26px', bottom: '22px' },
        xAxis: {
          type: 'category',
          data: expandedDates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: gridBorder } },
          axisLabel: {
            color: textColor,
            fontSize: 11,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            hideOverlap: klineInterval === '60m',
            formatter: formatChartAxisDate,
          },
          splitLine: {
            show: true,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' },
          },
        },
        yAxis: {
          type: 'value',
          min: 0,
          max: 100,
          position: 'right',
          splitNumber: 2,
          axisLabel: { color: textColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
        },
        dataZoom: [
          {
            type: 'inside',
            start: curStart,
            end: curEnd,
            zoomOnMouseWheel: true,
            moveOnMouseMove: true,
            moveOnMouseWheel: false,
            minSpan: ((MIN_VISIBLE_BARS) / (kline.length + BUFFER_DAYS)) * 100,
            maxSpan: 100,
          },
        ],
        series: [
          // 超買區 (>80) 塗紅填充 (如看盤軟體)
          {
            name: '>80 超買',
            type: 'line',
            data: rsi6Over80,
            smooth: true,
            showSymbol: false,
            lineStyle: { opacity: 0 },
            areaStyle: {
              origin: 80,
              color: 'rgba(239, 68, 68, 0.4)',
            },
            silent: true,
            tooltip: { show: false },
            z: 1,
          },
          // 超賣區 (<20) 塗綠填充 (如看盤軟體)
          {
            name: '<20 超賣',
            type: 'line',
            data: rsi6Under20,
            smooth: true,
            showSymbol: false,
            lineStyle: { opacity: 0 },
            areaStyle: {
              origin: 20,
              color: 'rgba(16, 185, 129, 0.4)',
            },
            silent: true,
            tooltip: { show: false },
            z: 1,
          },
          {
            name: 'RSI(6)',
            type: 'line',
            data: rsi6Vals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#0ea5e9', width: 1.8 },
            markLine: {
              symbol: 'none',
              silent: true,
              data: [
                { yAxis: 80, lineStyle: { color: '#ef4444', type: 'dashed', width: 0.8 }, label: { formatter: '超買 80', position: 'insideStartTop', fontSize: 9, color: '#ef4444' } },
                { yAxis: 50, lineStyle: { color: '#64748b', type: 'dotted', width: 0.8 }, label: { formatter: '多空 50', position: 'insideStartTop', fontSize: 9, color: '#64748b' } },
                { yAxis: 20, lineStyle: { color: '#10b981', type: 'dashed', width: 0.8 }, label: { formatter: '超賣 20', position: 'insideStartBottom', fontSize: 9, color: '#10b981' } },
              ],
            },
            z: 2,
          },
          {
            name: 'RSI(12)',
            type: 'line',
            data: rsi12Vals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#f97316', width: 1.8 },
            z: 2,
          },
        ],
      };
    } else if (activeTab === 'dmi') {
      // 技術指標：DMI (14) 趨向指標 (+DI 藍、-DI 橘、ADX 紫)
      const kline = (data.kline || []).filter(
        (k) => k.volume > 0 || k.open !== k.close || k.high !== k.low
      );
      const expandedDates = kline.map((k) => k.date).concat(new Array(BUFFER_DAYS).fill(''));
      const { pdiVals, ndiVals, adxVals } = getCalculatedDMI(kline);

      const defaultZoom = calcZoomFromVisibleBars(Math.min(DEFAULT_VISIBLE_BARS, kline.length), kline.length, BUFFER_DAYS);
      const curStart = zoomRangeRef.current?.start ?? defaultZoom.start;
      const curEnd = zoomRangeRef.current?.end ?? defaultZoom.end;

      subOption = {
        animation: false,
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'cross' },
          backgroundColor: isDark ? 'rgba(15, 23, 42, 0.95)' : 'rgba(255, 255, 255, 0.95)',
          borderColor: isDark ? '#334155' : '#cbd5e1',
          textStyle: { color: isDark ? '#f8fafc' : '#0f172a', fontSize: 12 },
          formatter: (params: any) => {
            if (!Array.isArray(params) || params.length === 0) return '';
            const idx = params[0].dataIndex;
            if (idx >= kline.length) return '';
            const kItem = kline[idx];
            if (!kItem) return '';
            const pdi = pdiVals[idx];
            const ndi = ndiVals[idx];
            const adx = adxVals[idx];
            const pdiStr = pdi != null ? pdi.toFixed(2) : '-';
            const ndiStr = ndi != null ? ndi.toFixed(2) : '-';
            const adxStr = adx != null ? adx.toFixed(2) : '-';
            return `<div style="font-weight:700;margin-bottom:3px;">${kItem.date} DMI(14) 趨向指標</div>` +
              `<div><span style="color:#2962FF;font-weight:700;">◆ +DI (多方強度):</span> ${pdiStr}</div>` +
              `<div><span style="color:#FF6D00;font-weight:700;">◆ -DI (空方強度):</span> ${ndiStr}</div>` +
              `<div><span style="color:#E040FB;font-weight:700;">◆ ADX (趨勢強度):</span> ${adxStr}</div>`;
          },
        },
        legend: {
          data: ['+DI (多方)', '-DI (空方)', 'ADX (趨勢強度)'],
          textStyle: { color: textColor, fontSize: 11 },
          top: 0,
        },
        grid: { left: '45px', right: '78px', top: '26px', bottom: '22px' },
        xAxis: {
          type: 'category',
          data: expandedDates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: gridBorder } },
          axisLabel: {
            color: textColor,
            fontSize: 11,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            hideOverlap: klineInterval === '60m',
            formatter: formatChartAxisDate,
          },
          splitLine: {
            show: true,
            interval: klineInterval === '60m'
              ? (index: number, value: string) => {
                  if (!value) return false;
                  if (index === 0) return true;
                  const prevVal = expandedDates[index - 1];
                  return Boolean(prevVal && prevVal.split(' ')[0] !== value.split(' ')[0]);
                }
              : undefined,
            lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' },
          },
        },
        yAxis: {
          type: 'value',
          min: 0,
          max: 100,
          position: 'right',
          splitNumber: 2,
          axisLabel: { color: textColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? '#1e293b' : '#f1f5f9' } },
        },
        dataZoom: [
          {
            type: 'inside',
            start: curStart,
            end: curEnd,
            zoomOnMouseWheel: true,
            moveOnMouseMove: true,
            moveOnMouseWheel: false,
            minSpan: ((MIN_VISIBLE_BARS) / (kline.length + BUFFER_DAYS)) * 100,
            maxSpan: 100,
          },
        ],
        series: [
          {
            name: '+DI (多方)',
            type: 'line',
            data: pdiVals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#2962FF', width: 1.8 },
            markLine: {
              symbol: 'none',
              silent: true,
              data: [
                { yAxis: 20, lineStyle: { color: '#64748b', type: 'dotted', width: 0.8 }, label: { formatter: '盤整 20', position: 'insideStartTop', fontSize: 9, color: '#64748b' } },
                { yAxis: 40, lineStyle: { color: '#f59e0b', type: 'dashed', width: 0.8 }, label: { formatter: '強勢 40', position: 'insideStartTop', fontSize: 9, color: '#f59e0b' } },
              ],
            },
          },
          {
            name: '-DI (空方)',
            type: 'line',
            data: ndiVals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#FF6D00', width: 1.8 },
          },
          {
            name: 'ADX (趨勢強度)',
            type: 'line',
            data: adxVals,
            smooth: true,
            showSymbol: false,
            lineStyle: { color: '#E040FB', width: 2.0 },
          },
        ],
      };
    }

    const subStructKey = `${data.code}|${activeTab}|${klineInterval}|${theme}|${marginSubMode}|${kdPeriod}|${kline.length}`;
    const shouldReplaceSub = subStructKeyRef.current !== subStructKey;
    subStructKeyRef.current = subStructKey;
    try {
      if (shouldReplaceSub) {
        chart.setOption({ ...subOption, animation: false }, true);
        // 確保次圖容器在結構切換後即時重新計算畫布尺寸，絕不在 1Hz 跳動時重複 resize 造成閃爍
        requestAnimationFrame(() => {
          if (chart && !chart.isDisposed()) {
            chart.resize();
          }
        });
      } else {
        chart.setOption({ animation: false, xAxis: (subOption as any).xAxis, series: (subOption as any).series }, false);
      }
    } catch (e) {
      console.error('[StockChartDrawer] sub chart setOption error:', e);
    }

    // 監聽次圖縮放平移並同步回主圖 (僅在日K全部副圖或60分K技術指標時同步)
    const isAlignedSubChart =
      ['kd', 'rsi', 'dmi'].includes(activeTab) ||
      (klineInterval === '1d' && ['chips', 'margin', 'holders'].includes(activeTab));
    const handleSubDataZoom = (e?: any) => {
      if (!isAlignedSubChart) return;
      let start: number | undefined;
      let end: number | undefined;
      if (e?.batch && e.batch.length > 0) {
        start = e.batch[0].start;
        end = e.batch[0].end;
      } else if (e?.start !== undefined && e?.end !== undefined) {
        start = e.start;
        end = e.end;
      }
      if (start !== undefined && end !== undefined) {
        zoomRangeRef.current = { start, end };
      }
    };
    chart.on('datazoom', handleSubDataZoom);

    const handleResize = () => chart.resize();
    window.addEventListener('resize', handleResize);

    const resizeObserver = new ResizeObserver(() => {
      if (chart && !chart.isDisposed()) {
        chart.resize();
      }
    });
    if (subChartRef.current) {
      resizeObserver.observe(subChartRef.current);
    }

    return () => {
      chart.off('datazoom', handleSubDataZoom);
      window.removeEventListener('resize', handleResize);
      resizeObserver.disconnect();
    };
  }, [liveMergedData, activeTab, theme, isOpen, marginSubMode, kdPeriod, klineInterval]);

  // ESC 鍵支援關閉走勢圖/分頁
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  // 僅在技術指標模式（KD, RSI, DMI 次圖與主圖時間軸與數據長度一致）時同步十字游標與 dataZoom
  // 其餘 Tab（三大法人籌碼、融資融券、大戶持股比例）日期尺度不同且無 dataZoom，必須斷開連線以防事件衝突
  useEffect(() => {
    const SYNC_GROUP = 'stock_chart_sync_group';
    const mainChart = mainInstanceRef.current;
    const subChart = subInstanceRef.current;

    if (!mainChart || mainChart.isDisposed()) return;

    const isAlignedTab =
      ['kd', 'rsi', 'dmi'].includes(activeTab) ||
      (klineInterval === '1d' && ['chips', 'margin', 'holders'].includes(activeTab));
    try {
      if (subChart && !subChart.isDisposed() && isAlignedTab) {
        mainChart.group = SYNC_GROUP;
        subChart.group = SYNC_GROUP;
        echarts.connect(SYNC_GROUP);
      } else {
        mainChart.group = '';
        if (subChart && !subChart.isDisposed()) {
          subChart.group = '';
        }
        echarts.disconnect(SYNC_GROUP);
      }
    } catch (e) {
      console.error('[StockChartDrawer] echarts.connect error:', e);
    }

    return () => {
      try {
        echarts.disconnect(SYNC_GROUP);
      } catch (_) {}
    };
  }, [code, activeTab, klineInterval, isOpen, loading]);

  if (!isOpen) return null;

  return (
    <div
      className={`chart-drawer-overlay ${isStandalone ? 'is-standalone-overlay' : ''}`}
      onClick={(e) => {
        if (!isStandalone) {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <aside
        className={`chart-drawer-panel ${isStandalone ? 'is-standalone' : ''}`}
        onClick={(e) => e.stopPropagation()}
        aria-label="個股動態技術分析走勢圖"
      >
        {/* 抽屜/分頁頂部標題列 */}
        <div className="chart-drawer-header">
          <div className="chart-drawer-title-area">
            {isStandalone && (
              <button
                type="button"
                className="btn-standalone-back"
                onClick={onClose}
                title="關閉此獨立分頁並切換回原瀏覽分頁"
              >
                <span className="back-arrow">‹</span>
                <span>返回原分頁總覽</span>
              </button>
            )}
            <span className="chart-stock-code">{code}</span>
            <span className="chart-stock-name">{data?.name || '載入中...'}</span>
            {currentPrice !== undefined && currentPrice !== null && (
              <span
                className={`chart-live-price ${
                  (changePercent ?? 0) > 0 ? 'color-up' : (changePercent ?? 0) < 0 ? 'color-down' : ''
                }`}
              >
                現價: {currentPrice} ({typeof changePercent === 'number' && Number.isFinite(changePercent) ? `${changePercent > 0 ? '+' : ''}${changePercent.toFixed(2)}%` : '—'})
              </span>
            )}
            <span
              className={`chart-live-price chart-odd-price ${
                oddLotPrice && previousClose && oddLotPrice > previousClose
                  ? 'color-up'
                  : oddLotPrice && previousClose && oddLotPrice < previousClose
                  ? 'color-down'
                  : (changePercent ?? 0) > 0
                  ? 'color-up'
                  : (changePercent ?? 0) < 0
                  ? 'color-down'
                  : ''
              }`}
              title="盤中零股最新成交價"
            >
              零股: {oddLotPrice !== null && oddLotPrice !== undefined && oddLotPrice > 0 ? oddLotPrice : '—'}
            </span>
            {data?.isAppendedToday && (
              <span
                className="chart-live-badge-dot"
                title="盤中動態同步中 (已將今日最新報價無縫拼接至 K 線末端)"
                aria-label="盤中動態同步中"
              />
            )}
          </div>
          <div className="chart-drawer-actions">
            <div className="margin-submode-toggles" style={{ flexShrink: 0 }}>
              <button
                type="button"
                className={`margin-submode-btn ${klineInterval === '1d' ? 'active' : ''}`}
                onClick={() => setKlineInterval('1d')}
                title="切換為日 K 線"
              >
                日K
              </button>
              {supports60m && (
                <button
                  type="button"
                  className={`margin-submode-btn ${klineInterval === '60m' ? 'active' : ''}`}
                  onClick={() => setKlineInterval('60m')}
                  title="切換為 60 分 K 線"
                >
                  60分K
                </button>
              )}
            </div>
            {klineInterval === '1d' && (
              <div className="margin-submode-toggles" style={{ flexShrink: 0 }}>
                <button
                  type="button"
                  className={`margin-submode-btn ${dailyChartStyle === 'candlestick' ? 'active' : ''}`}
                  onClick={() => handleSelectDailyChartStyle('candlestick')}
                  title="以傳統 K 線顯示日線"
                >
                  K線
                </button>
                <button
                  type="button"
                  className={`margin-submode-btn ${dailyChartStyle === 'line' ? 'active' : ''}`}
                  onClick={() => handleSelectDailyChartStyle('line')}
                  title="以收盤價面積線顯示日線"
                >
                  收盤線
                </button>
              </div>
            )}
            {!isStandalone && (
              <button
                type="button"
                className="btn-drawer-popout"
                onClick={() => {
                  if (!code) return;
                  const url = `${window.location.origin}${window.location.pathname}?chart=${encodeURIComponent(code)}&tab=${encodeURIComponent(activeTab)}`;
                  window.open(url, '_blank');
                  // 自動收起原分頁的 1/3 抽屜，讓原分頁直接呈現完整股票自選總覽列表
                  onClose();
                }}
                title="在新分頁開啟全螢幕技術分析走勢圖，原分頁自動還原為完整股票列表"
              >
                <span className="popout-icon">↗</span>
                <span className="popout-text">新分頁開啟</span>
              </button>
            )}
            {isStandalone && onToggleTheme && (
              <button
                type="button"
                className="btn-standalone-theme"
                onClick={onToggleTheme}
                title={theme === 'dark' ? '切換日間模式' : '切換夜間模式'}
              >
                {theme === 'dark' ? '☀️ 日間' : '🌙 夜間'}
              </button>
            )}
            <button
              type="button"
              className="btn-drawer-close"
              onClick={onClose}
              title={isStandalone ? '關閉此分頁並切回原分頁總覽 (Esc)' : '關閉走勢圖 (Esc)'}
            >
              ✕
            </button>
          </div>
        </div>

        {/* 內容區塊 */}
        <div className="chart-drawer-body">
          {loading && (
            <div className="chart-loading-state">
              <span className="chart-loading-spinner" />
              <span>正在載入 {code} 歷史走勢與籌碼分析...</span>
              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '6px' }}>
                （若為新個股，系統正自動連動 StockCenter 建立完整報告與指標數據，完成後將自動永久存檔）
              </div>
            </div>
          )}

          {error && (
            <div className="chart-error-state">
              <div style={{ fontSize: '24px', marginBottom: '8px' }}>⚠️</div>
              <div>{error}</div>
              <div style={{ fontSize: '12px', color: 'var(--text-muted)', marginTop: '4px' }}>
                請確認 StockCenter/reports 是否已產出該個股之 HTML 技術分析報告。
              </div>
            </div>
          )}

          {!loading && !error && data && (
            <>
              {intervalNotice && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '8px',
                    padding: '6px 12px',
                    marginBottom: '6px',
                    borderRadius: '6px',
                    fontSize: '12px',
                    backgroundColor: 'rgba(245, 158, 11, 0.14)',
                    border: '1px solid rgba(245, 158, 11, 0.4)',
                    color: '#f59e0b',
                  }}
                >
                  <span>⚠️ {intervalNotice}</span>
                  <button
                    type="button"
                    onClick={() => setIntervalNotice(null)}
                    style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontSize: '13px' }}
                  >
                    ✕
                  </button>
                </div>
              )}
              {/* 1. 主圖：K線與成交量 */}
              <div className="chart-container-main" ref={mainChartRef} />

              {/* 2. 次圖切換 Tab 列 */}
              <div className="chart-sub-tabs">
                <button
                  className={`sub-tab-btn ${activeTab === 'chips' ? 'active' : ''}`}
                  onClick={() => setActiveTab('chips')}
                  title={`三大法人籌碼變動 (${data.institutional?.length ?? 0}日)`}
                >
                  🏛️ 三大法人
                </button>
                <button
                  className={`sub-tab-btn ${activeTab === 'margin' ? 'active' : ''}`}
                  onClick={() => setActiveTab('margin')}
                  title={`資券主力變動 (${data.margin?.length ?? 0}日)`}
                >
                  ⚡ 資券主力
                </button>
                <button
                  className={`sub-tab-btn ${activeTab === 'holders' ? 'active' : ''}`}
                  onClick={() => setActiveTab('holders')}
                  title={`大戶散戶比例 (${data.holders?.length ?? 0}週)`}
                >
                  👑 大戶散戶
                </button>
                <button
                  className={`sub-tab-btn ${activeTab === 'kd' ? 'active' : ''}`}
                  onClick={() => setActiveTab('kd')}
                  title="9日 KD 隨機指標 (含 >80 超買塗紅、<20 超賣塗綠)"
                >
                  📈 KD
                </button>
                <button
                  className={`sub-tab-btn ${activeTab === 'rsi' ? 'active' : ''}`}
                  onClick={() => setActiveTab('rsi')}
                  title="相對強弱指標 RSI (含 >80 超買塗紅、<20 超賣塗綠)"
                >
                  📉 RSI
                </button>
                <button
                  className={`sub-tab-btn ${activeTab === 'dmi' ? 'active' : ''}`}
                  onClick={() => setActiveTab('dmi')}
                  title="DMI 趨向指標 (+DI 多方、-DI 空方與 ADX 趨勢強度)"
                >
                  🧭 DMI
                </button>
                {activeTab === 'kd' && klineInterval === '1d' && (
                  <div className="margin-submode-toggles" style={{ marginLeft: 'auto', flexShrink: 0 }}>
                    <button
                      type="button"
                      className={`margin-submode-btn ${kdPeriod === 'daily' ? 'active' : ''}`}
                      onClick={() => setKdPeriod('daily')}
                      title="切換為 9 日 KD 隨機指標"
                    >
                      日KD
                    </button>
                    <button
                      type="button"
                      className={`margin-submode-btn ${kdPeriod === 'weekly' ? 'active' : ''}`}
                      onClick={() => setKdPeriod('weekly')}
                      title="切換為 9 週 KD 隨機指標"
                    >
                      週KD
                    </button>
                  </div>
                )}
              </div>

              {/* 2.5 資券主力關鍵指標摘要欄 */}
              {activeTab === 'margin' && hasMarginMetrics && latestMargin && (
                <div className="margin-summary-bar">
                  <div className="margin-summary-metrics">
                    <div className="margin-metric-card">
                      <span className="margin-metric-label">⚡ 融資使用率</span>
                      <div className="margin-metric-value-wrap">
                        <span className="margin-metric-val">
                          {latestMargin.margin_utilization != null
                            ? `${latestMargin.margin_utilization.toFixed(2)}%`
                            : '--'}
                        </span>
                        {latestMargin.margin_utilization != null && (
                          <span
                            className={`margin-badge ${
                              latestMargin.margin_utilization > 60
                                ? 'badge-danger'
                                : latestMargin.margin_utilization > 30
                                ? 'badge-warning'
                                : 'badge-safe'
                            }`}
                          >
                            {latestMargin.margin_utilization > 60
                              ? '水位偏高'
                              : latestMargin.margin_utilization > 30
                              ? '適中'
                              : '籌碼健康'}
                          </span>
                        )}
                      </div>
                      {latestMargin.margin_limit && (
                        <span className="margin-metric-sub">
                          餘額 {latestMargin.margin_balance.toLocaleString()} / 限額{' '}
                          {latestMargin.margin_limit.toLocaleString()} 張
                        </span>
                      )}
                    </div>

                    <div className="margin-metric-card">
                      <span className="margin-metric-label">🛡️ 融資維持率</span>
                      <div className="margin-metric-value-wrap">
                        <span className="margin-metric-val">
                          {latestMargin.margin_maintenance != null
                            ? `${latestMargin.margin_maintenance.toFixed(1)}%`
                            : '--'}
                        </span>
                        {latestMargin.margin_maintenance != null && (
                          <span
                            className={`margin-badge ${
                              latestMargin.margin_maintenance < 130
                                ? 'badge-danger'
                                : latestMargin.margin_maintenance < 145
                                ? 'badge-warning'
                                : 'badge-safe'
                            }`}
                          >
                            {latestMargin.margin_maintenance < 130
                              ? '已達追繳門檻'
                              : latestMargin.margin_maintenance < 145
                              ? '追繳警戒 (門檻130%)'
                              : '安全水位'}
                          </span>
                        )}
                      </div>
                      {latestMargin.margin_cost != null && (
                        <span className="margin-metric-sub">
                          估算成本: NT$ {latestMargin.margin_cost.toFixed(1)} (距追繳{' '}
                          {latestMargin.margin_maintenance != null
                            ? (latestMargin.margin_maintenance - 130 > 0 ? '+' : '') +
                              (latestMargin.margin_maintenance - 130).toFixed(1) +
                              '%'
                            : '--'}
                          )
                        </span>
                      )}
                    </div>
                  </div>

                  {/* 子模式切換按鈕 */}
                  <div className="margin-submode-toggles">
                    <button
                      className={`margin-submode-btn ${marginSubMode === 'maintenance' ? 'active' : ''}`}
                      onClick={() => setMarginSubMode('maintenance')}
                      title="檢視融資維持率與使用率走勢圖"
                    >
                      🛡️ 維持率 & 使用率
                    </button>
                    <button
                      className={`margin-submode-btn ${marginSubMode === 'balance' ? 'active' : ''}`}
                      onClick={() => setMarginSubMode('balance')}
                      title="檢視每日融資張數餘額與增減柱狀圖"
                    >
                      📊 資券張數變化
                    </button>
                  </div>
                </div>
              )}

              {/* 3. 次圖指標容器 */}
              <div className="chart-container-sub" ref={subChartRef} />
            </>
          )}
        </div>
      </aside>
    </div>
  );
};

interface ChartErrorBoundaryProps {
  children: React.ReactNode;
  code: string | null;
  isOpen: boolean;
  onClose: () => void;
}

interface ChartErrorBoundaryState {
  hasError: boolean;
  errorMsg: string;
}

class ChartDrawerErrorBoundary extends React.Component<ChartErrorBoundaryProps, ChartErrorBoundaryState> {
  constructor(props: ChartErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, errorMsg: '' };
  }

  static getDerivedStateFromError(error: any): ChartErrorBoundaryState {
    return { hasError: true, errorMsg: error?.message || 'K 線圖表渲染發生異常' };
  }

  componentDidCatch(error: any, info: any) {
    console.error('[StockChartDrawer] Caught render error:', error, info);
  }

  componentDidUpdate(prevProps: ChartErrorBoundaryProps) {
    if (this.state.hasError && (prevProps.code !== this.props.code || (!prevProps.isOpen && this.props.isOpen))) {
      this.setState({ hasError: false, errorMsg: '' });
    }
  }

  render() {
    if (this.state.hasError && this.props.isOpen) {
      return (
        <div className="chart-drawer-overlay" onClick={this.props.onClose}>
          <aside className="chart-drawer-panel" onClick={(e) => e.stopPropagation()}>
            <div className="chart-drawer-header">
              <div className="chart-drawer-title-area">
                <span className="chart-stock-code">{this.props.code}</span>
                <span className="chart-stock-name">圖表載入異常</span>
              </div>
              <button type="button" className="btn-drawer-close" onClick={this.props.onClose}>✕</button>
            </div>
            <div className="chart-drawer-body">
              <div className="chart-error-state">
                <div style={{ fontSize: '24px', marginBottom: '8px' }}>⚠️</div>
                <div>圖表渲染發生錯誤：{this.state.errorMsg}</div>
                <button
                  type="button"
                  className="btn-retry"
                  style={{ marginTop: '12px' }}
                  onClick={() => this.setState({ hasError: false, errorMsg: '' })}
                >
                  重新載入圖表
                </button>
              </div>
            </div>
          </aside>
        </div>
      );
    }
    return this.props.children;
  }
}

export const StockChartDrawer: React.FC<StockChartDrawerProps> = (props) => (
  <ChartDrawerErrorBoundary code={props.code} isOpen={props.isOpen} onClose={props.onClose}>
    <StockChartDrawerInner {...props} />
  </ChartDrawerErrorBoundary>
);
