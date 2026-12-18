import glob
import logging
import os
import re
import time
from datetime import datetime, date, timedelta
from typing import Optional
from bs4 import BeautifulSoup
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# StockCenter 根目錄與檔案夾路徑
STOCK_CENTER_DIR = os.getenv(
    "STOCK_CENTER_DIR",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "StockCenter"))
)
STOCK_CENTER_REPORTS_DIR = os.path.join(STOCK_CENTER_DIR, "reports")
STOCK_CENTER_STATE_FILE = os.path.join(STOCK_CENTER_DIR, "reports_state.json")

import threading
_generation_locks_lock = threading.Lock()
_generation_locks: dict[str, threading.Lock] = {}

def _get_generation_lock(code: str) -> threading.Lock:
    with _generation_locks_lock:
        if code not in _generation_locks:
            _generation_locks[code] = threading.Lock()
        return _generation_locks[code]

_last_generation_attempt: dict[str, float] = {}

def get_latest_market_cutoff() -> datetime:
    """
    計算市場最新已結算交易日的盤後時間點（基準點定為該日 15:00）。
    - 平日（週一至週五）15:30 之後：當日已收盤，基準點為今天 15:00。
    - 平日 15:30 之前：尚未產生當日完整盤後，基準點為前一交易日 15:00（若今天是週一則為上週五 15:00）。
    - 週末（週六、週日）：基準點為週五 15:00。
    - 若遇國定假日或天然災害（颱風假）休市，自動往前遞延至最近之實際交易日。
    """
    now = datetime.now()
    weekday = now.weekday()  # 0: Mon, ..., 4: Fri, 5: Sat, 6: Sun

    if weekday in (5, 6):  # 週六或週日
        days_back = 1 if weekday == 5 else 2
        ref_date = (now - timedelta(days=days_back)).date()
    elif weekday == 0:  # 週一
        if now.hour > 15 or (now.hour == 15 and now.minute >= 30):
            ref_date = now.date()
        else:
            ref_date = (now - timedelta(days=3)).date()
    else:  # 週二至週五
        if now.hour > 15 or (now.hour == 15 and now.minute >= 30):
            ref_date = now.date()
        else:
            ref_date = (now - timedelta(days=1)).date()

    # 考量天然災害（颱風假）與國定假日休市：若基準日期為休市日，往前遞延至最近之實際交易日
    try:
        from backend.app.services.market_calendar_service import get_tw_annual_holidays, check_twse_emergency_closure
        holidays = get_tw_annual_holidays()
        for _ in range(10):  # 最多往前查找 10 天
            d_str = ref_date.strftime("%Y-%m-%d")
            is_hol = d_str in holidays
            is_em, _, _ = check_twse_emergency_closure(ref_date)
            is_wk = ref_date.weekday() >= 5
            if is_hol or is_em or is_wk:
                ref_date -= timedelta(days=1)
            else:
                break
    except Exception:
        pass

    return datetime(ref_date.year, ref_date.month, ref_date.day, 15, 0, 0)

def is_report_stale(filepath: str) -> bool:
    """判斷報告檔案是否早於最近應結算的交易日基準點"""
    if not os.path.exists(filepath):
        return True
    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(filepath))
        cutoff = get_latest_market_cutoff()
        return mtime < cutoff
    except Exception as e:
        logger.warning(f"Error checking report mtime for {filepath}: {e}")
        return False

def is_etf_or_bond(code: str) -> bool:
    """判定是否為 ETF 或債券標的（以 00 開頭）"""
    return code.startswith("00")

def revive_if_tombstone(code: str):
    """若個股在 StockCenter 狀態檔中被標記為刪除墓碑 (deletedAt)，將其設為 None 以允許重新生成"""
    if not os.path.exists(STOCK_CENTER_STATE_FILE):
        return
    try:
        import json
        with open(STOCK_CENTER_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        stocks = data.get("stocks", {})
        if code in stocks and stocks[code].get("deletedAt") is not None:
            logger.info(f"Reviving tombstone stock {code} in {STOCK_CENTER_STATE_FILE}")
            stocks[code]["deletedAt"] = None
            now_iso = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            stocks[code]["updatedAt"] = now_iso
            with open(STOCK_CENTER_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Failed to revive tombstone stock {code}: {e}")

def generate_stock_report_via_stockcenter(code: str) -> bool:
    """連動 StockCenter 執行 stock_report_generator.py 生成新個股 HTML 報告並持久化存檔"""
    if not os.path.isdir(STOCK_CENTER_DIR):
        logger.error(f"StockCenter directory not found: {STOCK_CENTER_DIR}")
        return False

    revive_if_tombstone(code)

    logger.info(f"Triggering StockCenter to generate report for {code}...")
    try:
        import subprocess, sys
        res = subprocess.run(
            [sys.executable, "stock_report_generator.py", code],
            cwd=STOCK_CENTER_DIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120
        )
        if res.returncode == 0:
            logger.info(f"StockCenter successfully generated and saved report for {code}!")
            return True
        else:
            logger.error(f"StockCenter generator returned error ({res.returncode}): {res.stderr or res.stdout}")
            return False
    except subprocess.TimeoutExpired:
        logger.error(f"StockCenter generator timed out for {code}")
        return False
    except Exception as e:
        logger.error(f"Exception while generating report for {code}: {e}")
        return False

class KlineBar(BaseModel):
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    ma5: Optional[float] = None
    ma10: Optional[float] = None
    ma20: Optional[float] = None
    ma60: Optional[float] = None
    ma120: Optional[float] = None
    ma240: Optional[float] = None
    boll_up: Optional[float] = None
    boll_mid: Optional[float] = None
    boll_down: Optional[float] = None
    rsi: Optional[float] = None
    rsi6: Optional[float] = None
    rsi12: Optional[float] = None
    macd_dif: Optional[float] = None
    macd_dem: Optional[float] = None
    macd_hist: Optional[float] = None
    k: Optional[float] = None
    d: Optional[float] = None
    dmi_pdi: Optional[float] = None
    dmi_ndi: Optional[float] = None
    dmi_adx: Optional[float] = None


class InstitutionalFlowItem(BaseModel):
    date: str
    foreign: int
    trust: int
    dealer: int
    total: int

class MarginFlowItem(BaseModel):
    date: str
    margin_balance: float
    margin_change: float
    short_balance: int
    short_change: int
    margin_utilization: Optional[float] = None
    margin_maintenance: Optional[float] = None
    margin_cost: Optional[float] = None
    margin_limit: Optional[int] = None

class HolderFlowItem(BaseModel):
    date: str
    over400_pct: float
    over600_pct: float
    over800_pct: float
    over1000_pct: float
    retail_pct: float
    total_holders: int

class StockAnalysisChartData(BaseModel):
    code: str
    name: str
    title: str
    lastUpdate: str
    kline: list[KlineBar]
    institutional: list[InstitutionalFlowItem]
    margin: list[MarginFlowItem]
    holders: list[HolderFlowItem]
    isAppendedToday: bool = False
    source: Optional[str] = None
    backfillStatus: Optional[str] = None
    barCount: Optional[int] = None

_reports_dir_index: dict[str, str] = {}
_reports_dir_indexed_at: float = 0.0

INDEX_CODE_MAP: dict[str, tuple[str, str, str]] = {
    # 台股加權 (上市)
    "IX0001": ("MKT01", "加權指數", "TWSE"),
    "TSE": ("MKT01", "加權指數", "TWSE"),
    "^TWII": ("MKT01", "加權指數", "TWSE"),
    "MKT01": ("MKT01", "加權指數", "TWSE"),
    # 台股櫃買 (上櫃)
    "IX0043": ("MKT02", "櫃買指數", "TPEx"),
    "OTC": ("MKT02", "櫃買指數", "TPEx"),
    "^TWOII": ("MKT02", "櫃買指數", "TPEx"),
    "MKT02": ("MKT02", "櫃買指數", "TPEx"),
    # 美股道瓊
    "^DJI": ("MKT03", "道瓊指數", "Dow Jones"),
    "DJI": ("MKT03", "道瓊指數", "Dow Jones"),
    "MKT03": ("MKT03", "道瓊指數", "Dow Jones"),
    # 美股那斯達克
    "^IXIC": ("MKT04", "那斯達克", "NASDAQ"),
    "IXIC": ("MKT04", "那斯達克", "NASDAQ"),
    "NASDAQ": ("MKT04", "那斯達克", "NASDAQ"),
    "MKT04": ("MKT04", "那斯達克", "NASDAQ"),
    # 美股費城半導體
    "^SOX": ("MKT05", "費城半導體", "PHLX Semiconductor"),
    "SOX": ("MKT05", "費城半導體", "PHLX Semiconductor"),
    "MKT05": ("MKT05", "費城半導體", "PHLX Semiconductor"),
}

def _get_reports_index() -> dict[str, str]:
    global _reports_dir_index, _reports_dir_indexed_at
    now = time.time()
    if now - _reports_dir_indexed_at < 60 and _reports_dir_index:
        return _reports_dir_index
    if not os.path.isdir(STOCK_CENTER_REPORTS_DIR):
        return {}
    new_index: dict[str, tuple[str, float]] = {}
    for root, _, files in os.walk(STOCK_CENTER_REPORTS_DIR):
        for f in files:
            if f.endswith(".html") and "_" in f:
                c = f.split("_", 1)[0]
                full_path = os.path.join(root, f)
                try:
                    f_mtime = os.path.getmtime(full_path)
                except OSError:
                    continue
                if c not in new_index or f_mtime > new_index[c][1]:
                    new_index[c] = (full_path, f_mtime)
    _reports_dir_index = {c: path for c, (path, _) in new_index.items()}
    _reports_dir_indexed_at = now
    return _reports_dir_index

def find_stock_report_path(code: str) -> Optional[str]:
    """於 StockCenter/reports 中依據代碼搜尋對應的 HTML 報告（支援大盤指數映射）"""
    idx = _get_reports_index()
    if code in INDEX_CODE_MAP:
        mkt_code, _, _ = INDEX_CODE_MAP[code]
        if mkt_code in idx:
            return idx[mkt_code]
    return idx.get(code)

def recalculate_indicators(kline_bars: list[KlineBar]):
    """重新計算所有 K 棒的 MA (5/10/20/60/120/240)、布林通道及 RSI(6)、RSI(12) 指標"""
    closes = [b.close for b in kline_bars]
    for idx, b in enumerate(kline_bars):
        if idx >= 4:
            b.ma5 = round(sum(closes[idx-4:idx+1]) / 5.0, 2)
        if idx >= 9:
            b.ma10 = round(sum(closes[idx-9:idx+1]) / 10.0, 2)
        if idx >= 19:
            sub = closes[idx-19:idx+1]
            avg = sum(sub) / 20.0
            b.ma20 = round(avg, 2)
            var = sum((x - avg) ** 2 for x in sub) / 20.0
            std = var ** 0.5
            b.boll_mid = round(avg, 2)
            b.boll_up = round(avg + 2 * std, 2)
            b.boll_down = round(avg - 2 * std, 2)
        if idx >= 59:
            b.ma60 = round(sum(closes[idx-59:idx+1]) / 60.0, 2)
        if idx >= 119:
            b.ma120 = round(sum(closes[idx-119:idx+1]) / 120.0, 2)
        if idx >= 239:
            b.ma240 = round(sum(closes[idx-239:idx+1]) / 240.0, 2)

    # 計算標準 RSI(6) 與 RSI(12) (Wilder 平滑移動平均法)
    if len(kline_bars) >= 2:
        deltas = [kline_bars[i].close - kline_bars[i-1].close for i in range(1, len(kline_bars))]
        gains = [max(0.0, d) for d in deltas]
        losses = [max(0.0, -d) for d in deltas]

        def compute_wilder_rsi(period: int) -> list[Optional[float]]:
            res: list[Optional[float]] = [None]  # 第 0 根無前值
            if len(deltas) < period:
                return res + [None] * len(deltas)
            avg_g = sum(gains[:period]) / float(period)
            avg_l = sum(losses[:period]) / float(period)
            for _ in range(period - 1):
                res.append(None)
            rs = (avg_g / avg_l) if avg_l != 0 else (100.0 if avg_g > 0 else 1.0)
            res.append(round(100.0 - (100.0 / (1.0 + rs)), 1))
            for i in range(period, len(deltas)):
                avg_g = (avg_g * (period - 1) + gains[i]) / float(period)
                avg_l = (avg_l * (period - 1) + losses[i]) / float(period)
                rs = (avg_g / avg_l) if avg_l != 0 else (100.0 if avg_g > 0 else 1.0)
                res.append(round(100.0 - (100.0 / (1.0 + rs)), 1))
            return res

        rsi6_list = compute_wilder_rsi(6)
        rsi12_list = compute_wilder_rsi(12)
        for idx, b in enumerate(kline_bars):
            if idx < len(rsi6_list):
                b.rsi6 = rsi6_list[idx]
            if idx < len(rsi12_list):
                b.rsi12 = rsi12_list[idx]

    # 計算標準 KD(9, 3, 3) 隨機指標 (供指數及未計算 KD 之 K 棒完整補齊)
    if len(kline_bars) >= 9:
        k_val = 50.0
        d_val = 50.0
        for idx in range(len(kline_bars)):
            curr_b = kline_bars[idx]
            # 若為個股歷史且已有既定權威 K/D，且不是最後一根(最新動態拼接根)，優先沿用歷史基準
            if curr_b.k is not None and curr_b.d is not None and idx < len(kline_bars) - 1:
                k_val = curr_b.k
                d_val = curr_b.d
                continue

            sub_high = max(kline_bars[i].high for i in range(max(0, idx - 8), idx + 1))
            sub_low = min(kline_bars[i].low for i in range(max(0, idx - 8), idx + 1))
            if sub_high == sub_low:
                rsv = 50.0
            else:
                rsv = ((curr_b.close - sub_low) / (sub_high - sub_low)) * 100.0
                rsv = max(0.0, min(100.0, rsv))

            k_val = (2.0 / 3.0) * k_val + (1.0 / 3.0) * rsv
            d_val = (2.0 / 3.0) * d_val + (1.0 / 3.0) * k_val

            if idx >= 8:
                if curr_b.k is None:
                    curr_b.k = round(k_val, 2)
                if curr_b.d is None:
                    curr_b.d = round(d_val, 2)

    # 計算標準 MACD(12, 26, 9) 指標 (EMA12, EMA26, DIF, DEM, OSC)
    if len(kline_bars) >= 2:
        ema12 = kline_bars[0].close
        ema26 = kline_bars[0].close
        a12 = 2.0 / 13.0
        a26 = 2.0 / 27.0
        a9 = 2.0 / 10.0
        dif_vals = []
        for b in kline_bars:
            ema12 = b.close * a12 + ema12 * (1.0 - a12)
            ema26 = b.close * a26 + ema26 * (1.0 - a26)
            dif_vals.append(ema12 - ema26)

        dem = dif_vals[0]
        for idx, b in enumerate(kline_bars):
            dif_val = dif_vals[idx]
            dem = dif_val * a9 + dem * (1.0 - a9)
            osc = dif_val - dem
            b.macd_dif = round(dif_val, 2)
            b.macd_dem = round(dem, 2)
            b.macd_hist = round(osc, 2)

    # 計算標準 DMI(14) 趨向指標 (+DI, -DI, ADX)
    n_bars = len(kline_bars)
    period = 14
    if n_bars >= period + 1:
        tr_list = [0.0]
        pdm_list = [0.0]
        ndm_list = [0.0]
        for i in range(1, n_bars):
            h = kline_bars[i].high
            l = kline_bars[i].low
            prev_h = kline_bars[i-1].high
            prev_l = kline_bars[i-1].low
            prev_c = kline_bars[i-1].close

            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            up = h - prev_h
            down = prev_l - l

            pdm = up if (up > down and up > 0) else 0.0
            ndm = down if (down > up and down > 0) else 0.0

            tr_list.append(tr)
            pdm_list.append(pdm)
            ndm_list.append(ndm)

        tr14 = sum(tr_list[1:period+1])
        pdm14 = sum(pdm_list[1:period+1])
        ndm14 = sum(ndm_list[1:period+1])

        pdi = [None] * n_bars
        ndi = [None] * n_bars
        dx = [None] * n_bars
        adx = [None] * n_bars

        pdi[period] = round((pdm14 / tr14) * 100.0, 2) if tr14 > 0 else 0.0
        ndi[period] = round((ndm14 / tr14) * 100.0, 2) if tr14 > 0 else 0.0
        di_sum = (pdi[period] or 0.0) + (ndi[period] or 0.0)
        dx[period] = round((abs((pdi[period] or 0.0) - (ndi[period] or 0.0)) / di_sum) * 100.0, 2) if di_sum > 0 else 0.0

        for i in range(period + 1, n_bars):
            tr14 = tr14 - (tr14 / period) + tr_list[i]
            pdm14 = pdm14 - (pdm14 / period) + pdm_list[i]
            ndm14 = ndm14 - (ndm14 / period) + ndm_list[i]

            p_val = round((pdm14 / tr14) * 100.0, 2) if tr14 > 0 else 0.0
            n_val = round((ndm14 / tr14) * 100.0, 2) if tr14 > 0 else 0.0
            pdi[i] = p_val
            ndi[i] = n_val
            s = p_val + n_val
            dx[i] = round((abs(p_val - n_val) / s) * 100.0, 2) if s > 0 else 0.0

        first_adx_idx = period * 2 - 1
        if n_bars > first_adx_idx:
            valid_dx = [x for x in dx[period:first_adx_idx+1] if x is not None]
            if len(valid_dx) == period:
                curr_adx = sum(valid_dx) / float(period)
                adx[first_adx_idx] = round(curr_adx, 2)
                for i in range(first_adx_idx + 1, n_bars):
                    curr_adx = (curr_adx * (period - 1) + (dx[i] or 0.0)) / float(period)
                    adx[i] = round(curr_adx, 2)

        for idx, b in enumerate(kline_bars):
            b.dmi_pdi = pdi[idx]
            b.dmi_ndi = ndi[idx]
            b.dmi_adx = adx[idx]


def backfill_missing_kline_bars(code: str, kline_bars: list[KlineBar]) -> list[KlineBar]:
    """
    若 HTML 報告歷史 K 線與今天之間存在缺漏交易日（例如 StockCenter 暫停或未及時爬取），
    利用 yfinance 快速回補缺漏的真實交易日 K 線，確保日期序列完整連續不跳天。
    """
    if not kline_bars:
        return kline_bars

    existing_dates = {b.date for b in kline_bars}
    today_date = date.today()
    today_label = today_date.strftime("%m/%d")
    last_date_str = kline_bars[-1].date

    try:
        import yfinance as yf
        hist = None
        for suffix in [".TW", ".TWO"]:
            try:
                hist = yf.Ticker(f"{code}{suffix}").history(period="10d")
                if hist is not None and not hist.empty:
                    break
            except Exception:
                continue

        if hist is not None and not hist.empty:
            # 找出 hist 中對應 last_date_str 的位置，只回補該日期之後且在今日之前的交易日
            matching_indices = [i for i, ts in enumerate(hist.index) if ts.strftime("%m/%d") == last_date_str]
            start_pos = (matching_indices[-1] + 1) if matching_indices else 0
            sub_hist = hist.iloc[start_pos:]

            added_any = False
            for ts, row in sub_hist.iterrows():
                bar_date = ts.strftime("%m/%d")
                # 不回補今天（今天由即時報價處理）且尚未存在於歷史清單中
                if bar_date not in existing_dates and bar_date != today_label:
                    close_p = float(row["Close"])
                    vol = round(float(row["Volume"]) / 1000.0, 1)
                    # 必須確認有真實成交量 (> 0) 且股價合法，嚴格過濾休市日或颱風假 yfinance 回傳之 Volume=0 平盤假 K 棒
                    if close_p > 0 and vol > 0:
                        new_bar = KlineBar(
                            date=bar_date,
                            open=float(row["Open"]),
                            high=float(row["High"]),
                            low=float(row["Low"]),
                            close=close_p,
                            volume=vol,
                        )
                        kline_bars.append(new_bar)
                        existing_dates.add(bar_date)
                        added_any = True

            if added_any:
                recalculate_indicators(kline_bars)
    except Exception as e:
        logger.warning(f"Failed to backfill missing bars via yfinance for {code}: {e}")

    return kline_bars

def _append_live_quote_to_kline(
    code: str,
    kline_bars: list[KlineBar],
    live_quote: dict,
    is_index: bool = False,
) -> bool:
    """將盤中即時報價更新或追加至 K 線末端並重算指標，回傳是否成功更新。"""
    if not live_quote or not kline_bars:
        return False

    now = datetime.now()
    today_date = date.today()
    is_weekday = now.weekday() < 5
    now_hour = now.hour

    cur_open = float(live_quote.get("open") or live_quote.get("last") or 0.0)
    cur_close = float(live_quote.get("last") or live_quote.get("price") or 0.0)
    cur_high = float(live_quote.get("high") or cur_close)
    cur_low = float(live_quote.get("low") or cur_close)
    cur_vol = float(live_quote.get("totalVolume") or live_quote.get("volume") or 0.0)

    if is_index and cur_vol <= 0 and code in ("IX0001", "TSE", "^TWII", "MKT01", "IX0043", "OTC", "^TWOII", "MKT02"):
        try:
            from backend.app.services.shioaji_adapter import shioaji_adapter
            target_key = "TSE" if code in ("IX0001", "TSE", "^TWII", "MKT01") else "OTC"
            m_info = shioaji_adapter.market_indices.get(target_key)
            if m_info and m_info.get("volumeAmount"):
                cur_vol = float(m_info["volumeAmount"])
        except Exception:
            pass

    today_label = today_date.strftime("%Y-%m-%d") if is_index else today_date.strftime("%m/%d")
    last_date_str = kline_bars[-1].date

    should_update = (cur_open > 0 and cur_close > 0)
    if not is_index:
        should_update = should_update and is_weekday and now_hour >= 9 and cur_vol > 0

    if not should_update:
        return False

    if last_date_str == today_label:
        last_bar = kline_bars[-1]
        if not last_bar.open or last_bar.open <= 0:
            last_bar.open = cur_open
        last_bar.high = max(last_bar.high, cur_high)
        last_bar.low = min(last_bar.low, cur_low)
        last_bar.close = cur_close
        if cur_vol > 0:
            last_bar.volume = cur_vol
        recalculate_indicators(kline_bars)
        return True
    if (is_index and today_label > last_date_str) or (not is_index and today_label != last_date_str and is_weekday):
        today_bar = KlineBar(
            date=today_label,
            open=cur_open,
            high=cur_high,
            low=cur_low,
            close=cur_close,
            volume=cur_vol,
        )
        kline_bars.append(today_bar)
        recalculate_indicators(kline_bars)
        return True
    return False


_etf_daily_cache: dict[str, tuple[float, StockAnalysisChartData]] = {}
_inst_market_cache: dict[str, tuple[float, dict[str, InstitutionalFlowItem]]] = {}
_inst_market_lock = threading.Lock()
_inst_market_disk_loaded = False
_INST_MARKET_CACHE_FILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "data", "inst_market_cache.json")
)


