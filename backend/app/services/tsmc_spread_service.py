import asyncio
import logging
import threading
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Optional

logger = logging.getLogger("tsmc_spread")

TW_TZ = timezone(timedelta(hours=8))
MAX_SERIES_POINTS = 1800
SERIES_SAMPLE_INTERVAL_SEC = 10


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def is_tsmc_spread_watch_window(now_dt: Optional[datetime] = None) -> bool:
    """日盤觀察時段：週一至週五 08:45 ~ 13:35（涵蓋開盤前、盤中、尾盤收斂）。"""
    dt = now_dt or datetime.now(TW_TZ)
    if dt.weekday() >= 5:
        return False
    t = dt.time()
    return dtime(8, 45) <= t <= dtime(13, 35)


class TsmcSpreadService:
    """追蹤台積電現貨 (2330) vs 台積電期貨 (CDFR1) 價差與領先/收斂訊號。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._task: Optional[asyncio.Task] = None
        self._running = False

        self.spot_code = "2330"
        self.futures_symbol = "CDFR1"
        self.futures_code: Optional[str] = None
        self.futures_name: str = "台積電期貨 近月"
        self.futures_delivery_date: Optional[str] = None
        self.futures_subscribed: bool = False
        self.dirty: bool = False

        self._session_date: Optional[str] = None

        # 現貨狀態
        self.spot_price: Optional[float] = None
        self.spot_prev_close: Optional[float] = None
        self.spot_open: Optional[float] = None
        self.spot_high: Optional[float] = None
        self.spot_low: Optional[float] = None
        self.spot_bid: Optional[float] = None
        self.spot_ask: Optional[float] = None
        self.spot_updated_at: Optional[str] = None

        # 期貨狀態
        self.futures_price: Optional[float] = None
        self.futures_prev_close: Optional[float] = None
        self.futures_open: Optional[float] = None
        self.futures_high: Optional[float] = None
        self.futures_low: Optional[float] = None
        self.futures_bid: Optional[float] = None
        self.futures_ask: Optional[float] = None
        self.futures_updated_at: Optional[str] = None

        # 盤中創高/創低領先追蹤
        self._day_spot_high: Optional[float] = None
        self._day_spot_low: Optional[float] = None
        self._day_futures_high: Optional[float] = None
        self._day_futures_low: Optional[float] = None
        self._spot_high_ts: Optional[float] = None
        self._spot_low_ts: Optional[float] = None
        self._futures_high_ts: Optional[float] = None
        self._futures_low_ts: Optional[float] = None
        self._high_lead: str = "NONE"  # NONE | FUTURES | SPOT
        self._low_lead: str = "NONE"   # NONE | FUTURES | SPOT

        # 走勢序列
        self._series: list[dict[str, Any]] = []
        self._last_sample_epoch: float = 0.0
        self._backfilled_date: Optional[str] = None

    def _reset_if_new_day(self, now_dt: datetime) -> None:
        today_str = now_dt.strftime("%Y-%m-%d")
        if self._session_date != today_str:
            prev_session = self._session_date
            self._session_date = today_str
            # 只有從前一個交易日跨日過來時，才把前日收盤價保留為昨收，並清空今日盤中價位與高低點
            if prev_session is not None:
                if self.spot_price is not None and self.spot_price > 0:
                    self.spot_prev_close = self.spot_price
                self.spot_price = None
                self.spot_open = None
                self.spot_high = None
                self.spot_low = None
                self.spot_bid = None
                self.spot_ask = None
                self.spot_updated_at = None

                if self.futures_price is not None and self.futures_price > 0:
                    self.futures_prev_close = self.futures_price
                self.futures_price = None
                self.futures_open = None
                self.futures_high = None
                self.futures_low = None
                self.futures_bid = None
                self.futures_ask = None
                self.futures_updated_at = None

            self._day_spot_high = None
            self._day_spot_low = None
            self._day_futures_high = None
            self._day_futures_low = None
            self._spot_high_ts = None
            self._spot_low_ts = None
            self._futures_high_ts = None
            self._futures_low_ts = None
            self._high_lead = "NONE"
            self._low_lead = "NONE"
            self._series.clear()
            self._last_sample_epoch = 0.0
            self._backfilled_date = None

    def needs_day_backfill(self, now_dt: Optional[datetime] = None) -> bool:
        dt = now_dt or datetime.now(TW_TZ)
        # 08:45 ~ 09:00 開盤前時段保持今日空白起跑，不混入昨日走勢
        if dt.weekday() < 5 and dtime(8, 45) <= dt.time() < dtime(9, 0):
            return False
        today_str = dt.strftime("%Y-%m-%d")
        with self._lock:
            return self._backfilled_date != today_str and len(self._series) < 5

    def apply_backfilled_series(self, points: list[dict[str, Any]], session_date: str) -> None:
        if not points:
            return
        with self._lock:
            last_kb_ts = points[-1]["ts"]
            live_tail = [p for p in self._series if p["ts"] > last_kb_ts]
            merged = points + live_tail
            if len(merged) > MAX_SERIES_POINTS:
                merged = merged[-MAX_SERIES_POINTS:]
            self._series = merged
            self._last_sample_epoch = merged[-1]["ts"]
            self._backfilled_date = session_date
            self.dirty = True

    def set_futures_contract_meta(
        self,
        code: Optional[str],
        name: Optional[str] = None,
        delivery_date: Optional[str] = None,
    ) -> None:
        with self._lock:
            self.futures_code = code
            if name:
                self.futures_name = name
            if delivery_date:
                self.futures_delivery_date = delivery_date

    def matches_futures_code(self, code: Optional[str]) -> bool:
        if not code:
            return False
        with self._lock:
            return (
                code == self.futures_symbol
                or (self.futures_code is not None and code == self.futures_code)
                or code.startswith("CDF")
            )

    def on_spot_update(
        self,
        price: Optional[float] = None,
        prev_close: Optional[float] = None,
        open_price: Optional[float] = None,
        high: Optional[float] = None,
        low: Optional[float] = None,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        now_dt: Optional[datetime] = None,
    ) -> None:
        dt = now_dt or datetime.now(TW_TZ)
        epoch = dt.timestamp()
        with self._lock:
            self._reset_if_new_day(dt)
            changed = False
            if price is not None and price > 0:
                if self.spot_price != price:
                    changed = True
                self.spot_price = round(price, 2)
            if prev_close is not None and prev_close > 0:
                self.spot_prev_close = round(prev_close, 2)
            if open_price is not None and open_price > 0:
                self.spot_open = round(open_price, 2)
            if high is not None and high > 0:
                self.spot_high = round(high, 2)
            if low is not None and low > 0:
                self.spot_low = round(low, 2)
            if bid is not None and bid > 0:
                self.spot_bid = round(bid, 2)
            if ask is not None and ask > 0:
                self.spot_ask = round(ask, 2)
            self.spot_updated_at = dt.isoformat()

            # 盤中創高/創低追蹤 (09:00 ~ 13:25)
            if dtime(9, 0) <= dt.time() <= dtime(13, 25) and self.spot_price is not None:
                p = self.spot_price
                if self._day_spot_high is None or p > self._day_spot_high:
                    self._day_spot_high = p
                    self._spot_high_ts = epoch
                    if self._high_lead == "FUTURES":
                        self._high_lead = "NONE"
                    else:
                        self._high_lead = "SPOT"
                if self._day_spot_low is None or p < self._day_spot_low:
                    self._day_spot_low = p
                    self._spot_low_ts = epoch
                    if self._low_lead == "FUTURES":
                        self._low_lead = "NONE"
                    else:
                        self._low_lead = "SPOT"

            self._maybe_append_series(dt)
            if changed:
                self.dirty = True

    def on_futures_update(
        self,
        price: Optional[float] = None,
        prev_close: Optional[float] = None,
        open_price: Optional[float] = None,
        high: Optional[float] = None,
        low: Optional[float] = None,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        now_dt: Optional[datetime] = None,
    ) -> None:
        dt = now_dt or datetime.now(TW_TZ)
        epoch = dt.timestamp()
        with self._lock:
            self._reset_if_new_day(dt)
            changed = False
            if price is not None and price > 0:
                if self.futures_price != price:
                    changed = True
                self.futures_price = round(price, 2)
            if prev_close is not None and prev_close > 0:
                self.futures_prev_close = round(prev_close, 2)
            if open_price is not None and open_price > 0:
                self.futures_open = round(open_price, 2)
            if high is not None and high > 0:
                self.futures_high = round(high, 2)
            if low is not None and low > 0:
                self.futures_low = round(low, 2)
            if bid is not None and bid > 0:
                self.futures_bid = round(bid, 2)
            if ask is not None and ask > 0:
                self.futures_ask = round(ask, 2)
            self.futures_updated_at = dt.isoformat()

            if dtime(9, 0) <= dt.time() <= dtime(13, 25) and self.futures_price is not None:
                p = self.futures_price
                if self._day_futures_high is None or p > self._day_futures_high:
                    self._day_futures_high = p
                    self._futures_high_ts = epoch
                    if self._high_lead == "SPOT":
                        self._high_lead = "NONE"
                    else:
                        self._high_lead = "FUTURES"
                if self._day_futures_low is None or p < self._day_futures_low:
                    self._day_futures_low = p
                    self._futures_low_ts = epoch
                    if self._low_lead == "SPOT":
                        self._low_lead = "NONE"
                    else:
                        self._low_lead = "FUTURES"

            self._maybe_append_series(dt)
            if changed:
                self.dirty = True

    def _maybe_append_series(self, dt: datetime, force: bool = False) -> None:
        # 雙線走勢圖僅記錄週一至週五日盤 (08:45~13:35)，避免盤後/夜盤單點拉歪時間軸
        if not is_tsmc_spread_watch_window(dt):
            return
        if self.futures_price is None:
            return
        t = dt.time()
        spot_ref = self.spot_prev_close if (dtime(8, 45) <= t < dtime(9, 0)) else self.spot_price
        if spot_ref is None or spot_ref <= 0:
            return

        epoch = dt.timestamp()
        if not force and (epoch - self._last_sample_epoch) < SERIES_SAMPLE_INTERVAL_SEC:
            # 更新最後一個點的即時值，維持圖表最右側平滑
            if self._series:
                spread_val = round(self.futures_price - spot_ref, 2)
                self._series[-1]["spot"] = spot_ref
                self._series[-1]["futures"] = self.futures_price
                self._series[-1]["spread"] = spread_val
            return

        self._last_sample_epoch = epoch
        spread_val = round(self.futures_price - spot_ref, 2)
        self._series.append({
            "ts": int(epoch),
            "time": dt.strftime("%H:%M:%S"),
            "spot": spot_ref,
            "futures": self.futures_price,
            "spread": spread_val,
        })
        if len(self._series) > MAX_SERIES_POINTS:
            self._series = self._series[-MAX_SERIES_POINTS:]

    def _compute_recent_deltas(
        self,
        current_spread: Optional[float],
        current_futures: Optional[float],
        current_spot: Optional[float],
        now_epoch: float,
    ) -> tuple[Optional[float], Optional[float], Optional[float]]:
        """計算目前價差、期貨、現貨相對於過去 1~3 分鐘均值的變化量。"""
        if current_spread is None or len(self._series) < 2:
            return None, None, None
        window_pts = [
            pt
            for pt in self._series
            if 45 <= (now_epoch - pt["ts"]) <= 180
        ]
        if not window_pts:
            window_pts = self._series[: min(3, len(self._series) - 1)]
        if not window_pts:
            return None, None, None

        n = len(window_pts)
        base_spread = sum(pt["spread"] for pt in window_pts) / n
        s_delta = round(current_spread - base_spread, 2)

        f_delta = None
        if current_futures is not None:
            base_f = sum(pt["futures"] for pt in window_pts) / n
            f_delta = round(current_futures - base_f, 2)

        sp_delta = None
        if current_spot is not None:
            base_sp = sum(pt["spot"] for pt in window_pts) / n
            sp_delta = round(current_spot - base_sp, 2)

        return s_delta, f_delta, sp_delta

    def get_state(self, now_dt: Optional[datetime] = None) -> dict[str, Any]:
        dt = now_dt or datetime.now(TW_TZ)
        now_epoch = dt.timestamp()
        t = dt.time()

        with self._lock:
            is_weekday = dt.weekday() < 5
            if is_weekday and dtime(8, 45) <= t < dtime(9, 0):
                phase = "PRE_OPEN"
                phase_label = "開盤前 08:45–09:00 · 預告今日現貨開盤"
            elif is_weekday and dtime(9, 0) <= t < dtime(13, 20):
                phase = "INTRADAY"
                phase_label = "盤中 09:00–13:20 · 判斷現貨真漲／假漲"
            elif is_weekday and dtime(13, 20) <= t <= dtime(13, 30):
                phase = "LATE_SESSION"
                phase_label = "尾盤 13:20–13:30 · 收盤前方向確認"
            else:
                phase = "AFTER_HOURS"
                phase_label = "現貨收盤後 · 預告明日現貨開盤"

            spot_ref_used = self.spot_prev_close if phase == "PRE_OPEN" else self.spot_price
            if spot_ref_used is None:
                spot_ref_used = self.spot_prev_close or self.spot_price

            spread: Optional[float] = None
            spread_pct: Optional[float] = None
            if self.futures_price is not None and spot_ref_used is not None and spot_ref_used > 0:
                spread = round(self.futures_price - spot_ref_used, 2)
                spread_pct = round((spread / spot_ref_used) * 100, 3)

            spread_delta, futures_delta, spot_delta = self._compute_recent_deltas(
                spread, self.futures_price, spot_ref_used, now_epoch
            )
            countdown_sec: Optional[int] = None
            if phase == "LATE_SESSION":
                close_dt = dt.replace(hour=13, minute=30, second=0, microsecond=0)
                countdown_sec = max(0, int((close_dt - dt).total_seconds()))

            # 預設輸出欄位（以現貨投資人為主軸）
            formula_text = "等待報價數據中..."
            leader = "等待數據"
            leader_code = "WAIT"
            txf_direction = "尚無足夠報價進行判斷"
            do_not_do = "等待報價同步"
            watch_focus = "確認 2330 現貨與台積電期貨最新成交價"
            pill_badge = "待數據"
            signal_tone = "neutral"  # up | down | warn | neutral
            spread_trend = "SYNC"
            spread_trend_label = "同步"
            high_low_signal = "NONE"
            high_low_label = "尚無領先創高/創低訊號"
            convergence_reminder: Optional[str] = None

            if spread is not None and spot_ref_used is not None and self.futures_price is not None:
                if phase == "PRE_OPEN":
                    formula_text = f"期貨 {self.futures_price:.1f} − 昨收現貨 {spot_ref_used:.1f} = {spread:+.1f} ({spread_pct:+.2f}%)"
                    neutral_th = max(3.0, round(spot_ref_used * 0.002, 1))
                    if spread > neutral_th:
                        leader = f"預告今日現貨開高約 {self.futures_price:.1f}（{spread:+.1f} / {spread_pct:+.2f}%）"
                        leader_code = "FUTURES_BULL"
                        txf_direction = "期貨已先反映買氣，09:00 現貨高機率跳空開高"
                        do_not_do = "現貨開盤勿急著追高，避免開高後短線震盪洗盤"
                        watch_focus = "觀察 09:00 現貨開盤後買盤是否延續，回測有守再考慮"
                        pill_badge = f"估開高 {spread:+.0f}元"
                        signal_tone = "up"
                    elif spread < -neutral_th:
                        leader = f"預告今日現貨開低約 {self.futures_price:.1f}（{spread:+.1f} / {spread_pct:+.2f}%）"
                        leader_code = "FUTURES_BEAR"
                        txf_direction = "期貨已先反映賣壓，09:00 現貨高機率跳空開低"
                        do_not_do = "現貨開盤勿恐慌殺低，先看開低後是否有承接買盤"
                        watch_focus = "觀察 09:00 開低後現貨賣壓是否消化、或期貨止跌回穩"
                        pill_badge = f"估開低 {spread:+.0f}元"
                        signal_tone = "down"
                    else:
                        leader = f"預告今日現貨平盤附近開出（約 {self.futures_price:.1f}）"
                        leader_code = "NEUTRAL"
                        txf_direction = "期貨與昨收現貨價差極小，今日現貨大概平開"
                        do_not_do = "開盤前無特殊方向訊號，勿憑雜訊預先搶買賣"
                        watch_focus = "靜待 09:00 現貨開盤後，看期貨是否率先帶量表態"
                        pill_badge = "估平開"
                        signal_tone = "neutral"

                elif phase == "INTRADAY":
                    formula_text = f"期貨 {self.futures_price:.1f} − 現貨 {spot_ref_used:.1f} = {spread:+.1f} ({spread_pct:+.2f}%)"
                    deadband = 0.5
                    if spread_delta is not None and spread_delta > deadband:
                        spread_trend = "WIDENING"
                        spread_trend_label = f"價差擴大 ({spread_delta:+.1f})"
                    elif spread_delta is not None and spread_delta < -deadband:
                        spread_trend = "NARROWING"
                        spread_trend_label = f"價差縮小 ({spread_delta:+.1f})"
                    else:
                        spread_trend = "SYNC"
                        spread_trend_label = "價差同步"

                    # 檢查創高/創低領先（3 分鐘內未跟上才有效；若同時存在則以最新發生者優先）
                    high_fresh = self._high_lead == "FUTURES" and self._futures_high_ts is not None and (now_epoch - self._futures_high_ts) <= 180
                    low_fresh = self._low_lead == "SPOT" and self._spot_low_ts is not None and (now_epoch - self._spot_low_ts) <= 180

                    prefer_low = low_fresh and (
                        not high_fresh
                        or (self._spot_low_ts or 0.0) >= (self._futures_high_ts or 0.0)
                    )

                    if prefer_low:
                        high_low_signal = "SPOT_NEW_LOW"
                        high_low_label = "現貨先破低，期貨尚未跟跌"
                        leader = "現貨真弱警訊（現貨賣壓領先轉弱）"
                        leader_code = "SPOT"
                        txf_direction = "現貨先創新低代表實質賣壓出籠，期貨恐補跌、現貨續弱風險高"
                        do_not_do = "現貨不要急著抄底接刀，等期現同步止跌再看"
                        watch_focus = "觀察期貨是否補跌收斂，以及現貨低點能否止穩"
                        pill_badge = "現貨轉弱↘"
                        signal_tone = "down"
                    elif high_fresh:
                        high_low_signal = "FUTURES_NEW_HIGH"
                        high_low_label = "期貨先創新高，現貨尚未過高"
                        leader = "真漲訊號（期貨先創高，現貨有望跟上）"
                        leader_code = "FUTURES"
                        txf_direction = "期貨買盤先行突破，現貨這波上漲有底氣、補漲機率高"
                        do_not_do = "持有現貨勿被小震盪洗掉，也不要逆勢看空"
                        watch_focus = "緊盯 2330 現貨是否放量突破今日高點確認真漲"
                        pill_badge = "真漲撐腰↗"
                        signal_tone = "up"
                    elif spread_trend == "WIDENING":
                        is_falling_market = (
                            (futures_delta is not None and futures_delta < -0.5)
                            or (spot_delta is not None and spot_delta < -1.0)
                        )
                        if is_falling_market:
                            leader = "現貨急殺較重（現貨跌得比期貨快，紅柱擴大非真漲）"
                            leader_code = "SPOT_SELLOFF"
                            txf_direction = "兩條線都在往下跌，只是現貨殺得比較快導致價差擴大，並非多頭訊號"
                            do_not_do = "雖然底下出現紅柱，但大方向正在下跌，勿誤判為真漲而接刀"
                            watch_focus = "觀察現貨賣壓何時減緩止跌，以及期貨是否止穩不再破低"
                            pill_badge = "現貨急殺↘"
                            signal_tone = "down"
                        else:
                            leader = "偏向真漲（期貨往上帶頭拉開價差，撐住現貨）"
                            leader_code = "FUTURES"
                            txf_direction = "期貨與價格同步走高且期貨領先拉開，代表買盤偏多撐腰"
                            do_not_do = "偏多格局中勿輕易賣飛手中現貨"
                            watch_focus = "觀察現貨買盤是否跟進推升，確認不是期貨單邊空拉"
                            pill_badge = "真漲撐腰↗"
                            signal_tone = "up"
                    elif spread_trend == "NARROWING":
                        if futures_delta is not None and futures_delta < -0.5 and (spot_delta is None or spot_delta <= 0):
                            leader = "期貨補跌貼近現貨（短線偏弱整理）"
                            leader_code = "FUTURES_CATCHDOWN"
                            txf_direction = "期貨正在往下修正貼近現貨，短線買氣偏弱"
                            do_not_do = "現貨先觀望，勿急著在修正段追買"
                            watch_focus = "觀察期貨回落後是否止穩，或現貨能否守住平盤/支撐"
                            pill_badge = "期貨補跌↘"
                            signal_tone = "down"
                        else:
                            leader = "留意假漲／動能鈍化（現貨漲但期貨未跟上）"
                            leader_code = "SPOT"
                            txf_direction = "現貨往上推但價差縮小，代表期貨不願追價，慎防拉現貨出貨"
                            do_not_do = "現貨勿在這時候過度追高，留意短線拉回風險"
                            watch_focus = "觀察期貨是否重新轉強放大價差，若持續收斂則保守看待"
                            pill_badge = "留意假漲⚠"
                            signal_tone = "warn"
                    else:
                        leader = "期現同步（現貨走勢真實反映盤面，無背離）"
                        leader_code = "SYNC"
                        txf_direction = "期貨與現貨步伐一致，目前沒有「假漲」或「搶跑」的背離訊號"
                        do_not_do = "沒有背離訊號時，照現貨原本趨勢與技術面持有即可"
                        watch_focus = "等待期貨是否先拉開價差（真漲）或現貨漲但期貨不動（假漲）"
                        pill_badge = "期現同步"
                        signal_tone = "neutral"

                elif phase == "LATE_SESSION":
                    formula_text = f"期貨 {self.futures_price:.1f} − 現貨 {spot_ref_used:.1f} = {spread:+.1f} ({spread_pct:+.2f}%)"
                    convergence_reminder = "13:30 收盤時，期貨通常會收斂向現貨；若期現仍偏離過大，最後 10 分鐘現貨易出現補漲或壓盤撮合"
                    neutral_th = max(2.0, round(spot_ref_used * 0.0015, 1))
                    if spread > neutral_th:
                        leader = "尾盤期貨仍高於現貨（留意現貨補漲或期貨壓回）"
                        leader_code = "CONVERGE_DOWN"
                        txf_direction = "期貨高掛代表尾盤偏多氣氛仍在，但 13:30 前期貨也可能往下收斂"
                        do_not_do = "尾盤最後 10 分鐘勿在現貨高點盲目追買"
                        watch_focus = "觀察 13:25–13:30 現貨最後一盤撮合是否拉高向期貨靠攏"
                        pill_badge = "尾盤偏多盯緊"
                        signal_tone = "warn"
                    elif spread < -neutral_th:
                        leader = "尾盤期貨仍低於現貨（留意現貨尾盤壓回或期貨拉回）"
                        leader_code = "CONVERGE_UP"
                        txf_direction = "期貨低於現貨代表尾盤偏保守，留意現貨最後一盤是否受壓"
                        do_not_do = "尾盤勿急著搶進現貨，等最後一盤撮合或明日開盤"
                        watch_focus = "觀察 13:25–13:30 現貨最後一盤買賣力道"
                        pill_badge = "尾盤偏弱盯緊"
                        signal_tone = "warn"
                    else:
                        leader = "尾盤期現已收斂貼近（無異常訊號）"
                        leader_code = "CONVERGED"
                        txf_direction = "期貨與現貨價格一致，收盤可平穩觀察"
                        do_not_do = "尾盤沒有價差異常，按既定現貨部位規劃即可"
                        watch_focus = "收盤後可繼續對照夜盤期貨，預判明日現貨開盤方向"
                        pill_badge = "尾盤已收斂"
                        signal_tone = "neutral"

                else:
                    formula_text = f"最新期貨/夜盤 {self.futures_price:.1f} − 今日現貨收盤 {spot_ref_used:.1f} = {spread:+.1f} ({spread_pct:+.2f}%)"
                    neutral_th = max(3.0, round(spot_ref_used * 0.002, 1))
                    if spread > neutral_th:
                        leader = f"預告明日現貨開高約 {self.futures_price:.1f}（較今日收盤 {spread:+.1f} / {spread_pct:+.2f}%）"
                        leader_code = "NEXT_OPEN_UP"
                        txf_direction = "目前台積電期貨／夜盤高於今日現貨收盤，明日現貨開高機率大"
                        do_not_do = "實際仍受美股夜盤影響，勿過度提前鎖定單邊"
                        watch_focus = "明早 08:45 開盤前再確認最終期貨位置，評估開高幅度"
                        pill_badge = f"明估開高 {spread:+.0f}元"
                        signal_tone = "up"
                    elif spread < -neutral_th:
                        leader = f"預告明日現貨開低約 {self.futures_price:.1f}（較今日收盤 {spread:+.1f} / {spread_pct:+.2f}%）"
                        leader_code = "NEXT_OPEN_DOWN"
                        txf_direction = "目前台積電期貨／夜盤低於今日現貨收盤，明日現貨開低壓力較大"
                        do_not_do = "勿急著預設明日一定殺到底，留意夜盤後半段是否止穩"
                        watch_focus = "明早 08:45 開盤前再核對期貨最新價，確認實際開低幅度"
                        pill_badge = f"明估開低 {spread:+.0f}元"
                        signal_tone = "down"
                    else:
                        leader = f"預告明日現貨平盤附近開出（約 {self.futures_price:.1f}）"
                        leader_code = "NEXT_OPEN_FLAT"
                        txf_direction = "目前期貨／夜盤與今日現貨收盤接近，明日現貨暫看平開"
                        do_not_do = "暫無大幅跳空訊號，安心休息即可"
                        watch_focus = "明早 08:45 開盤前再確認最新期貨與現貨昨收價差"
                        pill_badge = "明估平開"
                        signal_tone = "neutral"

            return {
                "phase": phase,
                "phaseLabel": phase_label,
                "isWatchWindow": is_tsmc_spread_watch_window(dt),
                "futuresSubscribed": self.futures_subscribed,
                "countdownSeconds": countdown_sec,
                "spot": {
                    "code": self.spot_code,
                    "name": "台積電現貨",
                    "price": self.spot_price,
                    "prevClose": self.spot_prev_close,
                    "open": self.spot_open,
                    "high": self.spot_high,
                    "low": self.spot_low,
                    "bid": self.spot_bid,
                    "ask": self.spot_ask,
                    "updatedAt": self.spot_updated_at,
                },
                "futures": {
                    "symbol": self.futures_symbol,
                    "code": self.futures_code,
                    "name": self.futures_name,
                    "deliveryDate": self.futures_delivery_date,
                    "price": self.futures_price,
                    "prevClose": self.futures_prev_close,
                    "open": self.futures_open,
                    "high": self.futures_high,
                    "low": self.futures_low,
                    "bid": self.futures_bid,
                    "ask": self.futures_ask,
                    "updatedAt": self.futures_updated_at,
                },
                "spread": spread,
                "spreadPercent": spread_pct,
                "spreadDelta": spread_delta,
                "spreadTrend": spread_trend,
                "spreadTrendLabel": spread_trend_label,
                "highLowSignal": high_low_signal,
                "highLowLabel": high_low_label,
                "formulaText": formula_text,
                "leader": leader,
                "leaderCode": leader_code,
                "txfDirection": txf_direction,
                "doNotDo": do_not_do,
                "watchFocus": watch_focus,
                "convergenceReminder": convergence_reminder,
                "pillBadge": pill_badge,
                "signalTone": signal_tone,
                "series": list(self._series),
                "generatedAt": dt.isoformat(),
            }

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("TsmcSpreadService started.")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("TsmcSpreadService stopped.")

    async def _loop(self) -> None:
        # 啟動後稍待 Shioaji 登入完成再抓一次初始快照
        await asyncio.sleep(3.0)
        await self.refresh_from_broker(ensure_subscription=is_tsmc_spread_watch_window())

        while self._running:
            try:
                await asyncio.sleep(15.0)
                from backend.app.services.shioaji_adapter import shioaji_adapter

                if not shioaji_adapter.is_connected:
                    continue

                in_window = is_tsmc_spread_watch_window()
                if in_window and not self.futures_subscribed:
                    await asyncio.to_thread(shioaji_adapter.sync_tsmc_spread_subscription, True)
                    await self.refresh_from_broker(ensure_subscription=True)
                elif not in_window and self.futures_subscribed:
                    # 收盤後自動退訂期貨，避免夜盤消耗 API 流量額度
                    await asyncio.to_thread(shioaji_adapter.sync_tsmc_spread_subscription, False)
                elif in_window:
                    # 盤中定期補同步一次 2330 snapshot 以確保參考價/高低價一致
                    with self._lock:
                        if self.spot_price is None or self.futures_price is None:
                            need_snap = True
                        else:
                            need_snap = False
                    if need_snap:
                        await self.refresh_from_broker(ensure_subscription=True)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"TsmcSpreadService loop error: {e}")

    async def refresh_from_broker(self, ensure_subscription: Optional[bool] = None) -> dict[str, Any]:
        from backend.app.services.shioaji_adapter import shioaji_adapter

        if ensure_subscription is None:
            ensure_subscription = is_tsmc_spread_watch_window()

        await asyncio.to_thread(shioaji_adapter.refresh_tsmc_spread_snapshot, ensure_subscription)
        return self.get_state()


tsmc_spread_service = TsmcSpreadService()
