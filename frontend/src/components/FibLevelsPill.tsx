import React, { useState, useEffect, useCallback } from 'react';
import type { MarketIndexState } from '../types';
import { fetchFibLevels, saveFibLevels } from '../services/api';

export interface FibLevelItem {
  ratio: string;
  value: number;
}

const STORAGE_KEY = 'stockbrowser_fib_levels_v2';

const DEFAULT_FIB_LEVELS: FibLevelItem[] = [
  { ratio: '-0.191', value: 40086 },
  { ratio: '-0.382', value: 39631 },
  { ratio: '-0.500', value: 39350 },
  { ratio: '-0.618', value: 39069 },
  { ratio: '-0.809', value: 38614 },
];

function normalizeLevels(raw: unknown): FibLevelItem[] | null {
  if (
    Array.isArray(raw) &&
    raw.length === 5 &&
    raw.every((item) => typeof item?.ratio === 'string' && Number.isFinite(Number(item?.value)) && Number(item?.value) > 0)
  ) {
    return raw.map((item) => ({ ratio: String(item.ratio), value: Number(item.value) }));
  }
  return null;
}

function loadSavedLevels(): FibLevelItem[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_FIB_LEVELS;
    const normalized = normalizeLevels(JSON.parse(raw));
    if (normalized) return normalized;
  } catch {
    // ignore storage parse error
  }
  return DEFAULT_FIB_LEVELS;
}

interface FibLevelsPillProps {
  tse?: MarketIndexState;
  txf?: MarketIndexState;
  matchWidth?: number | null;
}

