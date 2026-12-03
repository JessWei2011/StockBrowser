import type { KlineBar, MarketCalendarStatus } from '../types';

/**
 * Format chart X-axis date uniformly for both YYYY-MM-DD / YYYY-MM-DD HH:00
 * and legacy MM/DD / MM/DD HH:00 (lossless rollback compatibility).
 */
export function formatChartAxisDate(val: string): string {
  if (!val) return '';
  // YYYY-MM-DD HH:00 -> MM/DD HH:00
  if (val.length === 16 && val[4] === '-' && val[7] === '-' && val[10] === ' ') {
    return `${val.slice(5, 7)}/${val.slice(8, 10)} ${val.slice(11, 16)}`;
  }
  // YYYY-MM-DD -> MM/DD
  if (val.length === 10 && val[4] === '-' && val[7] === '-') {
    return `${val.slice(5, 7)}/${val.slice(8, 10)}`;
  }
  return val;
}

/**
 * Normalize date key for matching (returns MM/DD or YYYY-MM-DD components).
 */
export function getTodayTwStrings(): { isoDate: string; mmdd: string; hourKey: string; hm: number } {
  const now = new Date();
  const tw = new Date(now.getTime() + (now.getTimezoneOffset() + 480) * 60000);
  const y = tw.getFullYear();
  const m = String(tw.getMonth() + 1).padStart(2, '0');
  const d = String(tw.getDate()).padStart(2, '0');
  const hh = tw.getHours();
  const mm = tw.getMinutes();
  const bucketH = hh >= 13 ? '13:00' : `${String(hh).padStart(2, '0')}:00`;
  return {
    isoDate: `${y}-${m}-${d}`,
    mmdd: `${m}/${d}`,
    hourKey: `${y}-${m}-${d} ${bucketH}`,
    hm: hh * 60 + mm,
  };
}

/**
 * Derive whether chart live updates are allowed (09:00..13:35 on trading days,
 * decoupled from 13:30 isOpen=false cutoff).
 */
export function resolveIsChartLiveWindow(
  isChartLiveWindow?: boolean,
  twMarketCalendar?: MarketCalendarStatus | null
): boolean {
  if (typeof isChartLiveWindow === 'boolean') return isChartLiveWindow;
  if (twMarketCalendar) {
    const bt = twMarketCalendar.badgeType;
    if (bt === 'typhoon' || bt === 'holiday' || bt === 'weekend') return false;
  }
  const { hm } = getTodayTwStrings();
  return hm >= 9 * 60 && hm <= 13 * 60 + 35;
}

export interface LiveQuoteInput {
  last?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  totalVolume?: number | null;
  isSimulated?: boolean;
}

/**
 * Merge 1Hz live quote into the latest 1D or 60m KlineBar and recalculate last-bar indicators.
 */
