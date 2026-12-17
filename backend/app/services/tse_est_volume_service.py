"""TSE (加權指數 IX0001) intraday estimated volume service.

Uses a 20-trading-day 5-minute median cumulative volume ratio profile fetched from
Shioaji `api.kbars` (cached to `data/tse_volume_profile.json` once per day), with a
calibrated Taiwan market default curve as an immediate fallback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from backend.app.services.market_calendar_service import is_tw_trading_day
from backend.app.settings import settings

logger = logging.getLogger("tse_est_volume")

TZ_TW = timezone(timedelta(hours=8))
PROFILE_CACHE_FILE = settings.DB_PATH.parent / "tse_volume_profile.json"

TARGET_HISTORY_DAYS = 20
LOOKBACK_CALENDAR_DAYS = 45
MIN_BARS_PER_COMPLETE_DAY = 180
MIN_SAMPLE_DAYS_FOR_HIST = 5
MAX_EARLY_MULTIPLIER = 30.0  # Safety cap in early minutes to prevent wild spikes

# Calibrated TWSE (加權指數) default cumulative volume ratio anchor points
# Key: elapsed minutes since 09:00 (0..270), Value: cumulative share of full-day turnover
_DEFAULT_ANCHORS: list[tuple[int, float]] = [
    (0, 0.000),
    (5, 0.067),    # 09:05 (~14.9x)
    (10, 0.100),   # 09:10 (~10.0x)
    (15, 0.128),   # 09:15 (~7.8x)
    (20, 0.160),   # 09:20 (~6.25x)
    (25, 0.192),   # 09:25 (~5.2x)
    (30, 0.222),   # 09:30 (~4.5x)
    (45, 0.295),   # 09:45 (~3.4x)
    (60, 0.355),   # 10:00 (~2.8x)
    (90, 0.465),   # 10:30 (~2.15x)
    (120, 0.560),  # 11:00 (~1.79x)
    (150, 0.650),  # 11:30 (~1.54x)
    (180, 0.735),  # 12:00 (~1.36x)
    (210, 0.815),  # 12:30 (~1.23x)
    (240, 0.895),  # 13:00 (~1.12x)
    (265, 0.945),  # 13:25 (~1.06x; 13:30 closing auction ~5.5%)
    (270, 1.000),  # 13:30 (1.00x)
]


def _build_default_5m_profile() -> dict[int, float]:
    """Interpolate _DEFAULT_ANCHORS onto every 5-minute mark from 5 to 270."""
    profile: dict[int, float] = {}
    for m in range(5, 271, 5):
        for i in range(len(_DEFAULT_ANCHORS) - 1):
            x0, y0 = _DEFAULT_ANCHORS[i]
            x1, y1 = _DEFAULT_ANCHORS[i + 1]
            if x0 <= m <= x1:
                ratio = (m - x0) / (x1 - x0) if x1 > x0 else 0.0
                profile[m] = round(y0 + (y1 - y0) * ratio, 6)
                break
    profile[270] = 1.0
    return profile


DEFAULT_5M_PROFILE: dict[int, float] = _build_default_5m_profile()


def compute_volume_profile_from_kbars(
    kbars: Any,
    *,
    target_days: int = TARGET_HISTORY_DAYS,
    exclude_date: Optional[str] = None,
) -> tuple[dict[int, float], int]:
    """Build a 5-minute median cumulative turnover ratio profile from Shioaji IX0001 1m kbars.

    Returns (profile_dict_5_to_270, sample_day_count).
    """
    ts_list = getattr(kbars, "ts", None) or []
    amts = getattr(kbars, "Amount", None) or []
    if not ts_list or not amts:
        return {}, 0

    # Group 1m amounts by day_key -> list of (elapsed_minute_int, amount)
    # Shioaji kbars ts_ns is UTC wall-clock naive Taiwan local time.
    day_buckets: dict[str, dict[int, float]] = {}
    day_bar_counts: dict[str, int] = {}

    for i, ts_ns in enumerate(ts_list):
        if i >= len(amts):
            break
        amt = float(amts[i])
        if amt < 0:
            amt = 0.0

        dt = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).replace(tzinfo=None)
        hms = (dt.hour, dt.minute, dt.second)
        # Keep only regular session 09:00:00..13:35:00 (exclude pre-open & 14:30 fixing)
        if hms < (9, 0, 0) or hms > (13, 35, 0):
            continue

        day_key = dt.strftime("%Y-%m-%d")
        if exclude_date and day_key >= exclude_date:
            continue

        elapsed = (dt.hour - 9) * 60 + dt.minute
        # Clamp delayed close (13:31..13:35) into minute 270
        if elapsed > 270:
            elapsed = 270
        elif elapsed < 0:
            elapsed = 0

        # Map into 5-minute ceiling bucket (5, 10, ..., 270)
        if elapsed == 0:
            bucket = 5
        else:
            bucket = ((elapsed + 4) // 5) * 5
            if bucket > 270:
                bucket = 270

        bmap = day_buckets.setdefault(day_key, {})
        bmap[bucket] = bmap.get(bucket, 0.0) + amt
        day_bar_counts[day_key] = day_bar_counts.get(day_key, 0) + 1

    # Filter to valid complete trading days
    valid_days = [
        d for d in sorted(day_buckets.keys())
        if day_bar_counts.get(d, 0) >= MIN_BARS_PER_COMPLETE_DAY
        and sum(day_buckets[d].values()) > 0
    ]
    if len(valid_days) < MIN_SAMPLE_DAYS_FOR_HIST:
        return {}, len(valid_days)

    recent_days = valid_days[-target_days:]
    per_bucket_ratios: dict[int, list[float]] = {m: [] for m in range(5, 271, 5)}

    for d in recent_days:
        bmap = day_buckets[d]
        total = sum(bmap.values())
        if total <= 0:
            continue
        cum = 0.0
        for m in range(5, 271, 5):
            cum += bmap.get(m, 0.0)
            per_bucket_ratios[m].append(min(1.0, cum / total))

    profile: dict[int, float] = {}
    prev_val = 0.0
    for m in range(5, 271, 5):
        vals = per_bucket_ratios[m]
        med = float(statistics.median(vals)) if vals else DEFAULT_5M_PROFILE[m]
        # Guarantee monotonic non-decreasing curve
        if med < prev_val:
            med = prev_val
        if med > 1.0:
            med = 1.0
        profile[m] = round(med, 6)
        prev_val = med

    profile[270] = 1.0
    return profile, len(recent_days)


def interpolate_profile_ratio(profile: dict[int, float], elapsed_minutes: float) -> float:
    """Linearly interpolate a 5-minute cumulative ratio profile at any elapsed minute in [0, 270]."""
    if elapsed_minutes <= 0:
        return 0.0
    if elapsed_minutes >= 270.0:
        return 1.0

    lower_m = (int(elapsed_minutes) // 5) * 5
    upper_m = min(270, lower_m + 5)

    lower_r = 0.0 if lower_m == 0 else profile.get(lower_m, DEFAULT_5M_PROFILE.get(lower_m, 0.0))
    upper_r = profile.get(upper_m, DEFAULT_5M_PROFILE.get(upper_m, 1.0))

    if upper_m == lower_m:
        return upper_r

    frac = (elapsed_minutes - lower_m) / (upper_m - lower_m)
    return lower_r + (upper_r - lower_r) * frac


class TseEstVolumeService:
    """Maintains the TSE 5-minute volume profile and computes intraday estimated turnover."""

    def __init__(self, cache_file: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._cache_file = cache_file or PROFILE_CACHE_FILE
        self._profile: dict[int, float] = dict(DEFAULT_5M_PROFILE)
        self._sample_days: int = 0
        self._updated_date: Optional[str] = None
        self._source: str = "default_curve"
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._load_disk_cache()

    def _load_disk_cache(self) -> None:
        try:
            if not self._cache_file.exists():
                return
            with open(self._cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw_profile = data.get("profile")
            sample_days = int(data.get("sample_days", 0))
            updated_date = data.get("updated_date")
            if isinstance(raw_profile, dict) and len(raw_profile) >= 54 and sample_days >= MIN_SAMPLE_DAYS_FOR_HIST:
                parsed = {int(k): float(v) for k, v in raw_profile.items()}
                if 5 in parsed and 270 in parsed:
                    with self._lock:
                        self._profile = parsed
                        self._sample_days = sample_days
                        self._updated_date = str(updated_date) if updated_date else None
                        self._source = f"historical_{sample_days}d"
                    logger.info(
                        f"Loaded TSE 5m volume profile cache ({sample_days}d, updated={updated_date})."
                    )
        except Exception as e:
            logger.warning(f"Failed to load TSE volume profile cache: {e}")

    def _save_disk_cache(self, profile: dict[int, float], sample_days: int, updated_date: str) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_file.with_suffix(".tmp")
            payload = {
                "updated_date": updated_date,
                "sample_days": sample_days,
                "profile": {str(k): v for k, v in sorted(profile.items())},
            }
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            tmp.replace(self._cache_file)
        except Exception as e:
            logger.warning(f"Failed to save TSE volume profile cache: {e}")

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._refresh_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _refresh_loop(self) -> None:
        """Background loop: refresh IX0001 20-day 5m volume profile once per day when Shioaji is ready."""
        while self._running:
            try:
                today_str = datetime.now(TZ_TW).strftime("%Y-%m-%d")
                with self._lock:
                    needs_refresh = self._updated_date != today_str

                if needs_refresh:
                    refreshed = await self.refresh_profile_once()
                    if not refreshed:
                        # Retry gently if Shioaji is still logging in
                        await asyncio.sleep(15.0)
                        continue

                # Sleep 30 minutes between daily-date checks
                await asyncio.sleep(1800.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"TSE volume profile refresh loop error: {e}")
                await asyncio.sleep(60.0)

    def _sync_fetch_ix0001_kbars(self, shioaji_adapter: Any, start_date: str, end_date: str) -> Any:
        if not shioaji_adapter.api or not shioaji_adapter.is_logged_in:
            return None
        contract = shioaji_adapter.api.Contracts.Indexs.TSE.get("IX0001")
        if not contract:
            return None
        return shioaji_adapter.api.kbars(
            contract=contract,
            start=start_date,
            end=end_date,
            timeout=10000,
        )

    async def refresh_profile_once(self) -> bool:
        """Fetch IX0001 1m kbars for the last ~45 calendar days and update the 20d 5m median profile."""
        from backend.app.services.shioaji_adapter import shioaji_adapter

        if not shioaji_adapter.is_logged_in or not shioaji_adapter.api:
            return False

        now_tw = datetime.now(TZ_TW)
        today_str = now_tw.strftime("%Y-%m-%d")
        yesterday_str = (now_tw - timedelta(days=1)).strftime("%Y-%m-%d")
        start_str = (now_tw - timedelta(days=LOOKBACK_CALENDAR_DAYS)).strftime("%Y-%m-%d")

        try:
            kbars = await shioaji_adapter.run_in_broker_executor(
                self._sync_fetch_ix0001_kbars,
                shioaji_adapter,
                start_str,
                yesterday_str,
                priority=3,
            )
            if kbars is None:
                return False

            profile, sample_days = await asyncio.to_thread(
                compute_volume_profile_from_kbars,
                kbars,
                target_days=TARGET_HISTORY_DAYS,
                exclude_date=today_str,
            )
            if profile and sample_days >= MIN_SAMPLE_DAYS_FOR_HIST:
                with self._lock:
                    self._profile = profile
                    self._sample_days = sample_days
                    self._updated_date = today_str
                    self._source = f"historical_{sample_days}d"
                await asyncio.to_thread(self._save_disk_cache, profile, sample_days, today_str)
                logger.info(
                    f"Updated TSE 5m volume profile from Shioaji IX0001 ({sample_days} trading days)."
                )
                return True
        except Exception as e:
            logger.warning(f"Failed to refresh TSE volume profile: {e}")
        return False

    def estimate(
        self,
        current_amount_yi: Optional[float],
        *,
        now_dt: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Estimate full-day TSE turnover (in 億元) during regular trading hours (09:00–13:30).

        Returns None outside regular trading hours or on non-trading days so the UI hides the pill.
        """
        if current_amount_yi is None or current_amount_yi <= 0:
            return None

        dt = now_dt if now_dt is not None else datetime.now(TZ_TW)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_TW)
        else:
            dt = dt.astimezone(TZ_TW)

        if not is_tw_trading_day(dt.date()):
            return None

        hms = (dt.hour, dt.minute, dt.second)
        # Strictly intraday regular session: 09:00:00 .. 13:30:00
        if hms < (9, 0, 0) or hms > (13, 30, 0):
            return None

        elapsed = (dt.hour - 9) * 60 + dt.minute + dt.second / 60.0
        # Wait until 09:01:00 so the first 60s of opening noise doesn't flash extreme numbers
        if elapsed < 1.0:
            return None

        # Freeze evaluation ratio at 13:25 during closing trial matching (13:25..13:29:59)
        eval_minute = 265.0 if 265.0 <= elapsed < 270.0 else elapsed

        with self._lock:
            profile = self._profile
            source = self._source
            sample_days = self._sample_days

        ratio = interpolate_profile_ratio(profile, eval_minute)
        min_ratio = 1.0 / MAX_EARLY_MULTIPLIER
        effective_ratio = max(ratio, min_ratio)

        est_amount = round(float(current_amount_yi) / effective_ratio, 2)
        est_text = f"{int(round(est_amount)):,}億"
        cur_text = f"{int(round(current_amount_yi)):,}億"
        pct_text = f"{effective_ratio * 100:.1f}%"

        if source.startswith("historical_") and sample_days > 0:
            model_desc = f"近 {sample_days} 日大盤 5 分鐘中位數佔比"
        else:
            model_desc = "台股通用分時量能曲線"

        tooltip = (
            f"加權指數盤中預估成交金額：{est_text}\n"
            f"目前累積：{cur_text}（歷史同時間進度約 {pct_text}）\n"
            f"推估模型：{model_desc}"
        )

        return {
            "estimatedVolumeAmount": est_amount,
            "estimatedVolumeText": est_text,
            "estimatedVolumeTooltip": tooltip,
        }

    def enrich_market_indices(
        self,
        market_indices: dict[str, dict[str, Any]],
        *,
        now_dt: Optional[datetime] = None,
    ) -> dict[str, dict[str, Any]]:
        """Return a shallow-copied market_indices dict with TSE estimated volume fields populated."""
        if not isinstance(market_indices, dict):
            return market_indices

        result = dict(market_indices)
        tse = market_indices.get("TSE")
        if isinstance(tse, dict):
            tse_copy = dict(tse)
            est = self.estimate(tse_copy.get("volumeAmount"), now_dt=now_dt)
            if est is not None:
                tse_copy["estimatedVolumeAmount"] = est["estimatedVolumeAmount"]
                tse_copy["estimatedVolumeText"] = est["estimatedVolumeText"]
                tse_copy["estimatedVolumeTooltip"] = est["estimatedVolumeTooltip"]
            else:
                tse_copy["estimatedVolumeAmount"] = None
                tse_copy["estimatedVolumeText"] = None
                tse_copy["estimatedVolumeTooltip"] = None
            result["TSE"] = tse_copy
        return result


tse_est_volume_service = TseEstVolumeService()
