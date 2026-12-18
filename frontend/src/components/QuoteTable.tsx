import React, { useEffect, useMemo, useState } from 'react';
import type { QuoteState, WatchlistItem, StockAnnouncement, StockMaSummary } from '../types';
import { filterActiveAnnouncements } from '../utils/announcements';
import { getSortedRealtimeMaTags } from '../utils/maUtils';
import { isLimitUpPrice, isLimitDownPrice } from '../utils/limitPriceUtils';
import { fetchBatchIntradaySparklines } from '../services/api';
import { StockNotePopover } from './StockNotePopover';
import { StockTrendSparkline, type IntradayPoint } from './StockTrendSparkline';

interface QuoteTableProps {
  items: WatchlistItem[];
  isWealthGroup?: boolean;
  quotes: Record<string, QuoteState>;
  announcements?: Record<string, StockAnnouncement[]>;
  indicators?: Record<string, StockMaSummary>;
  dirtyCodes: Set<string>;
  candidateCodes?: Set<string>;
  onToggleCandidate?: (code: string) => void;
  quickTrackedCodes?: Set<string>;
  onToggleQuickTrack?: (code: string, name?: string, exchange?: string) => void;
  pausedCodes?: Set<string>;
  onTogglePauseSubscription?: (code: string) => void | Promise<void>;
  onRemoveItem: (code: string) => Promise<void>;
  onMoveItem?: (index: number, direction: 'up' | 'down') => Promise<void>;
  onReorderItems: (fromIndex: number, toIndex: number) => Promise<void>;
  onSelectStock?: (code: string) => void;
  onOpenTrendModal?: (code: string) => void;
  onOpenOrder?: (code: string) => void;
}

