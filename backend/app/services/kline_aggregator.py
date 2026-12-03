"""In-memory hot K-line aggregator (1D + 60m) with RLock & model_copy safety."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from backend.app.repositories.kline_db import canonicalize_kline_code
from backend.app.services.market_calendar_service import is_chart_live_window

TZ_TW = timezone(timedelta(hours=8))
VALID_HOURS = ("09:00", "10:00", "11:00", "12:00", "13:00")


class LiveBar(BaseModel):
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class SymbolLiveState(BaseModel):
    code: str
    trade_date: str
    is_index: bool = False
    daily_bar: Optional[LiveBar] = None
    hourly_bars: dict[str, LiveBar] = Field(default_factory=dict)
    current_hour: Optional[str] = None
    prev_hour_cum_vol: float = 0.0
    last_seen_total_volume: Optional[float] = None


def _now_tw() -> datetime:
    return datetime.now(TZ_TW)


def _to_tw_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(TZ_TW).replace(tzinfo=None)
    return dt


def resolve_live_60m_hour(dt_tw: datetime) -> Optional[str]:
    """Map a Taipei-time quote timestamp to its 60m bucket ('09:00'..'13:00') or None."""
    hms = (dt_tw.hour, dt_tw.minute, dt_tw.second)
    if not ((9, 0, 0) <= hms <= (13, 35, 0)):
        return None
    if dt_tw.hour >= 13:
        return "13:00"
    return f"{dt_tw.hour:02d}:00"


class KlineAggregator:
    """Thread-safe hot-layer aggregator for intraday 1D and 60m K-lines."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, SymbolLiveState] = {}

    def _get_or_create_state(self, canon_code: str, trade_date: str, is_index: bool) -> SymbolLiveState:
        state = self._cache.get(canon_code)
        if state is None or state.trade_date != trade_date:
            state = SymbolLiveState(code=canon_code, trade_date=trade_date, is_index=is_index)
            self._cache[canon_code] = state
        return state

    def _update_bars(
        self,
        state: SymbolLiveState,
        hour_key: str,
        price: float,
        cum_vol: float,
        precision: int = 2,
    ) -> None:
        bar_ts = f"{state.trade_date} {hour_key}"
        p = round(float(price), precision)

        # Daily bar
        if state.daily_bar is None:
            state.daily_bar = LiveBar(
                date=state.trade_date,
                open=p,
                high=p,
                low=p,
                close=p,
                volume=round(cum_vol, 4 if state.is_index else 2),
            )
        else:
            d = state.daily_bar
            d.high = max(d.high, p)
            d.low = min(d.low, p)
            d.close = p
            d.volume = round(cum_vol, 4 if state.is_index else 2)

        # Lazy-lock prev_hour_cum_vol when crossing into a new hour on first actual trade
        if hour_key not in state.hourly_bars:
            if state.current_hour is not None and state.current_hour != hour_key:
                state.prev_hour_cum_vol = float(state.last_seen_total_volume or 0.0)
        state.current_hour = hour_key

        hour_vol = max(0.0, cum_vol - state.prev_hour_cum_vol)
        hour_vol_rounded = round(hour_vol, 4 if state.is_index else 2)

        if hour_key not in state.hourly_bars:
            state.hourly_bars[hour_key] = LiveBar(
                date=bar_ts,
                open=p,
                high=p,
                low=p,
                close=p,
                volume=hour_vol_rounded,
            )
        else:
            hb = state.hourly_bars[hour_key]
            hb.high = max(hb.high, p)
            hb.low = min(hb.low, p)
            hb.close = p
            hb.volume = hour_vol_rounded

        state.last_seen_total_volume = cum_vol

    def on_stock_quote(
        self,
        code: str,
        price: Optional[float],
        total_volume: Optional[float],
        *,
        quote_dt: Optional[datetime] = None,
        simtrade: int = 0,
    ) -> bool:
        """Process a QuoteSTKv1 tick. Returns True if hot cache was updated."""
        if simtrade != 0 or price is None or price <= 0 or total_volume is None or total_volume <= 0:
            return False

        dt_aware = quote_dt if quote_dt is not None else _now_tw()
        if dt_aware.tzinfo is None:
            dt_aware = dt_aware.replace(tzinfo=TZ_TW)
        else:
            dt_aware = dt_aware.astimezone(TZ_TW)

        if not is_chart_live_window(dt_aware):
            return False

        dt_naive = dt_aware.replace(tzinfo=None)
        hour_key = resolve_live_60m_hour(dt_naive)
        if hour_key is None:
            return False

        canon_code = canonicalize_kline_code(code)
        trade_date = dt_naive.strftime("%Y-%m-%d")
        cum_vol = float(total_volume)

        with self._lock:
            state = self._get_or_create_state(canon_code, trade_date, is_index=False)
            if state.last_seen_total_volume is not None and cum_vol <= state.last_seen_total_volume:
                return False
            self._update_bars(state, hour_key, float(price), cum_vol, precision=2)
            return True

    def on_index_quote(
        self,
        code: str,
        price: Optional[float],
        total_amount_yuan: Optional[float],
        *,
        quote_dt: Optional[datetime],
        now_tw: Optional[datetime] = None,
    ) -> bool:
        """Process a QuoteIdxV1 tick with deterministic yuan->億元 conversion & datetime validation."""
        if price is None or price <= 0 or total_amount_yuan is None or total_amount_yuan <= 0 or quote_dt is None:
            return False

        ref_now = now_tw if now_tw is not None else _now_tw()
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=TZ_TW)
        else:
            ref_now = ref_now.astimezone(TZ_TW)

        if not is_chart_live_window(ref_now):
            return False

        q_aware = quote_dt.replace(tzinfo=TZ_TW) if quote_dt.tzinfo is None else quote_dt.astimezone(TZ_TW)
        today_str = ref_now.strftime("%Y-%m-%d")
        if q_aware.strftime("%Y-%m-%d") != today_str:
            return False

        q_naive = q_aware.replace(tzinfo=None)
        hour_key = resolve_live_60m_hour(q_naive)
        if hour_key is None:
            return False

        canon_code = canonicalize_kline_code(code)
        cum_yi = round(float(total_amount_yuan) / 100_000_000.0, 4)
        if cum_yi <= 0:
            return False

        with self._lock:
            state = self._get_or_create_state(canon_code, today_str, is_index=True)
            if state.last_seen_total_volume is not None and cum_yi <= state.last_seen_total_volume:
                return False
            self._update_bars(state, hour_key, float(price), cum_yi, precision=2)
            return True

    def reconcile_from_kbars(
        self,
        code: str,
        trade_date: str,
        daily_bar: Optional[dict[str, Any]],
        hourly_bars: list[dict[str, Any]],
        *,
        is_index: bool = False,
        current_hour: Optional[str] = None,
    ) -> None:
        """Overwrite closed hourly bars from api.kbars and recompute prev_hour_cum_vol."""
        canon_code = canonicalize_kline_code(code)
        with self._lock:
            state = self._get_or_create_state(canon_code, trade_date, is_index=is_index)
            if daily_bar is not None:
                state.daily_bar = LiveBar(
                    date=trade_date,
                    open=float(daily_bar["open"]),
                    high=float(daily_bar["high"]),
                    low=float(daily_bar["low"]),
                    close=float(daily_bar["close"]),
                    volume=float(daily_bar["volume"]),
                )
            for hb in hourly_bars:
                ts = str(hb.get("bar_ts") or hb.get("date") or "")
                if len(ts) != 16 or not ts.startswith(trade_date):
                    continue
                hk = ts[11:16]
                if hk not in VALID_HOURS:
                    continue
                if current_hour is not None and hk >= current_hour:
                    continue
                state.hourly_bars[hk] = LiveBar(
                    date=ts,
                    open=float(hb["open"]),
                    high=float(hb["high"]),
                    low=float(hb["low"]),
                    close=float(hb["close"]),
                    volume=float(hb["volume"]),
                )
            closed_sum = sum(
                b.volume for hk, b in state.hourly_bars.items()
                if current_hour is None or hk < current_hour
            )
            state.prev_hour_cum_vol = round(closed_sum, 4 if is_index else 2)
            if current_hour is not None:
                state.current_hour = current_hour

    def seed_from_kbars(
        self,
        code: str,
        trade_date: str,
        daily_bar: Optional[dict[str, Any]],
        hourly_bars: list[dict[str, Any]],
        *,
        is_index: bool = False,
        last_total_vol: Optional[float] = None,
        current_hour: Optional[str] = None,
    ) -> None:
        """Seed hot cache on mid-day restart so subsequent quotes don't double-count morning volume."""
        canon_code = canonicalize_kline_code(code)
        with self._lock:
            state = SymbolLiveState(code=canon_code, trade_date=trade_date, is_index=is_index)
            if daily_bar is not None:
                state.daily_bar = LiveBar(
                    date=trade_date,
                    open=float(daily_bar["open"]),
                    high=float(daily_bar["high"]),
                    low=float(daily_bar["low"]),
                    close=float(daily_bar["close"]),
                    volume=float(daily_bar["volume"]),
                )
            for hb in hourly_bars:
                ts = str(hb.get("bar_ts") or hb.get("date") or "")
                if len(ts) != 16 or not ts.startswith(trade_date):
                    continue
                hk = ts[11:16]
                if hk not in VALID_HOURS:
                    continue
                state.hourly_bars[hk] = LiveBar(
                    date=ts,
                    open=float(hb["open"]),
                    high=float(hb["high"]),
                    low=float(hb["low"]),
                    close=float(hb["close"]),
                    volume=float(hb["volume"]),
                )
            closed_sum = sum(
                b.volume for hk, b in state.hourly_bars.items()
                if current_hour is None or hk < current_hour
            )
            state.prev_hour_cum_vol = round(closed_sum, 4 if is_index else 2)
            state.current_hour = current_hour or (max(state.hourly_bars.keys()) if state.hourly_bars else None)
            if last_total_vol is not None:
                state.last_seen_total_volume = float(last_total_vol)
            elif state.daily_bar is not None:
                state.last_seen_total_volume = state.daily_bar.volume
            else:
                state.last_seen_total_volume = state.prev_hour_cum_vol
            self._cache[canon_code] = state

    def get_hot_bars(
        self,
        code: str,
        trade_date: Optional[str] = None,
    ) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        """Return deep-copied (daily_bar, hourly_bars_sorted) for a symbol."""
        canon_code = canonicalize_kline_code(code)
        with self._lock:
            state = self._cache.get(canon_code)
            if state is None:
                return None, []
            if trade_date is not None and state.trade_date != trade_date:
                return None, []
            copied = state.model_copy(deep=True)
            daily = copied.daily_bar.model_dump() if copied.daily_bar else None
            hourly = [copied.hourly_bars[hk].model_dump() for hk in sorted(copied.hourly_bars.keys())]
            return daily, hourly

    def get_snapshot_for_archive(self, trade_date: str) -> dict[str, tuple[Optional[dict[str, Any]], list[dict[str, Any]]]]:
        """Return deep copies of all cached symbols matching trade_date for 13:45 archiving."""
        with self._lock:
            out: dict[str, tuple[Optional[dict[str, Any]], list[dict[str, Any]]]] = {}
            for code, state in self._cache.items():
                if state.trade_date != trade_date:
                    continue
                copied = state.model_copy(deep=True)
                daily = copied.daily_bar.model_dump() if copied.daily_bar else None
                hourly = [copied.hourly_bars[hk].model_dump() for hk in sorted(copied.hourly_bars.keys())]
                out[code] = (daily, hourly)
            return out

    def clear_trade_date(self, trade_date: Optional[str] = None) -> int:
        """Delete hot-cache entries matching trade_date (or all entries if trade_date is None)."""
        with self._lock:
            if trade_date is None:
                cnt = len(self._cache)
                self._cache.clear()
                return cnt
            to_delete = [c for c, st in self._cache.items() if st.trade_date == trade_date]
            for c in to_delete:
                del self._cache[c]
            return len(to_delete)


kline_aggregator = KlineAggregator()
