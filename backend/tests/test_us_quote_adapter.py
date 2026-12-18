"""Unit tests for US stock 16h day-session adapter, QuoteStore US isolation, and routing."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.app.services.quote_store import QuoteStore
from backend.app.services.us_quote_adapter import (
    USQuoteAdapter,
    evaluate_us_day_session,
    is_us_stock_code,
    to_yahoo_us_symbol,
)

ET = ZoneInfo("America/New_York")


def test_is_us_stock_code_classification():
    # Valid US tickers
    assert is_us_stock_code("NVDA") is True
    assert is_us_stock_code("AAPL") is True
    assert is_us_stock_code("F") is True
    assert is_us_stock_code("BRK-B") is True
    assert is_us_stock_code("BRK.B") is True
    assert is_us_stock_code("tsm") is True

    # Non-US codes (TW stocks, ETFs, dividers, indices, malformed)
    assert is_us_stock_code("2330") is False
    assert is_us_stock_code("0050") is False
    assert is_us_stock_code("00631L") is False
    assert is_us_stock_code("INVALID999") is False
    assert is_us_stock_code("/ASIC") is False
    assert is_us_stock_code("^DJI") is False
    assert is_us_stock_code("IX0001") is False
    assert is_us_stock_code("TSE") is False
    assert is_us_stock_code("") is False


def test_to_yahoo_us_symbol():
    assert to_yahoo_us_symbol("BRK.B") == "BRK-B"
    assert to_yahoo_us_symbol("nvda") == "NVDA"


def test_evaluate_us_16h_day_session_windows():
    # Mon 03:59 ET -> closed (outside 16h day session, no free overnight feed)
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 14, 3, 59, tzinfo=ET))
    assert (code, label, active) == ("closed", "休市", False)

    # Mon 04:00 ET -> pre
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 14, 4, 0, tzinfo=ET))
    assert (code, label, active) == ("pre", "盤前", True)

    # Mon 09:30 ET -> regular
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 14, 9, 30, tzinfo=ET))
    assert (code, label, active) == ("regular", "盤中", True)

    # Mon 16:00 ET -> post
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 14, 16, 0, tzinfo=ET))
    assert (code, label, active) == ("post", "盤後", True)

    # Mon 20:00 ET -> closed
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 14, 20, 0, tzinfo=ET))
    assert (code, label, active) == ("closed", "休市", False)

    # Sat 12:00 ET -> closed
    code, label, active = evaluate_us_day_session(datetime(2026, 12, 19, 12, 0, tzinfo=ET))
    assert (code, label, active) == ("closed", "休市", False)


def test_quote_store_us_skips_twse_limits_and_honors_explicit_change(tmp_path):
    store = QuoteStore(cache_file=tmp_path / "odd_cache.json")
    updated = store.update_quote(
        code="NVDA",
        name="NVIDIA Corporation",
        exchange="US",
        security_type="STOCK",
        last=129.31,
        previous_close=123.28,
        change=6.03,
        change_percent=4.89,
        total_volume=309337100,
        data_status="live",
        market_session="pre",
    )
    assert updated is True
    q = store.get_quote("NVDA")
    assert q is not None
    assert q.exchange == "US"
    assert q.limitUp is None
    assert q.limitDown is None
    assert q.change == 6.03
    assert q.changePercent == 4.89
    assert q.marketSession == "pre"
    assert q.totalVolume == 309337100


def test_us_adapter_ws_message_updates_quote_store(monkeypatch, tmp_path):
    store = QuoteStore(cache_file=tmp_path / "odd_cache.json")
    monkeypatch.setattr("backend.app.services.us_quote_adapter.quote_store", store)

    adapter = USQuoteAdapter()
    adapter._subscribed_codes.add("NVDA")
    adapter._yahoo_to_code["NVDA"] = "NVDA"
    store.init_or_get_quote("NVDA", name="NVIDIA Corporation", exchange="US", security_type="STOCK")

    adapter._handle_ws_message({
        "id": "NVDA",
        "price": 129.12,
        "change": 5.84,
        "change_percent": 4.74,
        "time": "1797502662000",
        "day_volume": "309337100",
    })

    q = store.get_quote("NVDA")
    assert q is not None
    assert q.last == 129.12
    assert q.previousClose == 123.28
    assert q.change == 5.84
    assert q.changePercent == 4.74
    assert q.limitUp is None
    assert q.limitDown is None
    assert q.dataStatus == "live"