export const QuoteTable: React.FC<QuoteTableProps> = ({
  items,
  isWealthGroup,
  quotes,
  announcements = {},
  indicators = {},
  candidateCodes,
  onToggleCandidate,
  quickTrackedCodes,
  onToggleQuickTrack,
  pausedCodes,
  onTogglePauseSubscription,
  onRemoveItem,
  onReorderItems,
  onSelectStock,
  onOpenTrendModal,
  onOpenOrder,
}) => {
  const [draggedIdx, setDraggedIdx] = useState<number | null>(null);
  const [dragOverIdx, setDragOverIdx] = useState<number | null>(null);
  const [sparklineMap, setSparklineMap] = useState<Record<string, IntradayPoint[]>>({});
  const [sparklineIsTradingDay, setSparklineIsTradingDay] = useState<boolean | undefined>(undefined);
  const sparklineSessionRef = React.useRef<string>('');
  const [activeNoteTarget, setActiveNoteTarget] = useState<{
    code: string;
    name: string;
    rect: DOMRect | null;
  } | null>(null);

  const visibleStockCodesKey = useMemo(() => {
    const codes = Array.from(
      new Set(
        items
          .filter((it) => it.securityType !== 'DIVIDER' && !it.code.startsWith('/'))
          .map((it) => it.code)
      )
    ).sort();
    return codes.join(',');
  }, [items]);

  // 批次載入當前列表個股的真實當日分時走勢縮圖 (並每 60 秒自動刷新)
  useEffect(() => {
    if (!visibleStockCodesKey) return;
    const codes = visibleStockCodesKey.split(',');
    let cancelled = false;

    const loadSparklines = async () => {
      try {
        const res = await fetchBatchIntradaySparklines(codes);
        if (!cancelled && res && res.sparklines) {
          const nextSession = res.sessionKey || res.date || '';
          if (typeof res.isTradingDay === 'boolean') {
            setSparklineIsTradingDay(res.isTradingDay);
          }
          if (nextSession && sparklineSessionRef.current && sparklineSessionRef.current !== nextSession) {
            // 跨日或跨 09:00 開盤會話時整包重置，避免殘留前一日縮圖
            sparklineSessionRef.current = nextSession;
            setSparklineMap(res.sparklines);
          } else {
            if (nextSession) sparklineSessionRef.current = nextSession;
            setSparklineMap((prev) => ({ ...prev, ...res.sparklines }));
          }
        }
      } catch (err) {
        console.warn('[QuoteTable] Failed to fetch batch intraday sparklines:', err);
      }
    };

    loadSparklines();
    const timer = window.setInterval(loadSparklines, 60000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [visibleStockCodesKey]);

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

  const formatVolume = (val: number | null | undefined, isUs?: boolean): string => {
    if (val === null || val === undefined || isNaN(val)) return '—';
    if (isUs) {
      if (val >= 1_000_000_000) return `${(val / 1_000_000_000).toFixed(2)}B`;
      if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(1)}M`;
      if (val >= 1_000) return `${(val / 1_000).toFixed(1)}K`;
      return val.toLocaleString();
    }
    return val.toLocaleString();
  };

  const getPriceClass = (val: number | null | undefined, prev: number | null | undefined): string => {
    if (val === null || val === undefined || isNaN(val) || val <= 0 || prev === null || prev === undefined || isNaN(prev) || prev <= 0) return 'color-neutral';
    if (val > prev) return 'color-up';
    if (val < prev) return 'color-down';
    return 'color-neutral';
  };

  const handleDragStart = (e: React.DragEvent, index: number) => {
    setDraggedIdx(index);
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', `${index}`);
  };

  const handleDragOver = (e: React.DragEvent, index: number) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    if (dragOverIdx !== index) {
      setDragOverIdx(index);
    }
  };

  const handleDragEnd = () => {
    setDraggedIdx(null);
    setDragOverIdx(null);
  };

  const handleDrop = async (e: React.DragEvent, dropIndex: number) => {
    e.preventDefault();
    if (draggedIdx === null || draggedIdx === dropIndex) {
      handleDragEnd();
      return;
    }
    const from = draggedIdx;
    handleDragEnd();
    await onReorderItems(from, dropIndex);
  };

  return (
    <div className="table-responsive-wrapper">
      <table className="quote-table">
        <thead>
          <tr>
            <th className="th-sticky-stock">商品</th>
            <th className="th-trend" title="今日分時微型走勢縮圖">走勢</th>
            <th>成交價</th>
            <th>零股價</th>
            <th>漲跌</th>
            <th>漲跌幅</th>
            <th>最高</th>
            <th>最低</th>
            <th>總量</th>
            <th>昨收</th>
            <th>開盤價</th>
            <th className="th-action">{isWealthGroup ? '均線' : '均線 / 刪除'}</th>
          </tr>
        </thead>
        <tbody>
          {items.length === 0 ? (
            <tr>
              <td colSpan={12} className="empty-message">
                目前群組沒有商品，請由上方搜尋並新增個股。
              </td>
            </tr>
          ) : (
            items.map((item, idx) => {
              const isDragging = draggedIdx === idx;
              const isDropTarget = dragOverIdx === idx;

              if (item.securityType === 'DIVIDER' || item.code.startsWith('/')) {
                const divLabel = item.name || item.code.replace(/^\/+/, '');
                return (
                  <tr
                    key={item.id}
                    className={`quote-divider-row ${isDragging ? 'row-dragging' : ''} ${
                      isDropTarget ? 'row-drop-target' : ''
                    }`}
                    draggable
                    onDragStart={(e) => handleDragStart(e, idx)}
                    onDragOver={(e) => handleDragOver(e, idx)}
                    onDragEnd={handleDragEnd}
                    onDrop={(e) => handleDrop(e, idx)}
                  >
                    <td colSpan={12} className="td-divider-banner">
                      <div className="divider-banner-inner">
                        <span className="drag-handle" title="按住滑鼠拖曳整列以調整順序">⠿</span>
                        <span className="divider-label">{divLabel}</span>
                        {!isWealthGroup && (
                          <button
                            type="button"
                            className="btn-cell-delete btn-divider-delete"
                            title="刪除此分隔標籤"
                            onClick={() => onRemoveItem(item.code)}
                          >
                            ✕
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              }

              const q = quotes[item.code];
              const prev = (q?.previousClose && q.previousClose > 0) ? q.previousClose : null;
              const last = (q?.last && q.last > 0) ? q.last : null;
              const chg = (last !== null && prev !== null) ? (q?.change ?? (last - prev)) : null;
              const pct = (last !== null && prev !== null) ? (q?.changePercent ?? (chg !== null ? (chg / prev) * 100 : null)) : null;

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

              // 3. 樣式與徽章判定
              let badgeClass = '';
              if (isLimitUp) {
                badgeClass = 'badge-limit-up';
                changeClass = 'color-up'; // 漲停必定為紅
              } else if (isLimitDown) {
                badgeClass = 'badge-limit-down';
                changeClass = 'color-down'; // 跌停必定為綠
              }

              const isSimulated = q?.isSimulated ?? false;
              const isAttention = q?.isAttention ?? false;
              const dispositionLevel = q?.dispositionLevel ?? 0;
              const dispositionPeriod = q?.dispositionPeriod ?? null;
              const lvlStr = dispositionLevel === 2 ? '二' : (dispositionLevel === 3 ? '三' : (dispositionLevel === 1 ? '一' : ''));
              const dispPrefix = lvlStr ? `處置${lvlStr}` : '處置';
              const dispText = dispositionPeriod ? `${dispPrefix} ${dispositionPeriod}` : dispPrefix;

              const isPaused = Boolean(pausedCodes?.has(item.code));
              const isDimmed = isPaused || Boolean(
                isWealthGroup && (
                  item.code.startsWith('00') ||
                  ['ETF', 'BOND'].includes((item.securityType || q?.securityType || '').toUpperCase()) ||
                  item.code === '6757'
                )
              );

              return (
                <tr
                  key={item.id}
                  className={`quote-row ${isDimmed ? 'row-dimmed' : ''} ${isDragging ? 'row-dragging' : ''} ${
                    isDropTarget ? 'row-drop-target' : ''
                  }`}
                  draggable
                  onDragStart={(e) => handleDragStart(e, idx)}
                  onDragOver={(e) => handleDragOver(e, idx)}
                  onDragEnd={handleDragEnd}
                  onDrop={(e) => handleDrop(e, idx)}
                >
                  {/* Sticky 商品代號與名稱（整合滑鼠拖曳圖標與選手星號） */}
                  <td className="td-sticky-stock">
                    {(() => {
                      const isOtc = ((item.exchange || q?.exchange || '').toUpperCase() === 'OTC');
                      const isEtfOrBond = !isUsStock && (item.code.startsWith('00') || ['ETF', 'BOND'].includes((item.securityType || q?.securityType || '').toUpperCase()));
                      const isStarred = Boolean(candidateCodes?.has(item.code));
                      const isTracked = Boolean(quickTrackedCodes?.has(item.code));
                      const usSessionLabel = isUsStock
                        ? (q?.marketSession === 'pre'
                          ? '盤前'
                          : q?.marketSession === 'post'
                          ? '盤後'
                          : q?.marketSession === 'closed'
                          ? '休市'
                          : null)
                        : null;
                      return (
                        <div className="stock-cell-wrap">
                          <span className="drag-handle" title="按住滑鼠拖曳整列以調整順序">⠿</span>
                          <div className="stock-icon-stack">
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
                                width="12"
                                height="12"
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
                            <button
                              type="button"
                              className={`btn-quick-track ${isTracked ? 'tracked' : ''}`}
                              title={isTracked ? '從最上方快速追蹤區移除' : '加入最上方快速追蹤區 (1~8號)'}
                              onClick={(e) => {
                                e.stopPropagation();
                                onToggleQuickTrack?.(item.code, item.name || q?.name, item.exchange || q?.exchange);
                              }}
                            >
                              <svg
                                width="12"
                                height="12"
                                viewBox="0 0 24 24"
                                fill={isTracked ? "#ef4444" : "none"}
                                stroke="#ef4444"
                                strokeWidth="2.2"
                                strokeLinecap="round"
                                strokeLinejoin="round"
                              >
                                <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
                                <line x1="12" y1="9" x2="12" y2="13" stroke={isTracked ? "#ffffff" : "#ef4444"} strokeWidth="2.5" />
                                <line x1="12" y1="17" x2="12.01" y2="17" stroke={isTracked ? "#ffffff" : "#ef4444"} strokeWidth="2.5" />
                              </svg>
                            </button>
                          </div>
                          <span
                            className="stock-clickable"
                            onClick={onSelectStock ? () => onSelectStock(item.code) : undefined}
                            title={
                              isUsStock
                                ? '點擊開啟美股技術走勢圖 (日K/60分K/均線/布林/KD/RSI/DMI)'
                                : isEtfOrBond
                                ? '點擊開啟 ETF 動態技術走勢圖 (K線/均線/布林/KD/RSI/DMI)'
                                : '點擊開啟個股動態技術走勢圖 (K線/均線/布林/籌碼/大戶)'
                            }
                          >
                            <span
                              className={`exchange-badge ${isUsStock ? 'badge-us' : (isOtc ? 'badge-otc' : 'badge-tse')}`}
                              title={isUsStock ? '美股 (USD，16 小時日盤即時)' : (isOtc ? '上櫃股票' : '上市股票')}
                            >
                              {isUsStock ? '美' : (isOtc ? '櫃' : '市')}
                            </span>
                            <span className={`stock-code ${isUsStock ? 'code-us' : (isOtc ? 'code-otc' : 'code-tse')}`}>{item.code}</span>
                            <span className="stock-name">{item.name || q?.name || ''}</span>
                            {usSessionLabel && (
                              <span
                                className={`stock-badge badge-us-session badge-us-${q?.marketSession}`}
                                title={q?.marketSession === 'closed' ? '美東 20:00–04:00 及週末無免費夜盤源，維持最新盤後價' : `美股${usSessionLabel}即時報價`}
                              >
                                [{usSessionLabel}]
                              </span>
                            )}
                          </span>
                        </div>
                      );
                    })()}
                    {(() => {
                      const rawAnns = announcements[item.code] || [];
                      // 自動過濾已超過有效天數的標籤（自結 5 天、重訊 3 天、法說與財報 5 天）
                      const stockAnns = filterActiveAnnouncements(rawAnns);

                      // 1. 處置標籤
                      const dispAnn = stockAnns.find((a) => a.category === 'disposition');
                      const hasDisp = dispAnn || dispositionLevel > 0 || dispositionPeriod;
                      const dispTitle = dispAnn ? `${dispAnn.title}\n${dispAnn.detail || ''}`.trim() : (dispositionPeriod ? `處置股票 (期間: ${dispositionPeriod})` : '處置股票');
                      const dispLabel = dispAnn?.tag || dispText;

                      // 2. 注意標籤
                      const attAnn = stockAnns.find((a) => a.category === 'attention');
                      const hasAtt = !hasDisp && (attAnn || isAttention);
                      const attTitle = attAnn ? `${attAnn.title}\n${attAnn.detail || ''}`.trim() : '注意股票';

                      // 3. 財報標籤
                      const earnAnn = stockAnns.find((a) => a.category === 'earnings');

                      // 4. 法說會標籤
                      const briefAnn = stockAnns.find((a) => a.category === 'briefing');

                      // 5. 重大訊息標籤
                      const newsAnn = stockAnns.find((a) => a.category === 'news');

                      // 6. 除權除息標籤
                      const exdivAnn = stockAnns.find((a) => a.category === 'exdividend');

                      // 7. 最新自結營收標籤 (5天內有效)
                      const revAnn = stockAnns.find((a) => a.category === 'revenue');

                      return (
                        <>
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
                          {revAnn && (
                            <span className="stock-badge badge-revenue" title={`${revAnn.title}\n${revAnn.detail || ''}`.trim()}>
                              [{revAnn.tag}]
                            </span>
                          )}
                          {earnAnn && (
                            <span className="stock-badge badge-earnings" title={`${earnAnn.title}\n${earnAnn.detail || ''}`.trim()}>
                              [{earnAnn.tag}]
                            </span>
                          )}
                          {briefAnn && (
                            <span className="stock-badge badge-briefing" title={`${briefAnn.title}\n${briefAnn.detail || ''}`.trim()}>
                              [{briefAnn.tag}]
                            </span>
                          )}
                          {newsAnn && (
                            <span className="stock-badge badge-news" title={`${newsAnn.title}\n${newsAnn.detail || ''}`.trim()}>
                              [{newsAnn.tag}]
                            </span>
                          )}
                          {exdivAnn && (
                            <span className="stock-badge badge-exdiv" title={`${exdivAnn.title}\n${exdivAnn.detail || ''}`.trim()}>
                              [{exdivAnn.tag}]
                            </span>
                          )}
                        </>
                      );
                    })()}
                  </td>

                  {/* 當日走勢縮圖（進階版美股不顯示台股分時縮圖） */}
                  <td className="td-trend">
                    {isUsStock ? (
                      <span className="color-neutral">—</span>
                    ) : (
                      <StockTrendSparkline
                        open={q?.open}
                        high={q?.high}
                        low={q?.low}
                        last={last}
                        previousClose={prev}
                        intradayPoints={sparklineMap[item.code]}
                        isTradingDay={sparklineIsTradingDay}
                        code={item.code}
                        name={item.name || q?.name}
                        onClick={onOpenTrendModal ? () => onOpenTrendModal(item.code) : undefined}
                      />
                    )}
                  </td>

                  {/* 成交價（美股依使用者習慣改顯示於零股價欄，此欄顯示 —） */}
                  <td className="td-num">
                    {isUsStock ? (
                      <span className="color-neutral">—</span>
                    ) : badgeClass ? (
                      <span className={`cell-badge ${badgeClass}`}>{formatPrice(last, isSimulated)}</span>
                    ) : (
                      <span className={getPriceClass(last, prev)}>{formatPrice(last, isSimulated)}</span>
                    )}
                  </td>

                  {/* 零股價（美股以股為單位，即時成交價顯示於此欄） */}
                  <td
                    className="td-num"
                    title={isUsStock ? '美股即時成交價 (USD，以 1 股為單位)' : '盤中零股最新撮合成交價'}
                  >
                    {isUsStock ? (
                      <span className={getPriceClass(last, prev)}>
                        {formatPrice(last)}
                      </span>
                    ) : (
                      <span className={getPriceClass(q?.oddLotLast, prev)}>
                        {formatPrice(q?.oddLotLast)}
                      </span>
                    )}
                  </td>

                  {/* 漲跌 */}
                  <td className="td-num">
                    <span className={changeClass}>
                      {effectiveChg === null || isNaN(effectiveChg)
                        ? '—'
                        : effectiveChg > 0
                        ? `▲ ${effectiveChg.toFixed(2)}`
                        : effectiveChg < 0
                        ? `▼ ${Math.abs(effectiveChg).toFixed(2)}`
                        : `— 0.00`}
                    </span>
                  </td>

                  {/* 漲跌幅 */}
                  <td className="td-num">
                    <span className={changeClass}>
                      {effectivePct === null || isNaN(effectivePct)
                        ? '—'
                        : effectivePct > 0
                        ? `▲ ${effectivePct.toFixed(2)} %`
                        : effectivePct < 0
                        ? `▼ ${Math.abs(effectivePct).toFixed(2)} %`
                        : `0.00 %`}
                    </span>
                  </td>

                  {/* 最高 */}
                  <td className={`td-num ${getPriceClass(q?.high, prev)}`}>
                    {formatPrice(q?.high)}
                  </td>

                  {/* 最低 */}
                  <td className={`td-num ${getPriceClass(q?.low, prev)}`}>
                    {formatPrice(q?.low)}
                  </td>

                  {/* 總量 */}
                  <td
                    className="td-num td-vol"
                    title={isUsStock && q?.totalVolume != null ? `${q.totalVolume.toLocaleString()} 股` : undefined}
                  >
                    {formatVolume(q?.totalVolume, isUsStock)}
                  </td>

                  {/* 昨收 */}
                  <td className="td-num color-neutral">{formatPrice(prev)}</td>

                  {/* 開盤價 (遵循1.png標準，中性無色彩) */}
                  <td className="td-num color-neutral">
                    {formatPrice(q?.open)}
                  </td>

                  {/* 均線燈號與操作欄位 (個股顯示 5MA/10MA/20MA/60MA 燈號，ETF與債券不用；非財神簿保留刪除鍵) */}
                  <td className="td-action">
                    {(() => {
                      const isEtfOrBond = !isUsStock && (item.code.startsWith('00') || ['ETF', 'BOND'].includes((item.securityType || q?.securityType || '').toUpperCase()));
                      const ind = indicators[item.code];
                      const currP = (q?.last && q.last > 0)
                        ? q.last
                        : ((prev && prev > 0) ? prev : ((ind?.lastClose && ind.lastClose > 0) ? ind.lastClose : null));
                      const sortedMaTags = getSortedRealtimeMaTags(ind, currP);

                      return (
                        <div className="action-cell-content">
                          {/* 均線標籤（依即時均線價位由高到低排序，對齊 K 線由上而下順序，站上亮燈、跌落熄燈）：個股顯示，ETF與債券不用 */}
                          {!isEtfOrBond ? (
                            <div className="ma-tag-group">
                              {sortedMaTags.map((tag) => (
                                <span
                                  key={tag.key}
                                  className={`ma-tag ${tag.isUp === true ? 'tag-up' : (tag.isUp === false ? 'tag-down' : 'tag-neutral')}`}
                                  title={tag.value !== null ? `${tag.label}: ${tag.value.toFixed(2)}${currP !== null ? ` (現價 ${currP.toFixed(2)} ${tag.isUp ? '衝破/站上' : '跌破'})` : ''}` : `${tag.label} 資料計算中`}
                                >
                                  {tag.label}
                                </span>
                              ))}
                              <button
                                type="button"
                                className={`stock-note-btn ${activeNoteTarget?.code === item.code ? 'active' : ''}`}
                                title={`查看 ${item.name || item.code} AI 產業筆記 (業務/客戶/AI交會)`}
                                onClick={(e) => handleOpenNote(e, item.code, item.name || q?.name || '')}
                              >
                                📝
                              </button>
                            </div>
                          ) : isWealthGroup ? (
                            <span className="color-neutral ma-empty">—</span>
                          ) : null}

                          {/* 下單快捷鍵（美股純看股，隱藏永豐下單按鈕） */}
                          {!isUsStock && (
                            <button
                              type="button"
                              className="btn-order-shortcut"
                              title={`帶入「${item.name || item.code}」快速下單`}
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenOrder?.(item.code);
                              }}
                            >
                              <span>下單</span>
                              <span className="order-shortcut-arrow">↗</span>
                            </button>
                          )}

                          {/* 停止訂閱與刪除鍵：財神簿外之群組保留操作功能 */}
                          {!isWealthGroup && (
                            <>
                              <button
                                type="button"
                                className={`btn-cell-pause ${isPaused ? 'paused' : ''}`}
                                title={
                                  isPaused
                                    ? '恢復訂閱即時報價'
                                    : isUsStock
                                    ? '暫停訂閱美股即時報價'
                                    : '停止訂閱即時報價（保留清單、釋放永豐額度）'
                                }
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onTogglePauseSubscription?.(item.code);
                                }}
                              >
                                <svg
                                  width="14"
                                  height="14"
                                  viewBox="0 0 24 24"
                                  fill="none"
                                  stroke="currentColor"
                                  strokeWidth="2.2"
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                >
                                  <circle cx="12" cy="12" r="9" />
                                  <line x1="5.6" y1="18.4" x2="18.4" y2="5.6" />
                                </svg>
                              </button>
                              <button
                                className="btn-cell-delete"
                                title="從此群組移除"
                                onClick={() => onRemoveItem(item.code)}
                              >
                                ✕
                              </button>
                            </>
                          )}
                        </div>
                      );
                    })()}
                  </td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>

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
