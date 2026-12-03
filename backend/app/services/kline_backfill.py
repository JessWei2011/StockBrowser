"""Background backfill, P1 single-flight on-demand fetch, P2 hourly reconcile, and 13:45 archive service."""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from backend.app.repositories.kline_db import (
    canonicalize_kline_code,
    get_60m_bars,
    get_daily_bars,
    get_last_archived_date,
    get_sync_meta,
    kline_db_writer,
    upsert_60m_bars,
    upsert_archive_meta,
    upsert_daily_bars,
    upsert_sync_meta,
)
from backend.app.services.kline_aggregator import kline_aggregator
from backend.app.services.market_calendar_service import is_chart_live_window, is_tw_trading_day
from backend.app.services.shioaji_adapter import shioaji_adapter
from backend.app.settings import settings

logger = logging.getLogger("kline_backfill")

TZ_TW = timezone(timedelta(hours=8))
DAILY_TRAFFIC_BUDGET_BYTES = int(500 * 1024 * 1024 * 0.80)  # 80% of 500MB
P1_COOLDOWN_SECONDS = 60.0
NEGATIVE_CACHE_TTL_HOURS = 24


def _now_tw() -> datetime:
    return datetime.now(TZ_TW)


def _persist_bars_sync(
    code: str,
    daily_bars: list[dict[str, Any]],
    hourly_bars: list[dict[str, Any]],
    source: str,
    status: str = "ready",
) -> None:
    canon = canonicalize_kline_code(code)
    if daily_bars:
        upsert_daily_bars(canon, daily_bars, source=source)
    if hourly_bars:
        upsert_60m_bars(canon, hourly_bars, source=source)
    d_min = daily_bars[0]["bar_date"] if daily_bars else None
    d_max = daily_bars[-1]["bar_date"] if daily_bars else None
    m_max = hourly_bars[-1]["bar_ts"] if hourly_bars else None
    upsert_sync_meta(
        canon,
        status=status,
        daily_min_date=d_min,
        daily_max_date=d_max,
        m60_max_ts=m_max,
        negative_cache_until=None,
        last_error=None,
    )


def _persist_archive_sync(
    trade_date: str,
    snapshot: dict[str, tuple[Optional[dict[str, Any]], list[dict[str, Any]]]],
) -> int:
    count = 0
    for code, (daily, hourly) in snapshot.items():
        if daily:
            upsert_daily_bars(code, [daily], source="shioaji_live")
        if hourly:
            upsert_60m_bars(code, hourly, source="shioaji_live")
        if daily or hourly:
            count += 1
    upsert_archive_meta(trade_date, "completed", count)
    return count