export function mergeLiveQuoteToKlineBars(
  bars: KlineBar[],
  liveQuote: LiveQuoteInput | null | undefined,
  interval: '1d' | '60m',
  canLiveUpdate: boolean
): KlineBar[] {
  if (!bars || bars.length === 0 || !canLiveUpdate || !liveQuote || liveQuote.isSimulated) {
    return bars;
  }
  const lastPrice = liveQuote.last;
  if (lastPrice == null || lastPrice <= 0) return bars;

  const { isoDate, mmdd, hourKey } = getTodayTwStrings();
  const nextBars = bars.map((b) => ({ ...b }));
  const lastIdx = nextBars.length - 1;
  const lastBar = nextBars[lastIdx];

  if (interval === '1d') {
    const isTodayBar = lastBar.date === isoDate || lastBar.date === mmdd;
    if (isTodayBar) {
      lastBar.close = lastPrice;
      lastBar.high = Math.max(lastBar.high, liveQuote.high ?? lastPrice, lastPrice);
      lastBar.low = Math.min(lastBar.low, liveQuote.low ?? lastPrice, lastPrice);
      if (liveQuote.totalVolume != null && liveQuote.totalVolume > 0) {
        lastBar.volume = liveQuote.totalVolume;
      }
    } else {
      const o = liveQuote.open && liveQuote.open > 0 ? liveQuote.open : lastPrice;
      const h = liveQuote.high && liveQuote.high > 0 ? Math.max(liveQuote.high, lastPrice) : lastPrice;
      const l = liveQuote.low && liveQuote.low > 0 ? Math.min(liveQuote.low, lastPrice) : lastPrice;
      const useIso = lastBar.date.includes('-');
      nextBars.push({
        date: useIso ? isoDate : mmdd,
        open: o,
        high: h,
        low: l,
        close: lastPrice,
        volume: liveQuote.totalVolume ?? 0,
      });
    }
  } else {
    // 60m: update current hour bucket or append if new hour
    const mmddHour = `${mmdd} ${hourKey.slice(11, 16)}`;
    const isCurrentHour = lastBar.date === hourKey || lastBar.date === mmddHour;
    if (isCurrentHour) {
      lastBar.close = lastPrice;
      lastBar.high = Math.max(lastBar.high, lastPrice);
      lastBar.low = Math.min(lastBar.low, lastPrice);
      // Compute 60m delta volume relative to prior closed hours on today's date
      if (liveQuote.totalVolume != null && liveQuote.totalVolume > 0) {
        let prevHourSum = 0;
        for (let i = 0; i < lastIdx; i++) {
          const d = nextBars[i].date;
          if (d.startsWith(isoDate) || d.startsWith(mmdd)) {
            prevHourSum += nextBars[i].volume || 0;
          }
        }
        lastBar.volume = Math.max(0, Number((liveQuote.totalVolume - prevHourSum).toFixed(2)));
      }
    } else {
      const useIso = lastBar.date.includes('-');
      let prevHourSum = 0;
      for (let i = 0; i < nextBars.length; i++) {
        const d = nextBars[i].date;
        if (d.startsWith(isoDate) || d.startsWith(mmdd)) {
          prevHourSum += nextBars[i].volume || 0;
        }
      }
      const vol = liveQuote.totalVolume != null ? Math.max(0, Number((liveQuote.totalVolume - prevHourSum).toFixed(2))) : 0;
      nextBars.push({
        date: useIso ? hourKey : mmddHour,
        open: lastPrice,
        high: lastPrice,
        low: lastPrice,
        close: lastPrice,
        volume: vol,
      });
    }
  }

  recalculateLastBarIndicators(nextBars);
  return nextBars;
}

/**
 * Incrementally recalculate MA5/10/20/60, BOLL, KD, RSI6/12, and DMI on the last bar
 * so 1Hz live updates never freeze at the previous close's indicator values.
 */
