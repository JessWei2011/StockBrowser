from datetime import datetime, timedelta, timezone

import pytest

from backend.app.services import kline_aggregator as agg_mod
from backend.app.services.kline_aggregator import KlineAggregator

TZ_TW = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def mock_trading_day(monkeypatch):
    monkeypatch.setattr("backend.app.services.market_calendar_service.is_tw_trading_day", lambda d=None: True)
    monkeypatch.setattr(agg_mod, "is_chart_live_window", lambda dt=None: (9, 0, 0) <= (dt.hour, dt.minute, dt.second) <= (13, 35, 0))


def test_trial_matching_and_delayed_close_1331_1333():
    agg = KlineAggregator()

    # 08:30 trial matching rejected
    assert not agg.on_stock_quote("2330", 1000.0, 500, quote_dt=datetime(2026, 12, 3, 8, 35, 0, tzinfo=TZ_TW), simtrade=1)
    # 13:26 closing trial matching (simtrade=1) rejected
    assert not agg.on_stock_quote("2330", 1000.0, 500, quote_dt=datetime(2026, 12, 3, 13, 26, 0, tzinfo=TZ_TW), simtrade=1)

    # 13:24 real trade
    assert agg.on_stock_quote("2330", 1000.0, 500, quote_dt=datetime(2026, 12, 3, 13, 24, 0, tzinfo=TZ_TW), simtrade=0)
    # 13:33 delayed close (simtrade=0, even though isOpen=False after 13:30) MUST update 13:00 bar
    assert agg.on_stock_quote("2330", 1015.0, 900, quote_dt=datetime(2026, 12, 3, 13, 33, 0, tzinfo=TZ_TW), simtrade=0)

    daily, hourly = agg.get_hot_bars("2330", "2026-12-03")
    assert daily is not None and daily["close"] == 1015.0 and daily["volume"] == 900.0
    assert len(hourly) == 1 and hourly[0]["date"] == "2026-12-03 13:00"
    assert hourly[0]["close"] == 1015.0 and hourly[0]["volume"] == 900.0


def test_strict_total_volume_increment_and_illiquid_lazy_lock():
    agg = KlineAggregator()

    # 09:05 trade
    assert agg.on_stock_quote("2330", 100.0, 200, quote_dt=datetime(2026, 12, 3, 9, 5, 0, tzinfo=TZ_TW))
    # Orderbook-only tick with unchanged total_volume=200 must be rejected
    assert not agg.on_stock_quote("2330", 101.0, 200, quote_dt=datetime(2026, 12, 3, 9, 6, 0, tzinfo=TZ_TW))

    # Illiquid stock skips 10:00 entirely and next trades at 11:05 with total_volume=260
    assert agg.on_stock_quote("2330", 102.0, 260, quote_dt=datetime(2026, 12, 3, 11, 5, 0, tzinfo=TZ_TW))

    daily, hourly = agg.get_hot_bars("2330", "2026-12-03")
    assert daily["volume"] == 260.0
    assert [h["date"] for h in hourly] == ["2026-12-03 09:00", "2026-12-03 11:00"]
    assert hourly[0]["volume"] == 200.0
    assert hourly[1]["volume"] == 60.0


def test_seed_from_kbars_midday_restart_and_index_datetime_guard():
    agg = KlineAggregator()

    # Mid-day restart at 10:30: 09:00 closed=1200, 10:00 partial=300 (total=1500)
    agg.seed_from_kbars(
        "2330",
        "2026-12-03",
        {"open": 1000, "high": 1020, "low": 995, "close": 1010, "volume": 1500},
        [
            {"bar_ts": "2026-12-03 09:00", "open": 1000, "high": 1015, "low": 995, "close": 1010, "volume": 1200},
            {"bar_ts": "2026-12-03 10:00", "open": 1010, "high": 1020, "low": 1005, "close": 1010, "volume": 300},
        ],
        last_total_vol=1500.0,
        current_hour="10:00",
    )

    # Next tick at 10:35 with total_volume=1650 -> 10:00 bar must be 1650 - 1200 = 450 (NOT 1650!)
    assert agg.on_stock_quote("2330", 1025.0, 1650, quote_dt=datetime(2026, 12, 3, 10, 35, 0, tzinfo=TZ_TW))
    _, hourly = agg.get_hot_bars("2330", "2026-12-03")
    assert hourly[1]["volume"] == 450.0

    # Index QuoteIdxV1: stale yesterday datetime must be rejected; today's 50億 (5_000_000_000 yuan) converts deterministically
    now_tw = datetime(2026, 12, 3, 9, 15, 0, tzinfo=TZ_TW)
    assert not agg.on_index_quote(
        "IX0043",
        320.0,
        5_000_000_000.0,
        quote_dt=datetime(2026, 12, 2, 13, 30, 0, tzinfo=TZ_TW),
        now_tw=now_tw,
    )
    assert agg.on_index_quote(
        "MKT02",
        325.0,
        5_000_000_000.0,
        quote_dt=datetime(2026, 12, 3, 9, 15, 0, tzinfo=TZ_TW),
        now_tw=now_tw,
    )
    idx_daily, idx_hourly = agg.get_hot_bars("IX0043", "2026-12-03")
    assert idx_daily["volume"] == 50.0
    assert idx_hourly[0]["volume"] == 50.0

    # clear_trade_date deletes only matching trade_date
    assert agg.clear_trade_date("2026-12-02") == 0
    assert agg.clear_trade_date("2026-12-03") == 2
