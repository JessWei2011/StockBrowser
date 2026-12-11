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


def _analyze_stock_kd_and_state(
    api_base: str,
    code: str,
    name: str,
    interval: str = "60m",
    today_prefix: str | tuple[str, ...] | None = None,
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
        sig = _detect_pair(kline[-2], kline[-1])
        if sig:
            matched_idx = len(kline) - 1
            matched_signal = sig

    if matched_signal is None or matched_idx is None:
        return None, state_info

    prev_bar = kline[matched_idx - 1]
    curr_bar = kline[matched_idx]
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
            if not code or code.startswith("/") or item.get("securityType") == "DIVIDER" or is_etf(code) or code in paused_set:
                continue
            if code not in watchlist:
                watchlist[code] = str(item.get("name") or code)

    golden: list[dict] = []
    death: list[dict] = []
    status_by_code: dict[str, dict] = {}

    if watchlist:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {
                executor.submit(_analyze_stock_kd_and_state, api_base, code, name, interval, today_prefix): (code, name)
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
) -> list[dict]:
    """將 KD 金叉/死叉結果格式化為 Discord Embed 字典列表"""
    embeds: list[dict] = []
    label_prefix = "60分KD" if interval == "60m" else "日KD"

    def _fmt_lines(items: list[dict]) -> str:
        lines = []
        for h in items:
            lines.append(
                f"• **{h['code']} {h['name']}** | `{h['bar_date']}` 現價 **{h['close']}** | "
                f"K: `{h['prev_k']:.1f}→{h['curr_k']:.1f}` / D: `{h['prev_d']:.1f}→{h['curr_d']:.1f}`"
            )
        return "\n".join(lines)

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
            logger.warning(f"盤前清空「{DYNAMIC_GROUP_NAME}」{code} 失敗: {e}")

    save_dynamic_state({"_cleared_date": today_str})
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
    自動維護 StockBrowser「動態區」追蹤清單：
    - 移除條件：任一週期 (60m / 1d) KD 死叉、60m 已處於 K < D 空頭、60m DMI 轉弱 (-DI > +DI) 或已暫停訂閱。
    - 加入條件：任一週期 KD 金叉 且 60m DMI 符合 (+DI >= -DI) 且未處於 60m KD 空頭，並排除同輪應移出者。
    - 依「雙金叉優先置頂，其次依最新觸發金叉時間由新到舊」重新排序。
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
    current_codes = [str(it.get("code") or "").strip().upper() for it in (target_grp.get("items") or []) if it.get("code")]
    current_set = set(current_codes)
    paused_set = {str(c).strip().upper() for c in (bootstrap.get("pausedCodes") or [])}
    state = load_dynamic_state()
    now_ts = time.time()

    # 1. 移除發生死叉、60m K<D、60m DMI 轉弱或已停止訂閱的個股
    state_map = status_60m_by_code or {}
    weak_codes = {
        c for c in current_set
        if state_map.get(c, {}).get("kd_bearish") or state_map.get(c, {}).get("dmi_bearish")
    }
    to_remove = death_codes | weak_codes | (current_set & paused_set)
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
                current_codes = [c for c in current_codes if c != code]
                removed.append(code)
            except Exception as e:
                logger.warning(f"從「{DYNAMIC_GROUP_NAME}」移出 {code} 失敗: {e}")

    # 2. 加入金叉個股（排除同輪應移出者，且須符合 60m DMI 多方且未處於 60m K<D 空頭）
    added: list[str] = []
    for interval in ("60m", "1d"):
        for item in golden_by_interval.get(interval) or []:
            code = str(item.get("code") or "").strip().upper()
            if not code or code in to_remove or code in paused_set:
                continue
            st_60m = state_map.get(code)
            if st_60m and (
                not st_60m.get("dmi_ok", True)
                or st_60m.get("kd_bearish")
                or st_60m.get("dmi_bearish")
            ):
                continue
            entry = state.get(code) or {"intervals": [], "last_ts": now_ts}
            intervals = set(entry.get("intervals") or [])
            if interval not in intervals:
                intervals.add(interval)
                entry["last_ts"] = now_ts
            elif code not in current_set:
                entry["last_ts"] = now_ts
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
                    current_codes.append(code)
                    added.append(code)
                except urllib.error.HTTPError as he:
                    if he.code == 409:
                        current_set.add(code)
                    else:
                        logger.warning(f"加入 {code} 至「{DYNAMIC_GROUP_NAME}」失敗 (HTTP {he.code})")
                except Exception as e:
                    logger.warning(f"加入 {code} 至「{DYNAMIC_GROUP_NAME}」失敗: {e}")

    # 3. 排序：雙金叉 (2) > 單金叉 (1)，再依最新觸發時間由新到舊
    for c in current_codes:
        if c not in state:
            state[c] = {"intervals": [], "last_ts": 0.0}

    sorted_codes = sorted(
        current_codes,
        key=lambda c: (len(state.get(c, {}).get("intervals") or []), float(state.get(c, {}).get("last_ts") or 0.0)),
        reverse=True,
    )

    if sorted_codes != current_codes and sorted_codes:
        try:
            request_json(
                f"{api_base}/api/v1/groups/{urllib.parse.quote(group_id)}/items/order",
                method="PATCH",
                body={"codes": sorted_codes},
                timeout=10,
            )
        except Exception as e:
            logger.warning(f"重新排序「{DYNAMIC_GROUP_NAME}」失敗: {e}")

    save_dynamic_state(state)
    if added or removed:
        logger.info(f"「{DYNAMIC_GROUP_NAME}」同步完成：新增 {added or '無'}、移出 {removed or '無'}，目前共 {len(sorted_codes)} 檔")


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
    hm_now = now_tw.hour * 60 + now_tw.minute
    cal = bootstrap.get("marketCalendar") or {}
    tw_cal = cal.get("tw") if isinstance(cal.get("tw"), dict) else cal
    is_trading_day_today = (
        now_tw.weekday() < 5
        and tw_cal.get("badgeType") not in ("typhoon", "holiday", "weekend")
        and tw_cal.get("isTradingDay") is not False
    )

    if not dry_run and is_trading_day_today:
        dyn_state = load_dynamic_state()
        if dyn_state.get("_cleared_date") != today_str and (hm_now < 9 * 60 or is_startup):
            clear_dynamic_zone(api_base, bootstrap, today_str, logger)
            # 重新取得最新 bootstrap 確保後續判斷使用清空後之名單
            try:
                bootstrap = fetch_json(f"{api_base}/api/v1/bootstrap", timeout=15)
            except Exception:
                pass

    is_open, reason = is_tw_market_open(now_tw, bootstrap)
    if not is_open and not force:
        logger.info(f"非掃描時段 ({reason})，略過本次掃描。")
        return []

    today_prefix = (now_tw.strftime("%Y-%m-%d"), now_tw.strftime("%m/%d")) if is_startup else None
    all_hits: list[dict] = []
    embeds_to_send: list[dict] = []
    golden_by_interval: dict[str, list[dict]] = {"60m": [], "1d": []}
    death_codes: set[str] = set()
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
        )
        if interval == "60m":
            status_60m_by_code = result.get("status_by_code") or {}
        golden = result["golden"]
        death = result["death"]
        golden_by_interval[interval] = golden
        for d in death:
            death_codes.add(str(d["code"]).strip().upper())

        hits = golden + death
        all_hits.extend(hits)

        if not hits:
            logger.info(f"掃描 {result['total_scanned']} 檔完成，無個股發生 {label_prefix} 金叉或死叉。")
            continue

        new_golden: list[dict] = []
        new_death: list[dict] = []
        for h in hits:
            dedup_key = (interval, h["code"], h["bar_date"], h["signal"])
            label = f"📈 {label_prefix}金叉" if h["signal"] == "golden" else f"📉 {label_prefix}死叉"
            msg = (
                f"{h['bar_date']} 現價 {h['close']} | "
                f"K: {h['prev_k']:.1f}→{h['curr_k']:.1f}, D: {h['prev_d']:.1f}→{h['curr_d']:.1f}"
            )
            logger.info(f"{label} | {h['code']} {h['name']} | {msg}")
            if dedup_key not in sent_keys:
                sent_keys.add(dedup_key)
                if h["signal"] == "golden":
                    if not status_60m_by_code.get(str(h["code"]).strip().upper(), {}).get("dmi_ok", True):
                        logger.info(f"略過 {h['code']} {h['name']} Discord 金叉推薦（60m DMI 未符合多方或即將金叉條件）")
                        continue
                    new_golden.append(h)
                else:
                    new_death.append(h)

        if new_golden or new_death:
            embeds_to_send.extend(
                build_discord_embed_dicts(
                    new_golden,
                    new_death,
                    result["total_scanned"],
                    result["scanned_at"],
                    interval=interval,
                )
            )

    if not dry_run:
        sync_dynamic_zone(
            api_base,
            bootstrap,
            golden_by_interval,
            death_codes,
            logger,
            status_60m_by_code=status_60m_by_code,
        )

    if embeds_to_send and not dry_run:
        send_discord_embeds(embeds_to_send, logger=logger)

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

    sent_keys: set[tuple[str, str, str, str]] = set()
    logger.info(f"啟動 60 分 KD / 日 KD Discord 監控外掛 (API={args.api}, 間隔={args.interval}s)")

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