def _load_inst_market_disk_cache():
    global _inst_market_disk_loaded
    if _inst_market_disk_loaded:
        return
    _inst_market_disk_loaded = True
    if not os.path.exists(_INST_MARKET_CACHE_FILE):
        return
    try:
        import json
        with open(_INST_MARKET_CACHE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            now_ts = time.time()
            for d_str, day_dict in raw.items():
                if d_str not in _inst_market_cache and isinstance(day_dict, dict) and day_dict:
                    _inst_market_cache[d_str] = (
                        now_ts,
                        {c: InstitutionalFlowItem(**v) for c, v in day_dict.items()},
                    )
    except Exception as e:
        logger.warning(f"Failed to load inst market disk cache: {e}")


def _save_inst_market_disk_cache():
    try:
        import json
        os.makedirs(os.path.dirname(_INST_MARKET_CACHE_FILE), exist_ok=True)
        payload = {}
        for d_str, (_, day_dict) in _inst_market_cache.items():
            if day_dict:
                payload[d_str] = {c: v.model_dump() for c, v in day_dict.items()}
        with open(_INST_MARKET_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Failed to save inst market disk cache: {e}")
_market_margin_cache: dict[str, tuple[float, Optional[MarginFlowItem]]] = {}
_market_margin_lock = threading.Lock()
_market_margin_disk_loaded = False
_MARKET_MARGIN_CACHE_FILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "data", "market_margin_cache.json")
)


