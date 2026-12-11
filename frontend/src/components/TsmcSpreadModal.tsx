import React, { useState } from 'react';
import type { TsmcSpreadState } from '../types';

interface TsmcSpreadModalProps {
  isOpen: boolean;
  onClose: () => void;
  data: TsmcSpreadState | null;
  isLoading: boolean;
  onRefresh: () => void;
}

type ZoomRange = 'all' | '60m' | '30m';

function formatCountdown(seconds: number | null): string {
  if (seconds === null || seconds < 0) return '--:--';
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function formatPrice(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '--';
  return val.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export const TsmcSpreadModal: React.FC<TsmcSpreadModalProps> = ({
  isOpen,
  onClose,
  data,
  isLoading,
  onRefresh,
}) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [zoomRange, setZoomRange] = useState<ZoomRange>('all');

  if (!isOpen) return null;

  const spread = data?.spread ?? null;
  const tone = data?.signalTone ?? 'neutral';

  const toneColors: Record<string, { bg: string; border: string; text: string }> = {
    up: {
      bg: 'rgba(220, 38, 38, 0.10)',
      border: 'rgba(220, 38, 38, 0.40)',
      text: 'var(--color-up, #dc2626)',
    },
    down: {
      bg: 'rgba(22, 163, 74, 0.10)',
      border: 'rgba(22, 163, 74, 0.40)',
      text: 'var(--color-down, #16a34a)',
    },
    warn: {
      bg: 'rgba(180, 83, 9, 0.12)',
      border: 'rgba(180, 83, 9, 0.45)',
      text: 'var(--color-orange, #b45309)',
    },
    neutral: {
      bg: 'var(--bg-surface)',
      border: 'var(--border-color)',
      text: 'var(--text-secondary)',
    },
  };
  const activeTone = toneColors[tone] || toneColors.neutral;

  const fullSeries = data?.series || [];
  let series = fullSeries;
  if (zoomRange !== 'all' && fullSeries.length > 2) {
    const lastTs = fullSeries[fullSeries.length - 1].ts;
    const windowSec = zoomRange === '30m' ? 1800 : 3600;
    const sliced = fullSeries.filter((pt) => lastTs - pt.ts <= windowSec);
    if (sliced.length >= 2) {
      series = sliced;
    } else {
      const fallbackCount = zoomRange === '30m' ? 30 : 60;
      series = fullSeries.slice(-Math.min(fallbackCount, fullSeries.length));
    }
  }
  const hasChart = series.length >= 2;

  // 高解析 SVG 雙軌走勢圖尺寸
  const svgW = 900;
  const svgH = 352;
  const padL = 58;
  const padR = 54;
  const padT = 16;
  const priceH = 200;
  const gapY = 26;
  const spreadTop = padT + priceH + gapY;
  const spreadH = 82;
  const plotW = svgW - padL - padR;

  let priceMin = 0;
  let priceMax = 1;
  let spreadAbsMax = 5;
  if (hasChart) {
    const allPrices = series.flatMap((p) => [p.spot, p.futures]);
    const rawMin = Math.min(...allPrices);
    const rawMax = Math.max(...allPrices);
    const padP = Math.max(1.5, (rawMax - rawMin) * 0.12);
    priceMin = rawMin - padP;
    priceMax = rawMax + padP;

    const maxAbs = Math.max(...series.map((p) => Math.abs(p.spread)), 1);
    spreadAbsMax = Math.max(2, Math.ceil(maxAbs * 1.15));
  }

  const getX = (idx: number) =>
    series.length <= 1 ? padL + plotW / 2 : padL + (idx / (series.length - 1)) * plotW;

  const getPriceY = (val: number) => {
    const span = Math.max(0.01, priceMax - priceMin);
    return padT + priceH - ((val - priceMin) / span) * priceH;
  };

  const spreadZeroY = spreadTop + spreadH / 2;
  const getSpreadY = (val: number) => {
    const half = spreadH / 2;
    return spreadZeroY - (val / spreadAbsMax) * half;
  };

  const spotPath = hasChart
    ? series.map((p, i) => `${i === 0 ? 'M' : 'L'}${getX(i).toFixed(1)},${getPriceY(p.spot).toFixed(1)}`).join(' ')
    : '';
  const futuresPath = hasChart
    ? series.map((p, i) => `${i === 0 ? 'M' : 'L'}${getX(i).toFixed(1)},${getPriceY(p.futures).toFixed(1)}`).join(' ')
    : '';

  const hovered = hoverIdx !== null && series[hoverIdx] ? series[hoverIdx] : null;
  const openBaseline = hasChart ? series[0].spot : null;
  const xTickIndices = hasChart
    ? Array.from(new Set([0, Math.floor((series.length - 1) * 0.33), Math.floor((series.length - 1) * 0.66), series.length - 1]))
    : [];

  return (
    <div
      className="modal-overlay"
      onClick={onClose}
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0, 0, 0, 0.62)',
        backdropFilter: 'blur(4px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1200,
        padding: '16px',
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          width: 'min(960px, 100%)',
          maxHeight: '92vh',
          overflowY: 'auto',
          background: 'var(--bg-card)',
          color: 'var(--text-main)',
          border: '1px solid var(--border-color)',
          borderRadius: '14px',
          boxShadow: '0 24px 60px rgba(0, 0, 0, 0.45)',
          padding: '18px 20px',
          display: 'flex',
          flexDirection: 'column',
          gap: '14px',
        }}
      >
        {/* Header */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <span style={{ fontSize: '18px', fontWeight: 700 }}>⚡ 台積電現貨風向球 (看期貨預判現貨)</span>
            <span
              style={{
                fontSize: '12px',
                fontWeight: 600,
                padding: '3px 10px',
                borderRadius: '999px',
                background: activeTone.bg,
                border: `1px solid ${activeTone.border}`,
                color: activeTone.text,
              }}
            >
              {data?.phaseLabel || '載入中...'}
            </span>
            {data?.phase === 'LATE_SESSION' && data.countdownSeconds !== null && (
              <span
                style={{
                  fontSize: '12px',
                  fontWeight: 700,
                  padding: '3px 10px',
                  borderRadius: '999px',
                  background: 'rgba(220, 38, 38, 0.14)',
                  border: '1px solid rgba(220, 38, 38, 0.45)',
                  color: 'var(--color-up, #dc2626)',
                }}
              >
                ⏳ 收盤收斂倒數 {formatCountdown(data.countdownSeconds)}
              </span>
            )}
            <span style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
              {data?.futuresSubscribed ? '🟢 期貨即時串流中' : '⚪ 快照模式 (日盤 08:45–13:35 自動串流)'}
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <button
              onClick={onRefresh}
              disabled={isLoading}
              style={{
                padding: '5px 12px',
                borderRadius: '8px',
                border: '1px solid var(--border-color)',
                background: 'var(--bg-surface)',
                color: 'var(--text-main)',
                fontSize: '12px',
                fontWeight: 600,
                cursor: isLoading ? 'not-allowed' : 'pointer',
                opacity: isLoading ? 0.6 : 1,
              }}
            >
              {isLoading ? '更新中...' : '🔄 刷新快照'}
            </button>
            <button
              onClick={onClose}
              style={{
                padding: '5px 10px',
                borderRadius: '8px',
                border: '1px solid var(--border-color)',
                background: 'transparent',
                color: 'var(--text-secondary)',
                fontSize: '14px',
                cursor: 'pointer',
              }}
              aria-label="關閉"
            >
              ✕
            </button>
          </div>
        </div>

        {/* Hero Conclusion Banner */}
        <div
          style={{
            background: activeTone.bg,
            border: `1px solid ${activeTone.border}`,
            borderRadius: '12px',
            padding: '14px 16px',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ fontSize: '16px', fontWeight: 700, color: 'var(--text-main)' }}>
              {data?.leader || '等待數據'}
            </div>
            {data?.highLowSignal && data.highLowSignal !== 'NONE' && (
              <span
                style={{
                  fontSize: '12px',
                  fontWeight: 700,
                  padding: '3px 10px',
                  borderRadius: '8px',
                  background: data.highLowSignal === 'FUTURES_NEW_HIGH' ? 'rgba(220, 38, 38, 0.16)' : 'rgba(22, 163, 74, 0.16)',
                  color: data.highLowSignal === 'FUTURES_NEW_HIGH' ? 'var(--color-up, #dc2626)' : 'var(--color-down, #16a34a)',
                }}
              >
                {data.highLowLabel}
              </span>
            )}
          </div>

          <div style={{ fontSize: '14px', fontWeight: 600, color: activeTone.text }}>
            🧭 現貨判讀：{data?.txfDirection || '--'}
          </div>

          {data?.convergenceReminder && (
            <div style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-orange, #b45309)' }}>
              ⏰ 尾盤鐵律：{data.convergenceReminder}
            </div>
          )}

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px', marginTop: '2px' }}>
            <div
              style={{
                flex: '1 1 240px',
                background: 'rgba(220, 38, 38, 0.10)',
                border: '1px solid rgba(220, 38, 38, 0.35)',
                borderRadius: '8px',
                padding: '7px 11px',
                fontSize: '13px',
                fontWeight: 700,
                color: 'var(--color-up, #dc2626)',
              }}
            >
              🚫 現貨操作提醒：{data?.doNotDo || '--'}
            </div>
            <div
              style={{
                flex: '1 1 280px',
                background: 'var(--bg-card)',
                border: '1px solid var(--border-color)',
                borderRadius: '8px',
                padding: '7px 11px',
                fontSize: '13px',
                color: 'var(--text-sub)',
              }}
            >
              👀 觀察重點：{data?.watchFocus || '--'}
            </div>
          </div>
        </div>

        {/* 3-Card KPI Row */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' }}>
          {/* Spot Card */}
          <div
            style={{
              background: 'var(--bg-surface)',
              border: '1px solid var(--border-color)',
              borderRadius: '10px',
              padding: '12px 14px',
            }}
          >
            <div style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', justifyContent: 'space-between' }}>
              <span>台積電現貨 (2330)</span>
              <span>昨收 {formatPrice(data?.spot.prevClose)}</span>
            </div>
            <div style={{ fontSize: '24px', fontWeight: 700, marginTop: '4px', color: '#0284c7', fontVariantNumeric: 'tabular-nums' }}>
              {formatPrice(data?.spot.price)}
            </div>
            <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginTop: '4px' }}>
              高 {formatPrice(data?.spot.high)} / 低 {formatPrice(data?.spot.low)} · 買 {formatPrice(data?.spot.bid)} / 賣 {formatPrice(data?.spot.ask)}
            </div>
          </div>

          {/* Futures Card */}
          <div
            style={{
              background: 'var(--bg-surface)',
              border: '1px solid var(--border-color)',
              borderRadius: '10px',
              padding: '12px 14px',
            }}
          >
            <div style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', justifyContent: 'space-between' }}>
              <span>台積電期貨 ({data?.futures.code || data?.futures.symbol || 'CDFR1'})</span>
              <span>{data?.futures.deliveryDate ? `結算 ${data.futures.deliveryDate}` : ''}</span>
            </div>
            <div style={{ fontSize: '24px', fontWeight: 700, marginTop: '4px', color: 'var(--color-orange, #b45309)', fontVariantNumeric: 'tabular-nums' }}>
              {formatPrice(data?.futures.price)}
            </div>
            <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginTop: '4px' }}>
              高 {formatPrice(data?.futures.high)} / 低 {formatPrice(data?.futures.low)} · 買 {formatPrice(data?.futures.bid)} / 賣 {formatPrice(data?.futures.ask)}
            </div>
          </div>

          {/* Spread Card */}
          <div
            style={{
              background: 'var(--bg-surface)',
              border: '1px solid var(--border-color)',
              borderRadius: '10px',
              padding: '12px 14px',
            }}
          >
            <div style={{ fontSize: '12px', color: 'var(--text-muted)', display: 'flex', justifyContent: 'space-between' }}>
              <span>即時價差 (期 − 現)</span>
              <span>{data?.spreadTrendLabel || '--'}</span>
            </div>
            <div
              style={{
                fontSize: '24px',
                fontWeight: 700,
                marginTop: '4px',
                fontVariantNumeric: 'tabular-nums',
                color: spread === null ? 'var(--text-main)' : spread > 0 ? 'var(--color-up, #dc2626)' : spread < 0 ? 'var(--color-down, #16a34a)' : 'var(--text-main)',
              }}
            >
              {spread === null ? '--' : `${spread > 0 ? '+' : ''}${spread.toFixed(1)} 元`}
              {data?.spreadPercent !== null && data?.spreadPercent !== undefined && (
                <span style={{ fontSize: '13px', marginLeft: '6px', fontWeight: 600 }}>
                  ({data.spreadPercent > 0 ? '+' : ''}{data.spreadPercent.toFixed(2)}%)
                </span>
              )}
            </div>
            <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginTop: '4px' }}>
              {data?.formulaText || '--'}
            </div>
          </div>
        </div>

        {/* High-Resolution Dual-Track Chart */}
        <div
          style={{
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-color)',
            borderRadius: '10px',
            padding: '12px 14px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap', fontSize: '12px' }}>
              <span style={{ fontWeight: 700, fontSize: '13px' }}>雙線走勢對照</span>
              <span style={{ color: '#d97706', fontWeight: 600 }}>━━ 期貨</span>
              <span style={{ color: '#0284c7', fontWeight: 600 }}>┄┄ 現貨</span>
              <span style={{ color: 'var(--text-muted)' }}>
                <span style={{ color: 'var(--color-up, #dc2626)', fontWeight: 700 }}>■ 亮紅柱</span>=期貨領漲 ／{' '}
                <span style={{ color: '#64748b', fontWeight: 700 }}>□ 灰柱</span>=現貨急殺(非漲) ／{' '}
                <span style={{ color: 'var(--color-down, #16a34a)', fontWeight: 700 }}>■ 綠柱</span>=期貨領跌
              </span>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
              {(['all', '60m', '30m'] as ZoomRange[]).map((rng) => (
                <button
                  key={rng}
                  onClick={() => {
                    setZoomRange(rng);
                    setHoverIdx(null);
                  }}
                  style={{
                    padding: '3px 9px',
                    fontSize: '11px',
                    fontWeight: 600,
                    borderRadius: '6px',
                    border: '1px solid var(--border-color)',
                    background: zoomRange === rng ? 'var(--bg-hover)' : 'transparent',
                    color: zoomRange === rng ? 'var(--text-main)' : 'var(--text-muted)',
                    cursor: 'pointer',
                  }}
                >
                  {rng === 'all' ? '全程' : rng === '60m' ? '近60分放大' : '近30分放大'}
                </button>
              ))}
            </div>
          </div>

          <div style={{ minHeight: '20px', marginBottom: '6px', fontSize: '12px', color: 'var(--text-sub)', fontVariantNumeric: 'tabular-nums' }}>
            {hovered ? (() => {
              const prevPt = series[Math.max(0, (hoverIdx ?? 0) - 3)];
              const fChg = hovered.futures - prevPt.futures;
              const sChg = hovered.spot - prevPt.spot;
              return (
                <span>
                  <strong>{hovered.time}</strong> · 期貨{' '}
                  <strong style={{ color: '#d97706' }}>{hovered.futures.toFixed(1)}</strong>{' '}
                  <span style={{ color: fChg >= 0 ? 'var(--color-up, #dc2626)' : 'var(--color-down, #16a34a)' }}>
                    ({fChg >= 0 ? '▲' : '▼'}{Math.abs(fChg).toFixed(1)})
                  </span>{' '}
                  vs 現貨{' '}
                  <strong style={{ color: '#0284c7' }}>{hovered.spot.toFixed(1)}</strong>{' '}
                  <span style={{ color: sChg >= 0 ? 'var(--color-up, #dc2626)' : 'var(--color-down, #16a34a)' }}>
                    ({sChg >= 0 ? '▲' : '▼'}{Math.abs(sChg).toFixed(1)})
                  </span>{' '}
                  · 價差{' '}
                  <strong style={{ color: hovered.spread >= 0 ? 'var(--color-up, #dc2626)' : 'var(--color-down, #16a34a)' }}>
                    {hovered.spread > 0 ? '+' : ''}{hovered.spread.toFixed(1)} 元
                  </strong>
                </span>
              );
            })() : (
              <span style={{ color: 'var(--text-muted)' }}>
                {hasChart ? `顯示 ${series.length} 筆（可切換「近30分放大」拉開線距，滑鼠移上檢視每分鐘誰在上誰在下）` : '盤中串流累積 2 筆以上即繪製即時走勢'}
              </span>
            )}
          </div>

          {hasChart ? (
            <svg
              viewBox={`0 0 ${svgW} ${svgH}`}
              shapeRendering="geometricPrecision"
              style={{ width: '100%', height: 'auto', display: 'block', userSelect: 'none' }}
              onMouseLeave={() => setHoverIdx(null)}
            >
              {/* Price Grid */}
              {[0, 0.25, 0.5, 0.75, 1].map((ratio) => {
                const y = padT + ratio * priceH;
                const val = priceMax - ratio * (priceMax - priceMin);
                return (
                  <g key={ratio}>
                    <line x1={padL} y1={y} x2={svgW - padR} y2={y} stroke="var(--border-subtle)" strokeDasharray="3 3" />
                    <text x={padL - 6} y={y + 4} textAnchor="end" fontSize="10" fill="var(--text-muted)">
                      {val.toFixed(1)}
                    </text>
                  </g>
                );
              })}

              {/* 09:00 開盤基準線 */}
              {openBaseline !== null && openBaseline >= priceMin && openBaseline <= priceMax && (
                <g>
                  <line
                    x1={padL}
                    y1={getPriceY(openBaseline)}
                    x2={svgW - padR}
                    y2={getPriceY(openBaseline)}
                    stroke="var(--text-muted)"
                    strokeWidth="1"
                    strokeDasharray="2 4"
                    opacity="0.7"
                  />
                  <text
                    x={svgW - padR + 4}
                    y={getPriceY(openBaseline) + 3}
                    textAnchor="start"
                    fontSize="10"
                    fill="var(--text-muted)"
                  >
                    開 {openBaseline.toFixed(0)}
                  </text>
                </g>
              )}

              {/* Spread Ribbon Fill between Futures and Spot */}
              {series.slice(0, -1).map((p, i) => {
                const next = series[i + 1];
                const x0 = getX(i);
                const x1 = getX(i + 1);
                const f0 = getPriceY(p.futures);
                const f1 = getPriceY(next.futures);
                const s0 = getPriceY(p.spot);
                const s1 = getPriceY(next.spot);
                const avgDiff = ((p.futures - p.spot) + (next.futures - next.spot)) / 2;
                const fill =
                  avgDiff >= 0 ? 'rgba(220, 38, 38, 0.22)' : 'rgba(22, 163, 74, 0.22)';
                return (
                  <polygon
                    key={'rib-' + i}
                    points={`${x0.toFixed(1)},${f0.toFixed(1)} ${x1.toFixed(1)},${f1.toFixed(1)} ${x1.toFixed(1)},${s1.toFixed(1)} ${x0.toFixed(1)},${s0.toFixed(1)}`}
                    fill={fill}
                  />
                );
              })}

              {/* Spot Dashed Line */}
              <path d={spotPath} fill="none" stroke="#0284c7" strokeWidth="2.2" strokeDasharray="5 3" />
              {/* Futures Solid Line */}
              <path d={futuresPath} fill="none" stroke="#d97706" strokeWidth="2.5" />

              {/* Divider & Spread Zero Line */}
              <line x1={padL} y1={spreadZeroY} x2={svgW - padR} y2={spreadZeroY} stroke="var(--border-color)" strokeWidth="1" />
              <text x={padL - 6} y={spreadZeroY + 3} textAnchor="end" fontSize="10" fill="var(--text-muted)">
                0元
              </text>
              <text x={svgW - padR + 6} y={spreadTop + 10} textAnchor="start" fontSize="10" fill="var(--color-up, #dc2626)">
                +{spreadAbsMax}
              </text>
              <text x={svgW - padR + 6} y={spreadTop + spreadH} textAnchor="start" fontSize="10" fill="var(--color-down, #16a34a)">
                -{spreadAbsMax}
              </text>

              {/* Spread Bars (colored by actual direction: futures leading up vs spot dumping) */}
              {series.map((p, i) => {
                const x = getX(i);
                const y = getSpreadY(p.spread);
                const barW = Math.max(2, Math.min(10, plotW / Math.max(series.length, 20) - 0.8));
                const barTop = Math.min(y, spreadZeroY);
                const barH = Math.max(1.5, Math.abs(y - spreadZeroY));

                const lookbackIdx = Math.max(0, i - 12);
                const prev = series[lookbackIdx];
                const futMove = p.futures - prev.futures;
                const spotMove = p.spot - prev.spot;
                // 用 12 筆趨勢判斷整體是偏跌還是偏漲，避免短線 1~2 元跳動讓顏色閃來閃去
                const isDowntrend = spotMove <= -2.0 && futMove <= -1.0;
                const isUptrend = futMove >= 2.0 && spotMove >= 0;

                let barFill = 'rgba(100, 116, 139, 0.32)';
                let barStroke = 'rgba(100, 116, 139, 0.6)';
                if (p.spread >= 0) {
                  if (isUptrend) {
                    // 趨勢向上且期貨領先：實心亮紅
                    barFill = 'rgba(220, 38, 38, 0.85)';
                    barStroke = 'none';
                  } else if (isDowntrend) {
                    // 趨勢向下（現貨殺得比期貨快）：統一灰色，不誤導成多頭
                    barFill = 'rgba(100, 116, 139, 0.30)';
                    barStroke = 'rgba(100, 116, 139, 0.65)';
                  } else {
                    // 盤整區間：淡紅
                    barFill = 'rgba(220, 38, 38, 0.45)';
                    barStroke = 'none';
                  }
                } else {
                  if (isUptrend) {
                    barFill = 'rgba(2, 132, 199, 0.55)';
                    barStroke = 'none';
                  } else {
                    barFill = 'rgba(22, 163, 74, 0.82)';
                    barStroke = 'none';
                  }
                }

                return (
                  <rect
                    key={p.ts + '-' + i}
                    x={x - barW / 2}
                    y={barTop}
                    width={barW}
                    height={barH}
                    rx="1"
                    fill={barFill}
                    stroke={barStroke}
                    strokeWidth={barStroke === 'none' ? 0 : 0.8}
                  />
                );
              })}

              {/* X-axis Time Labels */}
              {xTickIndices.map((idx) => (
                <text
                  key={'xt-' + idx}
                  x={getX(idx)}
                  y={svgH - 4}
                  textAnchor={idx === 0 ? 'start' : idx === series.length - 1 ? 'end' : 'middle'}
                  fontSize="10"
                  fill="var(--text-muted)"
                >
                  {series[idx]?.time?.slice(0, 5)}
                </text>
              ))}

              {/* Hover Crosshair & Dots */}
              {hoverIdx !== null && series[hoverIdx] && (
                <g>
                  <line
                    x1={getX(hoverIdx)}
                    y1={padT}
                    x2={getX(hoverIdx)}
                    y2={spreadTop + spreadH}
                    stroke="var(--text-muted)"
                    strokeDasharray="2 2"
                  />
                  <circle cx={getX(hoverIdx)} cy={getPriceY(series[hoverIdx].futures)} r="4" fill="#d97706" stroke="#fff" strokeWidth="1.5" />
                  <circle cx={getX(hoverIdx)} cy={getPriceY(series[hoverIdx].spot)} r="4" fill="#0284c7" stroke="#fff" strokeWidth="1.5" />
                </g>
              )}

              <rect
                x={padL}
                y={padT}
                width={plotW}
                height={spreadTop + spreadH - padT}
                fill="transparent"
                onMouseMove={(e) => {
                  const rect = e.currentTarget.getBoundingClientRect();
                  const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
                  const idx = Math.round(relX * (series.length - 1));
                  setHoverIdx(idx);
                }}
              />
            </svg>
          ) : (
            <div
              style={{
                padding: '22px 16px',
                textAlign: 'center',
                color: 'var(--text-muted)',
                fontSize: '13px',
                border: '1px dashed var(--border-color)',
                borderRadius: '8px',
              }}
            >
              目前為非日盤串流時段或剛啟動，已顯示最新現貨與期貨快照；於 08:45–13:35 日盤時段將自動累積即時價差曲線。
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
