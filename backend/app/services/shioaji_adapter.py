import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
import functools
import itertools
import logging
import os
from pathlib import Path
import queue
import random
import re
import threading
import urllib.request
import json
import time
from datetime import datetime, date, timezone, timedelta, time as dtime
from typing import Optional, Any
import shioaji as sj
from backend.app.settings import settings
from backend.app.services.quote_store import quote_store
from backend.app.domain.models import InstrumentSearchResult
from backend.app.repositories.db import _LoopBoundLock
from backend.app.repositories.kline_db import canonicalize_kline_code
from backend.app.services.kline_aggregator import kline_aggregator

from backend.app.services.market_calendar_service import (
    evaluate_tw_market_status,
    check_twse_emergency_closure,
    get_tw_annual_holidays,
    is_chart_live_window,
)

logger = logging.getLogger("shioaji_adapter")

def is_taiwan_market_open() -> bool:
    """判斷台股現貨盤中交易時段 (結合證交所天然災害、颱風假、國定假日與盤中時段)"""
    return evaluate_tw_market_status().get("isOpen", False)

def is_taiwan_trial_matching() -> bool:
    """判斷目前是否處於台股試撮時段 (若休市則非試撮；開盤日 08:30~09:00 或 13:25~13:30)"""
    # 檢查今日是否為國定假日或重大天然災害休市
    is_closed, _, _ = check_twse_emergency_closure()
    if is_closed:
        return False
    tz_tw = timezone(timedelta(hours=8))
    now_tw = datetime.now(tz_tw)
    today_str = now_tw.strftime("%Y-%m-%d")
    holidays = get_tw_annual_holidays()
    if today_str in holidays:
        return False
    if now_tw.weekday() >= 5:
        return False
    t = now_tw.time()
    # 08:30 ~ 09:00 開盤前試撮
    if dtime(8, 30) <= t < dtime(9, 0):
        return True
    # 13:25 ~ 13:30 收盤前試撮
    if dtime(13, 25) <= t < dtime(13, 30):
        return True
    return False

def is_taiwan_trading_or_trial_day_hours() -> bool:
    """判斷是否處於台股營業日之交易或試撮時段 (週一至週五 08:30 ~ 13:35，非休市日)"""
    is_closed, _, _ = check_twse_emergency_closure()
    if is_closed:
        return False
    tz_tw = timezone(timedelta(hours=8))
    now_tw = datetime.now(tz_tw)
    today_str = now_tw.strftime("%Y-%m-%d")
    holidays = get_tw_annual_holidays()
    if today_str in holidays:
        return False
    if now_tw.weekday() >= 5:
        return False
    current_minutes = now_tw.hour * 60 + now_tw.minute
    return (8 * 60 + 30) <= current_minutes <= (13 * 60 + 35)

def parse_roc_date(d_str: str) -> str:
    m = re.search(r'(\d{2,3})[/\-.]?(\d{2})[/\-.]?(\d{2})', d_str)
    if m:
        _, mm, dd = m.groups()
        return f"{mm}/{dd}"
    return d_str

def parse_roc_to_date(d_str: str) -> Optional[date]:
    m = re.search(r'(\d{2,3})[/\-.]?(\d{2})[/\-.]?(\d{2})', d_str)
    if m:
        yy, mm, dd = m.groups()
        year = int(yy) + 1911
        return date(year, int(mm), int(dd))
    return None

def fetch_disposition_periods() -> dict[str, dict[str, Any]]:
    """向 TWSE (上市) 與 TPEx (上櫃) 官方公開 Open API 撈取公告之處置起訖日期表與處置等級"""
    results: dict[str, dict[str, Any]] = {}
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}

    # 1. TWSE 上市處置資訊
    try:
        url = 'https://openapi.twse.com.tw/v1/announcement/punish'
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            for item in data:
                code = str(item.get('Code', '')).strip()
                period = str(item.get('DispositionPeriod', '')).strip()
                measures = str(item.get('DispositionMeasures', '')).strip()
                detail = str(item.get('Detail', '')).strip()

                parts = re.split(r'[～~～至\-]+', period)
                if len(parts) >= 2:
                    start_d = parse_roc_date(parts[0])
                    end_d = parse_roc_date(parts[1])
                    fmt = f"{start_d}~{end_d}"
                    # 檢查處置結束日期是否過期
                    end_obj = parse_roc_to_date(parts[1])
                    if end_obj and end_obj < date.today():
                        continue
                else:
                    fmt = period

                level = 1
                if '第二次' in measures or '第二' in measures or '20分' in detail or '二十分' in detail:
                    level = 2
                elif '第三次' in measures or '第三' in measures:
                    level = 3

                if code:
                    results[code] = {"period": fmt, "level": level}
    except Exception as e:
        logger.warning(f"Failed to fetch TWSE disposition info: {e}")

    # 2. TPEx 上櫃處置資訊
    try:
        url = 'https://www.tpex.org.tw/openapi/v1/tpex_disposal_information'
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            for item in data:
                code = str(item.get('SecuritiesCompanyCode', '')).strip()
                period = str(item.get('DispositionPeriod', '')).strip()
                cond = str(item.get('DisposalCondition', '')).strip()

                parts = re.split(r'[～~～至\-]+', period)
                if len(parts) >= 2:
                    start_d = parse_roc_date(parts[0])
                    end_d = parse_roc_date(parts[1])
                    fmt = f"{start_d}~{end_d}"
                    # 檢查處置結束日期是否過期
                    end_obj = parse_roc_to_date(parts[1])
                    if end_obj and end_obj < date.today():
                        continue
                else:
                    fmt = period

                level = 2 if ('曾發布處置' in cond or '20分' in cond or '二十分' in cond) else 1

                if code:
                    results[code] = {"period": fmt, "level": level}
    except Exception as e:
        logger.warning(f"Failed to fetch TPEx disposition info: {e}")

    return results

def fetch_closing_odd_lots() -> tuple[dict[str, float], Optional[str]]:
    """向 TWSE 與 TPEx 官方公開管道撈取盤中零股收盤成交價"""
    results: dict[str, float] = {}
    twse_date: Optional[str] = None
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}

    # 1. TWSE 上市盤中零股行情 (TWTC7U)
    try:
        url = 'https://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U?response=json'
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            twse_date = str(data.get('date', '')).strip() or None
            rows = data.get('data', [])
            for r in rows:
                if len(r) > 6:
                    code = str(r[0]).strip()
                    price_str = str(r[6]).replace(',', '').strip()
                    try:
                        p = float(price_str)
                        if p > 0:
                            results[code] = p
                    except (ValueError, TypeError):
                        pass
    except Exception as e:
        logger.warning(f"Failed to fetch TWSE odd lots: {e}")

    # 2. TPEx 上櫃盤中零股行情
    try:
        url = 'https://www.tpex.org.tw/openapi/v1/tpex_odd_stock'
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            for item in data:
                code = str(item.get('SecuritiesCompanyCode', '')).strip()
                price_str = str(item.get('Price', '')).replace(',', '').strip()
                try:
                    p = float(price_str)
                    if p > 0:
                        results[code] = p
                except (ValueError, TypeError):
                    pass
    except Exception as e:
        logger.warning(f"Failed to fetch TPEx odd lots: {e}")

    return results, twse_date

def safe_float(val) -> Optional[float]:
    if val is None or val == "" or val == "-":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None

def safe_int(val) -> Optional[int]:
    if val is None or val == "" or val == "-":
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None

def calc_position_net_pnl(code: str, price: float, qty: float, cost: float, initial_last: float = 0.0, initial_pnl: float = 0.0) -> float:
    """計算扣除賣出手續費與證券交易稅後之個股淨損益"""
    if initial_last > 0 and abs(price - initial_last) < 1e-4:
        return initial_pnl
    mv = price * qty
    # 證券交易稅: 債券ETF 0%, 股票型ETF 0.1%, 普通現股 0.3%
    if 'B' in code:
        tax = 0.0
    elif code.startswith('00'):
        tax = float(int(mv * 0.001))
    else:
        tax = float(int(mv * 0.003))
    # 賣出手續費: 0.1425%, 最低 1 元
    fee = max(1.0, float(int(mv * 0.001425)))
    net_mv = mv - tax - fee
    return round(net_mv - cost, 2)

def format_index_amount(raw_amount: Optional[float], unit: str = "yuan") -> tuple[Optional[float], Optional[str]]:
    """
    將大盤成交金額確定性轉換為 (以億為單位的浮點數, 格式化文字如 '3,842億')。
    廢除 <100億 數量級猜測分支，改依來源單位 ('yuan' | 'million' | 'yi') 確定性換算。
    """
    if raw_amount is None or raw_amount <= 0:
        return None, None
    val = float(raw_amount)
    if unit == "yuan":
        val_in_yi = val / 100_000_000.0
    elif unit == "million":
        val_in_yi = val / 100.0
    elif unit == "yi":
        val_in_yi = val
    else:
        raise ValueError(f"Unsupported index amount unit: {unit!r}")

    val_in_yi_rounded = round(val_in_yi, 2)
    text = f"{int(round(val_in_yi)):,}億"
    return val_in_yi_rounded, text


