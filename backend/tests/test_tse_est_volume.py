"""Unit tests for TSE (IX0001) intraday estimated volume service."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.services import tse_est_volume_service as mod
from backend.app.services.tse_est_volume_service import (
    DEFAULT_5M_PROFILE,
    TseEstVolumeService,
    compute_volume_profile_from_kbars,
    interpolate_profile_ratio,
)

TZ_TW = timezone(timedelta(hours=8))


def _make_fake_kbars(days: list[tuple[str, float]], u_shape: bool = True) -> SimpleNamespace:
    """Create synthetic Shioaji 1m kbars with UTC wall-clock naive Taiwan timestamps."""
    ts_list: list[int] = []
    amts: list[float] = []
    for day_str, daily_total_yi in days:
        y, m, d = map(int, day_str.split("-"))
        # 270 minutes: 09:01..13:30
        weights: list[float] = []
        for idx in range(1, 271):
            if u_shape:
                if idx <= 30:
                    w = 2.0
                elif idx >= 266:
                    w = 3.0
                else:
                    w = 0.8
            else:
                w = 1.0
            weights.append(w)
        w_sum = sum(weights)
        for idx, w in enumerate(weights, start=1):
            hour = 9 + (idx // 60)
            minute = idx % 60
            dt = datetime(y, m, d, hour, minute, 0, tzinfo=timezone.utc)
            ts_list.append(int(dt.timestamp() * 1e9))
            amts.append(daily_total_yi * 1e8 * (w / w_sum))
        # Also inject an after-hours 14:30 fixing bar that must be ignored
        dt_fix = datetime(y, m, d, 14, 30, 0, tzinfo=timezone.utc)
        ts_list.append(int(dt_fix.timestamp() * 1e9))
        amts.append(50.0 * 1e8)
    return SimpleNamespace(ts=ts_list, Amount=amts)


def test_compute_volume_profile_from_kbars_median_and_monotonic():
    days = [(f"2026-11-{d:02d}", 4000.0 + d * 10.0) for d in range(2, 12)]
    kbars = _make_fake_kbars(days, u_shape=True)

    profile, sample_days = compute_volume_profile_from_kbars(
        kbars, target_days=20, exclude_date="2026-11-12"
    )
    assert sample_days == 10
    assert len(profile) == 54
    assert profile[270] == 1.0
    # Verify monotonic non-decreasing
    keys = sorted(profile.keys())
    for prev_k, curr_k in zip(keys, keys[1:]):
        assert profile[curr_k] >= profile[prev_k]
    # First 30 minutes should carry a larger share than linear (30/270 ≈ 11.1%)
    assert profile[30] > 0.18


def test_interpolate_profile_ratio_bounds_and_midpoints():
    assert interpolate_profile_ratio(DEFAULT_5M_PROFILE, 0.0) == 0.0
    assert interpolate_profile_ratio(DEFAULT_5M_PROFILE, 270.0) == 1.0
    r10 = interpolate_profile_ratio(DEFAULT_5M_PROFILE, 10.0)
    r15 = interpolate_profile_ratio(DEFAULT_5M_PROFILE, 15.0)
    r12_5 = interpolate_profile_ratio(DEFAULT_5M_PROFILE, 12.5)
    assert pytest.approx((r10 + r15) / 2.0, rel=1e-6) == r12_5


def test_estimate_intraday_and_offhours_visibility(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(mod, "is_tw_trading_day", lambda d: d.isoweekday() <= 5)
    svc = TseEstVolumeService(cache_file=tmp_path / "profile.json")

    # Pre-open (08:55) -> hidden
    assert svc.estimate(500.0, now_dt=datetime(2026, 12, 17, 8, 55, 0, tzinfo=TZ_TW)) is None
    # First 60s (09:00:30) -> hidden
    assert svc.estimate(50.0, now_dt=datetime(2026, 12, 17, 9, 0, 30, tzinfo=TZ_TW)) is None
    # After close (13:30:01) -> hidden
    assert svc.estimate(4200.0, now_dt=datetime(2026, 12, 17, 13, 30, 1, tzinfo=TZ_TW)) is None
    # Weekend (Saturday 10:30) -> hidden
    assert svc.estimate(2000.0, now_dt=datetime(2026, 12, 19, 10, 30, 0, tzinfo=TZ_TW)) is None

    # Intraday 09:30 -> DEFAULT_5M_PROFILE[30] == 0.222 => 1000 / 0.222 ≈ 4504.5
    res_0930 = svc.estimate(1000.0, now_dt=datetime(2026, 12, 17, 9, 30, 0, tzinfo=TZ_TW))
    assert res_0930 is not None
    assert res_0930["estimatedVolumeText"] == "4,504億"
    assert "台股通用分時量能曲線" in res_0930["estimatedVolumeTooltip"]

    # Closing trial matching window (13:25..13:29:59) freezes ratio at 13:25
    res_1325 = svc.estimate(4000.0, now_dt=datetime(2026, 12, 17, 13, 25, 0, tzinfo=TZ_TW))
    res_1328 = svc.estimate(4000.0, now_dt=datetime(2026, 12, 17, 13, 28, 0, tzinfo=TZ_TW))
    assert res_1325 is not None and res_1328 is not None
    assert res_1325["estimatedVolumeAmount"] == res_1328["estimatedVolumeAmount"]

    # Exact close 13:30:00 -> ratio == 1.0 => equals actual turnover
    res_1330 = svc.estimate(4321.0, now_dt=datetime(2026, 12, 17, 13, 30, 0, tzinfo=TZ_TW))
    assert res_1330 is not None
    assert res_1330["estimatedVolumeText"] == "4,321億"


def test_enrich_market_indices_only_populates_tse(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(mod, "is_tw_trading_day", lambda d: True)
    svc = TseEstVolumeService(cache_file=tmp_path / "profile.json")

    raw = {
        "TSE": {"code": "TSE", "name": "加權指數", "volumeAmount": 2000.0, "volumeText": "2,000億"},
        "OTC": {"code": "OTC", "name": "櫃買指數", "volumeAmount": 500.0, "volumeText": "500億"},
    }
    enriched = svc.enrich_market_indices(
        raw, now_dt=datetime(2026, 12, 17, 11, 0, 0, tzinfo=TZ_TW)
    )
    assert enriched["TSE"]["estimatedVolumeText"] is not None
    assert "estimatedVolumeText" not in enriched["OTC"]
    # Original dict should not be mutated
    assert "estimatedVolumeText" not in raw["TSE"]

    # Off-hours clears TSE estimated volume fields
    enriched_closed = svc.enrich_market_indices(
        raw, now_dt=datetime(2026, 12, 17, 14, 0, 0, tzinfo=TZ_TW)
    )
    assert enriched_closed["TSE"]["estimatedVolumeText"] is None
    assert enriched_closed["TSE"]["estimatedVolumeAmount"] is None
