import pytest
from datetime import datetime, date
from backend.app.services.stock_chart_service import (
    KlineBar,
    is_report_stale,
    get_latest_market_cutoff,
    recalculate_indicators,
    backfill_missing_kline_bars,
)

def test_cutoff_calculation():
    cutoff = get_latest_market_cutoff()
    assert isinstance(cutoff, datetime)
    assert cutoff.hour == 15
    assert cutoff.minute == 0

def test_recalculate_indicators():
    # 建立 25 根連續測試 K 棒
    bars = []
    for i in range(25):
        bars.append(KlineBar(
            date=f"01/{i+1:02d}",
            open=100.0 + i,
            high=105.0 + i,
            low=95.0 + i,
            close=100.0 + i,
            volume=1000.0,
        ))

    recalculate_indicators(bars)

    # 檢查第 5 根 (index 4) 的 MA5
    # closes: 100, 101, 102, 103, 104 -> 平均 = 102.0
    assert bars[4].ma5 == 102.0

    # 檢查第 10 根 (index 9) 的 MA10
    # closes 100..109 -> 平均 = 104.5
    assert bars[9].ma10 == 104.5

    # 檢查第 20 根 (index 19) 的 MA20 與布林通道
    # closes 100..119 -> 平均 = 109.5
    assert bars[19].ma20 == 109.5
    assert bars[19].boll_mid == 109.5
    assert bars[19].boll_up is not None and bars[19].boll_up > bars[19].boll_mid
    assert bars[19].boll_down is not None and bars[19].boll_down < bars[19].boll_mid

def test_gap_fill_preserves_continuous_dates():
    # 模擬缺少後續交易日的 K 棒
    bars = [
        KlineBar(date="11/02", open=2550.0, high=2575.0, low=2550.0, close=2550.0, volume=20000.0),
        KlineBar(date="11/03", open=2510.0, high=2550.0, low=2510.0, close=2540.0, volume=20000.0),
    ]

    # 對 2330 進行回補測試
    backfill_missing_kline_bars("2330", bars)

    dates = [b.date for b in bars]
    # 必須包含後續連續交易日且依序排列
    assert len(dates) > 2
    assert dates[0] == "11/02"
    assert dates[1] == "11/03"
    assert dates[2] > dates[1]

def test_backfill_skips_zero_volume_holiday_bars():
    # 測試對 2330 進行回補時，休市日（如 10/23 颱風假 Volume=0）不得被作為 K 棒回補
    bars = [
        KlineBar(date="10/21", open=2425.0, high=2435.0, low=2400.0, close=2420.0, volume=22322.0),
        KlineBar(date="10/22", open=2435.0, high=2435.0, low=2385.0, close=2385.0, volume=22930.0),
    ]
    backfill_missing_kline_bars("2330", bars)
    dates = [b.date for b in bars]
    assert "10/23" not in dates, "10/23 為休市日且成交量為 0，嚴禁畫入 K 線圖"