def parse_kbars_to_1d_and_60m(
    kbars: Any,
    *,
    is_index: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Single-pass aggregation of Shioaji api.kbars (1m right-labeled UTC wall-clock) into 1D & 60m bars.

    Bucketing rules:
    - ts_ns parsed as UTC wall-clock naive datetime (Taiwan local time).
    - < 09:00:00: discarded (pre-open trial matching).
    - == 09:00:00: clamped to '09:00' (never 08:00).
    - 09:00:01..13:00:00: (dt - 1s).replace(minute=0, second=0).
    - 13:00:01..13:35:00: clamped to '13:00' (includes 13:31-13:33 delayed close).
    - > 13:35:00 (including 14:30:00 Fixing): excluded from 60m bars; valid >=09:00 bars still aggregate into 1D.
    """
    ts_list = getattr(kbars, "ts", None) or []
    if not ts_list:
        return [], []

    opens = getattr(kbars, "Open", [])
    highs = getattr(kbars, "High", [])
    lows = getattr(kbars, "Low", [])
    closes = getattr(kbars, "Close", [])
    vols = getattr(kbars, "Volume", [])
    amts = getattr(kbars, "Amount", [])

    daily_buckets: dict[str, dict[str, Any]] = {}
    hourly_buckets: dict[str, dict[str, Any]] = {}

    for i, ts_ns in enumerate(ts_list):
        c = float(closes[i]) if i < len(closes) else 0.0
        if c <= 0:
            continue
        o = float(opens[i]) if i < len(opens) else c
        h = float(highs[i]) if i < len(highs) else c
        l = float(lows[i]) if i < len(lows) else c
        if is_index:
            raw_amt = float(amts[i]) if i < len(amts) else 0.0
            v = max(0.0, raw_amt / 100_000_000.0)
        else:
            raw_vol = float(vols[i]) if i < len(vols) else 0.0
            v = max(0.0, raw_vol)

        dt = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).replace(tzinfo=None)
        hms = (dt.hour, dt.minute, dt.second)
        if hms < (9, 0, 0):
            continue

        day_key = dt.strftime("%Y-%m-%d")
        if day_key not in daily_buckets:
            daily_buckets[day_key] = {
                "bar_date": day_key,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        else:
            db = daily_buckets[day_key]
            db["high"] = max(db["high"], h)
            db["low"] = min(db["low"], l)
            db["close"] = c
            db["volume"] += v

        # 60m bucketing: strictly 09:00:00..13:35:00
        if hms > (13, 35, 0):
            continue
        if hms == (9, 0, 0):
            bucket_dt = dt.replace(minute=0, second=0)
        elif hms <= (13, 0, 0):
            bucket_dt = (dt - timedelta(seconds=1)).replace(minute=0, second=0)
        else:
            bucket_dt = dt.replace(hour=13, minute=0, second=0)

        hour_key = bucket_dt.strftime("%Y-%m-%d %H:00")
        if hour_key not in hourly_buckets:
            hourly_buckets[hour_key] = {
                "bar_ts": hour_key,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        else:
            hb = hourly_buckets[hour_key]
            hb["high"] = max(hb["high"], h)
            hb["low"] = min(hb["low"], l)
            hb["close"] = c
            hb["volume"] += v

    vol_prec = 4 if is_index else 2
    daily_out = [
        {
            "bar_date": k,
            "open": round(b["open"], 2),
            "high": round(b["high"], 2),
            "low": round(b["low"], 2),
            "close": round(b["close"], 2),
            "volume": round(b["volume"], vol_prec),
        }
        for k, b in sorted(daily_buckets.items())
    ]
    hourly_out = [
        {
            "bar_ts": k,
            "open": round(b["open"], 2),
            "high": round(b["high"], 2),
            "low": round(b["low"], 2),
            "close": round(b["close"], 2),
            "volume": round(b["volume"], vol_prec),
        }
        for k, b in sorted(hourly_buckets.items())
    ]
    return daily_out, hourly_out


class PriorityBrokerScheduler:
    """Thread-safe PriorityQueue scheduler executing all Shioaji calls on a single worker thread."""

    def __init__(self) -> None:
        self._pq: queue.PriorityQueue[tuple[int, int, Optional[tuple[Any, ...]]]] = queue.PriorityQueue()
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._stopped = False
        self._high_prio_pending = 0
        self._thread = threading.Thread(
            target=self._worker_loop,
            name="shioaji_broker_priority",
            daemon=True,
        )
        self._thread.start()

    def _worker_loop(self) -> None:
        while True:
            prio, _, payload = self._pq.get()
            try:
                if payload is None:
                    break
                func, args, kwargs, fut = payload
                if prio <= 1:
                    with self._lock:
                        self._high_prio_pending = max(0, self._high_prio_pending - 1)
                if fut.set_running_or_notify_cancel():
                    try:
                        res = func(*args, **kwargs)
                        fut.set_result(res)
                    except Exception as exc:
                        fut.set_exception(exc)
            finally:
                self._pq.task_done()

    def has_high_priority_pending(self) -> bool:
        with self._lock:
            return self._high_prio_pending > 0

    def submit(self, func, *args, priority: int = 0, **kwargs) -> Future:
        with self._lock:
            if self._stopped:
                fut: Future = Future()
                fut.set_exception(RuntimeError("PriorityBrokerScheduler is stopped"))
                return fut
            if priority <= 1:
                self._high_prio_pending += 1
            fut = Future()
            seq = next(self._seq)
            self._pq.put((priority, seq, (func, args, kwargs, fut)))
            return fut

    async def async_submit(self, func, *args, priority: int = 0, **kwargs):
        fut = self.submit(func, *args, priority=priority, **kwargs)
        return await asyncio.wrap_future(fut)

    def stop(self, logout_fn=None, timeout: float = 10.0) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            if logout_fn is not None and self._thread.is_alive():
                fut: Future = Future()
                seq = next(self._seq)
                self._pq.put((0, seq, (logout_fn, (), {}, fut)))
            else:
                fut = None
            seq = next(self._seq)
            self._pq.put((999, seq, None))
        if fut is not None:
            try:
                fut.result(timeout=timeout)
            except Exception as e:
                logger.warning(f"Error during broker scheduler logout: {e}")
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

def get_market_order_cutoff(now: datetime) -> datetime:
    """
    計算委託單與成交單的自動保留截止時間。
    規則：
    1. 每個交易日（週一至週五）早上 08:25 開盤前自動清除前一交易日之成交單與歷史單。
    2. 盤中、盤後（15:00 收盤後）、夜間及週末假日皆完整保留該交易日之成交單供檢視複盤。
    """
    target_date = now.date()
    cutoff_minutes = 8 * 60 + 25
    current_minutes = now.hour * 60 + now.minute

    if now.weekday() == 5:  # 週六：保留週五交易日資料
        target_date = target_date - timedelta(days=1)
    elif now.weekday() == 6:  # 週日：保留週五交易日資料
        target_date = target_date - timedelta(days=2)
    elif current_minutes < cutoff_minutes:
        # 週一至週五 08:25 前：保留前一交易日資料
        if now.weekday() == 0:  # 週一 08:25 前保留週五資料
            target_date = target_date - timedelta(days=3)
        else:
            target_date = target_date - timedelta(days=1)
    # 若為週一至週五且已過 08:25，target_date 即為今天

    return datetime.combine(target_date, datetime.min.time()).replace(hour=8, minute=25, second=0, microsecond=0)


# Solace 報價連線主題上限控管 (永豐 Solace 硬上限 200，保留安全緩衝設為 195)
MAX_SOLACE_TOPICS = 195
INDEX_TOPICS = 2  # TSE (IX0001) 與 OTC (IX0043) 大盤指數

class ShioajiAdapter:
    def __init__(self):
        self.api: Optional[sj.Shioaji] = None
        self.is_connected = False
        self.is_logged_in = False
        self.last_quote_time: Optional[str] = None
        self.subscribed_codes: set[str] = set()
        self.streaming_quote_codes: set[str] = set()
        self.subscribed_odd_codes: set[str] = set()
        self.active_group_codes: set[str] = set()
        self.active_order_code: Optional[str] = None
        self.contracts_cache: dict[str, dict] = {}
        self.disposition_dates_cache: dict[str, dict[str, Any]] = {}
        self.market_indices: dict[str, dict[str, Any]] = {
            "TSE": {"code": "IX0001", "name": "加權指數", "price": 0.0, "change": 0.0, "changePercent": 0.0, "reference": None, "open": None, "high": None, "low": None, "volumeText": None, "volumeAmount": None, "points": [], "pointTimestamps": []},
            "OTC": {"code": "IX0043", "name": "櫃買指數", "price": 0.0, "change": 0.0, "changePercent": 0.0, "reference": None, "open": None, "high": None, "low": None, "volumeText": None, "volumeAmount": None, "points": [], "pointTimestamps": []},
            "TXF": {"code": "WTX&", "name": "台指近（全）", "price": 0.0, "change": 0.0, "changePercent": 0.0, "reference": None, "open": None, "high": None, "low": None, "volumeText": None, "volumeAmount": None, "points": [], "pointTimestamps": []},
        }
        self.indices_dirty = False
        self.stock_positions_detail: list[dict[str, Any]] = []
        self.cached_wealth_summary: dict[str, Any] = {
            "totalPnl": 0.0,
            "totalCost": 0.0,
            "totalMarketValue": 0.0,
            "returnPercent": 0.0,
        }
        self._mock_task: Optional[asyncio.Task] = None
        self._odd_lots_scheduler_task: Optional[asyncio.Task] = None
        self._morning_sync_scheduler_task: Optional[asyncio.Task] = None
        self._heartbeat_watchdog_task: Optional[asyncio.Task] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._last_odd_fetch_date: Optional[str] = None
        self._last_morning_sync_date: Optional[str] = None
        self._last_preopen_warmup_date: Optional[str] = None
        self._orders_cleared_at: Optional[datetime] = None
        self._cleared_order_ids: set[str] = set()
        self._notified_deal_keys: set[str] = set()
        self._known_deal_quantities: dict[str, int] = {}
        self._initialized_known_deals: bool = False
        self._last_reconnect_attempt_ts: float = 0.0
        self.stock_account: Any = None
        self.ca_activated: bool = False
        self._order_modified_prices: dict[str, float] = {}
        self._reconnect_lock = _LoopBoundLock()
        self._usage_lock = threading.Lock()
        self._usage_cache_ts: float = 0.0
        self._usage_cache_val: Optional[dict[str, Any]] = None
        # 專屬券商優先權排程器：單一背景執行緒嚴格序列化外部券商網路 I/O，確保 P0 交易/連線不被 kbars 阻塞
        self._scheduler = PriorityBrokerScheduler()
        self._broker_executor: Optional[ThreadPoolExecutor] = None

    async def run_in_broker_executor(self, func, *args, priority: int = 0, **kwargs):
        """保證所有外部券商 API 呼叫皆經 PriorityBrokerScheduler 序列化執行"""
        return await self._scheduler.async_submit(func, *args, priority=priority, **kwargs)

    async def _fetch_and_apply_closing_odd_lots(self) -> bool:
        """非同步向 TWSE / TPEx 抓取最新盤後零股行情並更新進 quote_store"""
        try:
            loop = asyncio.get_running_loop()
            odd_data, twse_date = await loop.run_in_executor(None, fetch_closing_odd_lots)
            if odd_data:
                quote_store.update_odd_lot_batch(odd_data)
                logger.info(f"Loaded {len(odd_data)} closing odd lot quotes (TWSE date: {twse_date}) into quote_store.")
                
                tz_tw = timezone(timedelta(hours=8))
                now_tw = datetime.now(tz_tw)
                today_tw = now_tw.strftime("%Y%m%d")
                if twse_date and twse_date == today_tw:
                    self._last_odd_fetch_date = now_tw.strftime("%Y-%m-%d")
                    logger.info(f"Successfully synchronized today's closing odd lots for {self._last_odd_fetch_date}.")
                return True
        except Exception as e:
            logger.warning(f"Error updating closing odd lots: {e}")
        return False

    async def _odd_lots_scheduler_loop(self):
        """盤後自動排程：營業日 13:35 後定期確保抓取今日最新盤後零股行情"""
        logger.info("Odd lots scheduler loop started.")
        while True:
            try:
                await asyncio.sleep(60.0)
                tz_tw = timezone(timedelta(hours=8))
                now_tw = datetime.now(tz_tw)
                today_str = now_tw.strftime("%Y-%m-%d")

                is_weekday = (now_tw.weekday() < 5)
                is_after_market = (now_tw.hour * 60 + now_tw.minute >= 13 * 60 + 35)

                if is_weekday and is_after_market and self._last_odd_fetch_date != today_str:
                    logger.info(f"Triggering scheduled closing odd lots fetch for {today_str}...")
                    await self._fetch_and_apply_closing_odd_lots()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Error in odd lots scheduler loop: {e}")

    def refresh_contracts_and_snapshots(self):
        """重新向 Shioaji 刷新最新合約快取與今日 snapshot (適用於開盤前或跨日自動重載)"""
        if not self.api or not self.is_logged_in:
            return
        try:
            logger.info("Rebuilding contracts cache with latest market data...")
            self._build_contracts_cache()
            if self.subscribed_codes:
                logger.info(f"Refreshing snapshots for {len(self.subscribed_codes)} subscribed codes...")
                self._fetch_snapshots(list(self.subscribed_codes))
            self._init_and_subscribe_indices()
            logger.info("Contracts, snapshots, and indices refreshed successfully.")
        except Exception as e:
            logger.error(f"Failed to refresh contracts and snapshots: {e}", exc_info=True)

    async def _morning_sync_scheduler_loop(self):
        """營業日開盤前自動排程：08:30 ~ 08:50 及 08:58 自動執行全新連線重建、登入、合約與快照更新"""
        logger.info("Morning sync scheduler loop started.")
        while True:
            try:
                await asyncio.sleep(20.0)
                tz_tw = timezone(timedelta(hours=8))
                now_tw = datetime.now(tz_tw)
                today_str = now_tw.strftime("%Y-%m-%d")

                is_weekday = (now_tw.weekday() < 5)
                current_minutes = now_tw.hour * 60 + now_tw.minute
                # 1. 營業日 08:25 開始執行開盤前重新登入連線、清除前日歷史快取與合約快照刷新
                is_morning_window = (8 * 60 + 25 <= current_minutes <= 8 * 60 + 55)

                if is_weekday and is_morning_window and self._last_morning_sync_date != today_str:
                    logger.info(f"Triggering scheduled 08:25 morning reconnect & sync for {today_str}...")
                    self._last_morning_sync_date = today_str
                    if hasattr(self, "_cleared_order_ids") and self._cleared_order_ids:
                        self._cleared_order_ids.clear()
                    self._orders_cleared_at = None
                    self._notified_deal_keys.clear()
                    self._known_deal_quantities.clear()
                    self._initialized_known_deals = False
                    kline_aggregator.clear_trade_date(None)
                    try:
                        from backend.app.services.watchlist_service import watchlist_service
                        await watchlist_service.clear_dynamic_zone_if_exists()
                    except Exception as _ce:
                        logger.warning(f"Failed to clear 動態區 during 08:25 warm-up: {_ce}")
                    # 執行完整的重新登入與連線重建 (重設底層 Solace 報價連線)
                    await self.reconnect()
                    # 刷新最新合約、基準昨收與當日最新 snapshot
                    await self.run_in_broker_executor(self.refresh_contracts_and_snapshots, priority=0)
                    logger.info(f"Scheduled 08:30 morning reconnect & sync completed for {today_str}.")

                # 2. 營業日 08:58 ~ 09:00 開盤前 2 分鐘暖機檢查，確保底層報價連線處於活躍連線狀態
                is_preopen_window = (8 * 60 + 58 <= current_minutes < 9 * 60)
                if is_weekday and is_preopen_window and self._last_preopen_warmup_date != today_str:
                    logger.info(f"Triggering scheduled 08:58 pre-market opening warm-up for {today_str}...")
                    self._last_preopen_warmup_date = today_str
                    if not self.is_connected or not self.is_logged_in:
                        await self.reconnect()
                    await self.run_in_broker_executor(self.refresh_contracts_and_snapshots, priority=0)
                    logger.info(f"Scheduled 08:58 pre-market warm-up completed for {today_str}.")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Error in morning sync scheduler loop: {e}")

    def start(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop
        try:
            logger.info("Initializing Shioaji API client...")
            self.api = sj.Shioaji(simulation=settings.SJ_SIMULATION)
            
            # 登入
            if settings.SJ_API_KEY and settings.SJ_SECRET_KEY:
                accounts = self.api.login(
                    api_key=settings.SJ_API_KEY,
                    secret_key=settings.SJ_SECRET_KEY,
                    subscribe_trade=True
                )
                self.is_logged_in = True
                self.is_connected = True
                logger.info(f"Shioaji login succeeded. Accounts: {len(accounts)}")

                # 鎖定台股證券帳號
                stock_accounts = [
                    acc for acc in accounts
                    if getattr(acc, "account_type", None) == sj.AccountType.Stock
                    or str(getattr(acc, "account_type", "")).lower() == "stock"
                    or getattr(acc, "account_type", None) == "H"
                ]
                self.stock_account = stock_accounts[0] if stock_accounts else (accounts[0] if accounts else None)
                if self.stock_account:
                    logger.info(f"Locked stock trading account: {self.stock_account.broker_id}-{self.stock_account.account_id}")

                # 啟用 CA 交易憑證
                self._activate_ca_if_needed()

                # 建立合約快取以供搜尋
                self._build_contracts_cache()
                
                # 設定 Quote callback (個股與指數) 與 盤中零股 Tick callback 及 委託成交 callback
                self.api.set_on_quote_stk_v1_callback(self._on_quote_callback)
                self.api.set_on_quote_idx_v1_callback(self._on_index_quote_callback)
                self.api.set_on_quote_fop_v1_callback(self._on_fop_quote_callback)
                self.api.set_on_tick_stk_v1_callback(self._on_tick_callback)
                self.api.set_session_down_callback(self._on_session_down)
                try:
                    self.api.set_order_callback(self._on_order_callback)
                except Exception as e:
                    logger.warning(f"Error registering order callback: {e}")

                # 初始化與訂閱大盤加權指數 (TSE IX0001) 與 櫃買指數 (OTC IX0043)
                self._init_and_subscribe_indices()
            else:
                logger.warning("SJ_API_KEY / SJ_SECRET_KEY not set. Running in offline/mock mode.")
        except Exception as e:
            logger.error(f"Failed to connect to Shioaji: {e}", exc_info=True)
            self.is_connected = False
            self.is_logged_in = False

        # 啟動非同步盤後零股定時排程任務與初次補抓任務
        self._odd_lots_scheduler_task = asyncio.create_task(self._odd_lots_scheduler_loop())
        asyncio.create_task(self._fetch_and_apply_closing_odd_lots())

        # 啟動開盤前自動更新合約與快照排程
        self._morning_sync_scheduler_task = asyncio.create_task(self._morning_sync_scheduler_loop())

        # 啟動盤中心跳監控自癒任務 (若盤中超過 35 秒無行情則主動自動重連)
        self._heartbeat_watchdog_task = asyncio.create_task(self._heartbeat_watchdog_loop())

        # 如果開啟非盤中模擬跳動或處於測試模式，啟動輔助跳動背景任務
        if settings.ENABLE_OFFHOURS_MOCK_TICKS:
            self._mock_task = asyncio.create_task(self._mock_ticks_loop())

    async def _heartbeat_watchdog_loop(self):
        """盤中即時行情心跳守護任務：若盤中斷線或超過時限完全無報價跳動，自動觸發重連自癒"""
        logger.info("Heartbeat watchdog loop started.")
        while True:
            try:
                await asyncio.sleep(10.0)
                # 判斷台股現貨盤中交易時段 (09:00 ~ 13:30) 或 開盤前試撮 (08:30 ~ 09:00)
                is_open = is_taiwan_market_open()
                is_trial = is_taiwan_trial_matching()

                if is_open or is_trial:
                    now_ts = time.time()
                    # 情況 A: 交易或試撮時段內未連線或未登入 -> 主動自動連線/登入
                    if not self.is_connected or not self.is_logged_in:
                        if (now_ts - self._last_reconnect_attempt_ts) > 30.0:
                            logger.warning(
                                "Market is active/trial matching but Shioaji is not connected/logged in! "
                                "Triggering auto-connect..."
                            )
                            self._last_reconnect_attempt_ts = now_ts
                            await self.reconnect()
                            await self.run_in_broker_executor(self.refresh_contracts_and_snapshots, priority=0)
                        continue

                    # 情況 B: 盤中交易時段 (09:00 ~ 13:30) 且有訂閱股票 -> 檢測行情心跳
                    if is_open and self.subscribed_codes and self.is_logged_in:
                        if (now_ts - self._last_reconnect_attempt_ts) > 60.0:
                            last_ts = 0.0
                            if self.last_quote_time:
                                try:
                                    if isinstance(self.last_quote_time, (int, float)):
                                        last_ts = float(self.last_quote_time)
                                    else:
                                        dt = datetime.fromisoformat(str(self.last_quote_time))
                                        last_ts = dt.timestamp()
                                except Exception:
                                    pass

                            tz_tw = timezone(timedelta(hours=8))
                            now_tw = datetime.now(tz_tw)
                            t = now_tw.time()
                            # 09:00 ~ 09:05 開盤前 5 分鐘容許寬限期 90 秒，避免剛開盤少數個股未立即撮合造成頻繁重連
                            silence_threshold = 90.0 if dtime(9, 0) <= t < dtime(9, 5) else 35.0

                            silence_duration = now_ts - last_ts
                            if silence_duration > silence_threshold:
                                logger.warning(
                                    f"Heartbeat watchdog detected market silence for {silence_duration:.1f}s "
                                    f"(threshold: {silence_threshold}s) during trading hours! Triggering auto-reconnect..."
                                )
                                self._last_reconnect_attempt_ts = now_ts
                                await self.reconnect()
                                await self.run_in_broker_executor(self.refresh_contracts_and_snapshots, priority=0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Error in heartbeat watchdog loop: {e}")

    def _activate_ca_if_needed(self):
        """啟用 CA 憑證 (登入或重新連線後使用)"""
        if not self.api:
            return
        ca_path = settings.SJ_CA_PATH
        if not ca_path or not os.path.exists(ca_path):
            candidates = [
                Path(__file__).resolve().parent.parent.parent.parent / "Sinopac.pfx",
            ]
            for c in candidates:
                if c.exists():
                    ca_path = str(c)
                    break

        ca_passwd = settings.SJ_CA_PASSWD
        person_id = settings.SJ_PERSON_ID or ca_passwd
        if ca_path and os.path.exists(ca_path) and ca_passwd:
            try:
                res = self.api.activate_ca(ca_path=ca_path, ca_passwd=ca_passwd, person_id=person_id)
                self.ca_activated = bool(res)
                logger.info(f"Shioaji CA activated successfully: {self.ca_activated} (path: {ca_path})")
            except Exception as e:
                logger.warning(f"Failed to activate Shioaji CA: {e}")

    def _on_session_down(self):
        logger.warning("Shioaji Solace session down event received! Scheduling reconnect...")
        self.is_connected = False
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self.reconnect())
            )

    def _sync_reconnect(self) -> bool:
        """在專屬券商執行緒中同步重設 Shioaji 連線、登入並重新訂閱（保證無跨執行緒競爭）"""
        logger.info("Executing synchronous reconnect in broker thread...")
        try:
            if self.api:
                try:
                    self.api.logout()
                except Exception as e:
                    logger.debug(f"Error during api.logout(): {e}")

            import time as _t
            _t.sleep(1.0)
            self.api = sj.Shioaji(simulation=settings.SJ_SIMULATION)

            if not (settings.SJ_API_KEY and settings.SJ_SECRET_KEY):
                logger.warning("SJ_API_KEY / SJ_SECRET_KEY not set during reconnect.")
                self.is_connected = False
                self.is_logged_in = False
                return False

            accounts = self.api.login(
                api_key=settings.SJ_API_KEY,
                secret_key=settings.SJ_SECRET_KEY,
                subscribe_trade=True
            )
            self.is_logged_in = True
            self.is_connected = True
            logger.info(f"Shioaji re-login succeeded. Accounts: {len(accounts)}")

            stock_accounts = [
                acc for acc in accounts
                if getattr(acc, "account_type", None) == sj.AccountType.Stock
                or str(getattr(acc, "account_type", "")).lower() == "stock"
                or getattr(acc, "account_type", None) == "H"
            ]
            self.stock_account = stock_accounts[0] if stock_accounts else (accounts[0] if accounts else None)
            if self.stock_account:
                logger.info(f"Locked stock trading account on reconnect: {self.stock_account.broker_id}-{self.stock_account.account_id}")

            self._activate_ca_if_needed()

            self.api.set_on_quote_stk_v1_callback(self._on_quote_callback)
            self.api.set_on_quote_idx_v1_callback(self._on_index_quote_callback)
            self.api.set_on_quote_fop_v1_callback(self._on_fop_quote_callback)
            self.api.set_on_tick_stk_v1_callback(self._on_tick_callback)
            self.api.set_session_down_callback(self._on_session_down)
            try:
                self.api.set_order_callback(self._on_order_callback)
            except Exception as e:
                logger.warning(f"Error registering order callback on reconnect: {e}")

            self._init_and_subscribe_indices()

            codes_to_resub = set(self.subscribed_codes)
            self.subscribed_codes.clear()
            self.subscribed_odd_codes.clear()
            self.subscribe_codes(codes_to_resub)

            # 斷線重連後若仍在台積電期現觀察時段，重新訂閱 CDFR1 並補抓快照
            try:
                from backend.app.services.tsmc_spread_service import tsmc_spread_service, is_tsmc_spread_watch_window
                tsmc_spread_service.futures_subscribed = False
                if is_tsmc_spread_watch_window():
                    self.refresh_tsmc_spread_snapshot(ensure_subscription=True)
            except Exception as e:
                logger.warning(f"Failed to resubscribe TSMC spread on reconnect: {e}")

            logger.info(f"Reconnected and successfully resubscribed {len(codes_to_resub)} stocks.")
            return True
        except Exception as e:
            logger.error(f"Reconnect failed: {e}", exc_info=True)
            self.is_connected = False
            self.is_logged_in = False
            return False

    async def reconnect(self) -> bool:
        """非同步重新連線永豐 API，採用 _reconnect_lock 確保防重入並於 PriorityBrokerScheduler P0 序列化執行"""
        async with self._reconnect_lock:
            now_ts = time.time()
            if self.is_connected and (now_ts - self._last_reconnect_attempt_ts) < 10.0:
                logger.info("Skipping reconnect as it was performed very recently.")
                return True
            self._last_reconnect_attempt_ts = now_ts
            return await self.run_in_broker_executor(self._sync_reconnect, priority=0)

    def stop(self):
        if self._odd_lots_scheduler_task:
            self._odd_lots_scheduler_task.cancel()
        if self._morning_sync_scheduler_task:
            self._morning_sync_scheduler_task.cancel()
        if self._heartbeat_watchdog_task:
            self._heartbeat_watchdog_task.cancel()
        if self._mock_task:
            self._mock_task.cancel()

        def _safe_logout():
            if self.api and self.is_logged_in:
                try:
                    self.api.logout()
                except Exception as e:
                    logger.warning(f"Error during Shioaji logout: {e}")

        if hasattr(self, "_scheduler") and self._scheduler:
            self._scheduler.stop(logout_fn=_safe_logout, timeout=10.0)
        else:
            _safe_logout()
        self.is_connected = False
        self.is_logged_in = False
        self.streaming_quote_codes.clear()
        if hasattr(self, "_broker_executor") and self._broker_executor:
            try:
                self._broker_executor.shutdown(wait=False, cancel_futures=True)
            except Exception as e:
                logger.warning(f"Error shutting down broker executor: {e}")

    def _build_contracts_cache(self):
        """讀取 TSE 與 OTC 合約並快取，同時更新證交所/櫃買處置公告快取"""
        if not self.api:
            return
        
        # 抓取官方處置公告區間與等級快取
        self.disposition_dates_cache = fetch_disposition_periods()
        logger.info(f"Loaded disposition periods cache for {len(self.disposition_dates_cache)} stocks.")

        count = 0
        try:
            for exchange_key, view in [("TSE", self.api.Contracts.Stocks.TSE), ("OTC", self.api.Contracts.Stocks.OTC)]:
                for contract in view:
                    sec_type = "ETF" if (contract.category == "00" or contract.code.startswith("00")) else "STOCK"
                    
                    is_att = bool(getattr(contract, "attention_flag", False))
                    disp_level = int(getattr(contract, "disposition_level", 0) or 0)
                    
                    disp_info = self.disposition_dates_cache.get(contract.code)
                    disp_period = disp_info["period"] if disp_info else None
                    if disp_info and disp_info.get("level"):
                        disp_level = max(disp_level, disp_info["level"])

                    self.contracts_cache[contract.code] = {
                        "code": contract.code,
                        "name": contract.name,
                        "exchange": contract.exchange,
                        "securityType": sec_type,
                        "reference": float(contract.reference) if contract.reference else None,
                        "limitUp": float(contract.limit_up) if getattr(contract, "limit_up", None) else None,
                        "limitDown": float(contract.limit_down) if getattr(contract, "limit_down", None) else None,
                        "isAttention": is_att,
                        "dispositionLevel": disp_level,
                        "dispositionPeriod": disp_period,
                        "contract": contract
                    }
                    count += 1
            logger.info(f"Contracts cache built with {count} symbols.")

            # 若已有訂閱中的股票，同步校正其昨收基準價、漲跌停與注意/處置狀態
            for code in self.subscribed_codes:
                info = self.contracts_cache.get(code)
                if info:
                    quote_store.update_quote(
                        code=code,
                        previous_close=info.get("reference"),
                        limit_up=info.get("limitUp"),
                        limit_down=info.get("limitDown"),
                        is_attention=info.get("isAttention", False),
                        disposition_level=info.get("dispositionLevel", 0),
                        disposition_period=info.get("dispositionPeriod"),
                    )
        except Exception as e:
            logger.error(f"Failed to build contracts cache: {e}", exc_info=True)

    def search_contracts(self, query: str, limit: int = 20) -> list[InstrumentSearchResult]:
        q = query.strip().upper()
        if not q:
            return []
        
        matches = []
        for code, info in self.contracts_cache.items():
            if q == code or q in code or q in info["name"].upper():
                matches.append(
                    InstrumentSearchResult(
                        code=info["code"],
                        name=info["name"],
                        exchange=info["exchange"],
                        securityType=info["securityType"],
                        reference=info["reference"],
                        isAttention=info.get("isAttention", False),
                        dispositionLevel=info.get("dispositionLevel", 0),
                        dispositionPeriod=info.get("dispositionPeriod")
                    )
                )
                if len(matches) >= limit:
                    break
        return matches

    def fetch_stock_positions(self) -> tuple[list[str], dict[str, Any]]:
        """從永豐證券 API 取得真實帳戶持股代號清單與持股損益匯總"""
        if not settings.SJ_API_KEY or not settings.SJ_SECRET_KEY:
            return [], {}
        
        try:
            # 優先使用現有已登入的 client，避免重複登入或呼叫 logout 破壞整體 Solace 連線
            api_client = self.api if (self.api and self.is_logged_in) else None
            if not api_client or not getattr(api_client, "stock_account", None):
                logger.warning("Shioaji client not ready for list_positions.")
                return [], {}

            positions = api_client.list_positions(api_client.stock_account, unit=sj.Unit.Share)
            codes = []
            total_cost = 0.0
            total_pnl = 0.0

            self.stock_positions_detail = []
            for p in positions:
                code_str = str(getattr(p, 'code', '')).strip()
                if code_str:
                    codes.append(code_str)
                qty = float(getattr(p, 'quantity', 0) or 0)
                yd_qty = float(getattr(p, 'yd_quantity', None) if getattr(p, 'yd_quantity', None) is not None else qty)
                price = float(getattr(p, 'price', 0) or 0)
                pnl = float(getattr(p, 'pnl', 0) or 0)
                last_p = float(getattr(p, 'last_price', 0) or 0)
                cost = price * qty
                total_cost += cost
                total_pnl += pnl
                if code_str:
                    info = self.contracts_cache.get(code_str)
                    s_name = info["name"] if info else code_str
                    s_ex = info["exchange"] if info else "TSE"
                    self.stock_positions_detail.append({
                        "code": code_str,
                        "name": s_name,
                        "exchange": s_ex,
                        "quantity": qty,
                        "yd_quantity": yd_qty,
                        "cost_price": price,
                        "initial_last": last_p if last_p > 0 else price,
                        "initial_pnl": pnl
                    })

            total_market_val = total_cost + total_pnl
            roi = round((total_pnl / total_cost * 100), 2) if total_cost > 0 else 0.0
            summary = {
                "totalPnl": round(total_pnl, 2),
                "totalCost": round(total_cost, 2),
                "totalMarketValue": round(total_market_val, 2),
                "returnPercent": roi,
            }
            self.cached_wealth_summary = summary
            logger.info(f"Fetched {len(codes)} stock positions from Shioaji. PnL: {summary['totalPnl']}, ROI: {summary['returnPercent']}%")
            try:
                self._rebalance_odd_lot_subscriptions()
            except Exception as e:
                logger.debug(f"Error rebalancing odd lots after fetch positions: {e}")
            return codes, summary
        except Exception as e:
            logger.error(f"Failed to fetch stock positions from Shioaji: {e}", exc_info=True)
            return [], {}

    async def async_fetch_stock_positions(self, timeout: float = 3.0) -> tuple[list[str], dict[str, Any]]:
        """非同步執行緒隔離索取持股庫存，絕不阻塞主 asyncio 事件迴圈"""
        # 快速短路檢查：未配置 API 金鑰或未連線登入時，無需派發至執行緒池
        if not settings.SJ_API_KEY or not settings.SJ_SECRET_KEY:
            return [], {}
        if not self.api or not self.is_logged_in or not getattr(self.api, "stock_account", None):
            return [], {}

        try:
            return await asyncio.wait_for(
                self.run_in_broker_executor(self.fetch_stock_positions, priority=0),
                timeout=timeout
            )
        except asyncio.TimeoutError:
            logger.warning(f"fetch_stock_positions timed out after {timeout}s")
            return [], {}
        except Exception as e:
            logger.error(f"Error in async_fetch_stock_positions: {e}")
            return [], {}

    def get_positions_detail(self) -> list[dict[str, Any]]:
        """回傳當前持股明細 (股票代號、名稱、市場別、剩餘股數、買進成本、初始參考價/損益)"""
        result = []
        for p in self.stock_positions_detail:
            code = p["code"]
            info = self.contracts_cache.get(code)
            name = p.get("name") or (info["name"] if info else code)
            exchange = p.get("exchange") or (info["exchange"] if info else "TSE")
            result.append({
                "code": code,
                "name": name,
                "exchange": exchange,
                "quantity": p.get("quantity", 0.0),
                "ydQuantity": p.get("yd_quantity", p.get("quantity", 0.0)),
                "costPrice": p.get("cost_price", 0.0),
                "initialLast": p.get("initial_last", p.get("cost_price", 0.0)),
                "initialPnl": p.get("initial_pnl", 0.0),
            })
        return result

    def get_live_wealth_summary(self) -> dict[str, Any]:
        """根據當前即時行情動態計算最新總損益與報酬率（計入賣出手續費與證券交易稅）"""
        if not self.stock_positions_detail:
            return self.cached_wealth_summary

        total_cost = 0.0
        total_pnl = 0.0
        _, quotes = quote_store.get_all_quotes()

        for p in self.stock_positions_detail:
            code = p["code"]
            qty = p["quantity"]
            cost_p = p["cost_price"]
            cost = cost_p * qty
            total_cost += cost

            curr_q = quotes.get(code)
            curr_price = curr_q.last if (curr_q and curr_q.last is not None and curr_q.last > 0) else p.get("initial_last", cost_p)
            
            p_pnl = calc_position_net_pnl(
                code=code,
                price=curr_price,
                qty=qty,
                cost=cost,
                initial_last=float(p.get("initial_last", 0.0) or 0.0),
                initial_pnl=float(p.get("initial_pnl", 0.0) or 0.0)
            )
            total_pnl += p_pnl

        total_market_val = total_cost + total_pnl
        roi = round((total_pnl / total_cost * 100), 2) if total_cost > 0 else 0.0
        live_summary = {
            "totalPnl": round(total_pnl, 2),
            "totalCost": round(total_cost, 2),
            "totalMarketValue": round(total_market_val, 2),
            "returnPercent": roi,
        }
        self.cached_wealth_summary = live_summary
        return live_summary

    def get_stock_name(self, code: str) -> str:
        """取得個股或ETF名稱，優先讀取快取，其次動態查詢 Shioaji 合約"""
        if not code:
            return ""
        info = self.contracts_cache.get(code)
        if info and info.get("name"):
            return info["name"]
        if self.api and hasattr(self.api, "Contracts") and hasattr(self.api.Contracts, "Stocks"):
            try:
                for ex in [self.api.Contracts.Stocks.TSE, self.api.Contracts.Stocks.OTC]:
                    for item in ex:
                        if getattr(item, "code", "") == code:
                            name = getattr(item, "name", "")
                            if name:
                                return name
            except Exception:
                pass
        return code

    @staticmethod
    def _normalize_date_str(d_raw: Any) -> str:
        s = str(d_raw or "").strip().replace("/", "-")
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        return s[:10] if len(s) >= 10 else s

    def fetch_settlement_history_details(self) -> dict[str, list[dict[str, Any]]]:
        """從券商庫存明細(買入)與已實現損益(賣出)中，索取近期交易紀錄"""
        if not self.api or not self.is_logged_in:
            return {}
        try:
            account = self.api.stock_account
            if not account:
                return {}

            import shioaji as sj
            from datetime import timedelta
            date_to_deals: dict[str, list[dict[str, Any]]] = {}

            # 1. 買進紀錄 (從庫存明細)
            positions = self.api.list_positions(account, unit=sj.Unit.Share)
            if positions:
                for pos in positions:
                    p_id = getattr(pos, "id", 0)
                    pos_last_p = float(getattr(pos, "last_price", 0.0) or 0.0)
                    details = self.api.list_position_detail(account, detail_id=p_id)
                    if not details:
                        continue
                    for d in details:
                        d_date = self._normalize_date_str(getattr(d, "date", ""))
                        if not d_date:
                            continue
                        code = str(getattr(d, "code", "")).strip()
                        fee = int(getattr(d, "fee", 0.0) or 0)
                        raw_cost = float(getattr(d, "price", 0.0) or 0.0)
                        d_qty_lots = int(getattr(d, "quantity", 0) or 0)
                        d_last_val = float(getattr(d, "last_price", 0.0) or 0.0)
                        if d_qty_lots > 0:
                            qty = d_qty_lots * 1000
                        elif d_last_val > 0 and pos_last_p > 0:
                            qty = max(1, round(d_last_val / pos_last_p))
                        else:
                            qty = int(getattr(pos, "quantity", 0) or 1)

                        # list_position_detail 的 d.price 已是含手續費的總買入成本
                        total_val = max(0.0, raw_cost - fee)
                        net_amt = -raw_cost if raw_cost > 0 else 0.0
                        name = self.get_stock_name(code)

                        item = {
                            "code": code,
                            "name": name,
                            "action": "Buy",
                            "qty": qty,
                            "price": round(total_val / qty, 2) if qty > 0 else raw_cost,
                            "totalPrice": round(total_val, 2),
                            "fee": fee,
                            "tax": 0,
                            "netAmount": round(net_amt, 2),
                            "netAmountWan": round(net_amt / 10000.0, 4),
                            "dealDate": d_date
                        }
                        date_to_deals.setdefault(d_date, []).append(item)

            # 2. 賣出紀錄 (從已實現損益查詢近 7 日)
            try:
                end_dt = datetime.now().date()
                begin_dt = end_dt - timedelta(days=7)
                pls = self.api.list_profit_loss(
                    account,
                    begin_date=begin_dt.isoformat(),
                    end_date=end_dt.isoformat(),
                    unit=sj.Unit.Share,
                )
                if pls:
                    for pl in pls:
                        pl_date = self._normalize_date_str(getattr(pl, "date", ""))
                        if not pl_date:
                            continue
                        code = str(getattr(pl, "code", "")).strip()
                        qty = int(getattr(pl, "quantity", 0) or 0)
                        price = float(getattr(pl, "price", 0.0) or 0.0)
                        if qty <= 0 or price <= 0:
                            continue
                        total_val = round(price * qty, 2)
                        min_fee = 1 if qty < 1000 else 20
                        fee = max(min_fee, int(total_val * 0.001425))

                        info = self.contracts_cache.get(code)
                        sec_type = info["securityType"] if info else "STOCK"
                        sec_upper = str(sec_type).upper()
                        tax_rate = 0.003
                        if sec_upper == "BOND" or (code.startswith("00") and code.upper().endswith("B")):
                            tax_rate = 0.0
                        elif code.startswith("00") or sec_upper == "ETF":
                            tax_rate = 0.001
                        tax = int(total_val * tax_rate)
                        net_amt = total_val - tax - fee
                        name = self.get_stock_name(code)

                        item = {
                            "code": code,
                            "name": name,
                            "action": "Sell",
                            "qty": qty,
                            "price": round(price, 2),
                            "totalPrice": total_val,
                            "fee": fee,
                            "tax": tax,
                            "netAmount": round(net_amt, 2),
                            "netAmountWan": round(net_amt / 10000.0, 4),
                            "dealDate": pl_date,
                        }
                        date_to_deals.setdefault(pl_date, []).append(item)
            except Exception as pl_err:
                logger.warning(f"Error fetching list_profit_loss for settlement history: {pl_err}")

            return date_to_deals
        except Exception as e:
            logger.error(f"Error fetching settlement history details: {e}", exc_info=True)
            return {}

    def fetch_settlements(self) -> list[dict[str, Any]]:
        """查詢 T+0, T+1, T+2 的交割金額與日期，並自動比對成交個股明細"""
        if not self.api or not self.is_logged_in:
            return []
        try:
            account = self.api.stock_account
            if not account:
                return []
            res = self.api.settlements(account)
            results = []
            if not res:
                return []

            # 預載歷史庫存交易明細
            hist_deals_by_date = self.fetch_settlement_history_details()
            today_deals = self.fetch_today_deals_breakdown()

            for item in res:
                d_val = getattr(item, 'date', None)
                d_str = str(d_val) if d_val else ""
                amt = float(getattr(item, 'amount', 0.0) or 0.0)
                t_val = int(getattr(item, 'T', 0) if getattr(item, 'T', None) is not None else 0)

                matched_details: list[dict[str, Any]] = []
                summary_str = ""

                if t_val == 2 and today_deals:
                    matched_details = today_deals
                    # 盤中券商尚未日結時，api.settlements() 的 T=2 常回傳 0；改以今日即時成交試算優先
                    if amt == 0.0:
                        amt = round(sum(float(d.get("netAmount", 0.0)) for d in today_deals), 2)
                elif t_val == 2 and not today_deals:
                    # 晚間清盤後 list_trades() 為空，優先以今日日期從歷史庫存/已實現損益取回今日交易清單
                    today_str = datetime.now().date().isoformat()
                    if today_str in hist_deals_by_date:
                        matched_details = hist_deals_by_date[today_str]
                elif amt != 0:
                    # 從歷史庫存/損益比對 (金額相符優先，寬容度放寬以兼容手續費折讓差異)
                    best_date = None
                    best_diff = float("inf")
                    for deal_date, d_list in hist_deals_by_date.items():
                        total_net = sum(x["netAmount"] for x in d_list)
                        diff = abs(total_net - amt)
                        if diff < best_diff and diff <= max(5000.0, abs(amt) * 0.02):
                            best_diff = diff
                            best_date = deal_date

                    # 若因部分庫存已賣出導致金額無法完全吻合，依交割日反推對應營業日 (T=0 對應 2 個營業日前, T=1 對應 1 個營業日前)
                    if not best_date and d_str:
                        try:
                            from datetime import timedelta
                            s_dt = datetime.fromisoformat(self._normalize_date_str(d_str)).date()
                            # 往回推 2 個工作日 (略過週六日)
                            target_dt = s_dt
                            steps_back = 2
                            while steps_back > 0:
                                target_dt -= timedelta(days=1)
                                if target_dt.weekday() < 5:
                                    steps_back -= 1
                            cand = target_dt.isoformat()
                            if cand in hist_deals_by_date:
                                best_date = cand
                        except Exception:
                            pass

                    if best_date and best_date in hist_deals_by_date:
                        matched_details = hist_deals_by_date[best_date]

                if matched_details:
                    names = [f"{d['name'] or d['code']}" for d in matched_details]
                    unique_names = list(dict.fromkeys(names))
                    act = "買入" if amt < 0 else ("賣出" if amt > 0 else "買賣互抵")
                    if len(unique_names) == 1:
                        qty_info = f" {matched_details[0]['qty']}股" if matched_details[0].get('qty') else ""
                        summary_str = f"{act} {unique_names[0]} ({matched_details[0]['code']}){qty_info}"
                    else:
                        summary_str = f"{act} {unique_names[0]} 等 {len(unique_names)} 檔"

                results.append({
                    "t": t_val,
                    "date": d_str,
                    "amount": amt,
                    "amountWan": round(amt / 10000.0, 4),
                    "details": matched_details,
                    "stockSummary": summary_str
                })

            # 確保按 t 排序 (0, 1, 2)
            results.sort(key=lambda x: x["t"])
            return results
        except Exception as e:
            logger.error(f"Error fetching settlements: {e}", exc_info=True)
            return []

    @staticmethod
    def _parse_trade_order_dt(t) -> Optional[datetime]:
        order_dt_raw = getattr(t.status, "order_datetime", None)
        order_dt: Optional[datetime] = None
        if isinstance(order_dt_raw, datetime):
            order_dt = order_dt_raw
        elif isinstance(order_dt_raw, (int, float)):
            try:
                order_dt = datetime.fromtimestamp(order_dt_raw)
            except Exception:
                pass
        elif isinstance(order_dt_raw, str):
            try:
                order_dt = datetime.fromisoformat(order_dt_raw)
            except Exception:
                pass
        if order_dt and order_dt.tzinfo is not None:
            order_dt = order_dt.astimezone().replace(tzinfo=None)
        return order_dt

    def fetch_today_deals_breakdown(self) -> list[dict[str, Any]]:
        """查詢今日所有已成交的委託明細與各筆淨交割款計算 (維持 0.1425% 保守估算)"""
        if not self.api or not self.is_logged_in:
            return []
        try:
            account = self.api.stock_account
            if not account:
                return []
            self.api.update_status(account)
            trades = self.api.list_trades()
            if not trades:
                return []

            auto_cutoff = get_market_order_cutoff(datetime.now())
            if auto_cutoff.tzinfo is not None:
                auto_cutoff = auto_cutoff.astimezone().replace(tzinfo=None)

            details = []
            for t in trades:
                order_dt = self._parse_trade_order_dt(t)
                if order_dt and order_dt < auto_cutoff:
                    continue

                deal_qty_raw = safe_int(getattr(t.status, 'deal_quantity', 0)) or 0
                if deal_qty_raw <= 0:
                    continue

                order_lot_raw = getattr(t.order, "order_lot", "Common")
                order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")
                is_odd = "Odd" in order_lot_str
                lot_multiplier = 1 if is_odd else 1000
                deal_shares = deal_qty_raw * lot_multiplier

                code = str(getattr(t.contract, 'code', '') or getattr(t.order, 'code', '')).strip()
                action_raw = getattr(t.order, 'action', 'Buy')
                action = 'Sell' if 'Sell' in str(action_raw) else 'Buy'

                info = self.contracts_cache.get(code)
                name = info['name'] if info else self.get_stock_name(code)
                sec_type = info['securityType'] if info else 'STOCK'

                deals = getattr(t.status, 'deals', [])
                total_val = 0.0
                if deals:
                    for d in deals:
                        d_p = safe_float(getattr(d, 'price', 0.0)) or 0.0
                        d_q = safe_int(getattr(d, 'quantity', 0)) or 0
                        total_val += d_p * (d_q * lot_multiplier)
                else:
                    avg_p = safe_float(getattr(t.order, 'price', 0.0)) or 0.0
                    total_val = avg_p * deal_shares

                avg_price = round(total_val / deal_shares, 2) if deal_shares > 0 else 0.0

                # 手續費維持 0.1425% 保守估算（零股低消 1 元，整股低消 20 元）
                min_fee = 1 if is_odd else 20
                fee = max(min_fee, int(total_val * 0.001425))

                # 計算證券交易稅 (賣出才有)
                tax = 0
                if action == 'Sell':
                    tax_rate = 0.003
                    sec_upper = str(sec_type).upper()
                    if sec_upper == 'BOND' or (code.startswith('00') and code.upper().endswith('B')):
                        tax_rate = 0.0
                    elif code.startswith('00') or sec_upper == 'ETF':
                        tax_rate = 0.001
                    tax = int(total_val * tax_rate)

                if action == 'Sell':
                    net_amt = total_val - tax - fee
                else:
                    net_amt = -(total_val + fee)

                ordno = str(getattr(t.order, "ordno", "") or "").strip()
                details.append({
                    "ordno": ordno,
                    "code": code,
                    "name": name,
                    "action": action,
                    "qty": deal_shares,
                    "price": avg_price,
                    "totalPrice": round(total_val, 2),
                    "fee": fee,
                    "tax": tax,
                    "netAmount": round(net_amt, 2),
                    "netAmountWan": round(net_amt / 10000.0, 4)
                })

            if details and self._loop and not self._loop.is_closed():
                try:
                    from backend.app.repositories.db import sync_today_trades_snapshot
                    today_str = datetime.now().date().isoformat()
                    asyncio.run_coroutine_threadsafe(
                        sync_today_trades_snapshot(today_str, details),
                        self._loop,
                    )
                except Exception as sync_err:
                    logger.debug(f"Failed to schedule sync_today_trades_snapshot: {sync_err}")

            return details
        except Exception as e:
            logger.error(f"Error fetching today deals breakdown: {e}", exc_info=True)
            return []

    def fetch_pending_buy_orders(self) -> dict[str, Any]:
        """查詢今日進行中（尚未成交）的買進委託單與預估凍結資金"""
        if not self.api or not self.is_logged_in:
            return {"totalAmountTwd": 0.0, "totalAmountWan": 0.0, "details": []}
        try:
            account = self.api.stock_account
            if not account:
                return {"totalAmountTwd": 0.0, "totalAmountWan": 0.0, "details": []}
            self.api.update_status(account)
            trades = self.api.list_trades()
            if not trades:
                return {"totalAmountTwd": 0.0, "totalAmountWan": 0.0, "details": []}

            auto_cutoff = get_market_order_cutoff(datetime.now())
            if auto_cutoff.tzinfo is not None:
                auto_cutoff = auto_cutoff.astimezone().replace(tzinfo=None)

            details = []
            total_twd = 0.0
            for t in trades:
                order_dt = self._parse_trade_order_dt(t)
                if order_dt and order_dt < auto_cutoff:
                    continue

                action_raw = getattr(t.order, "action", "Buy")
                action_str = getattr(action_raw, "value", str(action_raw)).replace("Action.", "")
                if "Buy" not in action_str:
                    continue

                status_raw = getattr(t.status, "status", "Pending")
                status_str = getattr(status_raw, "value", str(status_raw)).replace("OrderStatus.", "")
                if status_str not in ("Submitted", "PendingSubmit", "PreSubmitted", "PartFilled"):
                    continue

                orig_qty = safe_int(getattr(t.order, "quantity", 0)) or 0
                deal_qty = safe_int(getattr(t.status, "deal_quantity", 0)) or 0
                cancel_qty = safe_int(getattr(t.status, "cancel_quantity", 0)) or 0
                active_qty_raw = max(0, orig_qty - cancel_qty - deal_qty)
                if active_qty_raw <= 0:
                    continue

                order_lot_raw = getattr(t.order, "order_lot", "Common")
                order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")
                is_odd = "Odd" in order_lot_str
                lot_multiplier = 1 if is_odd else 1000
                active_shares = active_qty_raw * lot_multiplier

                orig_price = safe_float(getattr(t.order, "price", 0.0)) or 0.0
                mod_price = safe_float(getattr(t.status, "modified_price", 0.0)) or 0.0
                order_id = getattr(t.order, "id", "")
                if getattr(self, "_order_modified_prices", None) and order_id in self._order_modified_prices:
                    mod_price = self._order_modified_prices[order_id]
                price = mod_price if mod_price > 0 else orig_price
                if price <= 0:
                    continue

                code = str(getattr(t.contract, "code", "") or getattr(t.order, "code", "")).strip()
                name = self.get_stock_name(code)
                val = price * active_shares
                min_fee = 1 if is_odd else 20
                fee = max(min_fee, int(val * 0.001425))
                est_cost = round(val + fee, 2)
                total_twd += est_cost

                details.append({
                    "code": code,
                    "name": name,
                    "qty": active_shares,
                    "price": price,
                    "estimatedCostTwd": est_cost,
                    "estimatedCostWan": round(est_cost / 10000.0, 4),
                })

            return {
                "totalAmountTwd": round(total_twd, 2),
                "totalAmountWan": round(total_twd / 10000.0, 4),
                "details": details,
            }
        except Exception as e:
            logger.error(f"Error fetching pending buy orders: {e}", exc_info=True)
            return {"totalAmountTwd": 0.0, "totalAmountWan": 0.0, "details": []}

    def _init_and_subscribe_indices(self):
        """初始化並訂閱大盤加權指數 (TSE IX0001) 與 櫃買指數 (OTC IX0043)"""
        if not self.api:
            return
        
        try:
            contracts_to_snap = []
            tse_idx = self.api.Contracts.Indexs.TSE.get("IX0001")
            otc_idx = self.api.Contracts.Indexs.OTC.get("IX0043")
            if tse_idx:
                contracts_to_snap.append(tse_idx)
            if otc_idx:
                contracts_to_snap.append(otc_idx)

            if contracts_to_snap:
                snaps = self.api.snapshots(contracts_to_snap)
                for s in snaps:
                    code = str(getattr(s, "code", ""))
                    close_p = safe_float(getattr(s, "close", None))
                    ref_p = safe_float(getattr(s, "reference", None))
                    open_p = safe_float(getattr(s, "open", None))
                    high_p = safe_float(getattr(s, "high", None))
                    low_p = safe_float(getattr(s, "low", None))
                    chg_p = safe_float(getattr(s, "change_price", None))
                    chg_pct = safe_float(getattr(s, "change_rate", None))

                    idx_contract = tse_idx if code == "IX0001" else (otc_idx if code == "IX0043" else None)
                    contract_ref = safe_float(getattr(idx_contract, "reference", None)) if idx_contract else None
                    if (ref_p is None or ref_p <= 0) and contract_ref:
                        ref_p = contract_ref
                    if (ref_p is None or ref_p <= 0) and close_p is not None and chg_p is not None:
                        ref_p = close_p - chg_p
                    
                    if ref_p is not None and ref_p > 0 and close_p is not None:
                        chg_p = close_p - ref_p
                        chg_pct = (chg_p / ref_p) * 100
                    elif chg_p is not None and close_p is not None and chg_pct is None:
                        ref = close_p - chg_p
                        chg_pct = (chg_p / ref) * 100 if ref > 0 else 0.0

                    target_key = "TSE" if code == "IX0001" else ("OTC" if code == "IX0043" else None)
                    if target_key and close_p is not None:
                        self.market_indices[target_key]["price"] = round(close_p, 2)
                        self.market_indices[target_key]["change"] = round(chg_p or 0.0, 2)
                        self.market_indices[target_key]["changePercent"] = round(chg_pct or 0.0, 2)
                        if ref_p and ref_p > 0:
                            self.market_indices[target_key]["reference"] = round(ref_p, 2)
                        if open_p and open_p > 0:
                            self.market_indices[target_key]["open"] = round(open_p, 2)
                        if high_p and high_p > 0:
                            self.market_indices[target_key]["high"] = round(high_p, 2)
                        if low_p and low_p > 0:
                            self.market_indices[target_key]["low"] = round(low_p, 2)
                        raw_amt = safe_float(getattr(s, "total_amount", None)) or safe_float(getattr(s, "amount", None))
                        if raw_amt and raw_amt > 0:
                            amt_val, amt_str = format_index_amount(raw_amt)
                            if amt_str:
                                self.market_indices[target_key]["volumeText"] = amt_str
                                self.market_indices[target_key]["volumeAmount"] = amt_val
                logger.info(f"Initialized market indices snapshots: {self.market_indices}")

            # 訂閱指數即時行情
            if tse_idx:
                try:
                    self.api.subscribe(tse_idx, quote_type=sj.QuoteType.Quote, version=sj.QuoteVersion.v1)
                    self.streaming_quote_codes.add("IX0001")
                    logger.info("Subscribed index Quote for TSE (IX0001)")
                except Exception as e:
                    logger.warning(f"Failed to subscribe TSE index quote: {e}")
            if otc_idx:
                try:
                    self.api.subscribe(otc_idx, quote_type=sj.QuoteType.Quote, version=sj.QuoteVersion.v1)
                    self.streaming_quote_codes.add("IX0043")
                    logger.info("Subscribed index Quote for OTC (IX0043)")
                except Exception as e:
                    logger.warning(f"Failed to subscribe OTC index quote: {e}")
        except Exception as e:
            logger.error(f"Error in _init_and_subscribe_indices: {e}", exc_info=True)

    def _sync_fetch_kbars_1d_and_60m(
        self,
        code: str,
        start_date: str,
        end_date: str,
        timeout: int = 8000,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Inside-broker-thread helper: fetches api.kbars once and produces both 1D & 60m bars."""
        if not self.api or not self.is_logged_in:
            return [], [], 0
        canon_code = canonicalize_kline_code(code)
        is_index = canon_code in ("IX0001", "IX0043")
        if canon_code == "IX0001":
            contract = self.api.Contracts.Indexs.TSE.get("IX0001")
        elif canon_code == "IX0043":
            contract = self.api.Contracts.Indexs.OTC.get("IX0043")
        else:
            info = self.contracts_cache.get(canon_code)
            contract = info.get("contract") if info else None
            if contract is None:
                contract = self.api.Contracts.Stocks.get(canon_code)
        if not contract:
            return [], [], 0

        kb = self.api.kbars(
            contract=contract,
            start=start_date,
            end=end_date,
            timeout=timeout,
        )
        ts_count = len(getattr(kb, "ts", None) or [])
        approx_bytes = ts_count * 7 * 8
        daily_bars, hourly_bars = parse_kbars_to_1d_and_60m(kb, is_index=is_index)
        return daily_bars, hourly_bars, approx_bytes

    def _sync_fetch_usage(self) -> Optional[dict[str, Any]]:
        if not self.api or not self.is_logged_in:
            return None
        try:
            u = self.api.usage()
            if u is None:
                return None
            used_bytes = int(getattr(u, "bytes", 0) or 0)
            limit_bytes = int(getattr(u, "limit_bytes", 0) or 0)
            if limit_bytes <= 0:
                limit_bytes = 500 * 1024 * 1024
            raw_rem = getattr(u, "remaining_bytes", None)
            remaining_bytes = int(raw_rem) if raw_rem is not None else max(0, limit_bytes - used_bytes)
            connections = int(getattr(u, "connections", 0) or 0)
            return {
                "bytes": max(0, used_bytes),
                "limit_bytes": limit_bytes,
                "remaining_bytes": max(0, remaining_bytes),
                "connections": connections,
                "source": "shioaji_api",
            }
        except Exception as e:
            logger.debug(f"Shioaji api.usage() failed: {e}")
            return None

    def invalidate_usage_cache(self) -> None:
        # 單一 float 賦值為原子操作，不搶 _usage_lock，避免在 event loop 內被背景 fut.result(3s) 間接阻塞
        self._usage_cache_ts = 0.0

    def get_usage_status(self, *, force: bool = False, ttl_seconds: float = 30.0) -> Optional[dict[str, Any]]:
        """取得永豐 Shioaji 伺服器端真實每日流量統計（具執行緒安全與 30 秒快取，不額外消耗流量）"""
        if not self.api or not self.is_logged_in:
            return None
        with self._usage_lock:
            now_ts = time.time()
            if not force and self._usage_cache_val is not None and (now_ts - self._usage_cache_ts) < ttl_seconds:
                return dict(self._usage_cache_val)
            try:
                fut = self._scheduler.submit(self._sync_fetch_usage, priority=2)
                res = fut.result(timeout=3.0)
                if res is not None:
                    self._usage_cache_ts = time.time()
                    self._usage_cache_val = res
                    return dict(res)
            except Exception as e:
                logger.debug(f"get_usage_status failed: {e}")
            return dict(self._usage_cache_val) if self._usage_cache_val is not None else None

    async def get_kbars_1d_and_60m(
        self,
        code: str,
        start_date: str,
        end_date: str,
        *,
        priority: int = 1,
        timeout: int = 8000,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Priority-scheduled single-pass api.kbars fetch returning (daily_bars, hourly_bars, approx_bytes)."""
        return await self.run_in_broker_executor(
            self._sync_fetch_kbars_1d_and_60m,
            code,
            start_date,
            end_date,
            timeout,
            priority=priority,
        )

    def get_index_60m_kbars(self, mkt_code: str, days: int = 60) -> list[dict]:
        """透過 Shioaji kbars 取得加權 (MKT01) 或櫃買 (MKT02) 指數之 60 分 K 線資料"""
        if not self.api or not self.is_logged_in:
            return []
        try:
            contract = (
                self.api.Contracts.Indexs.TSE.get("IX0001")
                if mkt_code == "MKT01"
                else self.api.Contracts.Indexs.OTC.get("IX0043")
                if mkt_code == "MKT02"
                else None
            )
            if not contract:
                return []
            end_dt = datetime.now()
            start_dt = end_dt - timedelta(days=days)
            kbars = self.api.kbars(
                contract=contract,
                start=start_dt.strftime("%Y-%m-%d"),
                end=end_dt.strftime("%Y-%m-%d"),
            )
            ts_list = getattr(kbars, "ts", None) or []
            if not ts_list:
                return []

            opens = getattr(kbars, "Open", [])
            highs = getattr(kbars, "High", [])
            lows = getattr(kbars, "Low", [])
            closes = getattr(kbars, "Close", [])
            vols = getattr(kbars, "Volume", [])

            buckets: dict[str, dict] = {}
            bucket_order: list[str] = []
            for i, ts_ns in enumerate(ts_list):
                dt = datetime.fromtimestamp(ts_ns / 1e9)
                hour_key = dt.strftime("%m/%d %H:00")
                o = float(opens[i])
                h = float(highs[i])
                l = float(lows[i])
                c = float(closes[i])
                v = float(vols[i]) if i < len(vols) else 0.0
                if c <= 0:
                    continue
                if hour_key not in buckets:
                    buckets[hour_key] = {"open": o, "high": h, "low": l, "close": c, "vol": max(0.0, v)}
                    bucket_order.append(hour_key)
                else:
                    b = buckets[hour_key]
                    b["high"] = max(b["high"], h)
                    b["low"] = min(b["low"], l)
                    b["close"] = c
                    b["vol"] += max(0.0, v)

            return [
                {
                    "date": hk,
                    "open": round(buckets[hk]["open"], 2),
                    "high": round(buckets[hk]["high"], 2),
                    "low": round(buckets[hk]["low"], 2),
                    "close": round(buckets[hk]["close"], 2),
                    "volume": round(buckets[hk]["vol"], 2),
                }
                for hk in bucket_order
            ]
        except Exception as e:
            logger.warning(f"Failed to fetch Shioaji 60m kbars for {mkt_code}: {e}")
            return []

    def _on_index_quote_callback(self, quote):
        """大盤與櫃買指數即時回呼 (Shioaji QuoteIdxV1: 提供 close, reference, open, high, low, amount_sum)"""
        try:
            code = getattr(quote, "code", None)
            close_p = safe_float(getattr(quote, "close", None))
            ref_p = safe_float(getattr(quote, "reference", None))
            open_p = safe_float(getattr(quote, "open", None))
            high_p = safe_float(getattr(quote, "high", None))
            low_p = safe_float(getattr(quote, "low", None))
            chg_p = safe_float(getattr(quote, "change_price", None))
            if chg_p is None:
                chg_p = safe_float(getattr(quote, "change", None))

            target_key = "TSE" if code == "IX0001" else ("OTC" if code == "IX0043" else None)
            if target_key and close_p is not None:
                self.market_indices[target_key]["price"] = round(close_p, 2)
                if open_p and open_p > 0:
                    self.market_indices[target_key]["open"] = round(open_p, 2)
                if high_p and high_p > 0:
                    self.market_indices[target_key]["high"] = round(high_p, 2)
                if low_p and low_p > 0:
                    self.market_indices[target_key]["low"] = round(low_p, 2)

                # 優先使用 QuoteIdxV1 的 reference (昨收) 即時精確計算跌點與跌幅
                stored_ref = self.market_indices[target_key].get("reference")
                effective_ref = ref_p if (ref_p is not None and ref_p > 0) else stored_ref

                if effective_ref is not None and effective_ref > 0:
                    real_chg = close_p - effective_ref
                    real_pct = (real_chg / effective_ref) * 100
                    self.market_indices[target_key]["change"] = round(real_chg, 2)
                    self.market_indices[target_key]["changePercent"] = round(real_pct, 2)
                    self.market_indices[target_key]["reference"] = round(effective_ref, 2)
                elif chg_p is not None:
                    self.market_indices[target_key]["change"] = round(chg_p, 2)
                    ref = close_p - chg_p
                    if ref > 0:
                        self.market_indices[target_key]["changePercent"] = round((chg_p / ref) * 100, 2)
                        self.market_indices[target_key]["reference"] = round(ref, 2)

                raw_amt = safe_float(getattr(quote, "amount_sum", None)) or safe_float(getattr(quote, "amount", None))
                if raw_amt and raw_amt > 0:
                    amt_val, amt_str = format_index_amount(raw_amt, unit="yuan")
                    if amt_str:
                        self.market_indices[target_key]["volumeText"] = amt_str
                        self.market_indices[target_key]["volumeAmount"] = amt_val

                kline_aggregator.on_index_quote(
                    code=code,
                    price=close_p,
                    total_amount_yuan=raw_amt,
                    quote_dt=getattr(quote, "datetime", None),
                )

                # 即時更新當前最新點位至 points（並同步更新對應時間戳）
                pts = self.market_indices[target_key].setdefault("points", [])
                ts_list = self.market_indices[target_key].setdefault("pointTimestamps", [])
                now_epoch = int(datetime.now(timezone(timedelta(hours=8))).timestamp())
                if pts:
                    pts[-1] = round(close_p, 2)
                    if len(ts_list) == len(pts):
                        ts_list[-1] = now_epoch
                else:
                    pts.append(round(close_p, 2))
                    ts_list.append(now_epoch)

                self.indices_dirty = True
                self.last_quote_time = datetime.now(timezone(timedelta(hours=8))).isoformat()
        except Exception as e:
            logger.debug(f"Error parsing index quote callback: {e}")

    def _on_quote_callback(self, quote):
        """由 Solace 執行緒回呼，需輕量無鎖快速合併"""
        try:
            code = getattr(quote, "code", None)
            if not code:
                return

            dt = getattr(quote, "datetime", None)
            if isinstance(dt, datetime):
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
                source_ts = dt.isoformat()
                now_t = dt.time()
            else:
                now_dt = datetime.now(timezone(timedelta(hours=8)))
                source_ts = now_dt.isoformat()
                now_t = now_dt.time()
            self.last_quote_time = source_ts

            simtrade = safe_int(getattr(quote, "simtrade", 0)) or 0
            # 13:25 後收盤試撮判斷：
            # 13:25 ~ 13:30 全市場為收盤試撮時段；13:30 後若 simtrade == 1 亦為暫緩收盤試撮。
            # 此時段跳過試撮價格更新，維持 13:25 前之真實成交價，直到收盤正式成交 (simtrade == 0) 再更新
            is_closing_trial = (simtrade == 1 and now_t >= dtime(13, 25)) or (dtime(13, 25) <= now_t < dtime(13, 30))
            if is_closing_trial:
                return

            last_price = safe_float(getattr(quote, "close", None))
            if last_price is not None and last_price <= 0:
                last_price = None

            open_price = safe_float(getattr(quote, "open", None))
            if open_price is not None and open_price <= 0:
                open_price = None

            high_price = safe_float(getattr(quote, "high", None))
            if high_price is not None and high_price <= 0:
                high_price = None

            low_price = safe_float(getattr(quote, "low", None))
            if low_price is not None and low_price <= 0:
                low_price = None

            tot_vol = safe_int(getattr(quote, "total_volume", None))
            
            bids = getattr(quote, "bid_price", [])
            asks = getattr(quote, "ask_price", [])
            bid = safe_float(bids[0]) if bids and len(bids) > 0 else None
            ask = safe_float(asks[0]) if asks and len(asks) > 0 else None

            # 試撮判定：僅在開盤前試撮 (08:30~09:00) 標記試撮
            is_sim = is_taiwan_trial_matching()

            # 取得即時漲跌與計算昨收參考價 (重要：動態自我校正過期昨收)
            chg_price = safe_float(getattr(quote, "price_chg", None))
            if chg_price is None:
                chg_price = safe_float(getattr(quote, "diff_price", None))

            ref_close = None
            if last_price is not None and chg_price is not None:
                ref_close = round(last_price - chg_price, 2)

            quote_store.update_quote(
                code=code,
                last=last_price,
                bid=bid,
                ask=ask,
                open_price=open_price,
                high=high_price,
                low=low_price,
                total_volume=tot_vol,
                previous_close=ref_close,
                is_simulated=is_sim,
                source_ts=source_ts,
                data_status="live"
            )
            if code == "2330":
                from backend.app.services.tsmc_spread_service import tsmc_spread_service
                if is_sim or simtrade == 1:
                    # 08:30~09:00 試撮期間不把試撮價當作真實成交價，僅更新昨收參考價
                    if ref_close is not None and ref_close > 0:
                        tsmc_spread_service.on_spot_update(
                            prev_close=ref_close,
                            now_dt=dt if isinstance(dt, datetime) else None,
                        )
                else:
                    tsmc_spread_service.on_spot_update(
                        price=last_price,
                        prev_close=ref_close,
                        open_price=open_price,
                        high=high_price,
                        low=low_price,
                        bid=bid,
                        ask=ask,
                        now_dt=dt if isinstance(dt, datetime) else None,
                    )
            if code in self.streaming_quote_codes:
                kline_aggregator.on_stock_quote(
                    code=code,
                    price=last_price,
                    total_volume=tot_vol,
                    quote_dt=dt if isinstance(dt, datetime) else None,
                    simtrade=simtrade,
                )
        except Exception as e:
            logger.debug(f"Error parsing quote callback: {e}")

    def _on_tick_callback(self, *args):
        """由 Solace 執行緒回呼盤中零股 (TickSTKv1)"""
        try:
            tick = args[-1] if args else None
            if not tick:
                return
            code = getattr(tick, "code", None)
            if not code:
                return

            dt = getattr(tick, "datetime", None)
            if isinstance(dt, datetime):
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
                source_ts = dt.isoformat()
                now_t = dt.time()
            else:
                now_dt = datetime.now(timezone(timedelta(hours=8)))
                source_ts = now_dt.isoformat()
                now_t = now_dt.time()
            self.last_quote_time = source_ts

            simtrade = safe_int(getattr(tick, "simtrade", 0)) or 0
            # 13:25 後收盤試撮判斷：
            # 13:25 ~ 13:30 全市場為收盤試撮；13:30 後若 simtrade == 1 亦為暫緩收盤試撮。
            # 此時段跳過試撮價格更新，維持 13:25 前之真實成交價，直到收盤正式成交 (simtrade == 0) 再更新
            is_closing_trial = (simtrade == 1 and now_t >= dtime(13, 25)) or (dtime(13, 25) <= now_t < dtime(13, 30))
            if is_closing_trial:
                return

            close_p = safe_float(getattr(tick, "close", None))
            if close_p is not None and close_p > 0:
                quote_store.update_quote(
                    code=code,
                    odd_lot_last=close_p,
                    odd_lot_source_ts=source_ts
                )
                logger.info(f"Odd lot tick: {code} -> {close_p} (sourceTs: {source_ts})")
        except Exception as e:
            logger.error(f"Error parsing odd lot tick callback: {e}", exc_info=True)

    def _on_order_callback(self, stat: Any, msg: Any):
        """
        Shioaji 委託與成交即時回呼 (Order Event Callback)。
        當委託成交 (StockDeal) 或委託狀態變更 (StockOrder) 時由券商連線直接觸發。
        """
        try:
            stat_name = getattr(stat, "name", str(stat))
            stat_val = getattr(stat, "value", str(stat))
            logger.info(f"Shioaji on_order callback: stat={stat_name}({stat_val}), msg={msg}")

            is_deal = ("Deal" in stat_name) or ("DEAL" in stat_val) or (stat_name == "StockDeal")
            if is_deal:
                self._handle_deal_event(msg)
            else:
                self._handle_order_event(msg)
        except Exception as e:
            logger.error(f"Error handling order callback: {e}", exc_info=True)

    def _handle_deal_event(self, msg: Any):
        """解析 StockDealEvent 並即時透過 WebSocket 廣播成交通知"""
        try:
            def get_val(key, default=""):
                if isinstance(msg, dict):
                    return msg.get(key, default)
                return getattr(msg, key, default)

            code = str(get_val("code", "")).strip()
            if not code:
                return

            action_raw = get_val("action", "Buy")
            action_str = getattr(action_raw, "value", str(action_raw)).replace("Action.", "")
            action_str = "Buy" if "Buy" in action_str else "Sell"

            price = safe_float(get_val("price", 0.0)) or 0.0
            quantity = safe_int(get_val("quantity", 0)) or 0
            if quantity <= 0:
                return

            order_lot_raw = get_val("order_lot", "Common")
            order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")
            is_odd = order_lot_str in ("Odd", "IntradayOdd")
            unit = "股" if is_odd else "張"

            ordno = str(get_val("ordno", "")).strip()
            trade_id = str(get_val("trade_id", "")).strip()
            seqno = str(get_val("seqno", "")).strip()

            deal_key = f"{trade_id}_{ordno}_{seqno}_{code}_{quantity}_{price}"
            if deal_key in self._notified_deal_keys:
                return
            self._notified_deal_keys.add(deal_key)

            name = self.contracts_cache.get(code, {}).get("name", "")
            if not name and hasattr(self.api, "Contracts") and hasattr(self.api.Contracts, "Stocks"):
                try:
                    c_obj = self.api.Contracts.Stocks.get(code)
                    if c_obj:
                        name = getattr(c_obj, "name", "")
                except Exception:
                    pass

            time_str = datetime.now().strftime("%H:%M:%S")
            ts = get_val("ts", 0)
            if ts:
                try:
                    time_str = datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
                except Exception:
                    pass

            deal_payload = {
                "code": code,
                "name": name or code,
                "action": action_str,
                "price": price,
                "quantity": quantity,
                "orderLot": order_lot_str,
                "unit": unit,
                "time": time_str,
                "ordno": ordno,
                "tradeId": trade_id,
            }
            logger.info(f"Broadcasting order deal via WebSocket: {deal_payload}")
            if self._loop and not self._loop.is_closed():
                from backend.app.services.publisher import publisher
                from backend.app.repositories.db import record_intraday_deal_event

                fut = asyncio.run_coroutine_threadsafe(
                    publisher.broadcast_order_deal(deal_payload),
                    self._loop
                )
                fut.add_done_callback(
                    lambda f: logger.info(f"Broadcast order deal completed: {deal_payload.get('code')}") if not f.exception() else logger.error(f"Broadcast order deal failed: {f.exception()}")
                )

                # 即時將盤中真實成交金額寫入口袋成交紀錄 (零股/整股分開計價，不換算)
                deal_shares = quantity if is_odd else quantity * 1000
                total_val = round(price * deal_shares, 2)
                min_fee = 1 if is_odd else 20
                fee = max(min_fee, int(total_val * 0.001425))
                tax = 0
                if action_str == "Sell":
                    info = self.contracts_cache.get(code)
                    sec_upper = str(info["securityType"] if info else "STOCK").upper()
                    tax_rate = 0.003
                    if sec_upper == "BOND" or (code.startswith("00") and code.upper().endswith("B")):
                        tax_rate = 0.0
                    elif code.startswith("00") or sec_upper == "ETF":
                        tax_rate = 0.001
                    tax = int(total_val * tax_rate)
                net_amt = (total_val - tax - fee) if action_str == "Sell" else -(total_val + fee)
                trade_date_str = datetime.now().date().isoformat()
                if ts:
                    try:
                        trade_date_str = datetime.fromtimestamp(float(ts)).date().isoformat()
                    except Exception:
                        pass
                deal_uid = f"{trade_date_str}_ev_{deal_key}"
                asyncio.run_coroutine_threadsafe(
                    record_intraday_deal_event(
                        trade_date=trade_date_str,
                        deal_uid=deal_uid,
                        ordno=ordno,
                        code=code,
                        name=name or code,
                        action=action_str,
                        qty=deal_shares,
                        price=price,
                        total_price=total_val,
                        fee=fee,
                        tax=tax,
                        net_amount=net_amt,
                    ),
                    self._loop,
                )
        except Exception as e:
            logger.error(f"Error in _handle_deal_event: {e}", exc_info=True)

    def _handle_order_event(self, msg: Any):
        """解析 StockOrderEvent 委託狀態變更 (例如成交量增加)"""
        try:
            status_obj = getattr(msg, "status", None) if not isinstance(msg, dict) else msg.get("status")
            order_obj = getattr(msg, "order", None) if not isinstance(msg, dict) else msg.get("order")
            contract_obj = getattr(msg, "contract", None) if not isinstance(msg, dict) else msg.get("contract")

            if not status_obj or not order_obj:
                return

            order_id = getattr(order_obj, "id", "") if not isinstance(order_obj, dict) else order_obj.get("id", "")
            deal_qty = safe_int(getattr(status_obj, "deal_quantity", 0) if not isinstance(status_obj, dict) else status_obj.get("deal_quantity", 0)) or 0
            if deal_qty <= 0 or not order_id:
                return

            prev_deal_qty = self._known_deal_quantities.get(order_id, 0)
            if deal_qty > prev_deal_qty:
                new_filled_qty = deal_qty - prev_deal_qty
                self._known_deal_quantities[order_id] = deal_qty

                if self._initialized_known_deals:
                    code = getattr(contract_obj, "code", "") if not isinstance(contract_obj, dict) else contract_obj.get("code", "")
                    if not code and hasattr(order_obj, "code"):
                        code = getattr(order_obj, "code", "")
                    price = safe_float(getattr(order_obj, "price", 0.0) if not isinstance(order_obj, dict) else order_obj.get("price", 0.0)) or 0.0
                    action_raw = getattr(order_obj, "action", "Buy") if not isinstance(order_obj, dict) else order_obj.get("action", "Buy")
                    action_str = getattr(action_raw, "value", str(action_raw)).replace("Action.", "")
                    action_str = "Buy" if "Buy" in action_str else "Sell"

                    order_lot_raw = getattr(order_obj, "order_lot", "Common") if not isinstance(order_obj, dict) else order_obj.get("order_lot", "Common")
                    order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")
                    unit = "股" if order_lot_str in ("Odd", "IntradayOdd") else "張"

                    ordno = getattr(order_obj, "ordno", "") if not isinstance(order_obj, dict) else order_obj.get("ordno", "")
                    deal_key = f"order_{order_id}_{deal_qty}"
                    if deal_key not in self._notified_deal_keys:
                        self._notified_deal_keys.add(deal_key)
                        name = self.contracts_cache.get(code, {}).get("name", code)
                        deal_payload = {
                            "code": code,
                            "name": name,
                            "action": action_str,
                            "price": price,
                            "quantity": new_filled_qty,
                            "orderLot": order_lot_str,
                            "unit": unit,
                            "time": datetime.now().strftime("%H:%M:%S"),
                            "ordno": str(ordno or ""),
                            "tradeId": order_id,
                        }
                        logger.info(f"Broadcasting order deal from order status event: {deal_payload}")
                        if self._loop and not self._loop.is_closed():
                            from backend.app.services.publisher import publisher
                            fut = asyncio.run_coroutine_threadsafe(
                                publisher.broadcast_order_deal(deal_payload),
                                self._loop
                            )
                            fut.add_done_callback(
                                lambda f: logger.info(f"Broadcast order deal from status event completed: {deal_payload.get('code')}") if not f.exception() else logger.error(f"Broadcast order deal failed: {f.exception()}")
                            )
            else:
                self._known_deal_quantities[order_id] = deal_qty
        except Exception as e:
            logger.error(f"Error in _handle_order_event: {e}", exc_info=True)

    def _subscribe_odd_lot(self, code: str):
        """訂閱個股盤中零股 Tick（含 Solace 總主題限額控管）"""
        if not self.api or not self.is_logged_in:
            return
        if code in self.subscribed_odd_codes:
            return
        if (len(self.subscribed_codes) + len(self.subscribed_odd_codes) + INDEX_TOPICS) >= MAX_SOLACE_TOPICS:
            return
        info = self.contracts_cache.get(code)
        if info and "contract" in info:
            try:
                self.api.subscribe(
                    info["contract"],
                    quote_type=sj.QuoteType.Tick,
                    version=sj.QuoteVersion.v1,
                    intraday_odd=True
                )
                self.subscribed_odd_codes.add(code)
                logger.info(f"Subscribed Odd Lot Tick for {code} (total odd topics: {len(self.subscribed_odd_codes)})")
            except Exception as e:
                logger.warning(f"Failed to subscribe Odd Lot Tick for {code}: {e}")

    def _unsubscribe_odd_lot(self, code: str):
        """退訂個股盤中零股 Tick"""
        if not self.api or not self.is_logged_in:
            return
        if code not in self.subscribed_odd_codes:
            return
        info = self.contracts_cache.get(code)
        if info and "contract" in info:
            try:
                self.api.unsubscribe(
                    info["contract"],
                    quote_type=sj.QuoteType.Tick,
                    version=sj.QuoteVersion.v1,
                    intraday_odd=True
                )
                logger.info(f"Unsubscribed Odd Lot Tick for {code}")
            except Exception as e:
                logger.debug(f"Failed to unsubscribe Odd Lot Tick for {code}: {e}")
        self.subscribed_odd_codes.discard(code)

    def _rebalance_odd_lot_subscriptions(self):
        """
        動態重平衡盤中零股訂閱：
        優先順序 1: 真實持股庫存 (財神庫/財神簿)
        優先順序 2: 前端當前瀏覽群組 (activeGroup)
        優先順序 3: 其他自選股
        嚴格保證 Quote + OddLot + Index 總主題數 <= MAX_SOLACE_TOPICS (195)
        """
        if not self.api or not self.is_logged_in:
            return

        pos_codes = {p["code"] for p in self.stock_positions_detail}
        priority_codes: list[str] = []

        # 0. 財神筆目標下單代號（最高優先級，確保填寫時整股與零股即時推播）
        if getattr(self, "active_order_code", None) and self.active_order_code:
            if self.active_order_code in self.subscribed_codes and self.active_order_code not in priority_codes:
                priority_codes.append(self.active_order_code)

        # 1. 持股庫存最優先
        for c in pos_codes:
            if c in self.subscribed_codes and c not in priority_codes:
                priority_codes.append(c)

        # 2. 目前瀏覽群組次之
        for c in self.active_group_codes:
            if c in self.subscribed_codes and c not in priority_codes:
                priority_codes.append(c)

        # 3. 其他自選股票
        for c in self.subscribed_codes:
            if c not in priority_codes:
                priority_codes.append(c)

        # 計算可用零股配額 (Solace 總上限 195 減去 Quote 與指數主題)
        available_odd_slots = max(0, MAX_SOLACE_TOPICS - len(self.subscribed_codes) - INDEX_TOPICS)
        target_odd_codes = set(priority_codes[:available_odd_slots])

        # 退訂不再需要零股推播的股票
        to_unsub = self.subscribed_odd_codes - target_odd_codes
        for code in to_unsub:
            self._unsubscribe_odd_lot(code)

        # 增訂新納入配額的零股
        to_sub = target_odd_codes - self.subscribed_odd_codes
        for code in to_sub:
            self._subscribe_odd_lot(code)

    def set_active_group_codes(self, codes: set[str]):
        """更新前端目前瀏覽的群組個股，自動動態調整盤中零股訂閱分配"""
        if self.active_group_codes == codes:
            return
        self.active_group_codes = set(codes)
        logger.info(f"Active group codes updated: {len(self.active_group_codes)} codes. Rebalancing odd lot subscriptions...")
        self._rebalance_odd_lot_subscriptions()

    async def async_set_active_group_codes(self, codes: set[str]):
        await self.run_in_broker_executor(self.set_active_group_codes, codes, priority=0)

    def set_active_order_code(self, code: str):
        """更新財神筆當前關注目標代號，保證整股行情與盤中零股優先推播"""
        clean_code = str(code).strip().upper()
        if not clean_code or getattr(self, "active_order_code", None) == clean_code:
            return
        self.active_order_code = clean_code
        logger.info(f"Active order target code set to: {clean_code}")
        # 若該股票尚未被訂閱，則自動加入訂閱並補拉快照
        if clean_code not in self.subscribed_codes:
            self.subscribe_codes({clean_code})
            self._fetch_snapshots([clean_code])
        self._rebalance_odd_lot_subscriptions()

    async def async_set_active_order_code(self, code: str):
        await self.run_in_broker_executor(self.set_active_order_code, code, priority=0)

    def subscribe_codes(self, codes: set[str]):
        """增量訂閱新加入的股票（嚴格控管 Solace 主題總量不超過 195）"""
        to_add = codes - self.subscribed_codes
        if not to_add:
            return

        for code in to_add:
            info = self.contracts_cache.get(code)
            name = info["name"] if info else ""
            exchange = info["exchange"] if info else "TSE"
            sec_type = info["securityType"] if info else "STOCK"
            ref = info["reference"] if info else None
            is_att = info.get("isAttention", False) if info else False
            disp_lvl = info.get("dispositionLevel", 0) if info else 0
            disp_period = info.get("dispositionPeriod") if info else None
            
            # 初始化 quote store 記錄
            quote_store.init_or_get_quote(
                code,
                name=name,
                exchange=exchange,
                security_type=sec_type,
                is_attention=is_att,
                disposition_level=disp_lvl,
                disposition_period=disp_period
            )
            if ref is not None:
                quote_store.update_quote(
                    code=code,
                    previous_close=ref,
                    limit_up=info.get("limitUp") if info else None,
                    limit_down=info.get("limitDown") if info else None,
                )

        # 批次取得快照
        self._fetch_snapshots(list(to_add))

        # 呼叫 Shioaji API 訂閱即時行情 (嚴格限額控管)
        if self.api and self.is_logged_in:
            for code in to_add:
                info = self.contracts_cache.get(code)
                if info and "contract" in info:
                    # 若主題總數即將超標，優先釋放非關鍵零股主題以容納整股 Quote
                    while (len(self.subscribed_codes) + len(self.subscribed_odd_codes) + INDEX_TOPICS) >= MAX_SOLACE_TOPICS:
                        pos_codes = {p["code"] for p in self.stock_positions_detail}
                        evictable = [c for c in self.subscribed_odd_codes if c not in pos_codes and c not in self.active_group_codes]
                        if not evictable:
                            evictable = [c for c in self.subscribed_odd_codes if c not in pos_codes]
                        if not evictable and self.subscribed_odd_codes:
                            evictable = list(self.subscribed_odd_codes)
                        if evictable:
                            self._unsubscribe_odd_lot(evictable[0])
                        else:
                            break

                    if (len(self.subscribed_codes) + len(self.subscribed_odd_codes) + INDEX_TOPICS) < MAX_SOLACE_TOPICS:
                        try:
                            self.api.subscribe(
                                info["contract"],
                                quote_type=sj.QuoteType.Quote,
                                version=sj.QuoteVersion.v1
                            )
                            self.subscribed_codes.add(code)
                            self.streaming_quote_codes.add(code)
                            logger.info(f"Subscribed Quote for {code}")
                        except Exception as e:
                            logger.error(f"Failed to subscribe Quote for {code}: {e}")
                    else:
                        logger.warning(f"Solace topic limit reached ({MAX_SOLACE_TOPICS}), skipping Quote stream for {code}")
                        self.subscribed_codes.add(code)
                else:
                    self.subscribed_codes.add(code)

            # 動態重新分配盤中零股訂閱配額
            self._rebalance_odd_lot_subscriptions()
        else:
            for code in to_add:
                self.subscribed_codes.add(code)

    def unsubscribe_codes(self, codes: set[str]):
        """取消訂閱不再使用的股票"""
        for code in codes:
            if code in self.subscribed_odd_codes:
                self._unsubscribe_odd_lot(code)
            if code in self.subscribed_codes:
                info = self.contracts_cache.get(code)
                if self.api and self.is_logged_in and info and "contract" in info:
                    try:
                        self.api.unsubscribe(
                            info["contract"],
                            quote_type=sj.QuoteType.Quote,
                            version=sj.QuoteVersion.v1
                        )
                        logger.info(f"Unsubscribed Quote for {code}")
                    except Exception as e:
                        logger.error(f"Failed to unsubscribe Quote for {code}: {e}")
                self.subscribed_codes.discard(code)
                self.streaming_quote_codes.discard(code)
                quote_store.remove_quote(code)

        # 釋放後重新平衡零股配額
        self._rebalance_odd_lot_subscriptions()

    async def async_subscribe_codes(self, codes: set[str], timeout: float = 3.0):
        """非同步執行緒隔離訂閱行情與批次快照，絕不阻塞主 asyncio 事件迴圈"""
        if not codes:
            return
        try:
            await asyncio.wait_for(
                self.run_in_broker_executor(self.subscribe_codes, codes, priority=0),
                timeout=timeout
            )
        except asyncio.TimeoutError:
            logger.warning(f"subscribe_codes timed out after {timeout}s for codes: {codes}")
        except Exception as e:
            logger.error(f"Error in async_subscribe_codes: {e}")

    async def async_unsubscribe_codes(self, codes: set[str], timeout: float = 3.0):
        """非同步執行緒隔離退訂行情，絕不阻塞主 asyncio 事件迴圈"""
        if not codes:
            return
        try:
            await asyncio.wait_for(
                self.run_in_broker_executor(self.unsubscribe_codes, codes, priority=0),
                timeout=timeout
            )
        except asyncio.TimeoutError:
            logger.warning(f"unsubscribe_codes timed out after {timeout}s for codes: {codes}")
        except Exception as e:
            logger.error(f"Error in async_unsubscribe_codes: {e}")

    def _fetch_snapshots(self, codes: list[str]):
        """透過一次性 snapshot 初始化個股資料"""
        if not self.api or not self.is_logged_in:
            return
        
        contracts_to_snap = []
        for code in codes:
            info = self.contracts_cache.get(code)
            if info and "contract" in info:
                contracts_to_snap.append(info["contract"])

        if not contracts_to_snap:
            return

        try:
            snaps = self.api.snapshots(contracts_to_snap)
            for s in snaps:
                code = str(s.code)
                last_price = safe_float(s.close)
                if last_price is not None and last_price <= 0:
                    last_price = None

                open_price = safe_float(s.open)
                if open_price is not None and open_price <= 0:
                    open_price = None

                high_price = safe_float(s.high)
                if high_price is not None and high_price <= 0:
                    high_price = None

                low_price = safe_float(s.low)
                if low_price is not None and low_price <= 0:
                    low_price = None

                chg_price = safe_float(s.change_price)
                ref_close = (last_price - chg_price) if (last_price is not None and chg_price is not None) else None
                
                # 如果快取有 reference
                if ref_close is None:
                    info = self.contracts_cache.get(code)
                    if info and info.get("reference"):
                        ref_close = info["reference"]

                ts_str = None
                if getattr(s, "ts", None):
                    try:
                        ts_str = datetime.fromtimestamp(s.ts / 1e9, tz=timezone.utc).isoformat()
                    except Exception:
                        pass

                info_item = self.contracts_cache.get(code)
                quote_store.update_quote(
                    code=code,
                    last=last_price,
                    bid=safe_float(s.buy_price),
                    ask=safe_float(s.sell_price),
                    open_price=open_price,
                    high=high_price,
                    low=low_price,
                    total_volume=safe_int(s.total_volume),
                    previous_close=ref_close,
                    limit_up=info_item.get("limitUp") if info_item else None,
                    limit_down=info_item.get("limitDown") if info_item else None,
                    source_ts=ts_str,
                    data_status="live" if is_taiwan_market_open() else "closed"
                )
            logger.info(f"Loaded snapshots for {len(snaps)} contracts.")
        except Exception as e:
            logger.error(f"Error fetching snapshots: {e}")

    async def _mock_ticks_loop(self):
        """自動模式：僅在週末或非營業時段產生輔助跳動，營業日盤中與試撮時段嚴格自動停止"""
        logger.info("Mock ticks loop started in AUTO mode.")
        while True:
            try:
                await asyncio.sleep(2.0)
                # 營業日時段 (08:30~13:35) 絕對不進行任何模擬
                if is_taiwan_trading_or_trial_day_hours():
                    continue
                # 非模擬模式且未明確強制開啟盤後跳動時不模擬
                if not settings.SJ_SIMULATION and not settings.ENABLE_OFFHOURS_MOCK_TICKS:
                    continue
                if not self.subscribed_codes:
                    continue
                # 隨機挑選 1 ~ 3 檔
                chosen_codes = random.sample(list(self.subscribed_codes), min(3, len(self.subscribed_codes)))
                for code in chosen_codes:
                    _, all_q = quote_store.get_all_quotes()
                    curr = all_q.get(code)
                    if not curr or curr.last is None:
                        continue
                    # 決定 tick size
                    p = curr.last
                    tick = 0.05 if p < 50 else (0.1 if p < 100 else (0.5 if p < 500 else 1.0))
                    direction = random.choice([-1, 0, 1])
                    new_last = round(curr.last + direction * tick, 2)
                    new_vol = (curr.totalVolume or 100) + random.randint(1, 20)
                    quote_store.update_quote(
                        code=code,
                        last=new_last,
                        bid=round(new_last - tick, 2),
                        ask=round(new_last + tick, 2),
                        total_volume=new_vol,
                        is_simulated=is_taiwan_trial_matching(),
                        source_ts=datetime.now(timezone.utc).isoformat(),
                        data_status="live"
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Error in mock loop: {e}")

    def place_order(
        self,
        code: str,
        action: str,
        quantity: int,
        unit: str = "lot",
        price_type: str = "limit",
        price: float = 0.0,
        order_lot: Optional[str] = None,
    ) -> dict[str, Any]:
        """送出委託單至永豐金證券"""
        if not self.api or not self.is_logged_in:
            raise RuntimeError("Shioaji 尚未連線或未登入")

        if int(quantity) <= 0:
            raise ValueError("下單數量不合理（委託數量必須大於 0）")

        code = code.strip().upper()
        contract = None
        if code in self.contracts_cache:
            contract = self.contracts_cache[code].get("contract")

        if not contract:
            try:
                if hasattr(self.api.Contracts, "Stocks"):
                    contract = getattr(self.api.Contracts.Stocks, "TSE", {}).get(code) or getattr(self.api.Contracts.Stocks, "OTC", {}).get(code)
            except Exception:
                pass

        if not contract:
            try:
                contract = self.api.Contracts.Stocks[code]
            except Exception:
                pass

        if not contract:
            raise ValueError(f"找不到商品代碼 {code} 之證券合約")

        act = sj.Action.Buy if action.lower() == "buy" else sj.Action.Sell

        # 決定委託類別 (StockOrderLot)
        # 支援: Common(盤中整股), IntradayOdd(盤中零股), Fixing(盤後定價), Odd(盤後零股)
        if order_lot:
            lot_lower = str(order_lot).lower()
            if "fixing" in lot_lower:
                chosen_lot = sj.StockOrderLot.Fixing
            elif "intraday" in lot_lower:
                chosen_lot = sj.StockOrderLot.IntradayOdd
            elif "odd" in lot_lower:
                chosen_lot = sj.StockOrderLot.Odd
            else:
                chosen_lot = sj.StockOrderLot.Common
        else:
            unit_lower = unit.lower()
            if unit_lower == "fixing":
                chosen_lot = sj.StockOrderLot.Fixing
            elif unit_lower == "odd":
                chosen_lot = sj.StockOrderLot.Odd
            elif unit_lower == "share":
                chosen_lot = sj.StockOrderLot.IntradayOdd
            else:
                chosen_lot = sj.StockOrderLot.Common

        # 若為盤後定價 (Fixing)，價格依交易所法規必須以今日收盤價申報
        if chosen_lot == sj.StockOrderLot.Fixing:
            p_type = sj.StockPriceType.LMT
            if float(price) <= 0:
                quote = getattr(self, "quotes_cache", {}).get(code, {})
                ref_price = quote.get("close") or quote.get("last") or quote.get("previousClose") or getattr(contract, "reference", 0.0) or 0.0
                order_price = float(ref_price)
            else:
                order_price = float(price)
        else:
            is_mkt = (price_type.lower() == "market")
            p_type = sj.StockPriceType.MKT if is_mkt else sj.StockPriceType.LMT
            order_price = 0.0 if is_mkt else float(price)

        account = getattr(self, "stock_account", None)
        if not account and hasattr(self.api, "stock_account"):
            account = self.api.stock_account

        if not account:
            raise RuntimeError("找不到可用的台股證券帳號！")

        order = self.api.Order(
            action=act,
            price=order_price,
            quantity=int(quantity),
            price_type=p_type,
            order_type=sj.OrderType.ROD,
            order_lot=chosen_lot,
            order_cond=sj.StockOrderCond.Cash,
            account=account
        )

        logger.info(f"Submitting Shioaji order: code={code}, action={action}, qty={quantity}, unit={unit}, order_lot={chosen_lot}, price={order_price}, price_type={p_type}")
        trade = self.api.place_order(contract, order)

        try:
            self.api.update_status(account=account)
        except Exception:
            pass

        status_code = str(getattr(trade.status, "status_code", "") or "").strip()
        status_raw = getattr(trade.status, "status", "")
        status_str = getattr(status_raw, "value", str(status_raw)).replace("OrderStatus.", "")
        op_msg = getattr(trade.status, "msg", "")

        is_failed = (
            status_str in ("Failed", "OrderStatus.Failed")
            or (status_code and status_code not in ("0", "00", "R", "") and status_str not in ("Submitted", "PendingSubmit", "PreSubmitted", "PartFilled", "Filled"))
        )

        if is_failed:
            logger.warning(f"Shioaji order rejected/failed: code={code}, status={status_str}, statusCode={status_code}, msg={op_msg}")
            return {
                "success": False,
                "orderId": getattr(trade.order, "id", ""),
                "status": status_str or "Failed",
                "statusCode": status_code,
                "message": op_msg or f"券商/交易所退單 (代碼 {status_code or 'Failed'})"
            }

        unit_str = "張" if unit == "lot" else "股"
        price_str = "市價" if is_mkt else f"${order_price}"

        if status_str == "PreSubmitted" or status_code == "R":
            return {
                "success": True,
                "orderId": getattr(trade.order, "id", ""),
                "status": "PreSubmitted",
                "statusCode": status_code or "R",
                "message": f"預約單已成功受理 (代碼 R)！【{trade.order.action} {code}】{quantity}{unit_str} @ {price_str}（等待開盤/定盤時段撮合）"
            }

        return {
            "success": True,
            "orderId": getattr(trade.order, "id", ""),
            "status": status_str or "Submitted",
            "statusCode": status_code or "00",
            "message": f"委託成功送出！【{trade.order.action} {code}】{quantity}{unit_str} @ {price_str}"
        }

    def fetch_orders(self) -> list[dict[str, Any]]:
        """取得今日所有證券委託單與成交狀態 (含手動清空已取消單過濾與 08:25 開盤前自動清除)"""
        if not self.api or not self.is_logged_in:
            return []
        account = getattr(self, "stock_account", None)
        if not account and hasattr(self.api, "stock_account"):
            account = self.api.stock_account
        if not account:
            return []
        
        try:
            self.api.update_status(account=account)
        except Exception as e:
            logger.warning(f"Error calling update_status: {e}")

        now = datetime.now()
        # 決定基準截止點：營業日 08:25 開盤前自動清空前一日成交單；
        # 盤後 15:00 至夜間與清晨均完整保留成交單供檢視當日成交結果
        auto_cutoff = get_market_order_cutoff(now)
        if auto_cutoff.tzinfo is not None:
            auto_cutoff = auto_cutoff.astimezone().replace(tzinfo=None)

        orders: list[dict[str, Any]] = []
        try:
            trades = self.api.list_trades()
            for t in trades:
                order_id = getattr(t.order, "id", "")
                if not order_id:
                    continue

                code = getattr(t.contract, "code", "")
                name = self.contracts_cache.get(code, {}).get("name", "")
                if not name and hasattr(self.api, "Contracts") and hasattr(self.api.Contracts, "Stocks"):
                    try:
                        c_obj = self.api.Contracts.Stocks.get(code)
                        if c_obj:
                            name = getattr(c_obj, "name", "")
                    except Exception:
                        pass

                action_raw = getattr(t.order, "action", "Buy")
                action_str = getattr(action_raw, "value", str(action_raw)).replace("Action.", "")

                order_lot_raw = getattr(t.order, "order_lot", "Common")
                order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")

                price_type_raw = getattr(t.order, "price_type", "LMT")
                price_type_str = getattr(price_type_raw, "value", str(price_type_raw)).replace("StockPriceType.", "").replace("PriceType.", "")

                status_raw = getattr(t.status, "status", "Pending")
                status_str = getattr(status_raw, "value", str(status_raw)).replace("OrderStatus.", "")

                order_dt_raw = getattr(t.status, "order_datetime", None)
                order_dt: Optional[datetime] = None
                if isinstance(order_dt_raw, datetime):
                    order_dt = order_dt_raw
                elif isinstance(order_dt_raw, (int, float)):
                    try:
                        order_dt = datetime.fromtimestamp(order_dt_raw)
                    except Exception:
                        pass
                elif isinstance(order_dt_raw, str):
                    try:
                        order_dt = datetime.fromisoformat(order_dt_raw)
                    except Exception:
                        pass

                if order_dt and order_dt.tzinfo is not None:
                    order_dt = order_dt.astimezone().replace(tzinfo=None)

                # 營業日開盤 08:25 前之歷史單自動排除
                if order_dt and order_dt < auto_cutoff:
                    continue

                if order_dt:
                    time_str = order_dt.strftime("%H:%M:%S")
                else:
                    time_str = "--:--:--"

                orig_qty = safe_int(getattr(t.order, "quantity", 0)) or 0
                deal_qty = safe_int(getattr(t.status, "deal_quantity", 0)) or 0
                cancel_qty = safe_int(getattr(t.status, "cancel_quantity", 0)) or 0

                is_active = status_str in ("Submitted", "PendingSubmit", "PreSubmitted", "PartFilled")
                active_qty = max(0, orig_qty - cancel_qty - deal_qty) if is_active else 0
                if not is_active and status_str == "Filled":
                    active_qty = 0

                # 僅過濾手動清空之已取消/失效歷史單；進行中之掛單待撮合單（active_qty > 0）與當日成交單完整保留
                is_order_active = is_active and active_qty > 0
                is_order_filled = (status_str == "Filled") or (deal_qty > 0)
                cleared_order_ids = getattr(self, "_cleared_order_ids", None)
                if not is_order_active and not is_order_filled and cleared_order_ids and order_id in cleared_order_ids:
                    continue

                orig_price = safe_float(getattr(t.order, "price", 0.0)) or 0.0
                mod_price = safe_float(getattr(t.status, "modified_price", 0.0)) or 0.0
                if getattr(self, "_order_modified_prices", None) and order_id in self._order_modified_prices:
                    mod_price = self._order_modified_prices[order_id]
                display_price = mod_price if mod_price > 0 else orig_price

                can_cancel = is_active and active_qty > 0
                can_update_price = can_cancel and price_type_str == "LMT" and order_lot_str not in ("Fixing", "Odd")
                can_update_qty = can_cancel and active_qty > 1

                orders.append({
                    "id": order_id,
                    "ordno": getattr(t.order, "ordno", "") or "",
                    "code": code,
                    "name": name or code,
                    "action": action_str,
                    "price": display_price,
                    "originalPrice": orig_price,
                    "modifiedPrice": mod_price,
                    "priceType": price_type_str,
                    "qty": active_qty if is_active else orig_qty,
                    "originalQty": orig_qty,
                    "dealQty": deal_qty,
                    "cancelQty": cancel_qty,
                    "orderLot": order_lot_str,
                    "status": status_str,
                    "statusCode": getattr(t.status, "status_code", "") or "",
                    "msg": getattr(t.status, "msg", "") or "",
                    "time": time_str,
                    "canCancel": can_cancel,
                    "canUpdatePrice": can_update_price,
                    "canUpdateQty": can_update_qty,
                })

                # 追蹤已知成交數量，確保輪詢或更新委託清單時若有新成交也能即時廣播
                if deal_qty > 0 and order_id:
                    prev_deal = self._known_deal_quantities.get(order_id, 0)
                    if deal_qty > prev_deal:
                        diff = deal_qty - prev_deal
                        self._known_deal_quantities[order_id] = deal_qty
                        if self._initialized_known_deals:
                            deal_key = f"fetch_{order_id}_{deal_qty}"
                            if deal_key not in self._notified_deal_keys:
                                self._notified_deal_keys.add(deal_key)
                                is_odd = order_lot_str in ("Odd", "IntradayOdd")
                                unit = "股" if is_odd else "張"
                                deal_payload = {
                                    "code": code,
                                    "name": name or code,
                                    "action": action_str,
                                    "price": display_price,
                                    "quantity": diff,
                                    "orderLot": order_lot_str,
                                    "unit": unit,
                                    "time": time_str,
                                    "ordno": getattr(t.order, "ordno", "") or "",
                                    "tradeId": order_id,
                                }
                                logger.info(f"Detected new deal in fetch_orders: {deal_payload}")
                                if self._loop and not self._loop.is_closed():
                                    from backend.app.services.publisher import publisher
                                    fut = asyncio.run_coroutine_threadsafe(
                                        publisher.broadcast_order_deal(deal_payload),
                                        self._loop
                                    )
                                    fut.add_done_callback(
                                        lambda f: logger.info(f"Broadcast order deal from fetch_orders completed: {deal_payload.get('code')}") if not f.exception() else logger.error(f"Broadcast order deal failed: {f.exception()}")
                                    )
                    else:
                        self._known_deal_quantities[order_id] = deal_qty

            self._initialized_known_deals = True
        except Exception as e:
            logger.error(f"Error fetching orders from Shioaji: {e}", exc_info=True)

        orders.sort(key=lambda x: x["time"], reverse=True)
        return orders

    def clear_orders(self) -> dict[str, Any]:
        """手動清空今日已取消/失效之委託單（完整保留掛單中之委託單與今日成交單）"""
        if not hasattr(self, "_cleared_order_ids") or self._cleared_order_ids is None:
            self._cleared_order_ids = set()

        cleared_count = 0
        if self.api and self.is_logged_in:
            try:
                account = getattr(self, "stock_account", None)
                if not account and hasattr(self.api, "stock_account"):
                    account = self.api.stock_account
                if account:
                    try:
                        self.api.update_status(account=account)
                    except Exception:
                        pass
                trades = self.api.list_trades()
                for t in trades:
                    order_id = getattr(t.order, "id", "")
                    if not order_id:
                        continue

                    status_raw = getattr(t.status, "status", "Pending")
                    status_str = getattr(status_raw, "value", str(status_raw)).replace("OrderStatus.", "")

                    orig_qty = safe_int(getattr(t.order, "quantity", 0)) or 0
                    deal_qty = safe_int(getattr(t.status, "deal_quantity", 0)) or 0
                    cancel_qty = safe_int(getattr(t.status, "cancel_quantity", 0)) or 0

                    is_active = status_str in ("Submitted", "PendingSubmit", "PreSubmitted", "PartFilled")
                    active_qty = max(0, orig_qty - cancel_qty - deal_qty) if is_active else 0

                    # 進行中之掛單（active_qty > 0）與當日已成交單（status == 'Filled' 或 deal_qty > 0）一律保留，僅清除已取消/失敗之委託單
                    is_order_active = is_active and active_qty > 0
                    is_order_filled = (status_str == "Filled") or (deal_qty > 0)

                    if not is_order_active and not is_order_filled:
                        if order_id not in self._cleared_order_ids:
                            self._cleared_order_ids.add(order_id)
                            cleared_count += 1
            except Exception as e:
                logger.error(f"Error checking trades in clear_orders: {e}", exc_info=True)

        self._orders_cleared_at = datetime.now()
        logger.info(f"User manually cleared {cleared_count} cancelled orders (total cleared: {len(self._cleared_order_ids)}) at {self._orders_cleared_at}")
        return {
            "success": True,
            "message": f"今日已取消委託單已清空（已清除 {cleared_count} 筆已取消單，成交單與進行中掛單已保留）",
            "clearedCount": cleared_count,
            "clearedAt": self._orders_cleared_at.isoformat()
        }

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        """取消特定委託單"""
        if not self.api or not self.is_logged_in:
            raise RuntimeError("Shioaji 尚未連線或未登入")

        account = getattr(self, "stock_account", None)
        if not account and hasattr(self.api, "stock_account"):
            account = self.api.stock_account
        if not account:
            raise RuntimeError("找不到可用的台股證券帳號！")

        self.api.update_status(account=account)
        trades = self.api.list_trades()
        target_trade = next((t for t in trades if getattr(t.order, "id", "") == order_id), None)
        if not target_trade:
            raise ValueError(f"找不到委託單號 {order_id}")

        code = getattr(target_trade.contract, "code", "")
        name = self.contracts_cache.get(code, {}).get("name", code)
        self.api.cancel_order(trade=target_trade)
        try:
            self.api.update_status(account=account)
        except Exception:
            pass

        return {
            "success": True,
            "orderId": order_id,
            "message": f"已成功送出撤單委託【{code} {name}】"
        }

    def update_order(self, order_id: str, new_price: Optional[float] = None, new_qty: Optional[int] = None) -> dict[str, Any]:
        """修改委託價格或減量"""
        if not self.api or not self.is_logged_in:
            raise RuntimeError("Shioaji 尚未連線或未登入")

        account = getattr(self, "stock_account", None)
        if not account and hasattr(self.api, "stock_account"):
            account = self.api.stock_account
        if not account:
            raise RuntimeError("找不到可用的台股證券帳號！")

        self.api.update_status(account=account)
        trades = self.api.list_trades()
        target_trade = next((t for t in trades if getattr(t.order, "id", "") == order_id), None)
        if not target_trade:
            raise ValueError(f"找不到委託單號 {order_id}")

        order_lot_raw = getattr(target_trade.order, "order_lot", "Common")
        order_lot_str = getattr(order_lot_raw, "value", str(order_lot_raw)).replace("StockOrderLot.", "")

        orig_qty = safe_int(getattr(target_trade.order, "quantity", 0)) or 0
        cancel_qty = safe_int(getattr(target_trade.status, "cancel_quantity", 0)) or 0
        deal_qty = safe_int(getattr(target_trade.status, "deal_quantity", 0)) or 0
        current_active_qty = max(0, orig_qty - cancel_qty - deal_qty)

        code = getattr(target_trade.contract, "code", "")
        name = self.contracts_cache.get(code, {}).get("name", code)

        if not hasattr(self, "_order_modified_prices"):
            self._order_modified_prices = {}

        kwargs = {"trade": target_trade}

        # 1. 處理改量 (依交易所法規只能減少，不能增加)
        if new_qty is not None:
            if current_active_qty <= 1:
                raise ValueError(f"目前剩餘委託量僅為 {current_active_qty}，無法再減量！若欲取消請直接使用「撤單」。")
            if new_qty >= current_active_qty:
                raise ValueError(f"改量依法規只能減少！目前剩餘數量為 {current_active_qty}，請輸入小於該值的數量。")
            if new_qty <= 0:
                raise ValueError("修改後數量必須大於 0！若欲全數取消請直接使用「撤單」。")
            qty_to_reduce = current_active_qty - new_qty
            kwargs["qty"] = qty_to_reduce

        # 2. 處理改價
        if new_price is not None:
            if order_lot_str in ("Fixing", "Odd"):
                raise ValueError("台股交易所規範：盤後交易（盤後定價與盤後零股）均不支援線上改價！若欲變更價格請先撤單後重新送單。")
            if new_price <= 0:
                raise ValueError("委託價格必須大於 0")
            if "Common" in order_lot_str:
                kwargs["price"] = float(new_price)
            else:
                # 盤中零股依法規不可直接改價，執行背景智慧撤單重下
                self.api.cancel_order(trade=target_trade)
                target_qty = new_qty if new_qty is not None else current_active_qty
                contract = None
                if code in self.contracts_cache:
                    contract = self.contracts_cache[code].get("contract")
                if not contract:
                    contract = target_trade.contract
                
                new_order = sj.StockOrder(
                    action=target_trade.order.action,
                    price=float(new_price),
                    quantity=int(target_qty),
                    price_type=sj.StockPriceType.LMT,
                    order_type=sj.OrderType.ROD,
                    order_lot=target_trade.order.order_lot,
                    order_cond=sj.StockOrderCond.Cash,
                    account=account
                )
                new_trade = self.api.place_order(contract, new_order)
                try:
                    self.api.update_status(account=account)
                except Exception:
                    pass
                new_id = getattr(new_trade.order, "id", "")
                self._order_modified_prices[order_id] = float(new_price)
                if new_id:
                    self._order_modified_prices[new_id] = float(new_price)
                return {
                    "success": True,
                    "type": "smart_replace",
                    "orderId": new_id or order_id,
                    "message": f"零股已成功撤單重下：【{code} {name}】改價為 ${new_price}，新單號: {new_id}"
                }

        # 送出直接改單 (整張改價/減量，或零股直接減量)
        if "price" in kwargs or "qty" in kwargs:
            self.api.update_order(**kwargs)
            try:
                self.api.update_status(account=account)
            except Exception:
                pass
            if new_price is not None:
                self._order_modified_prices[order_id] = float(new_price)
            
            changes = []
            if new_price is not None:
                changes.append(f"改價為 ${new_price}")
            if new_qty is not None:
                changes.append(f"數量減少為 {new_qty}")
            return {
                "success": True,
                "orderId": order_id,
                "message": f"委託修改成功：【{code} {name}】" + "，".join(changes)
            }

        raise ValueError("未指定任何修改項目 (請輸入新價格或新數量)")

    def _get_tsmc_spread_contracts(self):
        """取得台積電現貨 (2330) 與台積電期貨近月 (CDFR1) 合約物件"""
        if not self.api:
            return None, None
        stock_2330 = None
        try:
            stock_2330 = self.api.Contracts.Stocks["2330"]
        except Exception:
            stock_2330 = None
        cdf_group = getattr(getattr(self.api.Contracts, "Futures", None), "CDF", None)
        cdf_r1 = getattr(cdf_group, "CDFR1", None) if cdf_group else None
        if cdf_r1 is not None:
            from backend.app.services.tsmc_spread_service import tsmc_spread_service
            actual_code = getattr(cdf_r1, "target_code", None) or getattr(cdf_r1, "code", None)
            tsmc_spread_service.set_futures_contract_meta(
                code=actual_code,
                name=getattr(cdf_r1, "name", None),
                delivery_date=str(getattr(cdf_r1, "delivery_date", "") or "") or None,
            )
        return stock_2330, cdf_r1

    def _on_fop_quote_callback(self, exchange, quote):
        """期貨/選擇權 Quote v1 回呼 (處理台積電期貨 CDFR1 即時報價)"""
        try:
            from backend.app.services.tsmc_spread_service import tsmc_spread_service
            q_code = getattr(quote, "code", None)
            if not tsmc_spread_service.matches_futures_code(q_code):
                return

            dt = getattr(quote, "datetime", None)
            if isinstance(dt, datetime):
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
            else:
                dt = datetime.now(timezone(timedelta(hours=8)))

            simtrade = safe_int(getattr(quote, "simtrade", 0)) or 0
            if simtrade == 1 and dt.time() >= dtime(13, 25):
                return

            close_p = safe_float(getattr(quote, "close", None))
            if close_p is not None and close_p <= 0:
                close_p = None
            open_p = safe_float(getattr(quote, "open", None))
            if open_p is not None and open_p <= 0:
                open_p = None
            high_p = safe_float(getattr(quote, "high", None))
            if high_p is not None and high_p <= 0:
                high_p = None
            low_p = safe_float(getattr(quote, "low", None))
            if low_p is not None and low_p <= 0:
                low_p = None

            bids = getattr(quote, "bid_price", [])
            asks = getattr(quote, "ask_price", [])
            bid = safe_float(bids[0]) if bids and len(bids) > 0 else None
            ask = safe_float(asks[0]) if asks and len(asks) > 0 else None
            ref_p = safe_float(getattr(quote, "reference", None))

            tsmc_spread_service.on_futures_update(
                price=close_p,
                prev_close=ref_p,
                open_price=open_p,
                high=high_p,
                low=low_p,
                bid=bid,
                ask=ask,
                now_dt=dt,
            )
        except Exception as e:
            logger.debug(f"Error parsing fop quote callback: {e}")

    def sync_tsmc_spread_subscription(self, enable: bool) -> bool:
        """訂閱或退訂台積電期貨 (CDFR1) Quote 串流；日盤外自動退訂以節省流量與額度"""
        if not self.api or not self.is_connected:
            return False
        from backend.app.services.tsmc_spread_service import tsmc_spread_service
        stock_2330, cdf_r1 = self._get_tsmc_spread_contracts()

        if enable:
            if stock_2330 and "2330" not in self.subscribed_codes:
                try:
                    self.subscribe_codes({"2330"})
                except Exception as e:
                    logger.warning(f"Failed to subscribe 2330 for spread radar: {e}")

            if cdf_r1 and not tsmc_spread_service.futures_subscribed:
                try:
                    self.api.subscribe(cdf_r1, quote_type=sj.QuoteType.Quote, version=sj.QuoteVersion.v1)
                    tsmc_spread_service.futures_subscribed = True
                    logger.info(f"Subscribed TSMC futures Quote: {getattr(cdf_r1, 'code', 'CDFR1')}")
                except Exception as e:
                    logger.warning(f"Failed to subscribe TSMC futures Quote: {e}")
            return tsmc_spread_service.futures_subscribed
        else:
            if cdf_r1 and tsmc_spread_service.futures_subscribed:
                try:
                    self.api.unsubscribe(cdf_r1, quote_type=sj.QuoteType.Quote, version=sj.QuoteVersion.v1)
                    tsmc_spread_service.futures_subscribed = False
                    logger.info(f"Unsubscribed TSMC futures Quote: {getattr(cdf_r1, 'code', 'CDFR1')}")
                except Exception as e:
                    logger.warning(f"Failed to unsubscribe TSMC futures Quote: {e}")
            return False

    def refresh_tsmc_spread_snapshot(self, ensure_subscription: bool = False) -> None:
        """抓取台積電現貨 (2330) 與台積電期貨 (CDFR1) 最新快照"""
        if not self.api or not self.is_connected:
            return
        from backend.app.services.tsmc_spread_service import tsmc_spread_service
        stock_2330, cdf_r1 = self._get_tsmc_spread_contracts()
        targets = [c for c in (stock_2330, cdf_r1) if c is not None]
        if not targets:
            return

        try:
            snaps = self.api.snapshots(targets)
            now_dt = datetime.now(timezone(timedelta(hours=8)))
            for s in snaps:
                s_code = str(getattr(s, "code", "") or "")
                close_p = safe_float(getattr(s, "close", None))
                ref_p = safe_float(getattr(s, "reference", None))
                open_p = safe_float(getattr(s, "open", None))
                high_p = safe_float(getattr(s, "high", None))
                low_p = safe_float(getattr(s, "low", None))
                bid = safe_float(getattr(s, "buy_price", None))
                ask = safe_float(getattr(s, "sell_price", None))

                if s_code == "2330":
                    contract_ref = safe_float(getattr(stock_2330, "reference", None)) if stock_2330 else None
                    eff_ref = ref_p if (ref_p and ref_p > 0) else contract_ref
                    tsmc_spread_service.on_spot_update(
                        price=close_p,
                        prev_close=eff_ref,
                        open_price=open_p,
                        high=high_p,
                        low=low_p,
                        bid=bid,
                        ask=ask,
                        now_dt=now_dt,
                    )
                elif tsmc_spread_service.matches_futures_code(s_code):
                    contract_ref = safe_float(getattr(cdf_r1, "reference", None)) if cdf_r1 else None
                    eff_ref = ref_p if (ref_p and ref_p > 0) else contract_ref
                    tsmc_spread_service.on_futures_update(
                        price=close_p,
                        prev_close=eff_ref,
                        open_price=open_p,
                        high=high_p,
                        low=low_p,
                        bid=bid,
                        ask=ask,
                        now_dt=now_dt,
                    )
        except Exception as e:
            logger.warning(f"Failed to snapshot TSMC spread contracts: {e}")

        if tsmc_spread_service.needs_day_backfill():
            self.backfill_tsmc_day_kbars(stock_2330, cdf_r1)

        if ensure_subscription:
            self.sync_tsmc_spread_subscription(True)

    def backfill_tsmc_day_kbars(self, stock_2330=None, cdf_r1=None) -> None:
        """回補最近一個交易日 (09:00~13:30) 台積電現貨與期貨 1 分 K 對齊序列"""
        if not self.api or not self.is_connected:
            return
        if stock_2330 is None or cdf_r1 is None:
            stock_2330, cdf_r1 = self._get_tsmc_spread_contracts()
        if stock_2330 is None or cdf_r1 is None:
            return

        from backend.app.services.tsmc_spread_service import tsmc_spread_service, TW_TZ
        now_dt = datetime.now(TW_TZ)

        try:
            # 往前找最近有日盤 2330 成交的交易日（最多 6 天）
            target_date_str = None
            kb_spot = None
            for offset in range(6):
                cand_dt = now_dt - timedelta(days=offset)
                if cand_dt.weekday() >= 5:
                    continue
                d_str = cand_dt.strftime("%Y-%m-%d")
                res_s = self.api.kbars(stock_2330, start=d_str, end=d_str)
                ts_s = getattr(res_s, "ts", None) or []
                if len(ts_s) > 0:
                    target_date_str = d_str
                    kb_spot = res_s
                    break

            if not target_date_str or kb_spot is None:
                return

            kb_fut = self.api.kbars(cdf_r1, start=target_date_str, end=target_date_str)

            # 解析現貨 1 分 K (Shioaji ts 以 UTC 表示台灣當地時間)
            spot_by_min: dict[str, tuple[int, float]] = {}
            s_ts = getattr(kb_spot, "ts", [])
            s_close = getattr(kb_spot, "Close", [])
            for i, ts_ns in enumerate(s_ts):
                dt_bar = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).replace(tzinfo=TW_TZ)
                t_bar = dt_bar.time()
                if dtime(9, 0) <= t_bar <= dtime(13, 30):
                    c_val = safe_float(s_close[i]) if i < len(s_close) else None
                    if c_val and c_val > 0:
                        hhmm = dt_bar.strftime("%H:%M")
                        spot_by_min[hhmm] = (int(dt_bar.timestamp()), round(c_val, 2))

            if not spot_by_min:
                return

            # 解析期貨 1 分 K (含 08:45~13:30 以便前值對齊)
            fut_by_min: dict[str, float] = {}
            f_ts = getattr(kb_fut, "ts", [])
            f_close = getattr(kb_fut, "Close", [])
            for i, ts_ns in enumerate(f_ts):
                dt_bar = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).replace(tzinfo=TW_TZ)
                if dt_bar.strftime("%Y-%m-%d") != target_date_str:
                    continue
                t_bar = dt_bar.time()
                if dtime(8, 45) <= t_bar <= dtime(13, 30):
                    c_val = safe_float(f_close[i]) if i < len(f_close) else None
                    if c_val and c_val > 0:
                        fut_by_min[dt_bar.strftime("%H:%M")] = round(c_val, 2)

            points: list[dict[str, Any]] = []
            last_fut: Optional[float] = None
            # 先取 08:45~08:59 最後一筆期貨價當作 09:00 初始基準
            for hhmm in sorted(k for k in fut_by_min.keys() if k < "09:00"):
                last_fut = fut_by_min[hhmm]

            for hhmm in sorted(spot_by_min.keys()):
                ep, sp = spot_by_min[hhmm]
                if hhmm in fut_by_min:
                    last_fut = fut_by_min[hhmm]
                if last_fut is None:
                    continue
                points.append({
                    "ts": ep,
                    "time": f"{hhmm}:00",
                    "spot": sp,
                    "futures": last_fut,
                    "spread": round(last_fut - sp, 2),
                })

            if points:
                tsmc_spread_service.apply_backfilled_series(points, now_dt.strftime("%Y-%m-%d"))
                logger.info(f"Backfilled {len(points)} TSMC day-session 1m spread points for {target_date_str}.")
        except Exception as e:
            logger.warning(f"Failed to backfill TSMC day kbars: {e}")

shioaji_adapter = ShioajiAdapter()

