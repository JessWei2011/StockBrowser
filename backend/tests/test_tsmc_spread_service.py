from datetime import datetime, timedelta, timezone
from backend.app.services.tsmc_spread_service import TsmcSpreadService, is_tsmc_spread_watch_window

TW_TZ = timezone(timedelta(hours=8))


def test_pre_open_spot_forecast():
    svc = TsmcSpreadService()
    dt = datetime(2026, 12, 10, 8, 50, 0, tzinfo=TW_TZ)

    # 昨收 1000，8:45 期貨 1012 (+12) -> 預告今日現貨開高約 1012.0，開盤勿急著追高
    svc.on_spot_update(price=1000.0, prev_close=1000.0, now_dt=dt)
    svc.on_futures_update(price=1012.0, now_dt=dt)
    state = svc.get_state(dt)
    assert state["phase"] == "PRE_OPEN"
    assert state["spread"] == 12.0
    assert "開高" in state["leader"]
    assert "勿急著追高" in state["doNotDo"]
    assert state["signalTone"] == "up"

    # 期貨 990 (-10) -> 預告今日現貨開低約 990.0，開盤勿恐慌殺低
    svc.on_futures_update(price=990.0, now_dt=dt + timedelta(seconds=15))
    state2 = svc.get_state(dt + timedelta(seconds=15))
    assert state2["spread"] == -10.0
    assert "開低" in state2["leader"]
    assert "勿恐慌殺低" in state2["doNotDo"]
    assert state2["signalTone"] == "down"


def test_intraday_true_vs_fake_rally():
    svc = TsmcSpreadService()
    t0 = datetime(2026, 12, 10, 9, 10, 0, tzinfo=TW_TZ)
    svc.on_spot_update(price=1000.0, prev_close=1000.0, now_dt=t0)
    svc.on_futures_update(price=1002.0, now_dt=t0)

    # 70 秒後期貨拉高到 1008，現貨仍在 1000 -> 真漲訊號（期貨先創新高撐腰）
    t1 = t0 + timedelta(seconds=70)
    svc.on_futures_update(price=1008.0, now_dt=t1)
    state = svc.get_state(t1)
    assert state["phase"] == "INTRADAY"
    assert state["spread"] == 8.0
    assert state["spreadTrend"] == "WIDENING"
    assert state["highLowSignal"] == "FUTURES_NEW_HIGH"
    assert "真漲" in state["leader"]
    assert state["signalTone"] == "up"

    # 85 秒後現貨先破低到 995，期貨仍在 1008 -> 現貨真弱警訊
    t2 = t1 + timedelta(seconds=15)
    svc.on_spot_update(price=995.0, now_dt=t2)
    state2 = svc.get_state(t2)
    assert state2["highLowSignal"] == "SPOT_NEW_LOW"
    assert state2["signalTone"] == "down"


def test_intraday_falling_market_widening_spread_is_not_bullish():
    svc = TsmcSpreadService()
    t0 = datetime(2026, 12, 10, 9, 30, 0, tzinfo=TW_TZ)
    svc.on_spot_update(price=2150.0, prev_close=2115.0, now_dt=t0)
    svc.on_futures_update(price=2150.0, now_dt=t0)

    # 兩邊同步先走低到 2145 (避免創低時間差搶先)，再由現貨殺更快到 2120，期貨跌到 2130 (價差變大 +10，但整體大跌)
    t1 = t0 + timedelta(seconds=65)
    svc.on_futures_update(price=2130.0, now_dt=t1)
    svc.on_spot_update(price=2120.0, now_dt=t1)

    state = svc.get_state(t1)
    assert state["spread"] == 10.0
    assert state["spreadTrend"] == "WIDENING"
    assert state["signalTone"] == "down"
    assert "急殺" in state["leader"] or "補跌" in state["txfDirection"] or "轉弱" in state["leader"]


def test_late_session_and_after_hours_next_day_forecast():
    svc = TsmcSpreadService()
    dt_late = datetime(2026, 12, 10, 13, 25, 0, tzinfo=TW_TZ)
    svc.on_spot_update(price=1000.0, prev_close=995.0, now_dt=dt_late)
    svc.on_futures_update(price=1008.0, now_dt=dt_late)

    state_late = svc.get_state(dt_late)
    assert state_late["phase"] == "LATE_SESSION"
    assert state_late["countdownSeconds"] == 300
    assert "收斂" in (state_late["convergenceReminder"] or "")

    # 現貨收盤後（夜盤 17:45）：今日收盤 1000，夜盤期貨 1015 -> 預告明日現貨開高
    dt_after = datetime(2026, 12, 10, 17, 45, 0, tzinfo=TW_TZ)
    svc.on_futures_update(price=1015.0, now_dt=dt_after)
    state_after = svc.get_state(dt_after)
    assert state_after["phase"] == "AFTER_HOURS"
    assert state_after["spread"] == 15.0
    assert "預告明日現貨開高" in state_after["leader"]
    assert state_after["signalTone"] == "up"

    assert is_tsmc_spread_watch_window(datetime(2026, 12, 10, 8, 45, 0, tzinfo=TW_TZ)) is True
    assert is_tsmc_spread_watch_window(datetime(2026, 12, 10, 13, 35, 0, tzinfo=TW_TZ)) is True
    assert is_tsmc_spread_watch_window(datetime(2026, 12, 10, 15, 0, 0, tzinfo=TW_TZ)) is False


def test_matches_futures_target_code():
    svc = TsmcSpreadService()
    svc.set_futures_contract_meta(code="CDFL6", name="台積電期貨 近月")
    assert svc.matches_futures_code("CDFR1") is True
    assert svc.matches_futures_code("CDFL6") is True
    assert svc.matches_futures_code("CDFA7") is True
    assert svc.matches_futures_code("TXFL6") is False


def test_new_day_reset_clears_stale_intraday_fields():
    svc = TsmcSpreadService()
    day1 = datetime(2026, 12, 11, 13, 30, 0, tzinfo=TW_TZ)
    svc.on_spot_update(price=2010.0, prev_close=2050.0, open_price=2035.0, high=2035.0, low=2000.0, now_dt=day1)
    svc.on_futures_update(price=2024.0, open_price=2030.0, high=2031.0, low=2000.0, now_dt=day1)
    assert len(svc.get_state(day1)["series"]) == 1

    # 隔天早上 08:45 期貨開出，應保留昨日收盤 2010.0 為昨收，並清空昨日高低點與走勢
    day2 = datetime(2026, 12, 14, 8, 45, 5, tzinfo=TW_TZ)
    svc.on_futures_update(price=2020.0, now_dt=day2)
    st = svc.get_state(day2)
    assert st["phase"] == "PRE_OPEN"
    assert st["spot"]["prevClose"] == 2010.0
    assert st["spot"]["price"] is None
    assert st["spot"]["high"] is None
    assert st["spot"]["low"] is None
    assert st["futures"]["high"] is None
    assert st["spread"] == 10.0
