import React, { useState, useRef } from 'react';
import type { QuoteState, StockPosition } from '../types';
import { calcPositionMetrics } from '../utils/positionMetrics';

export type QuickTrackMode = 'quote' | 'vault';

export interface QuickTrackedStock {
  code: string;
  name: string;
  exchange?: string;
  mode?: QuickTrackMode;
}

interface QuickTrackerBarProps {
  trackedStocks: QuickTrackedStock[];
  quotes: Record<string, QuoteState>;
  positions?: StockPosition[];
  toastMessage?: string | null;
  onDismissToast?: () => void;
  onRemoveTrack: (code: string, mode?: QuickTrackMode) => void;
  onReorderTrack?: (fromIndex: number, toIndex: number) => void;
  onOpenOrder: (code: string) => void;
}

export const QuickTrackerBar: React.FC<QuickTrackerBarProps> = ({
  trackedStocks,
  quotes,
  positions = [],
  toastMessage,
  onDismissToast,
  onRemoveTrack,
  onReorderTrack,
  onOpenOrder,
}) => {
  const [draggedIdx, setDraggedIdx] = useState<number | null>(null);
  const [dragOverIdx, setDragOverIdx] = useState<number | null>(null);
  const lastDragEndRef = useRef<number>(0);

  const handleDragStart = (e: React.DragEvent, idx: number) => {
    setDraggedIdx(idx);
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(idx));
  };

  const handleDragOver = (e: React.DragEvent, idx: number) => {
    if (draggedIdx === null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    if (dragOverIdx !== idx) {
      setDragOverIdx(idx);
    }
  };

  const handleDrop = (e: React.DragEvent, idx: number) => {
    e.preventDefault();
    if (draggedIdx !== null) {
      onReorderTrack?.(draggedIdx, idx);
    }
    setDraggedIdx(null);
    setDragOverIdx(null);
    lastDragEndRef.current = Date.now();
  };

  const handleDragEnd = () => {
    setDraggedIdx(null);
    setDragOverIdx(null);
    lastDragEndRef.current = Date.now();
  };

  const handleSlotClick = (code: string) => {
    if (Date.now() - lastDragEndRef.current < 150) return;
    onOpenOrder(code);
  };
  const formatPrice = (val: number | null | undefined, isSim?: boolean): React.ReactNode => {
    if (val === null || val === undefined || isNaN(val) || val <= 0) return '—';
    const text = val.toFixed(2);
    if (isSim) {
      return (
        <>
          <span className="sim-asterisk" title="試撮階段">*</span>
          {text}
        </>
      );
    }
    return text;
  };

  const getPriceClass = (val: number | null | undefined, prev: number | null | undefined): string => {
    if (val === null || val === undefined || isNaN(val) || val <= 0 || prev === null || prev === undefined || isNaN(prev) || prev <= 0) {
      return 'color-neutral';
    }
    if (val > prev) return 'color-up';
    if (val < prev) return 'color-down';
    return 'color-neutral';
  };

  // 永遠顯示固定 8 個快速追蹤槽位 (1~8 號，靠左對齊)
  const slots = Array.from({ length: 8 }, (_, i) => trackedStocks[i] || null);

  return (
    <div className="quick-tracker-wrapper">
      <div className="quick-tracker-container">
        <div className="quick-tracker-slots">
          {slots.map((item, idx) => {
            const slotNum = idx + 1;

            if (!item) {
              const isDropTarget = draggedIdx !== null && dragOverIdx === idx;
              return (
                <div
                  key={`empty-slot-${slotNum}`}
                  className={`quick-tracker-slot slot-empty ${isDropTarget ? 'slot-drop-target' : ''}`}
                  title="點擊個股或財神金庫旁的紅色三角驚嘆號 ⚠️ 加入追蹤"
                  onDragOver={(e) => handleDragOver(e, idx)}
                  onDrop={(e) => handleDrop(e, Math.max(0, trackedStocks.length - 1))}
                >
                  <div className="slot-empty-content">
                    <span className="slot-badge slot-badge-empty">{slotNum}</span>
                    <span className="slot-empty-text">待追蹤</span>
                  </div>
                </div>
              );
            }

            const mode: QuickTrackMode = item.mode === 'vault' ? 'vault' : 'quote';
            const q = quotes[item.code];
            const pos = mode === 'vault' ? positions.find((p) => p.code === item.code) : undefined;
            const displayName = item.name || pos?.name || q?.name || item.code;

            if (mode === 'vault') {
              let pnlText = '—';
              let roiText = '—';
              let pnlClass = 'color-neutral';
              let roiClass = 'color-neutral';

              if (pos && pos.quantity > 0) {
                const currPrice =
                  q?.last !== null && q?.last !== undefined && q.last > 0
                    ? q.last
                    : pos.initialLast && pos.initialLast > 0
                    ? pos.initialLast
                    : pos.costPrice;
                const { pnl, roi } = calcPositionMetrics(
                  pos.code,
                  currPrice,
                  pos.quantity,
                  pos.costPrice,
                  pos.initialLast,
                  pos.initialPnl
                );
                pnlText = `${pnl > 0 ? '+' : ''}${Math.round(pnl).toLocaleString()}元`;
                roiText = `${roi > 0 ? '+' : ''}${roi.toFixed(2)}%`;
                pnlClass = pnl > 0 ? 'color-up' : pnl < 0 ? 'color-down' : 'color-neutral';
                roiClass = roi > 0 ? 'color-up' : roi < 0 ? 'color-down' : 'color-neutral';
              }

              return (
                <div
                  key={`vault:${item.code}`}
                  className={`quick-tracker-slot slot-active slot-vault ${draggedIdx === idx ? 'slot-dragging' : ''} ${dragOverIdx === idx && draggedIdx !== idx ? 'slot-drop-target' : ''}`}
                  draggable
                  onDragStart={(e) => handleDragStart(e, idx)}
                  onDragOver={(e) => handleDragOver(e, idx)}
                  onDrop={(e) => handleDrop(e, idx)}
                  onDragEnd={handleDragEnd}
                  onClick={() => handleSlotClick(item.code)}
                  title={`【財神金庫】點擊「${item.code} ${displayName}」快速開啟下單；可拖曳調整順序`}
                >
                  <div className="slot-top-row">
                    <div className="slot-id-wrap">
                      <span className="slot-badge slot-badge-vault">{slotNum}</span>
                      <span className="slot-code">{item.code}</span>
                      <span className="slot-name" title={displayName}>{displayName}</span>
                    </div>
                    <button
                      type="button"
                      className="slot-btn-remove"
                      title="從快速追蹤區移除"
                      onClick={(e) => {
                        e.stopPropagation();
                        onRemoveTrack(item.code, 'vault');
                      }}
                    >
                      ×
                    </button>
                  </div>

                  <div className="slot-bottom-row">
                    <div className="slot-price-data">
                      <div className="slot-price-item">
                        <span className="slot-label">損益</span>
                        <span className={`slot-val ${pnlClass}`}>{pnlText}</span>
                      </div>

                      <div className="slot-price-item">
                        <span className="slot-label">報酬</span>
                        <span className={`slot-val ${roiClass}`}>{roiText}</span>
                      </div>
                    </div>
                  </div>
                </div>
              );
            }

            const prev = q?.previousClose && q.previousClose > 0 ? q.previousClose : null;
            const last = q?.last && q.last > 0 ? q.last : null;
            const oddLot = q?.oddLotLast && q.oddLotLast > 0 ? q.oddLotLast : null;
            const chg = last !== null && prev !== null ? (q?.change ?? (last - prev)) : null;
            const pct = last !== null && prev !== null ? (q?.changePercent ?? (chg !== null ? (chg / prev) * 100 : null)) : null;

            let changeClass = 'color-neutral';
            if (chg !== null && !isNaN(chg)) {
              if (chg > 0) changeClass = 'color-up';
              else if (chg < 0) changeClass = 'color-down';
            }

            return (
              <div
                key={`quote:${item.code}`}
                className={`quick-tracker-slot slot-active ${draggedIdx === idx ? 'slot-dragging' : ''} ${dragOverIdx === idx && draggedIdx !== idx ? 'slot-drop-target' : ''}`}
                draggable
                onDragStart={(e) => handleDragStart(e, idx)}
                onDragOver={(e) => handleDragOver(e, idx)}
                onDrop={(e) => handleDrop(e, idx)}
                onDragEnd={handleDragEnd}
                onClick={() => handleSlotClick(item.code)}
                title={`點擊「${item.code} ${displayName}」快速開啟下單；可拖曳調整順序`}
              >
                {/* 頂部：序號、代號、股名、移除鍵 */}
                <div className="slot-top-row">
                  <div className="slot-id-wrap">
                    <span className="slot-badge slot-badge-active">{slotNum}</span>
                    <span className="slot-code">{item.code}</span>
                    <span className="slot-name" title={displayName}>{displayName}</span>
                  </div>
                  <button
                    type="button"
                    className="slot-btn-remove"
                    title="從快速追蹤區移除"
                    onClick={(e) => {
                      e.stopPropagation();
                      onRemoveTrack(item.code, 'quote');
                    }}
                  >
                    ×
                  </button>
                </div>

                {/* 底部：成交價、零股價、漲跌幅 */}
                <div className="slot-bottom-row">
                  <div className="slot-price-data">
                    <div className="slot-price-item">
                      <span className="slot-label">現價</span>
                      <span className={`slot-val ${getPriceClass(last, prev)}`}>
                        {formatPrice(last, q?.isSimulated)}
                      </span>
                    </div>

                    <div className="slot-price-item">
                      <span className="slot-label">零股</span>
                      <span className={`slot-val ${getPriceClass(oddLot, prev)}`}>
                        {formatPrice(oddLot)}
                      </span>
                    </div>

                    <div className="slot-price-item">
                      <span className="slot-label">幅</span>
                      <span className={`slot-val ${changeClass}`}>
                        {pct === null || isNaN(pct)
                          ? '—'
                          : pct > 0
                          ? `+${pct.toFixed(2)}%`
                          : `${pct.toFixed(2)}%`}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        {/* 滿額提示 Toast */}
        {toastMessage && (
          <div className="quick-tracker-toast" role="alert" onClick={onDismissToast}>
            <span className="quick-tracker-toast-icon">⚠️</span>
            <span className="quick-tracker-toast-text">{toastMessage}</span>
            <button
              type="button"
              className="quick-tracker-toast-close"
              onClick={(e) => {
                e.stopPropagation();
                onDismissToast?.();
              }}
            >
              ×
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