def _load_market_margin_disk_cache():
    global _market_margin_disk_loaded
    if _market_margin_disk_loaded:
        return
    _market_margin_disk_loaded = True
    if not os.path.exists(_MARKET_MARGIN_CACHE_FILE):
        return
    try:
        import json
        with open(_MARKET_MARGIN_CACHE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            now_ts = time.time()
            for d_str, item_dict in raw.items():
                if d_str not in _market_margin_cache:
                    item_obj = MarginFlowItem(**item_dict) if item_dict else None
                    _market_margin_cache[d_str] = (now_ts, item_obj)
    except Exception as e:
        logger.warning(f"Failed to load market margin disk cache: {e}")


def _save_market_margin_disk_cache():
    try:
        import json
        os.makedirs(os.path.dirname(_MARKET_MARGIN_CACHE_FILE), exist_ok=True)
        payload = {}
        for d_str, (_, item_obj) in _market_margin_cache.items():
            # 只將成功取得資料的日期寫入磁碟持久化，避免暫時性連線/限流失敗被永久快取為 null
            if item_obj is not None:
                payload[d_str] = item_obj.model_dump()
        with open(_MARKET_MARGIN_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Failed to save market margin disk cache: {e}")


def _parse_int_val(val: object) -> int:
    try:
        s = str(val).replace(",", "").strip()
        if not s or s == "--":
            return 0
        return int(s)
    except Exception:
        return 0


def _fetch_twse_market_margin_by_date(target_date: date) -> Optional[MarginFlowItem]:
    """抓取指定日期的 TWSE 上市大盤信用交易統計（融資金額換算為億元）。"""
    date_iso = target_date.strftime("%Y-%m-%d")
    now_ts = time.time()
    is_today = (target_date == date.today())

    with _market_margin_lock:
        cached = _market_margin_cache.get(date_iso)
        if cached:
            ts_saved, item = cached
            if not is_today or (now_ts - ts_saved < 300):
                return item

    import requests
    item: Optional[MarginFlowItem] = None
    try:
        ymd = target_date.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={ymd}&selectType=MS"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
        if r.status_code == 200:
            payload = r.json()
            if payload.get("stat") == "OK":
                tables = payload.get("tables", [])
                if tables:
                    rows = tables[0].get("data", [])
                    short_prev = 0
                    short_curr = 0
                    amt_prev = 0
                    amt_curr = 0
                    has_amt = False
                    for row in rows:
                        if len(row) < 6:
                            continue
                        label = str(row[0]).strip()
                        if "融券" in label:
                            short_prev = _parse_int_val(row[4])
                            short_curr = _parse_int_val(row[5])
                        elif "融資金額" in label:
                            amt_prev = _parse_int_val(row[4])
                            amt_curr = _parse_int_val(row[5])
                            has_amt = True
                    if has_amt and amt_curr > 0:
                        # 仟元 -> 億元 (除以 100,000)
                        item = MarginFlowItem(
                            date=date_iso,
                            margin_balance=round(amt_curr / 100000.0, 2),
                            margin_change=round((amt_curr - amt_prev) / 100000.0, 2),
                            short_balance=short_curr,
                            short_change=short_curr - short_prev,
                        )
    except Exception as e:
        logger.debug(f"TWSE MI_MARGN MS fetch failed for {date_iso}: {e}")

    with _market_margin_lock:
        if item is not None or not is_today:
            _market_margin_cache[date_iso] = (now_ts, item)
    return item


def _fetch_twse_market_margin_flow(max_days: int = 120) -> list[MarginFlowItem]:
    """取得上市大盤近 max_days 個交易日之融資增減與餘額（單位：億元，含本機磁碟快取）。"""
    from concurrent.futures import ThreadPoolExecutor

    with _market_margin_lock:
        _load_market_margin_disk_cache()
        before_count = len(_market_margin_cache)

    cur = date.today()
    weekdays: list[date] = []
    while len(weekdays) < max_days + 15:
        if cur.weekday() < 5:
            weekdays.append(cur)
        cur -= timedelta(days=1)

    with ThreadPoolExecutor(max_workers=10) as ex:
        res_list = list(ex.map(_fetch_twse_market_margin_by_date, weekdays))

    with _market_margin_lock:
        if len(_market_margin_cache) > before_count:
            _save_market_margin_disk_cache()

    items = [x for x in res_list if x is not None]
    return items[:max_days]


def _parse_int_shares_to_lots(val: object) -> int:
    """將證交所/櫃買中心含逗號的股數字串轉換為張數 (四捨五入)。"""
    try:
        s = str(val).replace(",", "").strip()
        if not s or s == "--":
            return 0
        return int(round(int(s) / 1000.0))
    except Exception:
        return 0


def _fetch_market_institutional_by_date(target_date: date) -> dict[str, InstitutionalFlowItem]:
    """抓取指定日期的全市場 (TWSE + TPEx) 三大法人買賣超 (單位：張)，並依日期快取。"""
    date_iso = target_date.strftime("%Y-%m-%d")
    now_ts = time.time()
    is_today = (target_date == date.today())

    with _inst_market_lock:
        cached = _inst_market_cache.get(date_iso)
        if cached:
            ts_saved, data_map = cached
            if not is_today or (now_ts - ts_saved < 300):
                return data_map

    import requests
    headers = {"User-Agent": "Mozilla/5.0"}
    result: dict[str, InstitutionalFlowItem] = {}

    # 1. TWSE 上市三大法人 (T86)
    try:
        ymd = target_date.strftime("%Y%m%d")
        twse_url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999"
        r = requests.get(twse_url, headers=headers, timeout=6)
        if r.status_code == 200:
            payload = r.json()
            if payload.get("stat") == "OK":
                for row in payload.get("data", []):
                    if len(row) < 19:
                        continue
                    c = str(row[0]).strip()
                    if not c:
                        continue
                    foreign = _parse_int_shares_to_lots(row[4]) + _parse_int_shares_to_lots(row[7])
                    trust = _parse_int_shares_to_lots(row[10])
                    dealer = _parse_int_shares_to_lots(row[11])
                    total = _parse_int_shares_to_lots(row[18])
                    result[c] = InstitutionalFlowItem(
                        date=date_iso,
                        foreign=foreign,
                        trust=trust,
                        dealer=dealer,
                        total=total,
                    )
    except Exception as e:
        logger.debug(f"TWSE T86 fetch failed for {date_iso}: {e}")

    # 2. TPEx 上櫃三大法人
    try:
        slash_date = target_date.strftime("%Y/%m/%d")
        tpex_url = f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=AL&date={slash_date}&response=json"
        r = requests.get(tpex_url, headers=headers, timeout=6)
        if r.status_code == 200:
            payload = r.json()
            tables = payload.get("tables", [])
            if tables:
                for row in tables[0].get("data", []):
                    if len(row) < 24:
                        continue
                    c = str(row[0]).strip()
                    if not c or c in result:
                        continue
                    foreign = _parse_int_shares_to_lots(row[10])
                    trust = _parse_int_shares_to_lots(row[13])
                    dealer = _parse_int_shares_to_lots(row[22])
                    total = _parse_int_shares_to_lots(row[23])
                    result[c] = InstitutionalFlowItem(
                        date=date_iso,
                        foreign=foreign,
                        trust=trust,
                        dealer=dealer,
                        total=total,
                    )
    except Exception as e:
        logger.debug(f"TPEx insti fetch failed for {date_iso}: {e}")

    with _inst_market_lock:
        # 若歷史日期抓不到資料（如國定假日），仍快取空字典 300s 避免重複請求；有資料則長期快取
        if result or not is_today:
            _inst_market_cache[date_iso] = (now_ts, result)
    return result


def _fetch_etf_institutional_flow(code: str, max_days: int = 22) -> list[InstitutionalFlowItem]:
    """取得指定 ETF 近 20 個交易日的三大法人買賣超紀錄（含本機磁碟快取）。"""
    from concurrent.futures import ThreadPoolExecutor

    with _inst_market_lock:
        _load_inst_market_disk_cache()
        before_count = len(_inst_market_cache)

    now = datetime.now()
    cur = date.today() if now.hour >= 15 else (date.today() - timedelta(days=1))
    weekdays: list[date] = []
    while len(weekdays) < max_days + 5:
        if cur.weekday() < 5:
            weekdays.append(cur)
        cur -= timedelta(days=1)

    with ThreadPoolExecutor(max_workers=6) as ex:
        day_maps = list(ex.map(_fetch_market_institutional_by_date, weekdays))

    with _inst_market_lock:
        if len(_inst_market_cache) > before_count:
            _save_inst_market_disk_cache()

    items: list[InstitutionalFlowItem] = []
    for d_map in day_maps:
        if code in d_map:
            items.append(d_map[code])
            if len(items) >= max_days:
                break
    return items


def _build_etf_chart_data(code: str, live_quote: Optional[dict] = None) -> Optional[StockAnalysisChartData]:
    """透過 yfinance 取得 ETF 近一年日 K 線，拼接盤中即時報價並計算技術指標。"""
    import math
    now_ts = time.time()
    base_data: Optional[StockAnalysisChartData] = None

    cached = _etf_daily_cache.get(code)
    if cached and (now_ts - cached[0] < 300):
        base_data = cached[1]

    if base_data is None:
        stock_name = code
        exchange = "TSE"
        try:
            from backend.app.services.quote_store import quote_store
            with quote_store._lock:
                quote_obj = quote_store._quotes.get(code)
            if quote_obj:
                if quote_obj.name:
                    stock_name = quote_obj.name
                if quote_obj.exchange:
                    exchange = quote_obj.exchange.upper()
        except Exception:
            pass

        suffixes = [".TWO", ".TW"] if exchange == "OTC" else [".TW", ".TWO"]
        kline_bars: list[KlineBar] = []
        try:
            import yfinance as yf
            for suffix in suffixes:
                try:
                    hist = yf.Ticker(f"{code}{suffix}").history(period="1y")
                    if hist is None or hist.empty:
                        continue
                    for ts, row in hist.iterrows():
                        o = float(row["Open"])
                        h = float(row["High"])
                        l = float(row["Low"])
                        c = float(row["Close"])
                        raw_vol = float(row["Volume"]) if "Volume" in row else 0.0
                        if any(math.isnan(x) for x in (o, h, l, c, raw_vol)) or c <= 0 or raw_vol <= 0:
                            continue
                        kline_bars.append(
                            KlineBar(
                                date=ts.strftime("%m/%d"),
                                open=round(o, 2),
                                high=round(h, 2),
                                low=round(l, 2),
                                close=round(c, 2),
                                volume=round(raw_vol / 1000.0, 1),
                            )
                        )
                    if kline_bars:
                        break
                except Exception:
                    continue
        except Exception as e:
            logger.warning(f"Failed to fetch ETF daily kline via yfinance for {code}: {e}")
            return None

        if not kline_bars:
            return None

        recalculate_indicators(kline_bars)
        inst_data = _fetch_etf_institutional_flow(code)
        base_data = StockAnalysisChartData(
            code=code,
            name=stock_name,
            title=f"{code} {stock_name} ETF 技術分析",
            lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M"),
            kline=kline_bars,
            institutional=inst_data,
            margin=[],
            holders=[],
            isAppendedToday=False,
        )
        _etf_daily_cache[code] = (now_ts, base_data)

    kline_copy = [b.model_copy() for b in base_data.kline]
    is_appended = _append_live_quote_to_kline(code, kline_copy, live_quote, is_index=False) if live_quote else False

    return StockAnalysisChartData(
        code=base_data.code,
        name=base_data.name,
        title=base_data.title,
        lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M") if is_appended else base_data.lastUpdate,
        kline=kline_copy,
        institutional=base_data.institutional,
        margin=[],
        holders=[],
        isAppendedToday=is_appended,
    )


def parse_stock_report(
    code: str,
    live_quote: Optional[dict] = None,
    auto_generate: bool = True,
    backfill: bool = True,
    lite: bool = False,
) -> Optional[StockAnalysisChartData]:
    """解析 StockCenter 既有的 HTML 分析報告，若啟用 USE_KLINE_DB_PIPELINE 則改走 kline_db + kline_live_cache 管線。"""
    from backend.app.services.us_quote_adapter import is_us_stock_code
    if is_us_stock_code(code):
        return _build_us_stock_chart_via_yahoo(code, interval="1d", live_quote=live_quote)

    from backend.app.settings import settings
    if settings.USE_KLINE_DB_PIPELINE:
        return _query_kline_db_pipeline(code, interval="1d", lite=lite, live_quote=live_quote, allow_p1=backfill)

    if is_etf_or_bond(code):
        return _build_etf_chart_data(code, live_quote)

    is_index = code in INDEX_CODE_MAP
    if is_index:
        auto_generate = False
        backfill = False

    filepath = find_stock_report_path(code)
    is_stale = is_report_stale(filepath) if (filepath and os.path.exists(filepath)) else True

    if auto_generate and (not filepath or not os.path.exists(filepath) or is_stale):
        lock = _get_generation_lock(code)
        # 透過 lock 確保同一檔股票只有一個執行緒在執行 StockCenter 生成，併發請求會排隊等待並直接讀取新檔
        with lock:
            filepath = find_stock_report_path(code)
            is_stale = is_report_stale(filepath) if (filepath and os.path.exists(filepath)) else True
            if not filepath or not os.path.exists(filepath) or is_stale:
                now_ts = time.time()
                last_attempt = _last_generation_attempt.get(code, 0)
                # 若完全無報告，冷卻時間設為 60 秒（失敗允許快速重試）；若僅是既有報告過期，冷卻 300 秒
                cooldown = 60 if not filepath else 300
                if now_ts - last_attempt > cooldown:
                    _last_generation_attempt[code] = now_ts
                    reason = "not found" if not filepath else "stale"
                    logger.info(f"Report for stock {code} is {reason}. Triggering on-demand generation via StockCenter...")
                    success = generate_stock_report_via_stockcenter(code)
                    if success:
                        global _reports_dir_indexed_at
                        _reports_dir_indexed_at = 0.0
                        filepath = find_stock_report_path(code)
                    else:
                        # 生成失敗時重設嘗試時間，不硬鎖 5 分鐘
                        _last_generation_attempt[code] = 0.0

    if not filepath or not os.path.exists(filepath):
        logger.warning(f"Report for stock {code} could not be found or generated in {STOCK_CENTER_REPORTS_DIR}")
        return None

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            html = f.read()
    except Exception as e:
        logger.error(f"Failed to read report {filepath}: {e}")
        return None

    soup = BeautifulSoup(html, "html.parser")

    # 1. 解析標題
    if is_index:
        _, idx_name, _ = INDEX_CODE_MAP[code]
        stock_name = idx_name
        title_text = f"{idx_name} ({code}) 技術分析"
    else:
        h1 = soup.find("h1")
        title_text = h1.get_text(strip=True) if h1 else f"{code} 技術分析"
        m_name = re.search(r"\d+\s+([^\s]+)", title_text)
        stock_name = m_name.group(1) if m_name else code

    sub = soup.find("div", class_="sub")
    last_update = sub.get_text(strip=True).replace("產生時間：", "") if sub else ""

    tables = soup.find_all("table")

    # 2. 解析 K 線 (指數 500 日或個股 180 日)
    kline_bars: list[KlineBar] = []
    for t in tables:
        headers = [th.get_text(strip=True) for th in t.find_all("th")]
        # 指數報價表格 (日期, 開, 高, 低, 收, [成交額/量])
        if "日期" in headers and "開" in headers and "高" in headers and "低" in headers and "收" in headers and "MA5" not in headers:
            rows = t.find_all("tr")[1:]
            for r in rows:
                cols = [td.get_text(strip=True) for td in r.find_all("td")]
                if len(cols) >= 5:
                    try:
                        c_val = float(cols[4].replace(",", ""))
                        if c_val <= 0:
                            continue
                        vol_val = 0.0
                        if len(cols) >= 6:
                            try:
                                vol_val = float(cols[5].replace(",", "").replace("億", "").replace("張", "").strip())
                            except (ValueError, IndexError):
                                vol_val = 0.0
                        kline_bars.append(KlineBar(
                            date=cols[0],
                            open=float(cols[1].replace(",", "")),
                            high=float(cols[2].replace(",", "")),
                            low=float(cols[3].replace(",", "")),
                            close=c_val,
                            volume=vol_val,
                        ))
                    except (ValueError, IndexError):
                        continue
            break
        elif "MA5" in headers and ("BOLL上" in headers or "收" in headers):
            rows = t.find_all("tr")[1:]
            for r in rows:
                cols = [td.get_text(strip=True) for td in r.find_all("td")]
                if len(cols) >= 6:
                    vol_str = cols[5].replace("張", "").replace(",", "")
                    try:
                        vol = float(vol_str)
                    except ValueError:
                        vol = 0.0

                    # 嚴格過濾休市日/無成交之平盤假 K 棒（Volume <= 0 且無實際交易）
                    # 避免颱風假或休市日被繪製成平盤 K 棒
                    if vol <= 0:
                        continue

                    def safe_float(val: str) -> Optional[float]:
                        if not val or val == "-":
                            return None
                        try:
                            return float(val.replace(",", ""))
                        except ValueError:
                            return None

                    kline_bars.append(KlineBar(
                        date=cols[0],
                        open=float(cols[1]),
                        high=float(cols[2]),
                        low=float(cols[3]),
                        close=float(cols[4]),
                        volume=vol,
                        ma5=safe_float(cols[6]) if len(cols) > 6 else None,
                        rsi=safe_float(cols[7]) if len(cols) > 7 else None,
                        macd_hist=safe_float(cols[8]) if len(cols) > 8 else None,
                        k=safe_float(cols[9]) if len(cols) > 9 else None,
                        d=safe_float(cols[10]) if len(cols) > 10 else None,
                        boll_up=safe_float(cols[11]) if len(cols) > 11 else None,
                        boll_mid=safe_float(cols[12]) if len(cols) > 12 else None,
                        boll_down=safe_float(cols[13]) if len(cols) > 13 else None,
                    ))
            break

    # 執行缺日補齊與均線/布林指標全面計算
    if backfill:
        backfill_missing_kline_bars(code, kline_bars)
    recalculate_indicators(kline_bars)

    # 3. 解析三大法人 (近 20 日)
    institutional_data: list[InstitutionalFlowItem] = []
    for t in tables:
        headers = [th.get_text(strip=True) for th in t.find_all("th")]
        if "外資" in headers and "投信" in headers and "自營" in headers:
            rows = t.find_all("tr")[1:]
            for r in rows:
                cols = [td.get_text(strip=True) for td in r.find_all("td")]
                if len(cols) >= 5 and "累計" not in cols[0]:
                    try:
                        institutional_data.append(InstitutionalFlowItem(
                            date=cols[0],
                            foreign=int(cols[1].replace("+", "").replace(",", "")),
                            trust=int(cols[2].replace("+", "").replace(",", "")),
                            dealer=int(cols[3].replace("+", "").replace(",", "")),
                            total=int(cols[4].replace("+", "").replace(",", ""))
                        ))
                    except Exception:
                        pass
            break

    # 4. 解析融資融券 (近 20 日，包含指數之融資餘額)
    margin_data: list[MarginFlowItem] = []
    for t in tables:
        headers = [th.get_text(strip=True) for th in t.find_all("th")]
        if "融資餘額(億)" in headers or ("融資餘額" in headers and "融券餘額" in headers):
            rows = t.find_all("tr")[1:]
            for r in rows:
                cols = [td.get_text(strip=True) for td in r.find_all("td")]
                if len(cols) >= 5:
                    try:
                        if "融資餘額(億)" in headers:
                            margin_data.append(MarginFlowItem(
                                date=cols[0],
                                margin_change=int(float(cols[1].replace("+", "").replace(",", "")) * 100),
                                margin_balance=int(float(cols[2].replace(",", "")) * 100),
                                short_change=int(cols[3].replace("+", "").replace(",", "")),
                                short_balance=int(cols[4].replace(",", "")),
                            ))
                        elif re.match(r"^\d{4}-\d{2}-\d{2}$", cols[0]):
                            margin_data.append(MarginFlowItem(
                                date=cols[0],
                                margin_balance=int(cols[1].replace(",", "")),
                                margin_change=int(cols[2].replace("+", "").replace(",", "")),
                                short_balance=int(cols[3].replace(",", "")),
                                short_change=int(cols[4].replace("+", "").replace(",", ""))
                            ))
                    except Exception:
                        pass
            break

    # 5. 解析大戶持股比例 (集保近 8 週)
    holders_data: list[HolderFlowItem] = []
    for t in tables:
        headers = [th.get_text(strip=True) for th in t.find_all("th")]
        if "400張以上" in headers and "1000張以上" in headers:
            rows = t.find_all("tr")[1:]
            for r in rows:
                cols = [td.get_text(strip=True) for td in r.find_all("td")]
                if len(cols) >= 6 and re.match(r"^\d{4}-\d{2}-\d{2}$", cols[0]):
                    try:
                        holders_data.append(HolderFlowItem(
                            date=cols[0],
                            over400_pct=float(cols[1].replace("%", "")),
                            over600_pct=float(cols[2].replace("%", "")),
                            over800_pct=float(cols[3].replace("%", "")),
                            over1000_pct=float(cols[4].replace("%", "")),
                            retail_pct=float(cols[5].replace("%", "")),
                            total_holders=int(cols[6].replace(",", "")) if len(cols) > 6 else 0
                        ))
                    except Exception:
                        pass
            # 排序讓日期由舊到新 (左舊右新)
            holders_data.sort(key=lambda x: x.date)
            break

    # 6. 即時動態拼接與更新：交易時段有即時行情時，動態更新或追加今日即時 K 棒
    is_appended = False
    today_date = date.today()
    is_weekday = today_date.weekday() < 5
    now_hour = datetime.now().hour

    if live_quote and kline_bars:
        cur_open = float(live_quote.get("open") or live_quote.get("last") or 0.0)
        cur_close = float(live_quote.get("last") or live_quote.get("price") or 0.0)
        cur_high = float(live_quote.get("high") or cur_close)
        cur_low = float(live_quote.get("low") or cur_close)
        cur_vol = float(live_quote.get("totalVolume") or live_quote.get("volume") or 0.0)

        # 若為台股大盤指數但成交額尚未傳入，自動自 shioaji_adapter 補齊最新成交金額 (單位: 億元)
        if is_index and cur_vol <= 0 and code in ("IX0001", "TSE", "^TWII", "MKT01", "IX0043", "OTC", "^TWOII", "MKT02"):
            try:
                from backend.app.services.shioaji_adapter import shioaji_adapter
                target_key = "TSE" if code in ("IX0001", "TSE", "^TWII", "MKT01") else "OTC"
                m_info = shioaji_adapter.market_indices.get(target_key)
                if m_info and m_info.get("volumeAmount"):
                    cur_vol = float(m_info["volumeAmount"])
            except Exception:
                pass

        if is_index:
            today_label = today_date.strftime("%Y-%m-%d")
        else:
            today_label = today_date.strftime("%m/%d")

        last_date_str = kline_bars[-1].date

        # 指數交易或個股正常交易時段更新
        should_update = (cur_open > 0 and cur_close > 0)
        if not is_index:
            should_update = should_update and is_weekday and now_hour >= 9 and cur_vol > 0

        if should_update:
            if last_date_str == today_label:
                # 今日 K 棒已存在，更新其現價與極值
                last_bar = kline_bars[-1]
                if not last_bar.open or last_bar.open <= 0:
                    last_bar.open = cur_open
                last_bar.high = max(last_bar.high, cur_high)
                last_bar.low = min(last_bar.low, cur_low)
                last_bar.close = cur_close
                if cur_vol > 0:
                    last_bar.volume = cur_vol
                recalculate_indicators(kline_bars)
                is_appended = True
            elif (is_index and today_label > last_date_str) or (not is_index and today_label != last_date_str and is_weekday):
                # 今日尚未在 K 線中，追加今日即時 K 棒
                today_bar = KlineBar(
                    date=today_label,
                    open=cur_open,
                    high=cur_high,
                    low=cur_low,
                    close=cur_close,
                    volume=cur_vol,
                )
                kline_bars.append(today_bar)
                recalculate_indicators(kline_bars)
                is_appended = True

    # 5.5 計算個股融資維持率與融資使用率；加權指數補齊最新 TWSE 大盤融資金額增減 (億元)
    if is_index and code in ("IX0001", "TSE", "^TWII", "MKT01"):
        twse_margin = _fetch_twse_market_margin_flow(120)
        if twse_margin:
            margin_data = twse_margin
    elif not is_index and margin_data:
        try:
            from backend.app.services.margin_service import enrich_margin_data
            is_otc = bool(filepath and "(TWO)" in filepath)
            enrich_margin_data(code, is_otc, kline_bars, margin_data)
        except Exception as e:
            logger.warning(f"Failed to enrich margin metrics for {code}: {e}")

    return StockAnalysisChartData(
        code=code,
        name=stock_name,
        title=title_text,
        lastUpdate=last_update,
        kline=kline_bars,
        institutional=institutional_data,
        margin=margin_data,
        holders=holders_data,
        isAppendedToday=is_appended,
    )

_ma_cache: dict[str, tuple[float, Optional[dict]]] = {}

def invalidate_ma_summary_cache(code: Optional[str] = None) -> None:
    """Invalidate in-memory MA summary cache for a code (or all codes if None)."""
    if code is None:
        _ma_cache.clear()
        return
    from backend.app.repositories.kline_db import canonicalize_kline_code
    _ma_cache.pop(code, None)
    _ma_cache.pop(canonicalize_kline_code(code), None)


def get_stock_ma_summary(code: str) -> Optional[dict]:
    """獲取個股/ETF MA5, MA10, MA20, MA60 與近 59 日收盤價快取，供即時均線指標比對 (快取 300 秒)"""
    from backend.app.settings import settings
    now_ts = time.time()
    if code in _ma_cache:
        cached_ts, cached_val = _ma_cache[code]
        if now_ts - cached_ts < 300:
            return cached_val

    chart_data = parse_stock_report(code, auto_generate=False, backfill=False, lite=True)
    if not chart_data or not chart_data.kline:
        _ma_cache[code] = (now_ts, None)
        return None

    bars = chart_data.kline
    last_bar = bars[-1]
    if settings.USE_KLINE_DB_PIPELINE:
        from datetime import timezone as _tz, timedelta as _td
        today_tw = datetime.now(_tz(_td(hours=8))).strftime("%Y-%m-%d")
        recent_closes = [b.close for b in bars if b.date < today_tw][-59:]
    else:
        recent_closes = [b.close for b in bars[-59:]]

    summary = {
        "code": code,
        "name": chart_data.name,
        "ma5": last_bar.ma5,
        "ma10": last_bar.ma10,
        "ma20": last_bar.ma20,
        "ma60": last_bar.ma60,
        "lastClose": last_bar.close,
        "recentCloses": recent_closes,
    }
    _ma_cache[code] = (now_ts, summary)
    return summary

def get_multiple_stocks_ma_summary(codes: list[str]) -> dict[str, dict]:
    """批次獲取多檔股票 MA 指標（kline_db 模式採單連線批次查詢，避免多執行緒搶開 SQLite FD）"""
    from concurrent.futures import ThreadPoolExecutor
    from backend.app.settings import settings

    from backend.app.services.us_quote_adapter import is_us_stock_code
    res = {}
    valid_codes = [c for c in dict.fromkeys(codes) if c and not c.startswith("/")]
    
    # 快速命中記憶體快取
    uncached = []
    now_ts = time.time()
    for c in valid_codes:
        if c in _ma_cache:
            ts, val = _ma_cache[c]
            if now_ts - ts < 300:
                if val:
                    res[c] = val
                continue
        uncached.append(c)

    if not uncached:
        return res

    # 美股個股/ETF 走 Yahoo 日線快取計算 5/10/20/60 均線，不進台股 kline_db
    us_uncached = [c for c in uncached if is_us_stock_code(c)]
    if us_uncached:
        def _fetch_us_ma(c: str):
            try:
                return c, _get_us_stock_ma_summary(c)
            except Exception as e:
                logger.debug(f"US MA summary failed for {c}: {e}")
                return c, None

        with ThreadPoolExecutor(max_workers=min(4, len(us_uncached))) as executor:
            for c, s in executor.map(_fetch_us_ma, us_uncached):
                if s:
                    _ma_cache[c] = (now_ts, s)
                    res[c] = s
        uncached = [c for c in uncached if c not in us_uncached]
        if not uncached:
            return res

    if settings.USE_KLINE_DB_PIPELINE:
        from datetime import timezone as _tz, timedelta as _td
        from backend.app.repositories.kline_db import canonicalize_kline_code, get_daily_bars_batch
        from backend.app.services.kline_aggregator import kline_aggregator
        from backend.app.services.quote_store import quote_store

        today_tw = datetime.now(_tz(_td(hours=8))).strftime("%Y-%m-%d")
        # 過濾掉美股指數（保留原本路徑）
        db_codes = [c for c in uncached if not (c in INDEX_CODE_MAP and INDEX_CODE_MAP[c][0] in _US_INDEX_MKTS)]
        fallback_codes = [c for c in uncached if c not in db_codes]

        try:
            batch_rows = get_daily_bars_batch(db_codes, limit_per_code=70)
        except Exception as e:
            logger.warning(f"Batch MA DB query failed, falling back per-symbol: {e}")
            batch_rows = {}
            fallback_codes = uncached
            db_codes = []

        # 一次鎖定讀取報價名稱，減少鎖競爭
        name_map: dict[str, str] = {}
        try:
            with quote_store._lock:
                for c in db_codes:
                    canon = canonicalize_kline_code(c)
                    q_obj = quote_store._quotes.get(canon)
                    if q_obj and q_obj.name:
                        name_map[canon] = q_obj.name
        except Exception:
            pass

        def _calc_ma(closes: list[float], period: int) -> Optional[float]:
            if len(closes) < period:
                return None
            return round(sum(closes[-period:]) / period, 2)

        for c in db_codes:
            canon = canonicalize_kline_code(c)
            merged: dict[str, float] = {}
            for row in batch_rows.get(canon, []):
                dt_key = row.get("bar_date")
                if dt_key:
                    merged[dt_key] = float(row["close"])
            hot_daily, _ = kline_aggregator.get_hot_bars(canon)
            if hot_daily and hot_daily.get("date"):
                merged[hot_daily["date"]] = float(hot_daily["close"])

            if not merged:
                _ma_cache[c] = (now_ts, None)
                continue

            sorted_dates = sorted(merged.keys())
            closes = [merged[d] for d in sorted_dates]
            recent_closes = [merged[d] for d in sorted_dates if d < today_tw][-59:]
            stock_name = INDEX_CODE_MAP[canon][1] if canon in INDEX_CODE_MAP else name_map.get(canon, canon)

            summary = {
                "code": c,
                "name": stock_name,
                "ma5": _calc_ma(closes, 5),
                "ma10": _calc_ma(closes, 10),
                "ma20": _calc_ma(closes, 20),
                "ma60": _calc_ma(closes, 60),
                "lastClose": closes[-1],
                "recentCloses": recent_closes,
            }
            _ma_cache[c] = (now_ts, summary)
            res[c] = summary

        if not fallback_codes:
            return res
        uncached = fallback_codes

    def _fetch_one(c: str):
        try:
            return c, get_stock_ma_summary(c)
        except Exception as e:
            logger.warning(f"Failed to get MA summary for {c}: {e}")
            return c, None

    max_workers = min(8, os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for c, s in executor.map(_fetch_one, uncached):
            if s:
                res[c] = s
    return res


_intraday_cache: dict[str, tuple[float, str, dict]] = {}
_sparkline_cache: dict[str, tuple[float, str, list[dict]]] = {}
_sparkline_cache_lock = threading.Lock()


def _tw_now_dt() -> datetime:
    from datetime import timezone
    return datetime.now(timezone(timedelta(hours=8)))


def _is_tw_trading_window(tw_dt: datetime) -> bool:
    if tw_dt.weekday() >= 5:
        return False
    mins = tw_dt.hour * 60 + tw_dt.minute
    return 535 <= mins <= 820  # 08:55 ~ 13:40


def _get_intraday_session_context(tw_dt: Optional[datetime] = None) -> tuple[str, bool, Optional[date], bool]:
    """
    判定當前台灣時間的分時走勢會話上下文：
    回傳 (session_key, require_today, target_date, is_trading_day_today)
    - 交易日 09:00 起（含盤中與當日盤後）：require_today=True，嚴格只取今日日期之分時 K 棒，
      避免開盤初期 yfinance period='1d' 回傳前一日 09:00~13:30 走勢導致縮圖未清空重畫。
    - 盤前 (< 09:00) 或休市日（週末/國定假日/颱風假）：require_today=False，允許顯示最近一個交易日全日走勢。
    """
    now = tw_dt if tw_dt is not None else _tw_now_dt()
    tw_date = now.date()
    tw_date_str = tw_date.strftime("%Y-%m-%d")
    try:
        from backend.app.services.market_calendar_service import is_tw_trading_day
        is_trading_day_today = bool(is_tw_trading_day(tw_date))
    except Exception:
        is_trading_day_today = now.weekday() < 5

    mins = now.hour * 60 + now.minute
    require_today = is_trading_day_today and mins >= 540  # 09:00 起視為進入今日交易會話
    target_date: Optional[date] = tw_date if require_today else None
    session_key = f"{tw_date_str}:{'today' if require_today else 'prev'}"
    return session_key, require_today, target_date, is_trading_day_today


def _time_str_to_progress(t_str: str) -> float:
    parts = t_str.split(":")
    if len(parts) < 2:
        return 0.0
    total_mins = int(parts[0]) * 60 + int(parts[1])
    return round(max(0.0, min(1.0, (total_mins - 540) / 270.0)), 3)


def _extract_sparkline_points_from_df(df, target_date: Optional[date] = None) -> list[dict]:
    """將 yfinance 分時 DataFrame 轉換為精簡縮圖點位 [{r, p}, ...]"""
    if df is None or getattr(df, "empty", True):
        return []
    if "Close" not in df.columns:
        return []

    from datetime import timezone
    tw_tz = timezone(timedelta(hours=8))
    parsed_rows: list[tuple[datetime, float]] = []
    for ts_idx, row in df.iterrows():
        try:
            close_val = row["Close"]
            if close_val is None:
                continue
            close_f = float(close_val)
            if close_f != close_f or close_f <= 0:  # NaN or non-positive
                continue
            dt = ts_idx.to_pydatetime() if hasattr(ts_idx, "to_pydatetime") else ts_idx
            if getattr(dt, "tzinfo", None) is not None:
                dt = dt.astimezone(tw_tz)
            parsed_rows.append((dt, close_f))
        except Exception:
            continue

    if not parsed_rows:
        return []

    # 嚴格依日期隔離：若要求今日 (target_date)，丟棄所有非今日 (如昨日收盤前) 的 K 棒；
    # 若未指定 (盤前/休市日)，僅保留 DataFrame 中最新單一交易日，避免跨日混疊。
    keep_date = target_date if target_date is not None else max(dt.date() for dt, _ in parsed_rows)

    pts: list[dict] = []
    for dt, close_f in parsed_rows:
        if dt.date() != keep_date:
            continue
        total_mins = dt.hour * 60 + dt.minute
        r = round(max(0.0, min(1.0, (total_mins - 540) / 270.0)), 3)
        p = round(close_f, 2)
        if pts and pts[-1]["r"] == r:
            pts[-1]["p"] = p
        else:
            pts.append({"r": r, "p": p})

    pts.sort(key=lambda item: item["r"])
    return pts


_YAHOO_TW_LIBRA_URL = (
    "https://tw.stock.yahoo.com/_td-stock/api/resource/"
    "FinanceChartService.ApacLibraCharts;autoRefresh={ts};symbols={symbols};type=tick"
)
_YAHOO_TW_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": "https://tw.stock.yahoo.com/",
}


def _parse_yahoo_tw_libra_chart(chart: dict, target_date: Optional[date] = None) -> list[dict]:
    """解析 Yahoo TW ApacLibraCharts 單檔 1 分鐘即時分時資料（零延遲、含 13:30 尾盤撮合）。"""
    if not isinstance(chart, dict):
        return []
    timestamps = chart.get("timestamp") or []
    quotes_list = (chart.get("indicators") or {}).get("quote") or []
    if not timestamps or not quotes_list:
        return []
    q0 = quotes_list[0] or {}
    closes = q0.get("close") or []
    opens = q0.get("open") or []
    highs = q0.get("high") or []
    lows = q0.get("low") or []
    vols = q0.get("volume") or []

    from datetime import timezone
    tw_tz = timezone(timedelta(hours=8))

    parsed: list[tuple[datetime, float, float, float, float, int]] = []
    n = min(len(timestamps), len(closes))
    for i in range(n):
        ts_val = timestamps[i]
        c_val = closes[i]
        if ts_val is None or c_val is None:
            continue
        try:
            c_f = float(c_val)
            if c_f != c_f or c_f <= 0:
                continue
            dt = datetime.fromtimestamp(int(ts_val), tz=tw_tz)
            o_f = float(opens[i]) if i < len(opens) and opens[i] is not None else c_f
            h_f = float(highs[i]) if i < len(highs) and highs[i] is not None else c_f
            l_f = float(lows[i]) if i < len(lows) and lows[i] is not None else c_f
            # Yahoo TW Libra 的 volume 單位為「張」，轉換為「股」以與前端 StockTrendModal 一致
            v_lots = int(vols[i]) if i < len(vols) and vols[i] is not None and vols[i] > 0 else 0
            parsed.append((dt, o_f, h_f, l_f, c_f, v_lots * 1000))
        except Exception:
            continue

    if not parsed:
        return []

    keep_date = target_date if target_date is not None else max(item[0].date() for item in parsed)
    points: list[dict] = []
    for dt, o_f, h_f, l_f, c_f, v_shares in parsed:
        if dt.date() != keep_date:
            continue
        t_str = dt.strftime("%H:%M")
        pt = {
            "time": t_str,
            "r": _time_str_to_progress(t_str),
            "price": round(c_f, 2),
            "open": round(o_f, 2),
            "high": round(h_f, 2),
            "low": round(l_f, 2),
            "volume": v_shares,
        }
        if points and points[-1]["time"] == t_str:
            points[-1] = pt
        else:
            points.append(pt)

    points.sort(key=lambda item: item["r"])
    return points


def _downsample_intraday_to_sparkline(points_1m: list[dict]) -> list[dict]:
    """將 1 分鐘真實分時資料降採樣為縮圖點位（保留開盤、每 5 分鐘與最後一點如 13:30 尾盤）"""
    if not points_1m:
        return []
    sampled: list[dict] = []
    last_bucket: Optional[int] = None
    for idx, pt in enumerate(points_1m):
        parts = pt["time"].split(":")
        total_mins = int(parts[0]) * 60 + int(parts[1]) if len(parts) >= 2 else 540
        bucket = (total_mins - 540) // 5
        is_first = idx == 0
        is_last = idx == len(points_1m) - 1
        item = {"r": pt["r"], "p": pt["price"]}
        if is_first or is_last or bucket != last_bucket:
            if sampled and sampled[-1]["r"] == item["r"]:
                sampled[-1]["p"] = item["p"]
            else:
                sampled.append(item)
            last_bucket = bucket
        elif len(sampled) > 1:
            # 同一個 5 分鐘桶內更新為最新收盤價，但保留第一點 (09:00/09:01) 不被覆蓋
            sampled[-1] = item
    return sampled


def _fetch_yahoo_tw_libra_chunk(symbols: list[str], target_date: Optional[date] = None) -> dict[str, list[dict]]:
    """呼叫 Yahoo TW ApacLibraCharts 批次取得即時 1m 分時；若因單一無效代號 404 則退回逐檔抓取。"""
    import json
    import urllib.parse
    import requests

    if not symbols:
        return {}

    def _request_syms(sym_list: list[str]) -> Optional[dict[str, list[dict]]]:
        url = _YAHOO_TW_LIBRA_URL.format(
            ts=int(time.time()),
            symbols=urllib.parse.quote(json.dumps(sym_list, separators=(",", ":"))),
        )
        try:
            resp = requests.get(url, headers=_YAHOO_TW_HEADERS, timeout=6)
            if resp.status_code != 200:
                return None
            payload = resp.json()
            if not isinstance(payload, list):
                return None
            out: dict[str, list[dict]] = {}
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                sym = entry.get("symbol")
                if not sym:
                    continue
                pts = _parse_yahoo_tw_libra_chart(entry.get("chart") or {}, target_date=target_date)
                if pts:
                    out[sym] = pts
            return out
        except Exception as e:
            logger.debug(f"Yahoo TW Libra request failed for {len(sym_list)} symbols: {e}")
            return None

    batch_res = _request_syms(symbols)
    if batch_res is not None:
        return batch_res

    if len(symbols) == 1:
        return {}

    # 批次中若混有錯誤後綴 (.TW/.TWO) 會導致整批 404，退回並行單檔查詢確保其餘股票正常取得即時資料
    from concurrent.futures import ThreadPoolExecutor
    fallback_out: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(symbols))) as executor:
        for single_res in executor.map(lambda s: _request_syms([s]), symbols):
            if single_res:
                fallback_out.update(single_res)
    return fallback_out


