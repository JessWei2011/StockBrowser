import type { StockMaSummary } from '../types';

export interface RealtimeMaResult {
  ma5: number | null;
  ma10: number | null;
  ma20: number | null;
  ma60: number | null;
  is5Up: boolean | null;
  is10Up: boolean | null;
  is20Up: boolean | null;
  is60Up: boolean | null;
}

export interface SortedMaTag {
  key: '5' | '10' | '20' | '60';
  label: '5MA' | '10MA' | '20MA' | '60MA';
  shortLabel: '5M' | '10M' | '20M' | '60M';
  value: number | null;
  isUp: boolean | null;
}

function computeMa(
  period: number,
  staticMa: number | null | undefined,
  recentCloses: number[] | undefined,
  currP: number | null,
  validP: boolean
): number | null {
  const needed = period - 1;
  if (validP && Array.isArray(recentCloses) && recentCloses.length >= needed) {
    const sumPrev = recentCloses.slice(-needed).reduce((acc, v) => acc + v, 0);
    return Math.round(((sumPrev + currP!) / period) * 100) / 100;
  }
  if (staticMa !== undefined && staticMa !== null) {
    return staticMa;
  }
  return null;
}

/**
 * 計算盤中動態均線 (Realtime Moving Average) 與站上/跌破判定
 * 
 * 均線定義：
 * - 盤中交易時段：N 日均線 = (前 N-1 日收盤價總和 + 當前盤中即時現價) / N
 * - 當股價 currP 每跳動一檔，均線與燈號立即在瀏覽器端 0 延遲連動重算
 * - 若無 recentCloses 歷史序列，自動退回使用昨日收盤靜態均線 (fallback)
 */
export function getRealtimeMaIndicators(
  ind: StockMaSummary | undefined,
  currP: number | null
): RealtimeMaResult {
  if (!ind) {
    return {
      ma5: null,
      ma10: null,
      ma20: null,
      ma60: null,
      is5Up: null,
      is10Up: null,
      is20Up: null,
      is60Up: null,
    };
  }

  const recentCloses = ind.recentCloses;
  const validP = currP !== null && currP !== undefined && currP > 0;

  const ma5 = computeMa(5, ind.ma5, recentCloses, currP, validP);
  const ma10 = computeMa(10, ind.ma10, recentCloses, currP, validP);
  const ma20 = computeMa(20, ind.ma20, recentCloses, currP, validP);
  const ma60 = computeMa(60, ind.ma60, recentCloses, currP, validP);

  const is5Up = validP && ma5 !== null ? currP! >= ma5 : null;
  const is10Up = validP && ma10 !== null ? currP! >= ma10 : null;
  const is20Up = validP && ma20 !== null ? currP! >= ma20 : null;
  const is60Up = validP && ma60 !== null ? currP! >= ma60 : null;

  return { ma5, ma10, ma20, ma60, is5Up, is10Up, is20Up, is60Up };
}

/**
 * 依即時均線數值由高到低排序（由左至右，對齊 K 線由上而下的均線位置，例如 60MA > 20MA > 5MA > 10MA 即排成 [60MA, 20MA, 5MA, 10MA]），
 * 並維持各自「站上亮燈 / 跌破熄燈」狀態。
 */
export function getSortedRealtimeMaTags(
  ind: StockMaSummary | undefined,
  currP: number | null
): SortedMaTag[] {
  const { ma5, ma10, ma20, ma60, is5Up, is10Up, is20Up, is60Up } = getRealtimeMaIndicators(ind, currP);
  const items: SortedMaTag[] = [
    { key: '5', label: '5MA', shortLabel: '5M', value: ma5, isUp: is5Up },
    { key: '10', label: '10MA', shortLabel: '10M', value: ma10, isUp: is10Up },
    { key: '20', label: '20MA', shortLabel: '20M', value: ma20, isUp: is20Up },
    { key: '60', label: '60MA', shortLabel: '60M', value: ma60, isUp: is60Up },
  ];
  return items.sort((a, b) => {
    if (a.value === null && b.value === null) return 0;
    if (a.value === null) return 1;
    if (b.value === null) return -1;
    if (b.value !== a.value) return b.value - a.value;
    return Number(a.key) - Number(b.key);
  });
}