export function recalculateLastBarIndicators(bars: KlineBar[]): void {
  const n = bars.length;
  if (n === 0) return;
  const last = bars[n - 1];

  const sma = (period: number): number | null => {
    if (n < period) return null;
    let sum = 0;
    for (let i = n - period; i < n; i++) sum += bars[i].close;
    return Number((sum / period).toFixed(2));
  };

  last.ma5 = sma(5);
  last.ma10 = sma(10);
  last.ma20 = sma(20);
  last.ma60 = sma(60);

  // BOLL (20, 2)
  if (n >= 20 && last.ma20 != null) {
    let sqSum = 0;
    for (let i = n - 20; i < n; i++) {
      const diff = bars[i].close - last.ma20;
      sqSum += diff * diff;
    }
    const std = Math.sqrt(sqSum / 20);
    last.boll_mid = last.ma20;
    last.boll_up = Number((last.ma20 + 2 * std).toFixed(2));
    last.boll_down = Number((last.ma20 - 2 * std).toFixed(2));
  }

  // KD (9, 3, 3) on last bar using prev bar's K/D
  if (n >= 9) {
    let low9 = Infinity;
    let high9 = -Infinity;
    for (let i = n - 9; i < n; i++) {
      if (bars[i].low < low9) low9 = bars[i].low;
      if (bars[i].high > high9) high9 = bars[i].high;
    }
    const rsv = high9 > low9 ? ((last.close - low9) / (high9 - low9)) * 100 : 50;
    const prevK = n >= 2 && bars[n - 2].k != null ? (bars[n - 2].k as number) : 50;
    const prevD = n >= 2 && bars[n - 2].d != null ? (bars[n - 2].d as number) : 50;
    const curK = (2 / 3) * prevK + (1 / 3) * rsv;
    const curD = (2 / 3) * prevD + (1 / 3) * curK;
    last.k = Number(curK.toFixed(2));
    last.d = Number(curD.toFixed(2));
  }

  // Wilder RSI (6, 12)
  const calcRsi = (period: number): number | null => {
    if (n <= period) return null;
    let avgGain = 0;
    let avgLoss = 0;
    for (let i = 1; i <= period; i++) {
      const diff = bars[i].close - bars[i - 1].close;
      if (diff >= 0) avgGain += diff;
      else avgLoss -= diff;
    }
    avgGain /= period;
    avgLoss /= period;
    for (let i = period + 1; i < n; i++) {
      const diff = bars[i].close - bars[i - 1].close;
      const g = diff > 0 ? diff : 0;
      const l = diff < 0 ? -diff : 0;
      avgGain = (avgGain * (period - 1) + g) / period;
      avgLoss = (avgLoss * (period - 1) + l) / period;
    }
    if (avgLoss === 0) return 100;
    const rs = avgGain / avgLoss;
    return Number((100 - 100 / (1 + rs)).toFixed(2));
  };
  last.rsi6 = calcRsi(6);
  last.rsi12 = calcRsi(12);

  // DMI (14) last bar approximation from full series Wilder smoothing
  if (n >= 15) {
    const p = 14;
    let trS = 0;
    let pdmS = 0;
    let ndmS = 0;
    let adxVal = 0;
    const dxList: number[] = [];
    for (let i = 1; i < n; i++) {
      const cur = bars[i];
      const prev = bars[i - 1];
      const tr = Math.max(cur.high - cur.low, Math.abs(cur.high - prev.close), Math.abs(cur.low - prev.close));
      const upMove = cur.high - prev.high;
      const dnMove = prev.low - cur.low;
      const pdm = upMove > dnMove && upMove > 0 ? upMove : 0;
      const ndm = dnMove > upMove && dnMove > 0 ? dnMove : 0;
      if (i <= p) {
        trS += tr;
        pdmS += pdm;
        ndmS += ndm;
        if (i === p) {
          const pdi = trS > 0 ? (pdmS / trS) * 100 : 0;
          const ndi = trS > 0 ? (ndmS / trS) * 100 : 0;
          const dx = pdi + ndi > 0 ? (Math.abs(pdi - ndi) / (pdi + ndi)) * 100 : 0;
          dxList.push(dx);
        }
      } else {
        trS = trS - trS / p + tr;
        pdmS = pdmS - pdmS / p + pdm;
        ndmS = ndmS - ndmS / p + ndm;
        const pdi = trS > 0 ? (pdmS / trS) * 100 : 0;
        const ndi = trS > 0 ? (ndmS / trS) * 100 : 0;
        const dx = pdi + ndi > 0 ? (Math.abs(pdi - ndi) / (pdi + ndi)) * 100 : 0;
        dxList.push(dx);
        if (dxList.length === p) {
          adxVal = dxList.reduce((a, b) => a + b, 0) / p;
        } else if (dxList.length > p) {
          adxVal = (adxVal * (p - 1) + dx) / p;
        }
        if (i === n - 1) {
          last.dmi_pdi = Number(pdi.toFixed(2));
          last.dmi_ndi = Number(ndi.toFixed(2));
          if (dxList.length >= p) last.dmi_adx = Number(adxVal.toFixed(2));
        }
      }
    }
  }
}