def _batch_download_sparklines(
    symbol_to_code: dict[str, str],
    target_date: Optional[date] = None,
) -> dict[str, list[dict]]:
    """
    批次下載多檔當日即時分時走勢並解析為縮圖點位：
    1. 優先使用 Yahoo TW ApacLibraCharts（零延遲、含 13:30 最後一盤撮合）。
    2. 僅針對 Yahoo TW 未取到資料的個股退回 yfinance 5m（可能延遲 20 分鐘）。
    """
    if not symbol_to_code:
        return {}

    symbols = list(symbol_to_code.keys())
    extracted: dict[str, list[dict]] = {}

    # 1. Primary: Yahoo TW ApacLibraCharts（每批最多 15 檔，並行抓取）
    chunk_size = 15
    chunks = [symbols[i:i + chunk_size] for i in range(0, len(symbols), chunk_size)]
    from concurrent.futures import ThreadPoolExecutor
    try:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as executor:
            chunk_results = list(executor.map(lambda ch: _fetch_yahoo_tw_libra_chunk(ch, target_date=target_date), chunks))
        for res_map in chunk_results:
            for sym, pts_1m in res_map.items():
                code = symbol_to_code.get(sym)
                if code and pts_1m:
                    sp = _downsample_intraday_to_sparkline(pts_1m)
                    if sp:
                        extracted[code] = sp
    except Exception as e:
        logger.warning(f"Yahoo TW Libra batch sparkline failed: {e}")

    # 2. Fallback: yfinance（僅針對尚未取得的股票）
    missing_map = {sym: code for sym, code in symbol_to_code.items() if code not in extracted}
    if not missing_map:
        return extracted

    import pandas as pd
    import yfinance as yf

    missing_symbols = list(missing_map.keys())
    try:
        df = yf.download(
            tickers=missing_symbols,
            period="1d",
            interval="5m",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
    except Exception as e:
        logger.warning(f"Batch sparkline yf.download fallback failed for {len(missing_symbols)} symbols: {e}")
        return extracted

    if df is None or df.empty:
        return extracted

    is_multi = isinstance(df.columns, pd.MultiIndex)
    level0 = set(df.columns.get_level_values(0)) if is_multi else set()
    level1 = set(df.columns.get_level_values(1)) if is_multi else set()

    for sym, code in missing_map.items():
        try:
            sub_df = None
            if is_multi:
                if sym in level0:
                    sub_df = df[sym]
                elif sym in level1:
                    sub_df = df.xs(sym, axis=1, level=1)
            elif len(missing_symbols) == 1:
                sub_df = df

            pts = _extract_sparkline_points_from_df(sub_df, target_date=target_date)
            if pts:
                extracted[code] = pts
        except Exception as e:
            logger.debug(f"Sparkline extract failed for {sym}: {e}")
    return extracted


def get_batch_intraday_sparklines(codes: list[str]) -> dict:
    """
    批次獲取多檔個股當日真實分時走勢縮圖點位 (09:00 ~ 13:30)。
    - 使用 5 分鐘級真實分時資料，確保縮圖趨勢與點開後的走勢圖一致。
    - 具備記憶體快取（盤中 60 秒、盤後 300 秒），並依交易日與開盤前後會話隔離快取。
    """
    tw_now = _tw_now_dt()
    tw_date_str = tw_now.strftime("%Y-%m-%d")
    session_key, _require_today, target_date, is_trading_day_today = _get_intraday_session_context(tw_now)
    ttl = 60.0 if _is_tw_trading_window(tw_now) else 300.0
    now_ts = time.time()

    from backend.app.services.us_quote_adapter import is_us_stock_code
    clean_codes: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        c = raw.strip()
        if not c or c.startswith("/") or c in seen or is_us_stock_code(c):
            continue
        seen.add(c)
        clean_codes.append(c)
        if len(clean_codes) >= 80:
            break

    result_map: dict[str, list[dict]] = {}
    missing_codes: list[str] = []

    with _sparkline_cache_lock:
        for c in clean_codes:
            cached = _sparkline_cache.get(c)
            if cached and cached[1] == session_key and (now_ts - cached[0]) < ttl:
                result_map[c] = cached[2]
            else:
                missing_codes.append(c)

    if missing_codes:
        # 查詢每檔個股已知交易所，決定優先 .TW 或 .TWO
        from backend.app.services.quote_store import quote_store
        exchanges: dict[str, str] = {}
        with quote_store._lock:
            for c in missing_codes:
                q_obj = quote_store._quotes.get(c)
                exchanges[c] = (q_obj.exchange if q_obj and q_obj.exchange else "TSE").upper()

        primary_map: dict[str, str] = {}
        fallback_map: dict[str, str] = {}
        for c in missing_codes:
            if exchanges.get(c) == "OTC":
                primary_map[f"{c}.TWO"] = c
                fallback_map[f"{c}.TW"] = c
            else:
                primary_map[f"{c}.TW"] = c
                fallback_map[f"{c}.TWO"] = c

        fetched = _batch_download_sparklines(primary_map, target_date=target_date)

        # 對未抓到資料的個股嘗試另一市場後綴 (例如櫃買/上市判斷尚無 quote 時)
        retry_map = {sym: c for sym, c in fallback_map.items() if c not in fetched}
        if retry_map:
            retry_fetched = _batch_download_sparklines(retry_map, target_date=target_date)
            fetched.update(retry_fetched)

        with _sparkline_cache_lock:
            for c in missing_codes:
                pts = fetched.get(c, [])
                if pts:
                    _sparkline_cache[c] = (now_ts, session_key, pts)
                else:
                    # 空結果僅短暫快取 20 秒，避免開盤初期網路延遲時長時間無圖，同時防止頻繁重打
                    _sparkline_cache[c] = (now_ts - ttl + 20.0, session_key, [])
                result_map[c] = pts

    return {
        "date": tw_date_str,
        "sessionKey": session_key,
        "isTradingDay": is_trading_day_today,
        "sparklines": result_map,
    }


def get_stock_intraday_trend(code: str) -> dict:
    """
    獲取個股當日 1 分鐘級即時分時走勢數據 (09:00 ~ 13:30)。
    優先從 yfinance 獲取當日 1m K 線，並整合 quote_store 即時現價與昨收基準價。
    快取時間為 15 秒，以降低對外部請求頻率並維持即時性。
    """
    tw_now = _tw_now_dt()
    session_key, _require_today, target_date, _is_trading_day_today = _get_intraday_session_context(tw_now)
    now_ts = time.time()
    if code in _intraday_cache:
        ts, cached_session, cached_data = _intraday_cache[code]
        if cached_session == session_key and now_ts - ts < 15:
            return cached_data

    from backend.app.services.quote_store import quote_store
    quote_obj = None
    with quote_store._lock:
        quote_obj = quote_store._quotes.get(code)

    name = quote_obj.name if quote_obj and quote_obj.name else code
    exchange = (quote_obj.exchange if quote_obj and quote_obj.exchange else "TSE").upper()
    raw_prev = getattr(quote_obj, "previousClose", getattr(quote_obj, "previous_close", None))
    prev_close = raw_prev if raw_prev and raw_prev > 0 else None
    curr_price = (quote_obj.last if quote_obj and quote_obj.last and quote_obj.last > 0 else None)
    tot_vol = getattr(quote_obj, "totalVolume", getattr(quote_obj, "total_volume", None))

    from datetime import timezone
    tw_tz = timezone(timedelta(hours=8))

    points = []
    suffixes = [".TWO", ".TW"] if exchange == "OTC" else [".TW", ".TWO"]

    # 1. Primary: Yahoo TW ApacLibraCharts（零延遲、含 13:30 最後一盤撮合）
    for s in suffixes:
        sym = f"{code}{s}"
        libra_map = _fetch_yahoo_tw_libra_chunk([sym], target_date=target_date)
        libra_pts = libra_map.get(sym)
        if libra_pts:
            points = [
                {
                    "time": pt["time"],
                    "price": pt["price"],
                    "volume": pt["volume"],
                    "high": pt["high"],
                    "low": pt["low"],
                    "open": pt["open"],
                }
                for pt in libra_pts
            ]
            break

    # 2. Fallback: yfinance 1m（可能延遲 20 分鐘，僅在 Yahoo TW 不可用時啟用）
    if not points:
        try:
            import yfinance as yf
            for s in suffixes:
                try:
                    ticker = yf.Ticker(f"{code}{s}")
                    df = ticker.history(period="1d", interval="1m")
                    if df is not None and not df.empty:
                        parsed_1m = []
                        for ts_idx, row in df.iterrows():
                            dt = ts_idx.to_pydatetime() if hasattr(ts_idx, "to_pydatetime") else ts_idx
                            if getattr(dt, "tzinfo", None) is not None:
                                dt = dt.astimezone(tw_tz)
                            parsed_1m.append((dt, row))
                        if not parsed_1m:
                            continue
                        keep_date = target_date if target_date is not None else max(dt.date() for dt, _ in parsed_1m)
                        for dt, row in parsed_1m:
                            if dt.date() != keep_date:
                                continue
                            p = round(float(row["Close"]), 2)
                            v = int(row["Volume"]) if "Volume" in row and row["Volume"] > 0 else 0
                            t_str = dt.strftime("%H:%M")
                            points.append({
                                "time": t_str,
                                "price": p,
                                "volume": v,
                                "high": round(float(row["High"]), 2),
                                "low": round(float(row["Low"]), 2),
                                "open": round(float(row["Open"]), 2),
                            })
                        if points:
                            break
                except Exception:
                    continue
        except Exception as e:
            logger.warning(f"Failed to fetch intraday points for {code}: {e}")

    result = {
        "code": code,
        "name": name,
        "exchange": exchange,
        "prevClose": prev_close,
        "currPrice": curr_price,
        "open": quote_obj.open if quote_obj else None,
        "high": quote_obj.high if quote_obj else None,
        "low": quote_obj.low if quote_obj else None,
        "totalVolume": tot_vol,
        "points": points,
        "updatedAt": datetime.now().isoformat(),
    }
    _intraday_cache[code] = (now_ts, session_key, result)
    if points:
        spark_pts: list[dict] = []
        for pt in points:
            r = _time_str_to_progress(pt["time"])
            p = pt["price"]
            if spark_pts and spark_pts[-1]["r"] == r:
                spark_pts[-1]["p"] = p
            else:
                spark_pts.append({"r": r, "p": p})
        with _sparkline_cache_lock:
            _sparkline_cache[code] = (now_ts, session_key, spark_pts)
    return result


_chart_60m_cache: dict[str, tuple[float, StockAnalysisChartData]] = {}

INDEX_YF_MAP: dict[str, str] = {
    "MKT01": "^TWII",
    "MKT02": "^TWOII",
    "MKT03": "^DJI",
    "MKT04": "^IXIC",
    "MKT05": "^SOX",
}


def get_60m_chart_data(
    code: str,
    live_quote: Optional[dict] = None,
    lite: bool = False,
) -> Optional[StockAnalysisChartData]:
    """
    取得個股、ETF 或指數之 60 分 K 線資料，並計算均線、布林、KD、RSI、DMI 指標。
    啟用 USE_KLINE_DB_PIPELINE 時台股與 IX0001/IX0043 走 kline_db + kline_live_cache；美股維持 Yahoo。
    """
    from backend.app.services.us_quote_adapter import is_us_stock_code
    if is_us_stock_code(code):
        return _build_us_stock_chart_via_yahoo(code, interval="60m", live_quote=live_quote)

    from backend.app.settings import settings
    if settings.USE_KLINE_DB_PIPELINE:
        return _query_kline_db_pipeline(code, interval="60m", lite=lite, live_quote=live_quote)

    now_ts = time.time()
    cached = _chart_60m_cache.get(code)
    if cached and (now_ts - cached[0] < 60):
        return cached[1]

    is_index = code in INDEX_CODE_MAP
    stock_name = code
    yf_symbols: list[str] = []

    if is_index:
        mkt_code, idx_name, _ = INDEX_CODE_MAP[code]
        stock_name = idx_name
        yf_sym = INDEX_YF_MAP.get(mkt_code)
        if yf_sym:
            yf_symbols = [yf_sym]
    else:
        from backend.app.services.quote_store import quote_store
        with quote_store._lock:
            quote_obj = quote_store._quotes.get(code)
        if quote_obj and quote_obj.name:
            stock_name = quote_obj.name
        exchange = (quote_obj.exchange if quote_obj and quote_obj.exchange else "TSE").upper()
        suffixes = [".TWO", ".TW"] if exchange == "OTC" else [".TW", ".TWO"]
        yf_symbols = [f"{code}{s}" for s in suffixes]

    kline_bars: list[KlineBar] = []
    try:
        import yfinance as yf
        import math

        for sym in yf_symbols:
            try:
                if not is_index:
                    # Yahoo Finance 台股 60m 資料常遺失 09:00 成交量，改抓 30m 合併為完整 60 分 K
                    df = yf.Ticker(sym).history(period="60d", interval="30m")
                    if df is not None and not df.empty:
                        buckets: dict[str, dict] = {}
                        bucket_order: list[str] = []
                        for ts_idx, row in df.iterrows():
                            o = float(row["Open"])
                            h = float(row["High"])
                            l = float(row["Low"])
                            c = float(row["Close"])
                            if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0:
                                continue
                            raw_vol = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
                            hour_key = ts_idx.strftime("%m/%d %H:00")
                            if hour_key not in buckets:
                                buckets[hour_key] = {
                                    "open": o,
                                    "high": h,
                                    "low": l,
                                    "close": c,
                                    "vol": max(0.0, raw_vol),
                                }
                                bucket_order.append(hour_key)
                            else:
                                b = buckets[hour_key]
                                b["high"] = max(b["high"], h)
                                b["low"] = min(b["low"], l)
                                b["close"] = c
                                b["vol"] += max(0.0, raw_vol)
                        for hk in bucket_order:
                            b = buckets[hk]
                            kline_bars.append(
                                KlineBar(
                                    date=hk,
                                    open=round(b["open"], 2),
                                    high=round(b["high"], 2),
                                    low=round(b["low"], 2),
                                    close=round(b["close"], 2),
                                    volume=round(b["vol"] / 1000.0, 2),
                                )
                            )
                        if kline_bars:
                            break

                df = yf.Ticker(sym).history(period="90d", interval="60m")
                if df is None or df.empty:
                    continue
                for ts_idx, row in df.iterrows():
                    o = float(row["Open"])
                    h = float(row["High"])
                    l = float(row["Low"])
                    c = float(row["Close"])
                    if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0:
                        continue
                    raw_vol = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
                    # 台股個股轉為張數，其餘維持原始量
                    vol = round(raw_vol / 1000.0, 2) if not is_index else round(raw_vol, 2)
                    bar_date = ts_idx.strftime("%m/%d %H:%M")
                    kline_bars.append(
                        KlineBar(
                            date=bar_date,
                            open=round(o, 2),
                            high=round(h, 2),
                            low=round(l, 2),
                            close=round(c, 2),
                            volume=max(0.0, vol),
                        )
                    )
                if kline_bars:
                    break
            except Exception as ex:
                logger.warning(f"yfinance 60m fetch failed for {sym}: {ex}")
                continue
    except Exception as e:
        logger.warning(f"Failed to fetch 60m chart data for {code}: {e}")
        if not is_index:
            return None

    # 若為台股大盤/櫃買指數且 yfinance 無 60m 資料（例如 ^TWOII），改用 Shioaji kbars 補抓
    if is_index and not kline_bars:
        try:
            mkt_code = INDEX_CODE_MAP[code][0]
            if mkt_code in ("MKT01", "MKT02"):
                from backend.app.services.shioaji_adapter import shioaji_adapter
                sj_bars = shioaji_adapter.get_index_60m_kbars(mkt_code, days=60)
                for b in sj_bars:
                    kline_bars.append(KlineBar(**b))
        except Exception as ex:
            logger.warning(f"Shioaji 60m fallback failed for {code}: {ex}")

    if not kline_bars:
        return None

    # 若有即時報價且最後一根價格過舊，僅更新最後一根收盤/高低價（不破壞 60 分結構）
    is_appended = False
    if live_quote and live_quote.get("last") and float(live_quote["last"]) > 0:
        cur_p = round(float(live_quote["last"]), 2)
        last_b = kline_bars[-1]
        last_b.close = cur_p
        last_b.high = max(last_b.high, cur_p)
        last_b.low = min(last_b.low, cur_p)
        is_appended = True

    recalculate_indicators(kline_bars)

    result = StockAnalysisChartData(
        code=code,
        name=stock_name,
        title=f"{stock_name} ({code}) 60分K技術分析",
        lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        kline=kline_bars,
        institutional=[],
        margin=[],
        holders=[],
        isAppendedToday=is_appended,
    )
    _chart_60m_cache[code] = (now_ts, result)
    return result


_US_INDEX_MKTS = frozenset({"MKT03", "MKT04", "MKT05"})


def _build_us_index_daily_via_yahoo(
    code: str,
    live_quote: Optional[dict] = None,
) -> Optional[StockAnalysisChartData]:
    """Explicit Yahoo Finance (auto_adjust=False) 1D branch for US indices (^DJI/^IXIC/^SOX)."""
    import math
    import yfinance as yf

    mkt_code, idx_name, _ = INDEX_CODE_MAP[code]
    yf_sym = INDEX_YF_MAP.get(mkt_code)
    if not yf_sym:
        return None

    kline_bars: list[KlineBar] = []
    try:
        hist = yf.Ticker(yf_sym).history(period="2y", interval="1d", auto_adjust=False)
        if hist is not None and not hist.empty:
            for ts_idx, row in hist.iterrows():
                o = float(row["Open"])
                h = float(row["High"])
                l = float(row["Low"])
                c = float(row["Close"])
                v = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
                if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0 or v <= 0:
                    continue
                kline_bars.append(
                    KlineBar(
                        date=ts_idx.strftime("%Y-%m-%d"),
                        open=round(o, 2),
                        high=round(h, 2),
                        low=round(l, 2),
                        close=round(c, 2),
                        volume=round(v, 2),
                    )
                )
    except Exception as exc:
        logger.warning(f"US index Yahoo 1d fetch failed for {code} ({yf_sym}): {exc}")
        return None

    if not kline_bars:
        return None

    is_appended = False
    if live_quote and live_quote.get("last") and float(live_quote["last"]) > 0:
        cur_p = round(float(live_quote["last"]), 2)
        last_b = kline_bars[-1]
        last_b.close = cur_p
        last_b.high = max(last_b.high, cur_p)
        last_b.low = min(last_b.low, cur_p)
        is_appended = True

    recalculate_indicators(kline_bars)
    return StockAnalysisChartData(
        code=code,
        name=idx_name,
        title=f"{idx_name} ({code}) 技術分析",
        lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        kline=kline_bars,
        institutional=[],
        margin=[],
        holders=[],
        isAppendedToday=is_appended,
        source="yahoo_raw",
        backfillStatus="ready",
        barCount=len(kline_bars),
    )


def _fetch_yahoo_raw_fallback(
    canon_code: str,
    interval: str = "1d",
    *,
    is_us_index: bool = False,
) -> list[dict]:
    """Fallback Yahoo Finance fetch (auto_adjust=False, Volume<=0 filtered). Never raises."""
    import math
    try:
        import yfinance as yf
    except Exception:
        return []

    if canon_code in INDEX_CODE_MAP:
        mkt_code = INDEX_CODE_MAP[canon_code][0]
        yf_sym = INDEX_YF_MAP.get(mkt_code)
        yf_symbols = [yf_sym] if yf_sym else []
        is_idx = True
    else:
        is_idx = False
        exchange = "TSE"
        try:
            from backend.app.services.quote_store import quote_store
            with quote_store._lock:
                q_obj = quote_store._quotes.get(canon_code)
                if q_obj and q_obj.exchange:
                    exchange = q_obj.exchange.upper()
        except Exception:
            pass
        suffixes = [".TWO", ".TW"] if exchange == "OTC" else [".TW", ".TWO"]
        yf_symbols = [f"{canon_code}{s}" for s in suffixes]

    for sym in yf_symbols:
        try:
            if interval == "1d":
                df = yf.Ticker(sym).history(period="2y", interval="1d", auto_adjust=False)
                if df is None or df.empty:
                    continue
                out = []
                for ts_idx, row in df.iterrows():
                    o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
                    v = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
                    if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0 or v <= 0:
                        continue
                    vol_val = round(v, 2) if is_us_index else (0.0 if is_idx else round(v / 1000.0, 2))
                    out.append({
                        "date": ts_idx.strftime("%Y-%m-%d"),
                        "open": round(o, 2),
                        "high": round(h, 2),
                        "low": round(l, 2),
                        "close": round(c, 2),
                        "volume": vol_val,
                    })
                if out:
                    return out
            else:
                yf_int = "60m" if is_idx else "30m"
                df = yf.Ticker(sym).history(period="60d", interval=yf_int, auto_adjust=False)
                if df is None or df.empty:
                    continue
                buckets: dict[str, dict] = {}
                for ts_idx, row in df.iterrows():
                    o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
                    v = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
                    if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0 or v <= 0:
                        continue
                    hk = ts_idx.strftime("%Y-%m-%d %H:00")
                    vol_val = v if is_us_index else (0.0 if is_idx else v / 1000.0)
                    if hk not in buckets:
                        buckets[hk] = {"date": hk, "open": o, "high": h, "low": l, "close": c, "volume": vol_val}
                    else:
                        b = buckets[hk]
                        b["high"] = max(b["high"], h)
                        b["low"] = min(b["low"], l)
                        b["close"] = c
                        b["volume"] += vol_val
                if buckets:
                    return [
                        {
                            "date": k,
                            "open": round(b["open"], 2),
                            "high": round(b["high"], 2),
                            "low": round(b["low"], 2),
                            "close": round(b["close"], 2),
                            "volume": round(b["volume"], 2),
                        }
                        for k, b in sorted(buckets.items())
                    ]
        except Exception as exc:
            logger.debug(f"Yahoo fallback error for {sym} ({interval}): {exc}")
            continue
    return []


_chips_html_cache: dict[str, tuple[float, list[InstitutionalFlowItem], list[MarginFlowItem], list[HolderFlowItem]]] = {}


def _load_chips_margin_holders_for_pipeline(
    canon: str,
    kline_bars: list[KlineBar],
) -> tuple[list[InstitutionalFlowItem], list[MarginFlowItem], list[HolderFlowItem]]:
    """Load institutional, margin (enriched), and holder data from StockCenter HTML/TWSE with mtime cache."""
    if canon == "IX0001":
        twse_margin = _fetch_twse_market_margin_flow(120)
        return [], twse_margin or [], []

    if canon in INDEX_CODE_MAP:
        return [], [], []

    if is_etf_or_bond(canon):
        return _fetch_etf_institutional_flow(canon), [], []

    fp = find_stock_report_path(canon)
    if not fp or not os.path.exists(fp):
        # Trigger non-blocking background StockCenter generation for newly added stocks
        try:
            lock = _get_generation_lock(canon)
            if lock.acquire(blocking=False):
                def _bg_gen():
                    try:
                        generate_stock_report_via_stockcenter(canon)
                    finally:
                        lock.release()
                threading.Thread(target=_bg_gen, daemon=True).start()
        except Exception:
            pass
        return [], [], []

    try:
        mtime = os.path.getmtime(fp)
    except OSError:
        mtime = 0.0

    cached = _chips_html_cache.get(canon)
    if cached and cached[0] == mtime:
        inst_data = [x.model_copy() for x in cached[1]]
        margin_data = [x.model_copy() for x in cached[2]]
        holders_data = [x.model_copy() for x in cached[3]]
    else:
        with open(fp, "r", encoding="utf-8") as f:
            html = f.read()
        soup = BeautifulSoup(html, "html.parser")
        tables = soup.find_all("table")

        inst_data = []
        for t in tables:
            headers = [th.get_text(strip=True) for th in t.find_all("th")]
            if "外資" in headers and "投信" in headers and "自營" in headers:
                for r in t.find_all("tr")[1:]:
                    cols = [td.get_text(strip=True) for td in r.find_all("td")]
                    if len(cols) >= 5 and "累計" not in cols[0]:
                        try:
                            inst_data.append(InstitutionalFlowItem(
                                date=cols[0],
                                foreign=int(cols[1].replace("+", "").replace(",", "")),
                                trust=int(cols[2].replace("+", "").replace(",", "")),
                                dealer=int(cols[3].replace("+", "").replace(",", "")),
                                total=int(cols[4].replace("+", "").replace(",", "")),
                            ))
                        except Exception:
                            pass
                break

        margin_data = []
        for t in tables:
            headers = [th.get_text(strip=True) for th in t.find_all("th")]
            if "融資餘額(億)" in headers or ("融資餘額" in headers and "融券餘額" in headers):
                for r in t.find_all("tr")[1:]:
                    cols = [td.get_text(strip=True) for td in r.find_all("td")]
                    if len(cols) >= 5:
                        try:
                            if "融資餘額(億)" in headers:
                                margin_data.append(MarginFlowItem(
                                    date=cols[0],
                                    margin_change=int(float(cols[1].replace("+", "").replace(",", "")) * 100),
                                    margin_balance=int(float(cols[2].replace(",", "")) * 100),
                                    short_change=int(cols[3].replace("+", "").replace(",", "")),
                                    short_balance=int(cols[4].replace(",", "")),
                                ))
                            elif re.match(r"^\d{4}-\d{2}-\d{2}$", cols[0]):
                                margin_data.append(MarginFlowItem(
                                    date=cols[0],
                                    margin_balance=int(cols[1].replace(",", "")),
                                    margin_change=int(cols[2].replace("+", "").replace(",", "")),
                                    short_balance=int(cols[3].replace(",", "")),
                                    short_change=int(cols[4].replace("+", "").replace(",", "")),
                                ))
                        except Exception:
                            pass
                break

        holders_data = []
        for t in tables:
            headers = [th.get_text(strip=True) for th in t.find_all("th")]
            if "400張以上" in headers and "1000張以上" in headers:
                for r in t.find_all("tr")[1:]:
                    cols = [td.get_text(strip=True) for td in r.find_all("td")]
                    if len(cols) >= 6 and re.match(r"^\d{4}-\d{2}-\d{2}$", cols[0]):
                        try:
                            holders_data.append(HolderFlowItem(
                                date=cols[0],
                                over400_pct=float(cols[1].replace("%", "")),
                                over600_pct=float(cols[2].replace("%", "")),
                                over800_pct=float(cols[3].replace("%", "")),
                                over1000_pct=float(cols[4].replace("%", "")),
                                retail_pct=float(cols[5].replace("%", "")),
                                total_holders=int(cols[6].replace(",", "")) if len(cols) > 6 else 0,
                            ))
                        except Exception:
                            pass
                holders_data.sort(key=lambda x: x.date)
                break

        _chips_html_cache[canon] = (
            mtime,
            [x.model_copy() for x in inst_data],
            [x.model_copy() for x in margin_data],
            [x.model_copy() for x in holders_data],
        )

    if margin_data and kline_bars:
        try:
            from backend.app.services.margin_service import enrich_margin_data
            is_otc = bool(fp and "(TWO)" in fp)
            enrich_margin_data(canon, is_otc, kline_bars, margin_data)
        except Exception as e:
            logger.warning(f"Failed to enrich margin metrics for {canon}: {e}")

    return inst_data, margin_data, holders_data


_us_chart_cache: dict[tuple[str, str], tuple[float, StockAnalysisChartData]] = {}


def _get_us_stock_ma_summary(code: str) -> Optional[dict]:
    """透過 Yahoo Finance 取得美股日線並計算 5/10/20/60 均線摘要。"""
    import math
    import yfinance as yf
    from zoneinfo import ZoneInfo
    from backend.app.services.us_quote_adapter import to_yahoo_us_symbol

    sym = to_yahoo_us_symbol(code)
    today_et = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    dated_closes: list[tuple[str, float]] = []

    try:
        df = yf.Ticker(sym).history(period="6mo", interval="1d", auto_adjust=False)
        if df is not None and not df.empty:
            for ts_idx, row in df.iterrows():
                c = float(row["Close"])
                if math.isnan(c) or c <= 0:
                    continue
                dated_closes.append((ts_idx.strftime("%Y-%m-%d"), round(c, 2)))
    except Exception as exc:
        logger.debug(f"yfinance MA history failed for {code}, trying v8 chart fallback: {exc}")

    # Fallback: Yahoo v8 chart JSON (faster & independent of yfinance session)
    if not dated_closes:
        try:
            import requests
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                params={"range": "6mo", "interval": "1d"},
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
                timeout=6.0,
            )
            if r.status_code == 200:
                res_list = (r.json().get("chart") or {}).get("result") or []
                if res_list:
                    ts_list = res_list[0].get("timestamp") or []
                    quotes = ((res_list[0].get("indicators") or {}).get("quote") or [{}])[0]
                    closes_raw = quotes.get("close") or []
                    et_tz = ZoneInfo("America/New_York")
                    for ts_val, c_val in zip(ts_list, closes_raw):
                        if ts_val is None or c_val is None:
                            continue
                        cf = float(c_val)
                        if math.isnan(cf) or cf <= 0:
                            continue
                        d_str = datetime.fromtimestamp(int(ts_val), tz=et_tz).strftime("%Y-%m-%d")
                        dated_closes.append((d_str, round(cf, 2)))
        except Exception as exc:
            logger.debug(f"Yahoo v8 chart MA fallback failed for {code}: {exc}")

    if not dated_closes:
        return None

    closes = [c for _, c in dated_closes]
    recent_closes = [c for d, c in dated_closes if d < today_et][-59:]

    def _calc_ma(vals: list[float], period: int) -> Optional[float]:
        if len(vals) < period:
            return None
        return round(sum(vals[-period:]) / period, 2)

    stock_name = code
    try:
        from backend.app.services.quote_store import quote_store
        with quote_store._lock:
            q_obj = quote_store._quotes.get(code)
            if q_obj and q_obj.name:
                stock_name = q_obj.name
    except Exception:
        pass

    return {
        "code": code,
        "name": stock_name,
        "ma5": _calc_ma(closes, 5),
        "ma10": _calc_ma(closes, 10),
        "ma20": _calc_ma(closes, 20),
        "ma60": _calc_ma(closes, 60),
        "lastClose": closes[-1],
        "recentCloses": recent_closes,
    }


