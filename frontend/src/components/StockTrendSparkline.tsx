import React, { useId, useMemo } from 'react';

export interface StockTrendSparklineProps {
  open: number | null | undefined;
  high: number | null | undefined;
  low: number | null | undefined;
  last: number | null | undefined;
  previousClose: number | null | undefined;
  intradayPoints?: IntradayPoint[];
  isTradingDay?: boolean;
  width?: number;
  height?: number;
  name?: string;
  code?: string;
  onClick?: () => void;
}

export interface IntradayPoint {
  r: number; // 0.0 ~ 1.0 (相對於台股 09:00~13:30 之進度比例)
  p: number; // 價格
}

// 全域記憶體分時歷史點位 (按日期與開盤前後會話隔離，由後端真實分時資料灌入，並於盤中實時追加最新價)
export const stockIntradayStore = new Map<
  string,
  { date: string; sessionKey: string; points: IntradayPoint[]; isHydrated?: boolean }
>();

/** 判斷點位陣列是否屬於前一日殘留（例如盤中 09:05 卻出現 13:30 的 r=1.0 點位） */
function isStalePointsForTrading(pts: IntradayPoint[], currentR: number): boolean {
  if (pts.length === 0) return false;
  const lastPt = pts[pts.length - 1];
  // 容忍約 13 分鐘 (0.05 * 270 ≈ 13.5 分) 的裝置時鐘誤差；超過代表必為前一日盤後殘留
  return lastPt.r > currentR + 0.05;
}

/** 取得當前台灣市場時間資訊與交易時段進度 (09:00 - 13:30) */
export function getTaiwanMarketProgress() {
  const now = new Date();
  const utc = now.getTime() + now.getTimezoneOffset() * 60000;
  const twNow = new Date(utc + 3600000 * 8);

  const year = twNow.getFullYear();
  const month = String(twNow.getMonth() + 1).padStart(2, '0');
  const day = String(twNow.getDate()).padStart(2, '0');
  const dateStr = `${year}-${month}-${day}`;

  const dayOfWeek = twNow.getDay();
  const isWeekend = dayOfWeek === 0 || dayOfWeek === 6;

  const hour = twNow.getHours();
  const minute = twNow.getMinutes();
  const second = twNow.getSeconds();
  const currentMinutes = hour * 60 + minute + second / 60;

  // 09:00 = 540 分鐘, 13:30 = 810 分鐘, 總計 270 分鐘
  const openMin = 540;
  const closeMin = 810;
  const duration = closeMin - openMin; // 270

  if (isWeekend) {
    return { dateStr, sessionKey: `${dateStr}:post`, progress: 1.0, isTrading: false, minutesIn: 270 };
  }
  if (currentMinutes < openMin) {
    // 盤前 (< 09:00) 使用獨立 :pre 會話鍵，確保 09:00 開盤瞬間自動清空昨日快取重畫
    return { dateStr, sessionKey: `${dateStr}:pre`, progress: 0.0, isTrading: false, minutesIn: 0 };
  }
  if (currentMinutes >= closeMin) {
    return { dateStr, sessionKey: `${dateStr}:session`, progress: 1.0, isTrading: false, minutesIn: 270 };
  }

  // 盤中交易中：進度介於 0.02 (開盤剛起跑) 到 0.99 之間
  const elapsed = currentMinutes - openMin;
  const progress = Math.max(0.02, Math.min(0.99, elapsed / duration));
  return { dateStr, sessionKey: `${dateStr}:session`, progress, isTrading: true, minutesIn: Math.floor(elapsed) };
}