class KlineBackfillService:
    """Coordinates P1 single-flight fetch, P2 hourly reconcile, P3 backfill, and 13:45 archive."""

    def __init__(self) -> None:
        self._running = False
        self._scheduler_task: Optional[asyncio.Task] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._queue: Optional[asyncio.Queue[tuple[str, bool]]] = None
        self._queued_codes: set[str] = set()
        self._p1_locks: dict[str, threading.Lock] = {}
        self._p1_locks_guard = threading.Lock()
        self._p1_cooldown: dict[str, float] = {}
        self._kbars_daily_bytes = 0
        self._kbars_daily_count = 0
        self._quota_date: Optional[str] = None
        self._quota_exhausted = False
        self._last_reconcile_slot: Optional[str] = None
        self._last_reconcile_at: Optional[str] = None
        self._last_archive_date_mem: Optional[str] = None
        self._last_fixing_date: Optional[str] = None

    def _reset_daily_quota_if_needed(self, today_str: str) -> None:
        if self._quota_date != today_str:
            self._quota_date = today_str
            self._kbars_daily_bytes = 0
            self._kbars_daily_count = 0
            self._quota_exhausted = False

    def _record_kbars_traffic(self, approx_bytes: int) -> None:
        today_str = _now_tw().strftime("%Y-%m-%d")
        self._reset_daily_quota_if_needed(today_str)
        self._kbars_daily_count += 1
        self._kbars_daily_bytes += max(0, approx_bytes)
        if self._kbars_daily_bytes >= DAILY_TRAFFIC_BUDGET_BYTES:
            self._quota_exhausted = True
            logger.warning(
                f"kbars daily traffic budget reached ({self._kbars_daily_bytes:,} bytes); "
                "P2/P3 circuit breaker tripped for today."
            )

    def _get_p1_lock(self, canon_code: str) -> threading.Lock:
        with self._p1_locks_guard:
            lk = self._p1_locks.get(canon_code)
            if lk is None:
                lk = threading.Lock()
                self._p1_locks[canon_code] = lk
            return lk

    def get_health_metrics(self) -> dict[str, Any]:
        last_arch = self._last_archive_date_mem
        if last_arch is None:
            try:
                last_arch = get_last_archived_date()
            except Exception:
                last_arch = None
        return {
            "klinePipelineEnabled": settings.USE_KLINE_DB_PIPELINE,
            "klineDbReady": settings.KLINE_DB_PATH.exists(),
            "backfillQueueDepth": self._queue.qsize() if self._queue else 0,
            "kbarsDailyCount": self._kbars_daily_count,
            "kbarsQuotaExhausted": self._quota_exhausted,
            "lastArchiveDate": last_arch,
            "lastReconcileAt": self._last_reconcile_at,
        }

    def fetch_on_demand_p1_sync(
        self,
        code: str,
        *,
        days: int = 60,
        timeout: int = 8000,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Synchronous P1 single-flight fetch for unsubscribed/cold symbols.

        Returns in-memory (daily_bars, hourly_bars) immediately and submits DB persistence
        to the single serialized writer queue without blocking the caller on SQLite commit.
        """
        canon = canonicalize_kline_code(code)
        now_ts = datetime.now(timezone.utc).timestamp()
        today_str = _now_tw().strftime("%Y-%m-%d")
        self._reset_daily_quota_if_needed(today_str)

        if self._quota_exhausted or not shioaji_adapter.is_logged_in:
            return [], []

        meta = get_sync_meta(canon)
        if meta and meta.get("negative_cache_until"):
            try:
                if datetime.fromisoformat(meta["negative_cache_until"]) > datetime.now(timezone.utc):
                    return [], []
            except Exception:
                pass

        lk = self._get_p1_lock(canon)
        with lk:
            last_t = self._p1_cooldown.get(canon, 0.0)
            if (now_ts - last_t) < P1_COOLDOWN_SECONDS:
                return get_daily_bars(canon), get_60m_bars(canon)

            self._p1_cooldown[canon] = now_ts
            end_dt = _now_tw()
            start_dt = end_dt - timedelta(days=days)
            try:
                fut = shioaji_adapter._scheduler.submit(
                    shioaji_adapter._sync_fetch_kbars_1d_and_60m,
                    canon,
                    start_dt.strftime("%Y-%m-%d"),
                    end_dt.strftime("%Y-%m-%d"),
                    timeout,
                    priority=1,
                )
                daily_bars, hourly_bars, approx_bytes = fut.result(timeout=(timeout / 1000.0) + 20.0)
                self._record_kbars_traffic(approx_bytes)
                if daily_bars or hourly_bars:
                    kline_db_writer.submit(
                        _persist_bars_sync,
                        canon,
                        daily_bars,
                        hourly_bars,
                        "shioaji_kbars",
                        "ready",
                    )
                else:
                    neg_until = (datetime.now(timezone.utc) + timedelta(hours=NEGATIVE_CACHE_TTL_HOURS)).isoformat()
                    kline_db_writer.submit(
                        upsert_sync_meta,
                        canon,
                        "error",
                        negative_cache_until=neg_until,
                        last_error="empty_kbars",
                    )
                return daily_bars, hourly_bars
            except Exception as exc:
                err_msg = str(exc) or type(exc).__name__
                logger.warning(f"P1 kbars fetch failed for {canon}: {err_msg}")
                kline_db_writer.submit(
                    upsert_sync_meta,
                    canon,
                    "error",
                    last_error=err_msg,
                )
                return [], []

    async def enqueue(self, code: str, *, force: bool = False) -> bool:
        """Enqueue a symbol for P3 background backfill."""
        if not settings.USE_KLINE_DB_PIPELINE or self._queue is None:
            return False
        canon = canonicalize_kline_code(code)
        if canon in self._queued_codes and not force:
            return False
        self._queued_codes.add(canon)
        kline_db_writer.submit(upsert_sync_meta, canon, "queued")
        await self._queue.put((canon, force))
        return True

    async def _backfill_symbol_p3(self, canon: str) -> None:
        today_tw = _now_tw()
        today_str = today_tw.strftime("%Y-%m-%d")
        self._reset_daily_quota_if_needed(today_str)
        if self._quota_exhausted or not shioaji_adapter.is_logged_in:
            return

        # Avoid 08:25-09:05 morning warm-up peak
        hm = today_tw.hour * 60 + today_tw.minute
        if is_tw_trading_day(today_tw.date()) and (8 * 60 + 25 <= hm < 9 * 60 + 5):
            return

        kline_db_writer.submit(upsert_sync_meta, canon, "backfilling")
        is_intraday = is_chart_live_window(today_tw)
        chunk_days = 45 if is_intraday else 180
        total_days = 730  # ~500 trading days

        all_daily: list[dict[str, Any]] = []
        all_hourly: list[dict[str, Any]] = []
        cursor_end = today_tw

        try:
            remaining = total_days
            while remaining > 0 and self._running and not self._quota_exhausted:
                if shioaji_adapter._scheduler.has_high_priority_pending():
                    await asyncio.sleep(0.5)
                    continue
                span = min(chunk_days, remaining)
                cursor_start = cursor_end - timedelta(days=span)
                d_bars, h_bars, approx_bytes = await shioaji_adapter.get_kbars_1d_and_60m(
                    canon,
                    cursor_start.strftime("%Y-%m-%d"),
                    cursor_end.strftime("%Y-%m-%d"),
                    priority=3,
                    timeout=8000,
                )
                self._record_kbars_traffic(approx_bytes)
                if d_bars:
                    all_daily.extend(d_bars)
                if h_bars:
                    all_hourly.extend(h_bars)
                cursor_end = cursor_start - timedelta(days=1)
                remaining -= span
                await asyncio.sleep(0.30)

            # Deduplicate & sort
            d_map = {b["bar_date"]: b for b in all_daily}
            h_map = {b["bar_ts"]: b for b in all_hourly}
            sorted_d = [d_map[k] for k in sorted(d_map.keys())]
            sorted_h = [h_map[k] for k in sorted(h_map.keys())]

            if sorted_d or sorted_h:
                fut = kline_db_writer.submit(_persist_bars_sync, canon, sorted_d, sorted_h, "shioaji_kbars", "ready")
                await asyncio.wrap_future(fut)
                from backend.app.services.stock_chart_service import invalidate_ma_summary_cache
                invalidate_ma_summary_cache(canon)
                from backend.app.services.publisher import publisher
                await publisher.broadcast_kline_backfilled(canon, ["1d", "60m"])
            else:
                neg_until = (datetime.now(timezone.utc) + timedelta(hours=NEGATIVE_CACHE_TTL_HOURS)).isoformat()
                kline_db_writer.submit(
                    upsert_sync_meta,
                    canon,
                    "error",
                    negative_cache_until=neg_until,
                    last_error="empty_backfill",
                )
        except Exception as exc:
            logger.warning(f"P3 backfill error for {canon}: {exc}")
            kline_db_writer.submit(upsert_sync_meta, canon, "error", last_error=str(exc))

    async def reconcile_active_symbols(self, *, slot_label: str = "hourly") -> int:
        """P2 hourly/close reconciliation for active streaming symbols."""
        today_tw = _now_tw()
        today_str = today_tw.strftime("%Y-%m-%d")
        self._reset_daily_quota_if_needed(today_str)
        if self._quota_exhausted or not shioaji_adapter.is_logged_in:
            return 0

        codes = sorted(shioaji_adapter.streaming_quote_codes)
        current_hour = f"{today_tw.hour:02d}:00" if today_tw.hour < 13 else ("13:00" if today_tw.minute <= 35 else None)
        reconciled = 0

        for code in codes:
            if not self._running or self._quota_exhausted:
                break
            if shioaji_adapter._scheduler.has_high_priority_pending():
                await asyncio.sleep(0.3)
            try:
                d_bars, h_bars, approx_bytes = await shioaji_adapter.get_kbars_1d_and_60m(
                    code,
                    today_str,
                    today_str,
                    priority=2,
                    timeout=8000,
                )
                self._record_kbars_traffic(approx_bytes)
                is_idx = canonicalize_kline_code(code) in ("IX0001", "IX0043")
                daily_bar = d_bars[-1] if d_bars else None
                if daily_bar or h_bars:
                    hot_daily, _ = kline_aggregator.get_hot_bars(code, today_str)
                    if hot_daily and daily_bar and hot_daily.get("close"):
                        diff_pct = abs(daily_bar["close"] - hot_daily["close"]) / max(1e-6, hot_daily["close"])
                        if diff_pct > 0.005:
                            logger.warning(
                                f"kline_reconcile_divergence code={code} slot={slot_label} "
                                f"hot_close={hot_daily['close']} kbars_close={daily_bar['close']} diff_pct={diff_pct:.4f}"
                            )
                    kline_aggregator.reconcile_from_kbars(
                        code,
                        today_str,
                        daily_bar,
                        h_bars,
                        is_index=is_idx,
                        current_hour=current_hour,
                    )
                    kline_db_writer.submit(_persist_bars_sync, code, d_bars, h_bars, "shioaji_kbars", "ready")
                    reconciled += 1
                await asyncio.sleep(0.25)
            except Exception as exc:
                logger.warning(f"P2 reconcile failed for {code}: {exc}")

        self._last_reconcile_at = _now_tw().isoformat()
        return reconciled

    def archive_trade_date(self, trade_date: str) -> int:
        """Archive hot-layer bars for trade_date into SQLite, then clear only matching trade_date."""
        d_obj = date.fromisoformat(trade_date)
        if not is_tw_trading_day(d_obj):
            logger.info(f"Skipping archive for non-trading day {trade_date}")
            return 0
        snapshot = kline_aggregator.get_snapshot_for_archive(trade_date)
        fut = kline_db_writer.submit(_persist_archive_sync, trade_date, snapshot)
        count = fut.result(timeout=15.0)
        kline_aggregator.clear_trade_date(trade_date)
        self._last_archive_date_mem = trade_date
        from backend.app.services.stock_chart_service import invalidate_ma_summary_cache
        invalidate_ma_summary_cache(None)
        logger.info(f"Archived {count} symbols for {trade_date} and cleared hot cache.")
        return count

    async def _recover_on_startup(self) -> None:
        if not settings.USE_KLINE_DB_PIPELINE:
            return
        today_tw = _now_tw()
        today_str = today_tw.strftime("%Y-%m-%d")

        # 1. If mid-day restart, seed hot aggregator from today's kbars for streaming symbols
        if is_chart_live_window(today_tw) and shioaji_adapter.is_logged_in:
            current_hour = f"{today_tw.hour:02d}:00" if today_tw.hour < 13 else "13:00"
            for code in sorted(shioaji_adapter.streaming_quote_codes):
                try:
                    d_bars, h_bars, approx_bytes = await shioaji_adapter.get_kbars_1d_and_60m(
                        code, today_str, today_str, priority=2, timeout=8000
                    )
                    self._record_kbars_traffic(approx_bytes)
                    if d_bars or h_bars:
                        is_idx = canonicalize_kline_code(code) in ("IX0001", "IX0043")
                        kline_aggregator.seed_from_kbars(
                            code,
                            today_str,
                            d_bars[-1] if d_bars else None,
                            h_bars,
                            is_index=is_idx,
                            current_hour=current_hour,
                        )
                except Exception as exc:
                    logger.debug(f"Startup seed_from_kbars failed for {code}: {exc}")

        # 2. Check all tracked symbols that have insufficient history (< 200 daily bars) or missed archives
        all_tracked = set(shioaji_adapter.streaming_quote_codes) | {"IX0001", "IX0043"}
        try:
            from backend.app.repositories import db as repo_db
            wanted = await repo_db.get_all_subscribed_codes()
            all_tracked |= set(wanted)
        except Exception:
            pass

        last_arch = get_last_archived_date()
        has_missed_archive = False
        if last_arch:
            try:
                last_d = date.fromisoformat(last_arch)
                cur = last_d + timedelta(days=1)
                end_d = today_tw.date()
                while cur <= end_d:
                    if is_tw_trading_day(cur):
                        if cur < end_d or (today_tw.hour * 60 + today_tw.minute >= 13 * 60 + 45):
                            has_missed_archive = True
                            break
                    cur += timedelta(days=1)
            except Exception as exc:
                logger.warning(f"Missed archive check failed: {exc}")

        enqueued_count = 0
        for code in sorted(all_tracked):
            canon = canonicalize_kline_code(code)
            existing_d = get_daily_bars(canon, limit=250)
            if len(existing_d) < 200 or has_missed_archive:
                if await self.enqueue(canon):
                    enqueued_count += 1
        if enqueued_count:
            logger.info(f"Startup recovery enqueued {enqueued_count} symbols for P3 background backfill.")

    async def _worker_loop(self) -> None:
        while self._running and self._queue is not None:
            try:
                canon, _ = await self._queue.get()
                try:
                    await self._backfill_symbol_p3(canon)
                finally:
                    self._queued_codes.discard(canon)
                    self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"Backfill worker error: {exc}")

    async def _scheduler_loop(self) -> None:
        reconcile_slots = {(10, 1), (11, 1), (12, 1), (13, 1), (13, 38), (13, 42)}
        while self._running:
            try:
                await asyncio.sleep(20.0)
                if not settings.USE_KLINE_DB_PIPELINE:
                    continue
                now_tw = _now_tw()
                if not is_tw_trading_day(now_tw.date()):
                    continue
                today_str = now_tw.strftime("%Y-%m-%d")
                hm_tuple = (now_tw.hour, now_tw.minute)

                if hm_tuple in reconcile_slots:
                    slot_key = f"{today_str} {now_tw.hour:02d}:{now_tw.minute:02d}"
                    if self._last_reconcile_slot != slot_key:
                        self._last_reconcile_slot = slot_key
                        await self.reconcile_active_symbols(slot_label=slot_key)

                if hm_tuple >= (13, 45) and self._last_archive_date_mem != today_str:
                    await asyncio.to_thread(self.archive_trade_date, today_str)

                if hm_tuple >= (14, 40) and self._last_fixing_date != today_str:
                    self._last_fixing_date = today_str
                    await self.reconcile_active_symbols(slot_label=f"{today_str} 14:40_fixing")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"Backfill scheduler loop error: {exc}")

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._queue = asyncio.Queue()
        self._worker_task = asyncio.create_task(self._worker_loop())
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        asyncio.create_task(self._recover_on_startup())

    async def stop(self) -> None:
        self._running = False
        for t in (self._scheduler_task, self._worker_task):
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._scheduler_task = None
        self._worker_task = None


kline_backfill = KlineBackfillService()
