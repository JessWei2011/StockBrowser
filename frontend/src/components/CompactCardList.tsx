import React, { useState } from 'react';
import type { QuoteState, WatchlistItem, StockAnnouncement, StockMaSummary } from '../types';
import { filterActiveAnnouncements } from '../utils/announcements';
import { getSortedRealtimeMaTags } from '../utils/maUtils';
import { isLimitUpPrice, isLimitDownPrice } from '../utils/limitPriceUtils';
import { StockNotePopover } from './StockNotePopover';

interface CompactCardListProps {
  items: WatchlistItem[];
  isWealthGroup?: boolean;
  quotes: Record<string, QuoteState>;
  announcements?: Record<string, StockAnnouncement[]>;
  indicators?: Record<string, StockMaSummary>;
  dirtyCodes: Set<string>;
  candidateCodes?: Set<string>;
  onToggleCandidate?: (code: string) => void;
  pausedCodes?: Set<string>;
  onTogglePauseSubscription?: (code: string) => void | Promise<void>;
  onRemoveItem: (code: string) => Promise<void>;
  onMoveItem: (index: number, direction: 'up' | 'down') => Promise<void>;
  onSelectStock?: (code: string) => void;
  onOpenOrder?: (code: string) => void;
  isReorderMode?: boolean;
}

