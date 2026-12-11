from datetime import datetime
from zoneinfo import ZoneInfo

from backend.app.services.yahoo_market_service import evaluate_market_session


ET = ZoneInfo("America/New_York")


def test_us_23_5_session_windows_winter():
    # 週日 20:59 EST -> 週末休市
    status, label, desc = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 6, 20, 59, tzinfo=ET)
    )
    assert status == "weekend"
    assert label == "週末休市"
    assert "冬令正規" in desc

    # 週日 21:00 EST -> 夜盤交易 (台灣週一 10:00)
    status, label, _ = evaluate_market_session(
        "^IXIC", now_dt=datetime(2026, 12, 6, 21, 0, tzinfo=ET)
    )
    assert status == "overnight"
    assert label == "夜盤交易"

    # 週一 03:59 EST -> 夜盤交易
    status, label, _ = evaluate_market_session(
        "^SOX", now_dt=datetime(2026, 12, 7, 3, 59, tzinfo=ET)
    )
    assert status == "overnight"

    # 週一 04:00 EST -> 盤前交易
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 7, 4, 0, tzinfo=ET)
    )
    assert status == "pre"
    assert label == "盤前交易"

    # 週一 09:30 EST -> 盤中交易
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 7, 9, 30, tzinfo=ET)
    )
    assert status == "open"
    assert label == "盤中交易"

    # 週一 16:00 EST -> 盤後交易
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 7, 16, 0, tzinfo=ET)
    )
    assert status == "post"
    assert label == "盤後交易"

    # 週一 20:00 EST -> 每日維護休市
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 7, 20, 0, tzinfo=ET)
    )
    assert status == "closed"
    assert label == "維護休市"

    # 週五 19:59 EST -> 盤後交易 (尚未進入週末)
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 11, 19, 59, tzinfo=ET)
    )
    assert status == "post"

    # 週五 20:00 EST -> 週末休市
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 11, 20, 0, tzinfo=ET)
    )
    assert status == "weekend"

    # 週六 12:00 EST -> 週末休市
    status, label, _ = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 12, 12, 12, 0, tzinfo=ET)
    )
    assert status == "weekend"


def test_us_23_5_session_dst_label():
    # 夏令時間 (EDT)
    status, label, desc = evaluate_market_session(
        "^DJI", now_dt=datetime(2026, 7, 15, 22, 0, tzinfo=ET)
    )
    assert status == "overnight"
    assert label == "夜盤交易"
    assert "夏令正規" in desc


def test_us_current_trading_period_priority():
    dt = datetime(2026, 12, 7, 10, 0, tzinfo=ET)
    ts = int(dt.timestamp())
    meta = {
        "currentTradingPeriod": {
            "regular": {"start": ts - 60, "end": ts + 60},
        }
    }
    status, label, _ = evaluate_market_session("^DJI", meta=meta, now_dt=dt)
    assert status == "open"
    assert label == "盤中交易"