export const StockTrendSparkline: React.FC<StockTrendSparklineProps> = ({
  open,
  high,
  low,
  last,
  previousClose,
  intradayPoints,
  isTradingDay,
  width = 56,
  height = 22,
  name,
  code,
  onClick,
}) => {
  const uid = useId().replace(/:/g, '');

  const z = typeof last === 'number' && Number.isFinite(last) && last > 0 ? last : null;
  const y = typeof previousClose === 'number' && Number.isFinite(previousClose) && previousClose > 0
    ? previousClose
    : null;

  const o = typeof open === 'number' && Number.isFinite(open) && open > 0 ? open : (z ?? y);
  const h = typeof high === 'number' && Number.isFinite(high) && high > 0
    ? high
    : (o !== null && z !== null ? Math.max(o, z) : (z ?? y));
  const l = typeof low === 'number' && Number.isFinite(low) && low > 0
    ? low
    : (o !== null && z !== null ? Math.min(o, z) : (z ?? y));

  const { dateStr, sessionKey, progress, isTrading: rawIsTrading, minutesIn } = getTaiwanMarketProgress();
  // 若後端明確標記今日為休市日 (國定假日/颱風假)，視為非交易中以完整呈現前一交易日走勢
  const isTrading = isTradingDay === false ? false : rawIsTrading;

  // 維護並取得今日真實分時點位 (優先採用後端真實分時資料，盤中即時追加最新成交價)
  const points = useMemo(() => {
    if (!code) return [];

    const currentR = Math.round(progress * 1000) / 1000;

    // 1. 若外部傳入後端真實分時點位，先驗證非昨日殘留資料後再作為基準並同步更新快取
    const validIncomingPoints =
      intradayPoints && intradayPoints.length > 0 && !(isTrading && isStalePointsForTrading(intradayPoints, currentR))
        ? intradayPoints
        : null;

    if (validIncomingPoints) {
      const merged: IntradayPoint[] = validIncomingPoints.map((pt) => ({ r: pt.r, p: pt.p }));
      if (z !== null && (isTrading || (sessionKey.endsWith(':session') && currentR >= 1.0))) {
        const lastPt = merged[merged.length - 1];
        if (!lastPt || currentR > lastPt.r + 0.002) {
          merged.push({ r: Math.max(lastPt ? lastPt.r + 0.001 : 0, currentR), p: z });
        } else if (Math.abs(z - lastPt.p) > 0.001) {
          merged[merged.length - 1] = { r: Math.max(lastPt.r, currentR), p: z };
        }
      }
      stockIntradayStore.set(code, { date: dateStr, sessionKey, points: merged, isHydrated: true });
      return merged;
    }

    // 2. 若記憶體已有當日同會話已回填的真實分時資料 (例如切換群組返回或已點開過走勢圖)
    let entry = stockIntradayStore.get(code);
    if (
      entry &&
      entry.sessionKey === sessionKey &&
      entry.isHydrated &&
      entry.points.length > 0 &&
      !(isTrading && isStalePointsForTrading(entry.points, currentR))
    ) {
      const merged = entry.points.map((pt) => ({ r: pt.r, p: pt.p }));
      if (z !== null && (isTrading || (sessionKey.endsWith(':session') && currentR >= 1.0))) {
        const lastPt = merged[merged.length - 1];
        if (!lastPt || currentR > lastPt.r + 0.002) {
          merged.push({ r: Math.max(lastPt ? lastPt.r + 0.001 : 0, currentR), p: z });
        } else if (Math.abs(z - lastPt.p) > 0.001) {
          merged[merged.length - 1] = { r: Math.max(lastPt.r, currentR), p: z };
        }
        entry.points = merged;
      }
      return merged;
    }

    // 3. 尚未取得後端分時資料前：僅使用真實收到的點位，絕不虛構 35% 高點 / 70% 低點
    if (z === null) return [];

    if (
      !entry ||
      entry.sessionKey !== sessionKey ||
      (isTrading && isStalePointsForTrading(entry.points, currentR))
    ) {
      entry = { date: dateStr, sessionKey, points: [], isHydrated: false };
      stockIntradayStore.set(code, entry);
    }

    const pts = entry.points;
    const openVal = o ?? z;

    if (pts.length === 0) {
      pts.push({ r: 0, p: openVal });
      if (currentR > 0) {
        pts.push({ r: currentR, p: z });
      }
    } else {
      const lastPt = pts[pts.length - 1];
      const timeDelta = currentR - lastPt.r;
      const priceDelta = Math.abs(z - lastPt.p);

      if (timeDelta >= 0.005 || (priceDelta > 0.001 && timeDelta > 0.001)) {
        pts.push({ r: currentR, p: z });
      } else {
        lastPt.p = z;
        lastPt.r = currentR;
      }
    }

    return [...entry.points];
  }, [code, dateStr, sessionKey, progress, isTrading, z, o, intradayPoints]);

  // 若無充足資料可繪圖
  if ((z === null && y === null) || (points.length === 0 && z === null)) {
    return <span className="stock-sparkline-placeholder">—</span>;
  }

  const W = width;
  const H = height;
  const padTop = 2;
  const padBottom = 2;
  const padLeft = 2;
  const padRight = 2;
  const usableW = W - padLeft - padRight;
  const usableH = H - padTop - padBottom;

  const baselineRef = y !== null ? y : (o ?? z ?? 0);

  // 計算座標極值 (將昨收基準 baselineRef 納入範圍，確保基準線永遠在視圖內)
  let minVal = baselineRef;
  let maxVal = baselineRef;
  for (const pt of points) {
    if (pt.p < minVal) minVal = pt.p;
    if (pt.p > maxVal) maxVal = pt.p;
  }
  if (h !== null && h > maxVal) maxVal = h;
  if (l !== null && l < minVal) minVal = l;

  const span = maxVal - minVal;
  const margin = Math.max(span * 0.1, 0.05);
  const scaleMin = minVal - margin;
  const scaleMax = maxVal + margin;
  const scaleRange = scaleMax - scaleMin || 1;

  const getY = (val: number) => {
    const ratio = (val - scaleMin) / scaleRange;
    return padTop + (1 - ratio) * usableH;
  };

  const baseY = Math.max(padTop, Math.min(H - padBottom, getY(baselineRef)));

  // 將點位的時間進度 r (0~1) 映射到當前畫布 X 座標
  const coords: Array<[number, number]> = points.map((pt) => {
    const cx = padLeft + Math.min(1.0, Math.max(0, pt.r)) * usableW;
    const cy = getY(pt.p);
    return [Math.round(cx * 10) / 10, Math.round(cy * 10) / 10];
  });

  // 確保至少有兩個點能畫出線條
  if (coords.length === 1) {
    coords.push([coords[0][0] + 1, coords[0][1]]);
  }

  // 採用真實折線路徑（與點開後的 StockTrendModal 一致，避免貝茲曲線過衝扭曲轉折點）
  const buildPolylinePath = (pts: Array<[number, number]>) => {
    if (pts.length < 2) return '';
    return pts.map((pt, idx) => `${idx === 0 ? 'M' : 'L'} ${pt[0]} ${pt[1]}`).join(' ');
  };

  const lineD = buildPolylinePath(coords);
  const firstX = coords[0][0];
  const lastX = coords[coords.length - 1][0];
  const lastY = coords[coords.length - 1][1];
  const areaD = `${lineD} L ${lastX} ${baseY} L ${firstX} ${baseY} Z`;

  const isUp = z !== null && y !== null ? z >= y : (z !== null && o !== null ? z >= o : true);
  const pointColor = isUp ? '#ef4444' : '#10b981';

  const fmt = (num: number) =>
    num.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const chg = z !== null && y !== null ? z - y : null;
  const pct = chg !== null && y !== null && y > 0 ? (chg / y) * 100 : null;

  const tooltipLines: string[] = [];
  if (code || name) tooltipLines.push(`${code ? code + ' ' : ''}${name || ''} 今日即時分時走勢`);
  if (z !== null) {
    let priceLine = `現價: ${fmt(z)}`;
    if (chg !== null && pct !== null) {
      priceLine += ` (${chg >= 0 ? '+' : ''}${fmt(chg)}, ${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)`;
    }
    tooltipLines.push(priceLine);
  }
  if (y !== null) tooltipLines.push(`昨收基準: ${fmt(y)}`);
  tooltipLines.push(`開: ${o !== null ? fmt(o) : '-'} | 高: ${h !== null ? fmt(h) : '-'} | 低: ${l !== null ? fmt(l) : '-'}`);
  if (isTrading) {
    tooltipLines.push(`盤中交易進度: ${minutesIn} 分 / 270 分 (隨行情向右延伸)`);
  } else {
    tooltipLines.push('市場已收盤 (全日走勢)');
  }
  if (onClick) tooltipLines.push('點擊查看放大版當日即時走勢圖');

  return (
    <div
      className={`stock-sparkline-wrap ${onClick ? 'clickable' : ''}`}
      title={tooltipLines.join('\n')}
      onClick={onClick}
    >
      <svg
        className="stock-sparkline-svg"
        viewBox={`0 0 ${W} ${H}`}
        width={W}
        height={H}
        aria-hidden="true"
      >
        <defs>
          {/* 上半部：高於昨收的紅色漸層 */}
          <linearGradient id={`grad-up-${uid}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#ef4444" stopOpacity="0.4" />
            <stop offset="100%" stopColor="#ef4444" stopOpacity="0.05" />
          </linearGradient>

          {/* 下半部：低於昨收的綠色漸層 */}
          <linearGradient id={`grad-down-${uid}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#10b981" stopOpacity="0.05" />
            <stop offset="100%" stopColor="#10b981" stopOpacity="0.4" />
          </linearGradient>

          {/* 基準線上方裁切區 (紅) */}
          <clipPath id={`clip-above-${uid}`}>
            <rect x="0" y="0" width={W} height={baseY} />
          </clipPath>

          {/* 基準線下方裁切區 (綠) */}
          <clipPath id={`clip-below-${uid}`}>
            <rect x="0" y={baseY} width={W} height={H - baseY} />
          </clipPath>
        </defs>

        {/* 昨收基準水平線 (灰色虛線，貫穿全日 09:00 - 13:30) */}
        <line
          x1="1"
          y1={baseY}
          x2={W - 1}
          y2={baseY}
          stroke="var(--border-color, #64748b)"
          strokeDasharray="2,2"
          strokeWidth="0.8"
          opacity="0.85"
        />

        {/* 基準線上方部分：紅線 + 紅漸層填色 (僅延伸至當前進度 lastX) */}
        <g clipPath={`url(#clip-above-${uid})`}>
          <path d={areaD} fill={`url(#grad-up-${uid})`} />
          <path
            d={lineD}
            fill="none"
            stroke="#ef4444"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>

        {/* 基準線下方部分：綠線 + 綠漸層填色 (僅延伸至當前進度 lastX) */}
        <g clipPath={`url(#clip-below-${uid})`}>
          <path d={areaD} fill={`url(#grad-down-${uid})`} />
          <path
            d={lineD}
            fill="none"
            stroke="#10b981"
            strokeWidth="1.2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>

        {/* 最新價格點位小圓點 (座落於最新時間點與現價) */}
        {z !== null && coords.length > 0 && (
          <circle
            cx={lastX}
            cy={lastY}
            r="1.8"
            fill={pointColor}
            stroke="var(--bg-card, #1e293b)"
            strokeWidth="0.8"
          />
        )}
      </svg>
    </div>
  );
};