def test_extract_sparkline_points_rejects_yesterday_bars_on_target_date():
    import pandas as pd
    from datetime import timezone, timedelta
    from backend.app.services.stock_chart_service import _extract_sparkline_points_from_df

    tw_tz = timezone(timedelta(hours=8))
    # 模擬剛開盤時 yfinance period='1d' 仍回傳昨日 09:00~13:30 分時資料
    yesterday_idx = pd.DatetimeIndex([
        datetime(2026, 12, 16, 9, 0, tzinfo=tw_tz),
        datetime(2026, 12, 16, 11, 15, tzinfo=tw_tz),
        datetime(2026, 12, 16, 13, 30, tzinfo=tw_tz),
    ])
    df_yesterday = pd.DataFrame({"Close": [100.0, 102.0, 105.0]}, index=yesterday_idx)

    # 今日開盤後指定 target_date=今日：必須回傳空列表，絕不可把昨日 13:30 當成今日走勢
    pts_today = _extract_sparkline_points_from_df(df_yesterday, target_date=date(2026, 12, 17))
    assert pts_today == []

    # 盤前/休市日不指定 target_date：應保留最新交易日全日點位
    pts_prev = _extract_sparkline_points_from_df(df_yesterday, target_date=None)
    assert len(pts_prev) == 3
    assert pts_prev[0]["r"] == 0.0
    assert pts_prev[-1]["r"] == 1.0

    # 混合昨日與今日資料時：指定今日僅取今日，不指定亦只取最新單日避免跨日混疊
    mixed_idx = pd.DatetimeIndex([
        datetime(2026, 12, 16, 13, 25, tzinfo=tw_tz),
        datetime(2026, 12, 16, 13, 30, tzinfo=tw_tz),
        datetime(2026, 12, 17, 9, 0, tzinfo=tw_tz),
        datetime(2026, 12, 17, 9, 5, tzinfo=tw_tz),
    ])
    df_mixed = pd.DataFrame({"Close": [104.0, 105.0, 106.0, 107.0]}, index=mixed_idx)
    pts_mixed_today = _extract_sparkline_points_from_df(df_mixed, target_date=date(2026, 12, 17))
    assert pts_mixed_today == [{"r": 0.0, "p": 106.0}, {"r": 0.019, "p": 107.0}]
    pts_mixed_latest = _extract_sparkline_points_from_df(df_mixed, target_date=None)
    assert pts_mixed_latest == [{"r": 0.0, "p": 106.0}, {"r": 0.019, "p": 107.0}]


def test_intraday_session_context_flips_at_market_open(monkeypatch):
    from datetime import timezone, timedelta
    from backend.app.services import market_calendar_service
    from backend.app.services.stock_chart_service import _get_intraday_session_context

    monkeypatch.setattr(market_calendar_service, "is_tw_trading_day", lambda d: True)
    tw_tz = timezone(timedelta(hours=8))

    pre_key, pre_req, pre_target, pre_td = _get_intraday_session_context(
        datetime(2026, 12, 17, 8, 59, tzinfo=tw_tz)
    )
    assert pre_key == "2026-12-17:prev"
    assert pre_req is False
    assert pre_target is None
    assert pre_td is True

    open_key, open_req, open_target, open_td = _get_intraday_session_context(
        datetime(2026, 12, 17, 9, 0, tzinfo=tw_tz)
    )
    assert open_key == "2026-12-17:today"
    assert open_req is True
    assert open_target == date(2026, 12, 17)
    assert open_td is True
    assert pre_key != open_key


def test_yahoo_tw_libra_parser_preserves_closing_surge_and_filters_date():
    from datetime import timezone, timedelta
    from backend.app.services.stock_chart_service import (
        _parse_yahoo_tw_libra_chart,
        _downsample_intraday_to_sparkline,
    )

    tw_tz = timezone(timedelta(hours=8))
    ts_list = [
        int(datetime(2026, 12, 17, 9, 1, tzinfo=tw_tz).timestamp()),
        int(datetime(2026, 12, 17, 9, 4, tzinfo=tw_tz).timestamp()),
        int(datetime(2026, 12, 17, 13, 25, tzinfo=tw_tz).timestamp()),
        int(datetime(2026, 12, 17, 13, 30, tzinfo=tw_tz).timestamp()),
    ]
    chart = {
        "timestamp": ts_list,
        "indicators": {
            "quote": [{
                "open": [107.5, 108.0, 105.0, 112.5],
                "high": [108.0, 108.5, 105.5, 112.5],
                "low": [106.5, 107.5, 105.0, 112.5],
                "close": [106.5, 108.0, 105.5, 112.5],
                "volume": [6221, 1000, 764, 27756],
            }]
        },
    }

    pts = _parse_yahoo_tw_libra_chart(chart, target_date=date(2026, 12, 17))
    assert len(pts) == 4
    assert pts[0]["time"] == "09:01"
    assert pts[-1]["time"] == "13:30"
    assert pts[-1]["price"] == 112.5
    assert pts[-1]["volume"] == 27756000  # 張 -> 股

    sp = _downsample_intraday_to_sparkline(pts)
    assert sp[0] == {"r": 0.004, "p": 106.5}
    assert sp[-1] == {"r": 1.0, "p": 112.5}

    # 非目標日期應被過濾掉
    assert _parse_yahoo_tw_libra_chart(chart, target_date=date(2026, 12, 18)) == []