def _build_us_stock_chart_via_yahoo(
    code: str,
    interval: str = "1d",
    live_quote: Optional[dict] = None,
) -> Optional[StockAnalysisChartData]:
    """透過 Yahoo Finance 取得美股日 K / 60 分 K 並計算完整技術指標（均線、布林、KD、RSI、DMI）。"""
    import math
    import yfinance as yf
    from zoneinfo import ZoneInfo
    from backend.app.services.us_quote_adapter import to_yahoo_us_symbol

    norm = code.strip().upper()
    sym = to_yahoo_us_symbol(norm)
    cache_key = (norm, interval)
    now_ts = time.time()

    base_bars: Optional[list[KlineBar]] = None
    stock_name = norm
    try:
        from backend.app.services.quote_store import quote_store
        with quote_store._lock:
            q_obj = quote_store._quotes.get(norm)
            if q_obj and q_obj.name:
                stock_name = q_obj.name
    except Exception:
        pass

    cached = _us_chart_cache.get(cache_key)
    if cached and (now_ts - cached[0] < 60.0):
        base_bars = [b.model_copy() for b in cached[1].kline]
        if cached[1].name:
            stock_name = cached[1].name
    else:
        try:
            if interval == "60m":
                df = yf.Ticker(sym).history(period="60d", interval="60m", auto_adjust=False)
            else:
                df = yf.Ticker(sym).history(period="2y", interval="1d", auto_adjust=False)
        except Exception as exc:
            logger.warning(f"US stock Yahoo {interval} fetch failed for {norm} ({sym}): {exc}")
            return None

        if df is None or df.empty:
            return None

        bars: list[KlineBar] = []
        for ts_idx, row in df.iterrows():
            o = float(row["Open"])
            h = float(row["High"])
            l = float(row["Low"])
            c = float(row["Close"])
            v = float(row["Volume"]) if "Volume" in row and not math.isnan(float(row["Volume"])) else 0.0
            if any(math.isnan(x) for x in (o, h, l, c)) or c <= 0:
                continue
            dt_str = ts_idx.strftime("%Y-%m-%d %H:%M") if interval == "60m" else ts_idx.strftime("%Y-%m-%d")
            bars.append(
                KlineBar(
                    date=dt_str,
                    open=round(o, 2),
                    high=round(h, 2),
                    low=round(l, 2),
                    close=round(c, 2),
                    volume=round(max(0.0, v), 2),
                )
            )

        if not bars:
            return None

        base_bars = bars
        _us_chart_cache[cache_key] = (
            now_ts,
            StockAnalysisChartData(
                code=norm,
                name=stock_name,
                title=f"{stock_name} ({norm}) {'60分K' if interval == '60m' else ''}技術分析",
                lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                kline=[b.model_copy() for b in bars],
                institutional=[],
                margin=[],
                holders=[],
                isAppendedToday=False,
                source="yahoo_raw",
                backfillStatus="ready",
                barCount=len(bars),
            ),
        )

    kline_bars = base_bars
    is_appended = False
    # 僅於美股正規交易時段 (regular) 疊加當日盤中即時 K 棒，避免盤前/盤後混用昨日正規開高低
    live_session = (live_quote or {}).get("marketSession")
    if (
        interval == "1d"
        and live_quote
        and live_quote.get("last")
        and float(live_quote["last"]) > 0
        and live_session == "regular"
    ):
        cur_p = round(float(live_quote["last"]), 2)
        today_et = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        last_b = kline_bars[-1]
        if last_b.date == today_et:
            last_b.close = cur_p
            last_b.high = max(last_b.high, cur_p)
            last_b.low = min(last_b.low, cur_p)
            if live_quote.get("totalVolume") and float(live_quote["totalVolume"]) > last_b.volume:
                last_b.volume = round(float(live_quote["totalVolume"]), 2)
            is_appended = True
        else:
            open_p = round(float(live_quote["open"]), 2) if live_quote.get("open") else cur_p
            high_p = max(round(float(live_quote["high"]), 2), cur_p) if live_quote.get("high") else cur_p
            low_p = min(round(float(live_quote["low"]), 2), cur_p) if live_quote.get("low") else cur_p
            vol_v = round(float(live_quote["totalVolume"]), 2) if live_quote.get("totalVolume") else 0.0
            kline_bars.append(
                KlineBar(
                    date=today_et,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=cur_p,
                    volume=vol_v,
                )
            )
            is_appended = True

    recalculate_indicators(kline_bars)
    return StockAnalysisChartData(
        code=norm,
        name=stock_name,
        title=f"{stock_name} ({norm}) {'60分K' if interval == '60m' else ''}技術分析",
        lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        kline=kline_bars,
        institutional=[],
        margin=[],
        holders=[],
        isAppendedToday=is_appended,
        source="yahoo_raw",
        backfillStatus="ready",
        barCount=len(kline_bars),
    )


