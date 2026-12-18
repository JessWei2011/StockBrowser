#!/usr/bin/env python3
"""
StockBrowser 外掛監控腳本：
開盤後每 15 分鐘掃描所有追蹤清單（排除 00 開頭 ETF），
當個股盤中 60 分 KD 發生黃金交叉或死亡交叉時，發送 Discord 通知。

使用方式：
  python3 scripts/kd60_monitor.py                 # 持續背景監控（僅台股開盤時段 09:00~13:35 掃描）
  python3 scripts/kd60_monitor.py --once          # 立即掃描一次並結束（僅開盤時段）
  python3 scripts/kd60_monitor.py --once --force  # 忽略開盤時段限制，立即掃描一次
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_TAIPEI = ZoneInfo("Asia/Taipei")
DEFAULT_API_BASE = "http://localhost:8000"
DEFAULT_DISCORD_CHANNEL_ID = "1577516665493790731"
DYNAMIC_GROUP_NAME = "動態區"
DIVIDER_OVERSOLD_GOLDEN = "/超賣+黃叉"
DIVIDER_GOLDEN = "/黃金交叉"
MANAGED_DYNAMIC_DIVIDERS = (DIVIDER_OVERSOLD_GOLDEN, DIVIDER_GOLDEN)
OVERSOLD_KD_STRICT_THRESHOLD = 20.0
OVERSOLD_KD_NEAR_THRESHOLD = 25.0
SCAN_INTERVAL_SEC = 5 * 60  # 每 5 分鐘掃描一次


def load_env_files() -> None:
    """依序載入 StockBrowser/.env 與 NotifyRobot/.env 中的環境變數（不覆蓋既有值）"""
    base_dir = Path(__file__).resolve().parent.parent
    candidates = [
        base_dir / ".env",
        base_dir.parent / "NotifyRobot" / ".env",
    ]
    for env_path in candidates:
        if not env_path.exists():
            continue
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    key, val = key.strip(), val.strip()
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        val = val[1:-1]
                    os.environ.setdefault(key, val)
        except Exception:
            pass


def setup_logger(log_path: str) -> logging.Logger:
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    logger = logging.getLogger("kd60_monitor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(sh)
    logger.addHandler(fh)
    return logger


def request_json(url: str, method: str = "GET", body: dict | None = None, timeout: int = 30) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def fetch_json(url: str, timeout: int = 30) -> dict:
    return request_json(url, method="GET", timeout=timeout)


def send_discord_embeds(embeds: list[dict], logger: logging.Logger | None = None) -> bool:
    """透過 Discord Bot REST API 或 Webhook 發送 Embed 通知（不建立 Gateway 連線，不影響主機器人）"""
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    channel_id = (
        os.getenv("DISCORD_60KD_CHANNEL_ID", "").strip()
        or DEFAULT_DISCORD_CHANNEL_ID
        or os.getenv("DISCORD_CHANNEL_ID", "").strip()
    )
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

    if token and channel_id:
        url = f"https://discord.com/api/v10/channels/{channel_id}/messages"
        headers = {
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            "User-Agent": "StockBrowser-60KD-Monitor/1.0",
        }
    elif webhook_url:
        url = webhook_url
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "StockBrowser-60KD-Monitor/1.0",
        }
    else:
        if logger:
            logger.warning("未設定 DISCORD_BOT_TOKEN+DISCORD_CHANNEL_ID 或 DISCORD_WEBHOOK_URL，無法發送 Discord 通知。")
        return False

    ok = True
    # Discord 單次請求最多 10 個 embeds
    for i in range(0, len(embeds), 10):
        batch = embeds[i : i + 10]
        payload = json.dumps({"embeds": batch}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status not in (200, 201, 204):
                    ok = False
        except Exception as e:
            ok = False
            if logger:
                logger.error(f"發送 Discord 訊息失敗: {e}")
    return ok


def is_tw_market_open(now_tw: datetime, bootstrap_data: dict | None = None) -> tuple[bool, str]:
    """判斷目前是否處於台股盤中時段 (週一至週五 09:00 ~ 13:35，且非休市日)"""
    if now_tw.weekday() >= 5:
        return False, "週末休市"

    if bootstrap_data:
        cal = bootstrap_data.get("marketCalendar") or {}
        tw_cal = cal.get("tw") if isinstance(cal.get("tw"), dict) else cal
        if tw_cal.get("badgeType") in ("typhoon", "holiday", "weekend") or tw_cal.get("isTradingDay") is False:
            return False, tw_cal.get("reason") or "台股休市日"

    hm = now_tw.hour * 60 + now_tw.minute
    if hm < 9 * 60:
        return False, "尚未開盤 (09:00 開盤)"
    if hm > 13 * 60 + 35:
        return False, "已收盤 (13:35 後)"
    return True, "盤中交易時段"


def is_etf(code: str) -> bool:
    """排除 ETF / 債券（00 開頭）"""
    return code.startswith("00")


def is_us_stock(code: str, item: dict | None = None) -> bool:
    """排除美股（exchange == 'US' 或代號非數字開頭）"""
    if item and str(item.get("exchange") or "").strip().upper() == "US":
        return True
    c = code.strip().upper()
    if not c or c.startswith("/"):
        return False
    return not c[0].isdigit()


def evaluate_60m_dmi_bullish(kline: list[dict], near_gap: float = 0.0) -> tuple[bool, bool]:
    """
    評估 60 分 K 之 DMI 多空狀態：
    回傳 (dmi_ok, dmi_bearish)：
    - dmi_ok: +DI >= -DI（多方佔優或平手）
    - dmi_bearish: -DI > +DI（空方佔優，供動態區移出判定）
    """
    if not kline:
        return True, False
    curr = kline[-1]
    curr_pdi = curr.get("dmi_pdi")
    curr_ndi = curr.get("dmi_ndi")
    if curr_pdi is None or curr_ndi is None:
        return True, False

    gap = float(curr_ndi) - float(curr_pdi)
    if gap <= 0:
        return True, False

    if near_gap > 0 and gap <= near_gap and len(kline) >= 2:
        prev = kline[-2]
        prev_pdi = prev.get("dmi_pdi")
        prev_ndi = prev.get("dmi_ndi")
        if prev_pdi is not None and prev_ndi is not None:
            prev_gap = float(prev_ndi) - float(prev_pdi)
            return gap < prev_gap, False

    return False, gap > near_gap


def classify_60m_oversold_golden(
    prev_k: float | None,
    prev_d: float | None,
    curr_k: float | None,
    curr_d: float | None,
) -> str | None:
    """
    判斷 60 分 KD 黃金交叉是否位於超賣區或接近超賣區：
    - 交叉前或當根 K/D 最小值 <= 20.0 -> "oversold"（超賣區）
    - 交叉前或當根 K/D 最小值 <= 25.0 -> "near_oversold"（接近超賣區）
    - 其餘 -> None
    """
    vals = [v for v in (prev_k, prev_d, curr_k, curr_d) if v is not None]
    if len(vals) < 4:
        return None
    min_kd = min(float(v) for v in vals)
    if min_kd <= OVERSOLD_KD_STRICT_THRESHOLD:
        return "oversold"
    if min_kd <= OVERSOLD_KD_NEAR_THRESHOLD:
        return "near_oversold"
    return None


def _analyze_stock_kd_and_state(
    api_base: str,
    code: str,
    name: str,
    interval: str = "60m",
    today_prefix: str | tuple[str, ...] | None = None,
    require_today_prefixes: str | tuple[str, ...] | None = None,
) -> tuple[dict | None, dict]:
    """
    取得個股指定週期 (60m 或 1d) K 線資料，回傳 (KD交叉事件, 最新指標狀態)。
    """
    qs = "?interval=60m&lite=1" if interval == "60m" else "?lite=1"
    url = f"{api_base}/api/v1/charts/{urllib.parse.quote(code)}{qs}"
    data = fetch_json(url, timeout=30)
    kline = data.get("kline") or []
    if len(kline) < 2:
        return None, {}

    latest = kline[-1]
    lk, ld = latest.get("k"), latest.get("d")
    kd_bearish = (lk is not None and ld is not None and float(lk) < float(ld))
    dmi_ok, dmi_bearish = evaluate_60m_dmi_bullish(kline) if interval == "60m" else (True, False)
    state_info = {
        "kd_bearish": kd_bearish,
        "dmi_ok": dmi_ok,
        "dmi_bearish": dmi_bearish,
    }

    def _detect_pair(prev_b: dict, curr_b: dict) -> str | None:
        pk, pd = prev_b.get("k"), prev_b.get("d")
        ck, cd = curr_b.get("k"), curr_b.get("d")
        if None in (pk, pd, ck, cd):
            return None
        if pk <= pd and ck > cd:
            return "golden"
        if pk >= pd and ck < cd:
            return "death"
        return None

    matched_idx: int | None = None
    matched_signal: str | None = None

    if today_prefix:
        for i in range(1, len(kline)):
            b_date = str(kline[i].get("date") or "")
            if not b_date.startswith(today_prefix):
                continue
            sig = _detect_pair(kline[i - 1], kline[i])
            if sig:
                matched_idx = i
                matched_signal = sig
    else:
        latest_date = str(kline[-1].get("date") or "")
        if not require_today_prefixes or latest_date.startswith(require_today_prefixes):
            sig = _detect_pair(kline[-2], kline[-1])
            if sig:
                matched_idx = len(kline) - 1
                matched_signal = sig

    if matched_signal is None or matched_idx is None:
        return None, state_info

    prev_bar = kline[matched_idx - 1]
    curr_bar = kline[matched_idx]
    oversold_tier = (
        classify_60m_oversold_golden(
            prev_bar.get("k"),
            prev_bar.get("d"),
            curr_bar.get("k"),
            curr_bar.get("d"),
        )
        if interval == "60m" and matched_signal == "golden"
        else None
    )
    cross_res = {
        "code": code,
        "name": data.get("name") or name or code,
        "signal": matched_signal,
        "bar_date": curr_bar.get("date", ""),
        "close": curr_bar.get("close"),
        "prev_k": prev_bar.get("k"),
        "prev_d": prev_bar.get("d"),
        "curr_k": curr_bar.get("k"),
        "curr_d": curr_bar.get("d"),
        "oversold_tier": oversold_tier,
        "is_oversold_golden": oversold_tier is not None,
    }
    return cross_res, state_info


def check_stock_kd_cross(
    api_base: str,
    code: str,
    name: str,
    interval: str = "60m",
    today_prefix: str | tuple[str, ...] | None = None,
) -> dict | None:
    """
    取得個股指定週期 (60m 或 1d) K 線資料並檢查 KD 金叉或死叉。
    """
    cross_res, _ = _analyze_stock_kd_and_state(api_base, code, name, interval, today_prefix)
    return cross_res


def scan_kd_crosses(
    api_base: str = DEFAULT_API_BASE,
    bootstrap: dict | None = None,
    logger: logging.Logger | None = None,
    interval: str = "60m",
    today_prefix: str | tuple[str, ...] | None = None,
    require_today_prefixes: str | tuple[str, ...] | None = None,
) -> dict:
    """
    掃描所有追蹤清單非 ETF 個股之指定週期 (60m / 1d) KD 金叉/死叉，
    回傳 {"total_scanned": int, "golden": list[dict], "death": list[dict], "scanned_at": str, "interval": str}
    """
    if bootstrap is None:
        bootstrap = fetch_json(f"{api_base}/api/v1/bootstrap", timeout=15)

    paused_set = {str(c).strip().upper() for c in (bootstrap.get("pausedCodes") or [])}
    watchlist: dict[str, str] = {}
    for grp in bootstrap.get("groups") or []:
        for item in grp.get("items") or []:
            code = str(item.get("code") or "").strip().upper()
            if (
                not code
                or code.startswith("/")
                or item.get("securityType") == "DIVIDER"
                or is_etf(code)
                or is_us_stock(code, item)
                or code in paused_set
            ):
                continue
            if code not in watchlist:
                watchlist[code] = str(item.get("name") or code)

    golden: list[dict] = []
    death: list[dict] = []
    status_by_code: dict[str, dict] = {}

    if watchlist:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {
                executor.submit(
                    _analyze_stock_kd_and_state,
                    api_base,
                    code,
                    name,
                    interval,
                    today_prefix,
                    require_today_prefixes,
                ): (code, name)
                for code, name in watchlist.items()
            }
            for fut in as_completed(futures):
                code, name = futures[fut]
                try:
                    res, st_info = fut.result()
                    if st_info:
                        status_by_code[code] = st_info
                    if res:
                        if res["signal"] == "golden":
                            golden.append(res)
                        else:
                            death.append(res)
                except urllib.error.HTTPError as he:
                    if logger:
                        logger.debug(f"{code} ({name}) HTTP {he.code}")
                except Exception as e:
                    if logger:
                        logger.warning(f"{code} ({name}) 掃描失敗: {e}")

    golden.sort(key=lambda x: x["code"])
    death.sort(key=lambda x: x["code"])
    return {
        "total_scanned": len(watchlist),
        "golden": golden,
        "death": death,
        "status_by_code": status_by_code,
        "scanned_at": datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M:%S"),
        "interval": interval,
    }


def scan_60m_kd_crosses(
    api_base: str = DEFAULT_API_BASE,
    bootstrap: dict | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    return scan_kd_crosses(api_base=api_base, bootstrap=bootstrap, logger=logger, interval="60m")


def build_discord_embed_dicts(
    golden: list[dict],
    death: list[dict],
    total_scanned: int,
    scanned_at: str,
    interval: str = "60m",
    oversold_golden: list[dict] | None = None,
) -> list[dict]:
    """將 KD 金叉/死叉結果格式化為 Discord Embed 字典列表（超賣區黃金交叉獨立高優先置頂）"""
    embeds: list[dict] = []
    label_prefix = "60分KD" if interval == "60m" else "日KD"
    oversold_list = oversold_golden or []

    def _fmt_lines(items: list[dict], show_oversold_tag: bool = False) -> str:
        lines = []
        for h in items:
            tag = ""
            if show_oversold_tag:
                tag = "🔥[超賣] " if h.get("oversold_tier") == "oversold" else "⚡[近超賣] "
            lines.append(
                f"• {tag}**{h['code']} {h['name']}** | `{h['bar_date']}` 現價 **{h['close']}** | "
                f"K: `{h['prev_k']:.1f}→{h['curr_k']:.1f}` / D: `{h['prev_d']:.1f}→{h['curr_d']:.1f}`"
            )
        return "\n".join(lines)

    if oversold_list:
        embeds.append(
            {
                "title": f"🚨【高優先】{label_prefix} 超賣區黃金交叉（{len(oversold_list)} 檔）",
                "description": _fmt_lines(oversold_list, show_oversold_tag=True)[:4000],
                "color": 0xF59E0B,
                "footer": {
                    "text": (
                        f"高優先條件：60分K/D ≤ {int(OVERSOLD_KD_NEAR_THRESHOLD)} 且黃金交叉（不限 DMI）｜ "
                        f"掃描時間: {scanned_at} ｜ 共掃描 {total_scanned} 檔"
                    )
                },
            }
        )
    if golden:
        embeds.append(
            {
                "title": f"📈 {label_prefix} 黃金交叉（{len(golden)} 檔）",
                "description": _fmt_lines(golden)[:4000],
                "color": 0xEF4444,
                "footer": {"text": f"掃描時間: {scanned_at} ｜ 共掃描 {total_scanned} 檔（已排除 ETF）"},
            }
        )
    if death:
        embeds.append(
            {
                "title": f"📉 {label_prefix} 死亡交叉（{len(death)} 檔）",
                "description": _fmt_lines(death)[:4000],
                "color": 0x10B981,
                "footer": {"text": f"掃描時間: {scanned_at} ｜ 共掃描 {total_scanned} 檔（已排除 ETF）"},
            }
        )
    if not embeds:
        embeds.append(
            {
                "title": f"✅ {label_prefix} 掃描完成",
                "description": f"共掃描 **{total_scanned}** 檔追蹤清單個股（已排除 ETF），目前無個股發生 {label_prefix} 黃金交叉或死亡交叉。",
                "color": 0x38BDF8,
                "footer": {"text": f"掃描時間: {scanned_at}"},
            }
        )
    return embeds


def _dynamic_state_path() -> Path:
    base_dir = Path(__file__).resolve().parent.parent
    return base_dir / "data" / "dynamic_zone_state.json"


def _sent_keys_path() -> Path:
    base_dir = Path(__file__).resolve().parent.parent
    return base_dir / "data" / "kd60_sent_keys.json"


def load_sent_keys(today_str: str) -> set[tuple[str, str, str, str]]:
    """載入當日已發送的 Discord 通知去重鍵；跨日時自動清空。"""
    p = _sent_keys_path()
    if not p.exists():
        return set()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("date") != today_str:
            return set()
        raw_keys = data.get("keys") or []
        return {
            (str(k[0]), str(k[1]), str(k[2]), str(k[3]))
            for k in raw_keys
            if isinstance(k, list) and len(k) == 4
        }
    except Exception:
        return set()


def save_sent_keys(today_str: str, sent_keys: set[tuple[str, str, str, str]]) -> None:
    """持久化當日已發送的 Discord 通知去重鍵，避免盤中重啟腳本重複洗版。"""
    p = _sent_keys_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = {
            "date": today_str,
            "keys": [list(k) for k in sorted(sent_keys)],
        }
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def sync_sent_keys_for_today(today_str: str, sent_keys: set[tuple[str, str, str, str]]) -> None:
    """跨日時清空記憶體中的 sent_keys 並重設當日檔案；同日不重複清空。"""
    p = _sent_keys_path()
    file_date = None
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                file_date = data.get("date")
        except Exception:
            file_date = None
    if file_date != today_str:
        sent_keys.clear()
        save_sent_keys(today_str, sent_keys)


def load_dynamic_state() -> dict[str, dict]:
    p = _dynamic_state_path()
    if not p.exists():
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_dynamic_state(state: dict[str, dict]) -> None:
    p = _dynamic_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def clear_dynamic_zone(
    api_base: str,
    bootstrap: dict,
    today_str: str,
    logger: logging.Logger,
) -> None:
    """於盤前（08:30 前）清空「動態區」舊名單並重設本地狀態，待 09:00 開盤後由監控自動加入。"""
    target_grp = None
    for grp in bootstrap.get("groups") or []:
        if grp.get("name") == DYNAMIC_GROUP_NAME:
            target_grp = grp
            break
    if not target_grp:
        return

    group_id = target_grp["id"]
    items = target_grp.get("items") or []
    removed = 0
    failed = 0
    for it in items:
        code = str(it.get("code") or "").strip()
        if not code:
            continue
        try:
            url = (
                f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/divider?code={urllib.parse.quote(code)}"
                if code.startswith("/")
                else f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/{urllib.parse.quote(code)}"
            )
            request_json(url, method="DELETE", timeout=10)
            removed += 1
        except Exception as e:
            failed += 1
            logger.warning(f"盤前清空「{DYNAMIC_GROUP_NAME}」{code} 失敗: {e}")

    if failed == 0:
        save_dynamic_state({"_cleared_date": today_str})
    else:
        logger.warning(f"盤前清空「{DYNAMIC_GROUP_NAME}」有 {failed} 筆失敗，保留未清空標記待下輪重試。")
    if removed:
        logger.info(f"盤前已清空「{DYNAMIC_GROUP_NAME}」舊名單（共 {removed} 檔），等待 09:00 開盤後依條件自動加入。")


def sync_dynamic_zone(
    api_base: str,
    bootstrap: dict,
    golden_by_interval: dict[str, list[dict]],
    death_codes: set[str],
    logger: logging.Logger,
    status_60m_by_code: dict[str, dict] | None = None,
) -> None:
    """
    自動維護 StockBrowser「動態區」追蹤清單與分類分隔標籤：
    - 分類順序：/超賣+黃叉（高優先置頂）→ /黃金交叉（一般黃金交叉）；有股票時才顯示該分類標籤。
    - 加入條件：
      * 超賣+黃叉：60m KD 黃金交叉且交叉前/當根 K 或 D <= 25（不檢查 DMI，僅排除 60m K<D 空頭或暫停訂閱）。
      * 一般黃叉：任一週期 KD 金叉 且 60m DMI 符合 (+DI >= -DI) 且未處於 60m KD 空頭。
    - 移除條件（以 60 分 K 為主，不因日 K 死叉移出）：
      * 超賣+黃叉個股：60m KD 死叉、60m K < D 空頭、暫停訂閱或開盤前清空（不因 DMI 轉弱移出）。
      * 一般黃叉個股：60m KD 死叉、60m K < D 空頭、60m DMI 轉弱 (-DI > +DI)、暫停訂閱或開盤前清空。
    - 各分類內依「雙金叉優先，其次依最新觸發金叉時間由新到舊」排序。
    """
    target_grp = None
    for grp in bootstrap.get("groups") or []:
        if grp.get("name") == DYNAMIC_GROUP_NAME:
            target_grp = grp
            break
    if not target_grp:
        logger.warning(f"找不到名為「{DYNAMIC_GROUP_NAME}」的追蹤群組，略過自動同步。")
        return

    group_id = target_grp["id"]
    raw_items = target_grp.get("items") or []
    current_raw_order: list[str] = []
    current_stocks: list[str] = []
    existing_dividers: set[str] = set()
    custom_dividers: list[str] = []

    for it in raw_items:
        raw_code = str(it.get("code") or "").strip()
        if not raw_code:
            continue
        if raw_code.startswith("/") or it.get("securityType") == "DIVIDER":
            current_raw_order.append(raw_code)
            existing_dividers.add(raw_code)
            if raw_code not in MANAGED_DYNAMIC_DIVIDERS:
                custom_dividers.append(raw_code)
        else:
            norm = raw_code.upper()
            current_raw_order.append(norm)
            current_stocks.append(norm)

    current_set = set(current_stocks)
    paused_set = {str(c).strip().upper() for c in (bootstrap.get("pausedCodes") or [])}
    state = load_dynamic_state()
    now_ts = time.time()

    oversold_golden_codes = {
        str(item.get("code") or "").strip().upper()
        for item in (golden_by_interval.get("60m") or [])
        if item.get("is_oversold_golden")
    }

    # 1. 移除條件：死叉、60m K<D、暫停訂閱；一般個股另檢查 60m DMI 轉弱，超賣+黃叉個股不受 DMI 限制
    state_map = status_60m_by_code or {}
    weak_codes: set[str] = set()
    for c in current_set:
        st_c = state_map.get(c, {})
        is_oversold_member = bool(state.get(c, {}).get("oversold")) or (c in oversold_golden_codes)
        if st_c.get("kd_bearish"):
            weak_codes.add(c)
        elif not is_oversold_member and st_c.get("dmi_bearish"):
            weak_codes.add(c)

    us_codes_in_dynamic = {c for c in current_set if is_us_stock(c)}
    to_remove = death_codes | weak_codes | (current_set & paused_set) | us_codes_in_dynamic
    removed: list[str] = []
    for code in sorted(to_remove):
        state.pop(code, None)
        if code in current_set:
            try:
                request_json(
                    f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/{urllib.parse.quote(code)}",
                    method="DELETE",
                    timeout=10,
                )
                current_set.discard(code)
                current_stocks = [c for c in current_stocks if c != code]
                current_raw_order = [c for c in current_raw_order if c != code]
                removed.append(code)
            except Exception as e:
                logger.warning(f"從「{DYNAMIC_GROUP_NAME}」移出 {code} 失敗: {e}")

    # 2. 加入金叉個股（超賣+黃叉放寬 DMI；一般黃叉須符合 60m DMI 多方）
    added: list[str] = []
    has_60m_snapshot = bool(state_map)
    for interval in ("60m", "1d"):
        for item in golden_by_interval.get(interval) or []:
            code = str(item.get("code") or "").strip().upper()
            if not code or is_us_stock(code) or code in to_remove or code in paused_set:
                continue
            is_oversold_hit = interval == "60m" and bool(item.get("is_oversold_golden"))
            already_oversold = bool(state.get(code, {}).get("oversold"))
            st_60m = state_map.get(code)
            if st_60m and st_60m.get("kd_bearish"):
                continue
            if not (is_oversold_hit or already_oversold):
                if has_60m_snapshot and st_60m is None:
                    # 60m API 該輪逾時或查無資料時保守略過，避免未經驗證之個股混入
                    continue
                if st_60m and (not st_60m.get("dmi_ok", True) or st_60m.get("dmi_bearish")):
                    continue

            entry = state.get(code) or {"intervals": [], "last_ts": now_ts, "oversold": False}
            intervals = set(entry.get("intervals") or [])
            if interval not in intervals:
                intervals.add(interval)
                entry["last_ts"] = now_ts
            elif code not in current_set:
                entry["last_ts"] = now_ts
            if is_oversold_hit:
                if not entry.get("oversold"):
                    entry["last_ts"] = now_ts
                entry["oversold"] = True
                if item.get("oversold_tier"):
                    entry["oversold_tier"] = item.get("oversold_tier")
            else:
                entry.setdefault("oversold", False)
            entry["intervals"] = sorted(intervals)
            state[code] = entry

            if code not in current_set:
                try:
                    request_json(
                        f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items",
                        method="POST",
                        body={"code": code},
                        timeout=10,
                    )
                    current_set.add(code)
                    current_stocks.append(code)
                    current_raw_order.append(code)
                    added.append(code)
                except urllib.error.HTTPError as he:
                    if he.code == 409:
                        current_set.add(code)
                        if code not in current_stocks:
                            current_stocks.append(code)
                        if code not in current_raw_order:
                            current_raw_order.append(code)
                    else:
                        logger.warning(f"加入 {code} 至「{DYNAMIC_GROUP_NAME}」失敗 (HTTP {he.code})")
                except Exception as e:
                    logger.warning(f"加入 {code} 至「{DYNAMIC_GROUP_NAME}」失敗: {e}")

    # 3. 分類並同步分隔標籤（有股票時才顯示該分類標籤）
    for c in current_stocks:
        if c not in state:
            state[c] = {"intervals": [], "last_ts": 0.0, "oversold": False}

    def _sort_key(c: str) -> tuple[int, float]:
        return (len(state.get(c, {}).get("intervals") or []), float(state.get(c, {}).get("last_ts") or 0.0))

    oversold_stocks = sorted([c for c in current_stocks if state.get(c, {}).get("oversold")], key=_sort_key, reverse=True)
    normal_stocks = sorted([c for c in current_stocks if not state.get(c, {}).get("oversold")], key=_sort_key, reverse=True)

    needed_dividers = {
        DIVIDER_OVERSOLD_GOLDEN: len(oversold_stocks) > 0,
        DIVIDER_GOLDEN: len(normal_stocks) > 0,
    }
    for div_code, needed in needed_dividers.items():
        if needed and div_code not in existing_dividers:
            try:
                request_json(
                    f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items",
                    method="POST",
                    body={"code": div_code},
                    timeout=10,
                )
                existing_dividers.add(div_code)
                current_raw_order.append(div_code)
            except urllib.error.HTTPError as he:
                if he.code == 409:
                    existing_dividers.add(div_code)
                    if div_code not in current_raw_order:
                        current_raw_order.append(div_code)
                else:
                    logger.warning(f"建立分類標籤 {div_code} 失敗 (HTTP {he.code})")
            except Exception as e:
                logger.warning(f"建立分類標籤 {div_code} 失敗: {e}")
        elif not needed and div_code in existing_dividers:
            try:
                request_json(
                    f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/divider?code={urllib.parse.quote(div_code)}",
                    method="DELETE",
                    timeout=10,
                )
                existing_dividers.discard(div_code)
                current_raw_order = [c for c in current_raw_order if c != div_code]
            except Exception as e:
                logger.warning(f"移除空分類標籤 {div_code} 失敗: {e}")

    desired_order: list[str] = []
    if oversold_stocks:
        if DIVIDER_OVERSOLD_GOLDEN in existing_dividers:
            desired_order.append(DIVIDER_OVERSOLD_GOLDEN)
        desired_order.extend(oversold_stocks)
    if normal_stocks:
        if DIVIDER_GOLDEN in existing_dividers:
            desired_order.append(DIVIDER_GOLDEN)
        desired_order.extend(normal_stocks)
    desired_order.extend(custom_dividers)

    if desired_order != current_raw_order and desired_order:
        try:
            request_json(
                f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/order",
                method="PATCH",
                body={"codes": desired_order},
                timeout=10,
            )
        except Exception as e:
            logger.warning(f"重新排序「{DYNAMIC_GROUP_NAME}」失敗: {e}")

    save_dynamic_state(state)
    if added or removed:
        logger.info(
            f"「{DYNAMIC_GROUP_NAME}」同步完成：新增 {added or '無'}、移出 {removed or '無'}，"
            f"目前超賣+黃叉 {len(oversold_stocks)} 檔、黃金交叉 {len(normal_stocks)} 檔"
        )


def scan_once(
    api_base: str,
    logger: logging.Logger,
    sent_keys: set[tuple[str, str, str, str]],
    force: bool = False,
    dry_run: bool = False,
    is_startup: bool = False,
) -> list[dict]:
    now_tw = datetime.now(TZ_TAIPEI)
    try:
        bootstrap = fetch_json(f"{api_base}/api/v1/bootstrap", timeout=15)
    except Exception as e:
        logger.warning(f"無法連線 StockBrowser ({api_base}): {e}")
        return []

    today_str = now_tw.strftime("%Y-%m-%d")
    cal = bootstrap.get("marketCalendar") or {}
    tw_cal = cal.get("tw") if isinstance(cal.get("tw"), dict) else cal
    is_trading_day_today = (
        now_tw.weekday() < 5
        and tw_cal.get("badgeType") not in ("typhoon", "holiday", "weekend")
        and tw_cal.get("isTradingDay") is not False
    )

    did_daily_clear = False
    if not dry_run and is_trading_day_today:
        sync_sent_keys_for_today(today_str, sent_keys)
        dyn_state = load_dynamic_state()
        if dyn_state.get("_cleared_date") != today_str:
            clear_dynamic_zone(api_base, bootstrap, today_str, logger)
            did_daily_clear = True
            # 重新取得最新 bootstrap 確保後續判斷使用清空後之名單
            try:
                bootstrap = fetch_json(f"{api_base}/api/v1/bootstrap", timeout=15)
            except Exception:
                pass

    is_open, reason = is_tw_market_open(now_tw, bootstrap)
    if not is_open and not force:
        logger.info(f"非掃描時段 ({reason})，略過本次掃描。")
        return []

    today_prefixes = (now_tw.strftime("%Y-%m-%d"), now_tw.strftime("%m/%d"))
    today_prefix = today_prefixes if (is_startup or did_daily_clear) else None
    require_today_prefixes = today_prefixes if not force else None
    all_hits: list[dict] = []
    high_priority_embeds: list[dict] = []
    normal_embeds: list[dict] = []
    pending_dedup_keys: set[tuple[str, str, str, str]] = set()
    golden_by_interval: dict[str, list[dict]] = {"60m": [], "1d": []}
    death_codes_60m: set[str] = set()
    status_60m_by_code: dict[str, dict] = {}

    for interval in ("60m", "1d"):
        label_prefix = "60分KD" if interval == "60m" else "日KD"
        logger.info(f"開始掃描追蹤清單非 ETF 個股之盤中 {label_prefix}...")
        result = scan_kd_crosses(
            api_base=api_base,
            bootstrap=bootstrap,
            logger=logger,
            interval=interval,
            today_prefix=today_prefix,
            require_today_prefixes=require_today_prefixes,
        )
        if interval == "60m":
            status_60m_by_code = result.get("status_by_code") or {}
        golden = result["golden"]
        death = result["death"]
        golden_by_interval[interval] = golden
        if interval == "60m":
            for d in death:
                death_codes_60m.add(str(d["code"]).strip().upper())

        hits = golden + death
        all_hits.extend(hits)

        if not hits:
            logger.info(f"掃描 {result['total_scanned']} 檔完成，無個股發生 {label_prefix} 金叉或死叉。")
            continue

        new_oversold_golden: list[dict] = []
        new_golden: list[dict] = []
        new_death: list[dict] = []
        has_60m_snapshot = bool(status_60m_by_code)
        for h in hits:
            is_oversold_hit = interval == "60m" and h["signal"] == "golden" and bool(h.get("is_oversold_golden"))
            dedup_signal = "oversold_golden" if is_oversold_hit else h["signal"]
            dedup_key = (interval, h["code"], h["bar_date"], dedup_signal)
            if is_oversold_hit:
                tier_txt = "超賣" if h.get("oversold_tier") == "oversold" else "近超賣"
                label = f"🚨【高優先】{label_prefix}{tier_txt}金叉"
            elif h["signal"] == "golden":
                label = f"📈 {label_prefix}金叉"
            else:
                label = f"📉 {label_prefix}死叉"
            msg = (
                f"{h['bar_date']} 現價 {h['close']} | "
                f"K: {h['prev_k']:.1f}→{h['curr_k']:.1f}, D: {h['prev_d']:.1f}→{h['curr_d']:.1f}"
            )
            logger.info(f"{label} | {h['code']} {h['name']} | {msg}")
            if dedup_key not in sent_keys:
                if is_oversold_hit:
                    new_oversold_golden.append(h)
                    pending_dedup_keys.add(dedup_key)
                elif h["signal"] == "golden":
                    norm_code = str(h["code"]).strip().upper()
                    st_60m = status_60m_by_code.get(norm_code)
                    if has_60m_snapshot and st_60m is None:
                        logger.info(f"略過 {h['code']} {h['name']} Discord 金叉推薦（60m 指標資料缺失）")
                        continue
                    if st_60m and (not st_60m.get("dmi_ok", True) or st_60m.get("kd_bearish")):
                        logger.info(f"略過 {h['code']} {h['name']} Discord 金叉推薦（60m 未符合多方或仍處於 K<D，待轉強後補發）")
                        continue
                    new_golden.append(h)
                    pending_dedup_keys.add(dedup_key)
                else:
                    new_death.append(h)
                    pending_dedup_keys.add(dedup_key)

        if new_oversold_golden:
            high_priority_embeds.extend(
                build_discord_embed_dicts(
                    [],
                    [],
                    result["total_scanned"],
                    result["scanned_at"],
                    interval=interval,
                    oversold_golden=new_oversold_golden,
                )
            )
        if new_golden or new_death:
            normal_embeds.extend(
                build_discord_embed_dicts(
                    new_golden,
                    new_death,
                    result["total_scanned"],
                    result["scanned_at"],
                    interval=interval,
                )
            )

    embeds_to_send = high_priority_embeds + normal_embeds

    if not dry_run:
        sync_dynamic_zone(
            api_base,
            bootstrap,
            golden_by_interval,
            death_codes_60m,
            logger,
            status_60m_by_code=status_60m_by_code,
        )

    if embeds_to_send and not dry_run:
        if send_discord_embeds(embeds_to_send, logger=logger):
            sent_keys.update(pending_dedup_keys)
            save_sent_keys(today_str, sent_keys)
        else:
            logger.warning("Discord 發送未完全成功，保留本次通知鍵待下輪重試。")

    return all_hits


def main() -> None:
    load_env_files()
    parser = argparse.ArgumentParser(description="StockBrowser 盤中 60 分 KD / 日 KD 金叉/死叉監控外掛 (Discord)")
    parser.add_argument("--api", default=DEFAULT_API_BASE, help="StockBrowser API 位址")
    parser.add_argument("--interval", type=int, default=SCAN_INTERVAL_SEC, help="掃描間隔秒數 (預設 300 秒)")
    parser.add_argument("--once", action="store_true", help="僅掃描一次後結束")
    parser.add_argument("--force", action="store_true", help="忽略開盤時段與休市判斷，強制執行掃描")
    parser.add_argument("--dry-run", action="store_true", help="僅記錄日誌，不發送 Discord 通知與異動動態區")
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent.parent
    log_path = str(base_dir / "data" / "kd60_monitor.log")
    logger = setup_logger(log_path)

    today_str = datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")
    sent_keys: set[tuple[str, str, str, str]] = load_sent_keys(today_str)
    logger.info(f"啟動 60 分 KD / 日 KD Discord 監控外掛 (API={args.api}, 間隔={args.interval}s, 已載入當日去重鍵={len(sent_keys)})")

    if args.once:
        scan_once(args.api, logger, sent_keys, force=args.force, dry_run=args.dry_run, is_startup=True)
        return

    first_run = True
    while True:
        try:
            scan_once(
                args.api,
                logger,
                sent_keys,
                force=args.force,
                dry_run=args.dry_run,
                is_startup=first_run,
            )
            first_run = False
        except Exception as e:
            logger.error(f"掃描迴圈發生未預期錯誤: {e}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