export const CompactCardList: React.FC<CompactCardListProps> = ({
  items,
  isWealthGroup,
  quotes,
  announcements = {},
  indicators = {},
  candidateCodes,
  onToggleCandidate,
  pausedCodes,
  onTogglePauseSubscription,
  onRemoveItem,
  onMoveItem,
  onSelectStock,
  onOpenOrder,
  isReorderMode = false,
}) => {
  const [activeNoteTarget, setActiveNoteTarget] = useState<{
    code: string;
    name: string;
    rect: DOMRect | null;
  } | null>(null);

  const handleOpenNote = (e: React.MouseEvent<HTMLButtonElement>, code: string, name: string) => {
    e.stopPropagation();
    const rect = e.currentTarget.getBoundingClientRect();
    if (activeNoteTarget && activeNoteTarget.code === code) {
      setActiveNoteTarget(null);
    } else {
      setActiveNoteTarget({ code, name, rect });
    }
  };

  const formatPrice = (val: number | null | undefined, isSim?: boolean): React.ReactNode => {
    if (val === null || val === undefined || isNaN(val) || val <= 0) return '—';
    let text: string;
    if (val >= 1000 && val % 1 === 0) {
      text = Math.round(val).toLocaleString();
    } else {
      text = val.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }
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

  const formatVolume = (val: number | null | undefined): string => {
    if (val === null || val === undefined || isNaN(val)) return '—';
    if (val >= 10000) {
      const w = val / 10000;
      return (w >= 100 ? w.toFixed(0) : w.toFixed(1)) + '萬';
    }
    return val.toLocaleString();
  };

  const getPriceClass = (val: number | null | undefined, prev: number | null | undefined): string => {
    if (val === null || val === undefined || isNaN(val) || val <= 0 || prev === null || prev === undefined || isNaN(prev) || prev <= 0) return 'color-neutral';
    if (val > prev) return 'color-up';
    if (val < prev) return 'color-down';
    return 'color-neutral';
  };

  if (items.length === 0) {
    return (
      <div className="flat-card-container empty-flat-container">
        <p className="empty-message">目前組合沒有商品，請由上方搜尋並新增個股。</p>
      </div>
    );
  }

  return (
    <div className="flat-card-container">
      {items.map((item, idx) => {
        if (item.securityType === 'DIVIDER' || item.code.startsWith('/')) {
          const divLabel = item.name || item.code.replace(/^\/+/, '');
          return (
            <div key={item.id} className="compact-divider-row">
              <span className="divider-label">{divLabel}</span>
            </div>
          );
        }
        const q = quotes[item.code];
        const prev = (q?.previousClose && q.previousClose > 0) ? q.previousClose : null;
        const last = (q?.last && q.last > 0) ? q.last : null;
        const chg = (last !== null && prev !== null) ? (q?.change ?? (last - prev)) : null;
        const pct = (last !== null && prev !== null) ? (q?.changePercent ?? (chg !== null ? (chg / prev) * 100 : null)) : null;
        const isSimulated = q?.isSimulated ?? false;
        const isAttention = q?.isAttention ?? false;
        const dispositionLevel = q?.dispositionLevel ?? 0;
        const dispositionPeriod = q?.dispositionPeriod ?? null;

        // 1. 核心漲跌顏色判定 (紅漲、綠跌、平盤中性灰)
        let changeClass = 'color-neutral';
        const effectiveChg = chg;
        const effectivePct = pct;
        if (effectiveChg !== null && !isNaN(effectiveChg)) {
          if (effectiveChg > 0) changeClass = 'color-up';
          else if (effectiveChg < 0) changeClass = 'color-down';
        }

        const isUsStock = (item.exchange || q?.exchange || '').toUpperCase() === 'US';
        // 2. 檢查漲跌停 (精準依漲跌停價判定，解開漲跌停後燈號即刻熄滅；美股無漲跌停)
        const isEtfOrBond = !isUsStock && (item.code.startsWith('00') || ['ETF', 'BOND'].includes((item.securityType || q?.securityType || '').toUpperCase()));
        const isLimitUp = isUsStock ? false : isLimitUpPrice(last, q?.limitUp, prev, isEtfOrBond);
        const isLimitDown = isUsStock ? false : isLimitDownPrice(last, q?.limitDown, prev, isEtfOrBond);

        let badgeClass = '';
        if (isLimitUp) {
          badgeClass = 'badge-limit-up';
          changeClass = 'color-up';
        } else if (isLimitDown) {
          badgeClass = 'badge-limit-down';
          changeClass = 'color-down';
        }

        // 3. 處置與注意標籤文字（與電腦版完全一致：處置、注意）
        const rawAnns = announcements[item.code] || [];
        const stockAnns = filterActiveAnnouncements(rawAnns);
        const dispAnn = stockAnns.find((a) => a.category === 'disposition');
        const hasDisp = Boolean(dispAnn || dispositionLevel > 0 || dispositionPeriod);
        const dispTitle = dispAnn
          ? `${dispAnn.title}\n${dispAnn.detail || ''}`.trim()
          : (dispositionPeriod ? `處置股票 (期間: ${dispositionPeriod})` : '處置股票');

        const lvlStr = dispositionLevel === 2 ? '二' : (dispositionLevel === 3 ? '三' : (dispositionLevel === 1 ? '一' : ''));
        const dispPrefix = lvlStr ? `處置${lvlStr}` : '處置';
        const dispText = dispositionPeriod ? `${dispPrefix} ${dispositionPeriod}` : dispPrefix;
        const dispLabel = dispAnn?.tag || dispText;

        const attAnn = stockAnns.find((a) => a.category === 'attention');
        const hasAtt = !hasDisp && Boolean(attAnn || isAttention);
        const attTitle = attAnn ? `${attAnn.title}\n${attAnn.detail || ''}`.trim() : '注意股票';

        const isPaused = Boolean(pausedCodes?.has(item.code));
        const isDimmed = isPaused || Boolean(
          isWealthGroup && (
            item.code.startsWith('00') ||
            ['ETF', 'BOND'].includes((item.securityType || q?.securityType || '').toUpperCase()) ||
            item.code === '6757'
          )
        );

        const isOtc = ((item.exchange || q?.exchange || '').toUpperCase() === 'OTC');
        const isStarred = Boolean(candidateCodes?.has(item.code));

        return (
          <div
            key={item.id}
            className={`flat-stock-item ${isDimmed ? 'card-dimmed' : ''}`}
            onClick={onSelectStock ? () => onSelectStock(item.code) : undefined}
          >
            {/* 上半行：商品識別 (左) + 核心即時現價與漲跌 (右) */}
            <div className="flat-row-primary">
              <div className="flat-stock-id">
                <div className="flat-id-row">
                  <button
                    type="button"
                    className={`btn-star ${isStarred ? 'starred' : ''}`}
                    title={isStarred ? '從選手區移除' : '加入選手區'}
                    onClick={(e) => {
                      e.stopPropagation();
                      onToggleCandidate?.(item.code);
                    }}
                  >
                    <svg
                      width="13"
                      height="13"
                      viewBox="0 0 24 24"
                      fill={isStarred ? "#f59e0b" : "none"}
                      stroke={isStarred ? "#f59e0b" : "currentColor"}
                      strokeWidth="2.2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
                    </svg>
                  </button>
                  <span
                    className={`exchange-badge ${isUsStock ? 'badge-us' : (isOtc ? 'badge-otc' : 'badge-tse')}`}
                    title={isUsStock ? '美股 (USD，16 小時日盤即時)' : (isOtc ? '上櫃股票' : '上市股票')}
                  >
                    {isUsStock ? '美' : (isOtc ? '櫃' : '市')}
                  </span>
                  <span className={`flat-code ${isUsStock ? 'code-us' : (isOtc ? 'code-otc' : 'code-tse')}`}>{item.code}</span>
                  <span className="flat-name" title={item.name || q?.name || ''}>
                    {item.name || q?.name || ''}
                  </span>
                  {hasDisp && (
                    <span className="stock-badge badge-disposition" title={dispTitle}>
                      [{dispLabel}]
                    </span>
                  )}
                  {hasAtt && (
                    <span className="stock-badge badge-attention" title={attTitle}>
                      [注意]
                    </span>
                  )}
                </div>
              </div>

              <div className="flat-primary-right">
                <div className="flat-price-display">
                  {/* 左欄：左上現價、左下零股價 */}
                  <div className="flat-col-prices">
                    {/* 左上：現價 */}
                    <div className="flat-cell-price">
                      {badgeClass ? (
                        <span className={`flat-price-pill ${badgeClass}`}>
                          {formatPrice(last, isSimulated)}
                        </span>
                      ) : (
                        <span className={`flat-price-val ${getPriceClass(last, prev)}`}>
                          {formatPrice(last, isSimulated)}
                        </span>
                      )}
                    </div>
                    {/* 左下：零股價 */}
                    <div className="flat-cell-odd" title="盤中零股最新撮合成交價">
                      <span className="flat-odd-prefix">零</span>
                      <span className={`flat-odd-val ${getPriceClass(q?.oddLotLast, prev)}`}>
                        {formatPrice(q?.oddLotLast)}
                      </span>
                    </div>
                  </div>

                  {/* 右欄：右上漲跌幅、右下損益價 */}
                  <div className="flat-col-changes">
                    {/* 右上：漲跌幅 (無框純文字) */}
                    <div className="flat-cell-pct">
                      <span className={`flat-pct-badge ${changeClass}`}>
                        {effectivePct === null || isNaN(effectivePct)
                          ? '0.00%'
                          : effectivePct > 0
                          ? `+${effectivePct.toFixed(2)}%`
                          : `${effectivePct.toFixed(2)}%`}
                      </span>
                    </div>
                    {/* 右下：損益價 (漲跌額) */}
                    <div className="flat-cell-chg">
                      <span className={`flat-chg-sub ${changeClass}`}>
                        {effectiveChg === null || isNaN(effectiveChg)
                          ? '— 0.00'
                          : effectiveChg > 0
                          ? `▲ ${effectiveChg.toFixed(2)}`
                          : effectiveChg < 0
                          ? `▼ ${Math.abs(effectiveChg).toFixed(2)}`
                          : '— 0.00'}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            {/* 第二行：精煉指標（量能、高低區間、均線/筆記）+ 快速下單快捷鍵 */}
            <div className="flat-row-metrics-modern">
              <div className="flat-metric-item flat-metric-vol">
                <span className="flat-metric-lbl">量</span>
                <span className="flat-metric-val vol-val" title={q?.totalVolume ? `總成交量: ${q.totalVolume.toLocaleString()} 張` : undefined}>
                  {formatVolume(q?.totalVolume)}
                </span>
              </div>

              <div className="flat-metric-item flat-metric-range">
                <span className="flat-metric-lbl">高/低</span>
                <span className="flat-metric-val range-val">
                  <span className={getPriceClass(q?.high, prev)}>{formatPrice(q?.high)}</span>
                  <span className="range-sep">/</span>
                  <span className={getPriceClass(q?.low, prev)}>{formatPrice(q?.low)}</span>
                </span>
              </div>

              {/* 均線燈號與 AI 筆記按鈕（若為個股） */}
              <div className="flat-metric-item flat-metric-extra">
                {!isEtfOrBond ? (() => {
                  const ind = indicators[item.code];
                  const currP = (q?.last && q.last > 0)
                    ? q.last
                    : ((prev && prev > 0) ? prev : ((ind?.lastClose && ind.lastClose > 0) ? ind.lastClose : null));
                  const sortedMaTags = getSortedRealtimeMaTags(ind, currP);

                  return (
                    <div className="ma-tag-group ma-tag-group-card">
                      {sortedMaTags.map((tag) => (
                        <span
                          key={tag.key}
                          className={`ma-tag ${tag.isUp === true ? 'tag-up' : (tag.isUp === false ? 'tag-down' : 'tag-neutral')}`}
                          title={tag.value !== null ? `${tag.label}: ${tag.value.toFixed(2)}${currP !== null ? ` (現價 ${currP.toFixed(2)} ${tag.isUp ? '衝破/站上' : '跌破'})` : ''}` : tag.label}
                        >
                          {tag.shortLabel}
                        </span>
                      ))}
                      <button
                        type="button"
                        className={`stock-note-btn stock-note-btn-compact ${activeNoteTarget?.code === item.code ? 'active' : ''}`}
                        title={`查看 ${item.name || item.code} AI 產業筆記`}
                        onClick={(e) => handleOpenNote(e, item.code, item.name || q?.name || '')}
                      >
                        📝
                      </button>
                    </div>
                  );
                })() : null}
              </div>

              {/* 快速下單按鈕 (美股純看股，隱藏永豐下單按鈕) */}
              {!isUsStock && (
                <button
                  type="button"
                  className="btn-order-shortcut-modern"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenOrder?.(item.code);
                  }}
                  title={`帶入「${item.name || item.code}」快速下單`}
                >
                  <span>下單</span>
                  <span className="order-shortcut-arrow">↗</span>
                </button>
              )}
            </div>

            {/* 排序與刪除控制列：僅在「排序整理模式」開啟時顯示 */}
            {isReorderMode && (
              <div className="flat-row-reorder-bar" onClick={(e) => e.stopPropagation()}>
                <span className="reorder-prompt">順序調整：</span>
                <div className="flat-actions">
                  <button
                    type="button"
                    className="btn-flat-action"
                    disabled={idx === 0}
                    onClick={() => onMoveItem(idx, 'up')}
                    title="上移"
                  >
                    ↑ 上移
                  </button>
                  <button
                    type="button"
                    className="btn-flat-action"
                    disabled={idx === items.length - 1}
                    onClick={() => onMoveItem(idx, 'down')}
                    title="下移"
                  >
                    ↓ 下移
                  </button>
                  {!isWealthGroup && (
                    <>
                      <button
                        type="button"
                        className={`btn-flat-action btn-flat-pause ${isPaused ? 'paused' : ''}`}
                        onClick={() => onTogglePauseSubscription?.(item.code)}
                        title={isPaused ? '恢復訂閱即時報價' : '停止訂閱即時報價（保留清單、釋放永豐額度）'}
                      >
                        <svg
                          width="12"
                          height="12"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2.2"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          style={{ marginRight: '3px' }}
                        >
                          <circle cx="12" cy="12" r="9" />
                          <line x1="5.6" y1="18.4" x2="18.4" y2="5.6" />
                        </svg>
                        {isPaused ? '恢復訂閱' : '停止訂閱'}
                      </button>
                      <button
                        type="button"
                        className="btn-flat-action btn-flat-delete"
                        onClick={() => onRemoveItem(item.code)}
                        title="刪除商品"
                      >
                        ✕ 刪除
                      </button>
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
        );
      })}

      {activeNoteTarget && (
        <StockNotePopover
          code={activeNoteTarget.code}
          name={activeNoteTarget.name}
          isOpen={Boolean(activeNoteTarget)}
          onClose={() => setActiveNoteTarget(null)}
          targetRect={activeNoteTarget.rect}
        />
      )}
    </div>
  );
};