def _query_kline_db_pipeline(
    code: str,
    interval: str = "1d",
    lite: bool = False,
    live_quote: Optional[dict] = None,
    allow_p1: bool = True,
) -> Optional[StockAnalysisChartData]:
    """Unified kline_db + kline_live_cache read path (ERR-02, ERR-03, ERR-06)."""
    from backend.app.repositories.kline_db import (
        canonicalize_kline_code,
        get_60m_bars,
        get_daily_bars,
        get_sync_meta,
    )
    from backend.app.services.kline_aggregator import kline_aggregator
    from backend.app.services.kline_backfill import kline_backfill
    from backend.app.services.shioaji_adapter import shioaji_adapter

    # US indices stay on Yahoo Finance (explicit 1d & 60m branches)
    if code in INDEX_CODE_MAP and INDEX_CODE_MAP[code][0] in _US_INDEX_MKTS:
        if interval == "1d":
            return _build_us_index_daily_via_yahoo(code, live_quote)
        bars_raw = _fetch_yahoo_raw_fallback(code, interval="60m", is_us_index=True)
        if not bars_raw:
            return None
        kline_bars = [KlineBar(**b) for b in bars_raw]
        recalculate_indicators(kline_bars)
        idx_name = INDEX_CODE_MAP[code][1]
        return StockAnalysisChartData(
            code=code,
            name=idx_name,
            title=f"{idx_name} ({code}) 60分K技術分析",
            lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            kline=kline_bars,
            institutional=[],
            margin=[],
            holders=[],
            isAppendedToday=False,
            source="yahoo_raw",
            backfillStatus="ready",
            barCount=len(kline_bars),
        )

    canon = canonicalize_kline_code(code)
    stock_name = INDEX_CODE_MAP[canon][1] if canon in INDEX_CODE_MAP else canon
    if canon not in INDEX_CODE_MAP:
        try:
            from backend.app.services.quote_store import quote_store
            with quote_store._lock:
                q_obj = quote_store._quotes.get(canon)
                if q_obj and q_obj.name:
                    stock_name = q_obj.name
        except Exception:
            pass

    cold_rows = get_daily_bars(canon) if interval == "1d" else get_60m_bars(canon)
    hot_daily, hot_hourly = kline_aggregator.get_hot_bars(canon)

    used_source = cold_rows[-1]["source"] if cold_rows else ("shioaji_live" if (hot_daily or hot_hourly) else "none")

    # Unsubscribed/cold symbols OR newly initialized DB (< 20 bars): fetch 180d via P1 (< 2s) when interactive
    if allow_p1 and len(cold_rows) < 20:
        p1_d, p1_h = kline_backfill.fetch_on_demand_p1_sync(canon, days=180)
        if interval == "1d" and len(p1_d) > len(cold_rows):
            cold_rows = p1_d
            used_source = "shioaji_kbars"
        elif interval == "60m" and len(p1_h) > len(cold_rows):
            cold_rows = p1_h
            used_source = "shioaji_kbars"

    # Merge Cold + Hot (Hot overwrites Cold by date/ts key -> zero duplicate today bars)
    merged: dict[str, dict] = {}
    for row in cold_rows:
        dt_key = row.get("bar_date") or row.get("bar_ts") or row.get("date")
        if dt_key:
            merged[dt_key] = {
                "date": dt_key,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            }

    is_appended = False
    if interval == "1d" and hot_daily:
        merged[hot_daily["date"]] = dict(hot_daily)
        is_appended = True
    elif interval == "60m" and hot_hourly:
        for hb in hot_hourly:
            merged[hb["date"]] = dict(hb)
        is_appended = True

    # ERR-02: if Shioaji offline/unlogged-in & DB empty, degrade gracefully to Yahoo (auto_adjust=False)
    if not merged:
        fb_bars = _fetch_yahoo_raw_fallback(canon, interval=interval)
        for b in fb_bars:
            merged[b["date"]] = b
        if fb_bars:
            used_source = "yahoo_raw"

    kline_bars = [KlineBar(**merged[k]) for k in sorted(merged.keys())]
    if kline_bars:
        recalculate_indicators(kline_bars)

    meta = get_sync_meta(canon)
    raw_status = meta["status"] if meta else None
    if raw_status == "error":
        backfill_status = "partial" if kline_bars else "error"
    elif raw_status in ("ready", "queued", "backfilling"):
        backfill_status = raw_status
    else:
        backfill_status = "ready" if kline_bars else "queued"

    # Non-lite: attach daily institutional, margin (enriched), and holders regardless of 1d/60m interval
    inst_data: list[InstitutionalFlowItem] = []
    margin_data: list[MarginFlowItem] = []
    holder_data: list[HolderFlowItem] = []
    if not lite:
        try:
            daily_bars_for_margin = kline_bars
            if interval != "1d":
                daily_rows = get_daily_bars(canon)
                daily_bars_for_margin = [
                    KlineBar(
                        date=r["bar_date"],
                        open=float(r["open"]),
                        high=float(r["high"]),
                        low=float(r["low"]),
                        close=float(r["close"]),
                        volume=float(r["volume"]),
                    )
                    for r in daily_rows
                    if r.get("bar_date")
                ]
            inst_data, margin_data, holder_data = _load_chips_margin_holders_for_pipeline(canon, daily_bars_for_margin)
        except Exception as exc:
            logger.debug(f"Optional chips/margin/holders load failed for {canon}: {exc}")

    return StockAnalysisChartData(
        code=code,
        name=stock_name,
        title=f"{stock_name} ({code}) {'60分K' if interval == '60m' else ''}技術分析",
        lastUpdate=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        kline=kline_bars,
        institutional=inst_data,
        margin=margin_data,
        holders=holder_data,
        isAppendedToday=is_appended,
        source=used_source,
        backfillStatus=backfill_status,
        barCount=len(kline_bars),
    )