export const FibLevelsPill: React.FC<FibLevelsPillProps> = ({ tse, txf, matchWidth }) => {
  const [levels, setLevels] = useState<FibLevelItem[]>(() => loadSavedLevels());
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [draftLevels, setDraftLevels] = useState<FibLevelItem[]>(levels);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(levels));
    } catch {
      // ignore storage write error
    }
  }, [levels]);

  const syncFromServer = useCallback(() => {
    fetchFibLevels()
      .then((serverLevels) => {
        const normalized = normalizeLevels(serverLevels);
        if (normalized) {
          setLevels(normalized);
        }
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    syncFromServer();
    const handleWsUpdate = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      const normalized = normalizeLevels(detail);
      if (normalized) {
        setLevels(normalized);
      }
    };
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        syncFromServer();
      }
    };
    window.addEventListener('stockbrowser:fib_levels_updated', handleWsUpdate);
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      window.removeEventListener('stockbrowser:fib_levels_updated', handleWsUpdate);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [syncFromServer]);

  // 5 個刻度等距分布於 0%, 25%, 50%, 75%, 100%，三角形採分段線性內插以精準對齊每個刻度
  const getTickPercent = (idx: number): number => (idx / (levels.length - 1)) * 100;

  const getPricePercent = (val: number): { pct: number; outOfRange: 'left' | 'right' | null } => {
    if (!Number.isFinite(val)) return { pct: 50, outOfRange: null };
    const v0 = levels[0].value;
    const vLast = levels[levels.length - 1].value;
    const isDesc = v0 >= vLast;

    // 檢查是否超出兩端邊界
    if (isDesc ? val > v0 : val < v0) {
      const firstSpan = Math.abs(levels[1].value - v0) || 1;
      const overshoot = (Math.abs(val - v0) / firstSpan) * 25;
      return { pct: Math.max(-4.5, -Math.max(2.2, overshoot)), outOfRange: 'left' };
    }
    if (isDesc ? val < vLast : val > vLast) {
      const lastSpan = Math.abs(vLast - levels[levels.length - 2].value) || 1;
      const overshoot = (Math.abs(val - vLast) / lastSpan) * 25;
      return { pct: Math.min(104.5, 100 + Math.max(2.2, overshoot)), outOfRange: 'right' };
    }

    // 落在 4 段區間內做分段線性內插
    for (let i = 0; i < levels.length - 1; i++) {
      const a = levels[i].value;
      const b = levels[i + 1].value;
      const inSeg = isDesc ? val <= a && val >= b : val >= a && val <= b;
      if (inSeg) {
        const segSpan = b - a;
        const t = segSpan === 0 ? 0 : (val - a) / segSpan;
        const pct = (i + t) * 25;
        return { pct, outOfRange: null };
      }
    }
    return { pct: 50, outOfRange: null };
  };

  const tsePrice = tse?.price && tse.price > 0 ? tse.price : null;
  const txfPrice = txf?.price && txf.price > 0 ? txf.price : null;

  const tsePos = tsePrice !== null ? getPricePercent(tsePrice) : null;
  const txfPos = txfPrice !== null ? getPricePercent(txfPrice) : null;

  // 若兩顆圓點非常靠近，稍微上下錯開避免完全重疊看不到
  const isClose =
    tsePos !== null && txfPos !== null && Math.abs(tsePos.pct - txfPos.pct) < 3.5;

  const handleOpenModal = () => {
    setDraftLevels(levels.map((l) => ({ ...l })));
    setIsModalOpen(true);
  };

  const handleAutoFillFromEnds = () => {
    const vStart = Number(draftLevels[0]?.value);
    const vEnd = Number(draftLevels[4]?.value);
    if (!Number.isFinite(vStart) || !Number.isFinite(vEnd) || vStart === vEnd) return;
    // 頭尾為 -0.191 與 -0.809（總距 0.618）
    const fullUnit = (vStart - vEnd) / 0.618;
    const next = [...draftLevels];
    next[1] = { ...next[1], value: Math.round(vStart - fullUnit * 0.191) }; // -0.382
    next[2] = { ...next[2], value: Math.round(vStart - fullUnit * 0.309) }; // -0.500
    next[3] = { ...next[3], value: Math.round(vStart - fullUnit * 0.427) }; // -0.618
    setDraftLevels(next);
  };

  const handleSave = async () => {
    const valid = draftLevels.every((l) => Number.isFinite(Number(l.value)) && Number(l.value) > 0);
    if (!valid) return;
    const cleaned = draftLevels.map((l) => ({ ratio: l.ratio.trim() || '-', value: Number(l.value) }));
    setLevels(cleaned);
    setIsModalOpen(false);
    try {
      const saved = await saveFibLevels(cleaned);
      const normalized = normalizeLevels(saved);
      if (normalized) setLevels(normalized);
    } catch (e) {
      console.error('Failed to sync fib levels to server:', e);
    }
  };

  return (
    <>
      <button
        type="button"
        className="index-pill btn-fib-levels"
        onClick={handleOpenModal}
        title="點擊修改費波納契 5 個黃金數字（藍點：加權指數 / 橘點：台指近）"
        style={{
          width: matchWidth && matchWidth > 260 ? `${matchWidth}px` : '360px',
          maxWidth: '100%',
          flex: '0 0 auto',
          padding: '4px 14px 5px',
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'center',
          alignItems: 'stretch',
          gap: '2px',
          cursor: 'pointer',
          textAlign: 'left',
        }}
      >
        {/* Track: 5 Equidistant Ticks + 2 Solid Colored Triangles */}
        <div style={{ position: 'relative', height: '14px', margin: '0 18px' }}>
          {/* Base Line */}
          <div
            style={{
              position: 'absolute',
              left: 0,
              right: 0,
              top: '6px',
              height: '2px',
              background: 'var(--border-color)',
              borderRadius: '2px',
            }}
          />

          {/* 5 Equidistant Fibonacci Tick Marks */}
          {levels.map((_, idx) => {
            const pct = getTickPercent(idx);
            return (
              <div
                key={idx}
                style={{
                  position: 'absolute',
                  left: `${pct}%`,
                  top: '2px',
                  width: '2px',
                  height: '10px',
                  background: 'var(--text-muted)',
                  transform: 'translateX(-50%)',
                  opacity: 0.65,
                }}
              />
            );
          })}

          {/* TSE Solid Red Left-Pointing Triangle */}
          {tsePos !== null && (
            <div
              title={`加權指數：${tsePrice?.toLocaleString()}`}
              style={{
                position: 'absolute',
                left: `${tsePos.pct}%`,
                top: isClose ? '0px' : '1px',
                width: '13px',
                height: '13px',
                transform: 'translateX(-50%)',
                zIndex: 3,
                transition: 'left 0.3s ease',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                filter: 'drop-shadow(0 1px 2px rgba(220, 38, 38, 0.5))',
              }}
            >
              <svg width="13" height="13" viewBox="0 0 13 13">
                <polygon points="11,1 1,6.5 11,12" fill="#dc2626" stroke="#ffffff" strokeWidth="1.4" strokeLinejoin="round" />
              </svg>
            </div>
          )}

          {/* TXF Solid Yellow Right-Pointing Triangle */}
          {txfPos !== null && (
            <div
              title={`台指近：${txfPrice?.toLocaleString()}`}
              style={{
                position: 'absolute',
                left: `${txfPos.pct}%`,
                top: isClose ? '2px' : '1px',
                width: '13px',
                height: '13px',
                transform: 'translateX(-50%)',
                zIndex: 2,
                transition: 'left 0.3s ease',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                filter: 'drop-shadow(0 1px 2px rgba(234, 179, 8, 0.55))',
              }}
            >
              <svg width="13" height="13" viewBox="0 0 13 13">
                <polygon points="2,1 12,6.5 2,12" fill="#eab308" stroke="#ffffff" strokeWidth="1.4" strokeLinejoin="round" />
              </svg>
            </div>
          )}
        </div>

        {/* Bottom Labels: All 5 Full Numbers (Equidistant) */}
        <div style={{ position: 'relative', height: '13px', margin: '0 18px', fontVariantNumeric: 'tabular-nums' }}>
          {levels.map((lvl, idx) => {
            const pct = getTickPercent(idx);
            const transform =
              idx === 0 ? 'translateX(0%)' : idx === levels.length - 1 ? 'translateX(-100%)' : 'translateX(-50%)';
            return (
              <span
                key={idx}
                style={{
                  position: 'absolute',
                  left: `${pct}%`,
                  transform,
                  fontSize: '10px',
                  fontWeight: 600,
                  color: 'var(--text-secondary)',
                  whiteSpace: 'nowrap',
                }}
              >
                {lvl.value}
              </span>
            );
          })}
        </div>
      </button>

      {/* Edit Modal */}
      {isModalOpen && (
        <div
          className="modal-overlay"
          onClick={() => setIsModalOpen(false)}
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(0, 0, 0, 0.58)',
            backdropFilter: 'blur(3px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1250,
            padding: '16px',
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: 'min(440px, 100%)',
              background: 'var(--bg-card)',
              color: 'var(--text-main)',
              border: '1px solid var(--border-color)',
              borderRadius: '14px',
              padding: '18px 20px',
              boxShadow: '0 20px 50px rgba(0, 0, 0, 0.4)',
              display: 'flex',
              flexDirection: 'column',
              gap: '12px',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: '16px', fontWeight: 700 }}>📐 設定費波納契 5 個黃金數字</span>
              <button
                type="button"
                onClick={() => setIsModalOpen(false)}
                style={{
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--text-muted)',
                  fontSize: '16px',
                  cursor: 'pointer',
                }}
              >
                ✕
              </button>
            </div>

            <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
              由左到右依序排列；紅色朝左三角代表「加權指數」，黃色朝右三角代表「台指近」。
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              {draftLevels.map((item, idx) => (
                <div key={idx} style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <input
                    type="text"
                    value={item.ratio}
                    onChange={(e) => {
                      const next = [...draftLevels];
                      next[idx] = { ...next[idx], ratio: e.target.value };
                      setDraftLevels(next);
                    }}
                    placeholder="比例"
                    style={{
                      width: '90px',
                      padding: '6px 8px',
                      borderRadius: '6px',
                      border: '1px solid var(--input-border, var(--border-color))',
                      background: 'var(--input-bg, var(--bg-surface))',
                      color: 'var(--text-main)',
                      fontSize: '13px',
                    }}
                  />
                  <span>＝</span>
                  <input
                    type="number"
                    value={item.value}
                    onChange={(e) => {
                      const next = [...draftLevels];
                      next[idx] = { ...next[idx], value: Number(e.target.value) };
                      setDraftLevels(next);
                    }}
                    placeholder="點位"
                    style={{
                      flex: 1,
                      padding: '6px 10px',
                      borderRadius: '6px',
                      border: '1px solid var(--input-border, var(--border-color))',
                      background: 'var(--input-bg, var(--bg-surface))',
                      color: 'var(--text-main)',
                      fontSize: '13px',
                      fontVariantNumeric: 'tabular-nums',
                    }}
                  />
                </div>
              ))}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '4px', gap: '8px', flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', gap: '6px' }}>
                <button
                  type="button"
                  onClick={() => setDraftLevels(DEFAULT_FIB_LEVELS.map((l) => ({ ...l })))}
                  style={{
                    padding: '6px 10px',
                    borderRadius: '8px',
                    border: '1px solid var(--border-color)',
                    background: 'transparent',
                    color: 'var(--text-muted)',
                    fontSize: '12px',
                    cursor: 'pointer',
                  }}
                >
                  恢復預設
                </button>
                <button
                  type="button"
                  onClick={handleAutoFillFromEnds}
                  title="依據第一格 (-0.191) 與最後一格 (-0.809) 自動推算中間三格"
                  style={{
                    padding: '6px 10px',
                    borderRadius: '8px',
                    border: '1px solid var(--border-color)',
                    background: 'var(--bg-surface)',
                    color: 'var(--text-main)',
                    fontSize: '12px',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  ⚡ 依頭尾自動算中間
                </button>
              </div>
              <div style={{ display: 'flex', gap: '8px' }}>
                <button
                  type="button"
                  onClick={() => setIsModalOpen(false)}
                  style={{
                    padding: '6px 14px',
                    borderRadius: '8px',
                    border: '1px solid var(--border-color)',
                    background: 'transparent',
                    color: 'var(--text-secondary)',
                    fontSize: '13px',
                    cursor: 'pointer',
                  }}
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={handleSave}
                  style={{
                    padding: '6px 16px',
                    borderRadius: '8px',
                    border: 'none',
                    background: '#0284c7',
                    color: '#ffffff',
                    fontSize: '13px',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  儲存套用
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
