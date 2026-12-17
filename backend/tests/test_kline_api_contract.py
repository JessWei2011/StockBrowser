from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.repositories.kline_db import (
    get_daily_bars,
    init_kline_db,
    kline_db_writer,
    upsert_daily_bars,
    upsert_sync_meta,
)
from backend.app.services import kline_backfill as kb_mod
from backend.app.services import stock_chart_service as scs
from backend.app.services.kline_aggregator import kline_aggregator
from backend.app.services.margin_service import enrich_margin_data
from backend.app.services.shioaji_adapter import shioaji_adapter
from backend.app.settings import settings
from scripts import kd60_monitor

TZ_TW = timezone(timedelta(hours=8))


def _setup_pipeline(tmp_path, monkeypatch):
    db_path = tmp_path / "kline_contract.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_path)
    monkeypatch.setattr(settings, "USE_KLINE_DB_PIPELINE", True)
    scs.invalidate_ma_summary_cache(None)
    kline_aggregator.clear_trade_date(None)
    init_kline_db(db_path)
    return db_path


def test_charts_lite_alias_canonicalization_and_hot_cold_dedup(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)
    today_tw = datetime.now(TZ_TW).strftime("%Y-%m-%d")

    # Seed Cold bar for IX0001 and today's Hot bar for MKT01 (must deduplicate!)
    upsert_daily_bars(
        "IX0001",
        [
            {"bar_date": "2026-12-01", "open": 41000, "high": 41200, "low": 40900, "close": 41100, "volume": 5000.0},
            {"bar_date": today_tw, "open": 41100, "high": 41300, "low": 41000, "close": 41200, "volume": 4000.0},
        ],
        source="shioaji_kbars",
    )
    upsert_sync_meta("IX0001", "ready")

    monkeypatch.setattr("backend.app.services.kline_aggregator.is_chart_live_window", lambda dt=None: True)
    now_dt = datetime.now(TZ_TW).replace(hour=13, minute=32, second=0, microsecond=0)
    kline_aggregator.on_index_quote("MKT01", 41500.0, 450_000_000_000.0, quote_dt=now_dt, now_tw=now_dt)

    client = TestClient(app)
    resp = client.get("/api/v1/charts/MKT01?lite=1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backfillStatus"] == "ready"
    dates = [b["date"] for b in body["kline"]]
    assert dates.count(today_tw) == 1  # Hot overwrote Cold, zero duplicate
    assert body["kline"][-1]["close"] == 41500.0


def test_err02_shioaji_offline_degrades_without_500(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)
    monkeypatch.setattr(shioaji_adapter, "is_logged_in", False)
    monkeypatch.setattr(scs, "_fetch_yahoo_raw_fallback", lambda code, interval="1d", **kw: [])
    upsert_sync_meta("9999", "error", last_error="shioaji_offline")

    client = TestClient(app)
    resp = client.get("/api/v1/charts/9999?lite=1")
    assert resp.status_code == 200  # ERR-02: never HTTP 500
    body = resp.json()
    assert body["backfillStatus"] == "error"
    assert body["barCount"] == 0


def test_err03_us_index_yahoo_1d_branch(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)
    called = []

    def fake_us_yahoo(code, live_quote=None):
        called.append(code)
        return scs.StockAnalysisChartData(
            code=code,
            name="道瓊指數",
            title="道瓊指數 (^DJI) 技術分析",
            lastUpdate="2026-12-03 14:00:00",
            kline=[scs.KlineBar(date="2026-12-02", open=44000, high=44200, low=43900, close=44100, volume=1000)],
            institutional=[],
            margin=[],
            holders=[],
            source="yahoo_raw",
            backfillStatus="ready",
            barCount=1,
        )

    monkeypatch.setattr(scs, "_build_us_index_daily_via_yahoo", fake_us_yahoo)
    res = scs.parse_stock_report("^DJI", lite=True)
    assert called == ["^DJI"]
    assert res is not None and res.source == "yahoo_raw"


def test_ma_summary_excludes_today_after_1345_archive(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)
    today_tw = datetime.now(TZ_TW).strftime("%Y-%m-%d")

    upsert_daily_bars(
        "2330",
        [
            {"bar_date": "2026-12-01", "open": 1000, "high": 1010, "low": 990, "close": 1005, "volume": 1000},
            {"bar_date": "2026-12-02", "open": 1005, "high": 1020, "low": 1000, "close": 1015, "volume": 1100},
            {"bar_date": today_tw, "open": 1015, "high": 1030, "low": 1010, "close": 1025, "volume": 1200},
        ],
        source="shioaji_kbars",
    )

    summary = scs.get_stock_ma_summary("2330")
    assert summary is not None
    assert summary["lastClose"] == 1025.0
    assert summary["recentCloses"] == [1005.0, 1015.0]  # strictly < today_tw


def test_1345_archive_skips_typhoon_and_archives_trading_day(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)
    monkeypatch.setattr("backend.app.services.kline_aggregator.is_chart_live_window", lambda dt=None: True)

    trade_date = "2026-12-03"
    dt = datetime(2026, 12, 3, 13, 32, 0, tzinfo=TZ_TW)
    kline_aggregator.on_stock_quote("2330", 1050.0, 5000, quote_dt=dt, simtrade=0)

    # Typhoon/holiday must skip archive
    monkeypatch.setattr(kb_mod, "is_tw_trading_day", lambda d=None: False)
    assert kb_mod.kline_backfill.archive_trade_date(trade_date) == 0

    # Normal trading day archives and clears matching trade_date
    monkeypatch.setattr(kb_mod, "is_tw_trading_day", lambda d=None: True)
    cnt = kb_mod.kline_backfill.archive_trade_date(trade_date)
    kline_db_writer.flush(timeout=5.0)
    assert cnt == 1
    assert kline_aggregator.get_hot_bars("2330", trade_date) == (None, [])
    bars = get_daily_bars("2330")
    assert len(bars) == 1 and bars[0]["source"] == "shioaji_live"


def test_err01_kd60_monitor_badge_type_and_dual_format():
    # 13:32 with isOpen=False & badgeType='closed' MUST remain open for kd60_monitor
    dt_1332 = datetime(2026, 12, 3, 13, 32, 0, tzinfo=TZ_TW)
    ok, _ = kd60_monitor.is_tw_market_open(
        dt_1332,
        {"marketCalendar": {"isOpen": False, "badgeType": "closed", "reason": "今日盤後收盤"}},
    )
    assert ok is True

    # Typhoon / holiday / weekend MUST block
    for btype in ("typhoon", "holiday", "weekend"):
        blocked, _ = kd60_monitor.is_tw_market_open(
            dt_1332,
            {"marketCalendar": {"isOpen": False, "badgeType": btype, "reason": "休市"}},
        )
        assert blocked is False


def test_margin_service_dual_format_and_health_fields(tmp_path, monkeypatch):
    _setup_pipeline(tmp_path, monkeypatch)

    # Dual-format YYYY-MM-DD and MM/DD in margin_service without hardcoded 2026-
    kline_bars = [
        scs.KlineBar(date="2026-12-01", open=100, high=101, low=99, close=100.0, volume=100),
        scs.KlineBar(date="12/02", open=100, high=102, low=99, close=102.0, volume=100),
    ]
    margins = [
        scs.MarginFlowItem(date="12/02", margin_balance=1000, margin_change=10, short_balance=0, short_change=0, offset=0),
        scs.MarginFlowItem(date="12/01", margin_balance=990, margin_change=0, short_balance=0, short_change=0, offset=0),
    ]
    enrich_margin_data("2330", False, kline_bars, margins)

    client = TestClient(app)
    health = client.get("/api/v1/health").json()
    for key in (
        "klinePipelineEnabled",
        "klineDbReady",
        "backfillQueueDepth",
        "kbarsDailyCount",
        "kbarsQuotaExhausted",
        "lastArchiveDate",
        "lastReconcileAt",
    ):
        assert key in health


def test_kd60_monitor_60m_dmi_filter_and_state_eviction(tmp_path, monkeypatch):
    import logging

    # 1. +DI >= -DI -> bullish
    assert kd60_monitor.evaluate_60m_dmi_bullish([{"dmi_pdi": 22.0, "dmi_ndi": 20.0}]) == (True, False)
    # 2. Strict DMI: any -DI > +DI (even within 3.0 and narrowing) -> reject + evict
    assert kd60_monitor.evaluate_60m_dmi_bullish(
        [{"dmi_pdi": 18.0, "dmi_ndi": 23.0}, {"dmi_pdi": 20.0, "dmi_ndi": 22.0}]
    ) == (False, True)
    assert kd60_monitor.evaluate_60m_dmi_bullish(
        [{"dmi_pdi": 21.0, "dmi_ndi": 22.0}, {"dmi_pdi": 20.0, "dmi_ndi": 22.5}]
    ) == (False, True)
    # 3. Bearish (-DI > +DI) -> reject + evict
    assert kd60_monitor.evaluate_60m_dmi_bullish([{"dmi_pdi": 15.0, "dmi_ndi": 25.0}]) == (False, True)

    # Mock state file & HTTP calls for sync_dynamic_zone
    monkeypatch.setattr(kd60_monitor, "load_dynamic_state", lambda: {})
    monkeypatch.setattr(kd60_monitor, "save_dynamic_state", lambda s: None)
    calls: list[tuple[str, str, dict | None]] = []

    def fake_request(url, method="GET", body=None, timeout=10):
        calls.append((method, url, body))
        return {}

    monkeypatch.setattr(kd60_monitor, "request_json", fake_request)

    bootstrap = {
        "groups": [{"id": "g1", "name": "動態區", "items": [{"code": "WEAK1"}, {"code": "STRONG1"}]}],
        "pausedCodes": [],
    }
    golden_by_interval = {
        "60m": [{"code": "BULL_NEW"}, {"code": "DMI_BAD"}],
        "1d": [{"code": "WEAK1"}],
    }
    status_60m = {
        "WEAK1": {"kd_bearish": True, "dmi_ok": False, "dmi_bearish": False},
        "STRONG1": {"kd_bearish": False, "dmi_ok": True, "dmi_bearish": False},
        "BULL_NEW": {"kd_bearish": False, "dmi_ok": True, "dmi_bearish": False},
        "DMI_BAD": {"kd_bearish": False, "dmi_ok": False, "dmi_bearish": True},
    }

    kd60_monitor.sync_dynamic_zone(
        "http://127.0.0.1:8000",
        bootstrap,
        golden_by_interval,
        death_codes=set(),
        logger=logging.getLogger("test"),
        status_60m_by_code=status_60m,
    )

    deleted = [u for m, u, _ in calls if m == "DELETE"]
    posted_codes = [b.get("code") for m, _, b in calls if m == "POST" and isinstance(b, dict)]
    patched_orders = [b.get("codes") for m, _, b in calls if m == "PATCH" and isinstance(b, dict)]
    assert any("WEAK1" in u for u in deleted)
    assert not any("STRONG1" in u for u in deleted)
    assert [c for c in posted_codes if not c.startswith("/")] == ["BULL_NEW"]
    assert kd60_monitor.DIVIDER_GOLDEN in posted_codes
    assert patched_orders[-1][0] == kd60_monitor.DIVIDER_GOLDEN
    assert kd60_monitor.evaluate_60m_dmi_bullish([{"dmi_pdi": 20.0, "dmi_ndi": 20.5}]) == (False, True)
    assert kd60_monitor.evaluate_60m_dmi_bullish([{"dmi_pdi": 21.0, "dmi_ndi": 20.5}]) == (True, False)


def test_divider_command_excluded_from_subscriptions(tmp_path, monkeypatch):
    import asyncio
    from backend.app.repositories import db as repo_db
    from backend.app.services.watchlist_service import watchlist_service

    db_path = tmp_path / "div_test.db"
    monkeypatch.setattr(settings, "DB_PATH", db_path)

    async def _run():
        await repo_db.init_db()
        g1 = await repo_db.create_group("GroupA")
        g2 = await repo_db.create_group("GroupB")
        item1 = await watchlist_service.add_item(g1.id, "/ASIC")
        item2 = await watchlist_service.add_item(g2.id, "/ASIC")
        assert item1.code == "/ASIC" and item1.name == "ASIC" and item1.securityType == "DIVIDER"
        assert item2.code == "/ASIC" and item2.securityType == "DIVIDER"

        # Dividers must NOT appear in get_all_subscribed_codes()
        sub_codes = await repo_db.get_all_subscribed_codes()
        assert "/ASIC" not in sub_codes

        # Verify DELETE divider via REST endpoint
        client = TestClient(app)
        del_resp = client.delete(f"/api/v1/groups/{g1.id}/items/divider", params={"code": "/ASIC"})
        assert del_resp.status_code == 200
        g1_after = await repo_db.get_all_groups()
        g1_items = next(g.items for g in g1_after if g.id == g1.id)
        assert not any(it.code == "/ASIC" for it in g1_items)

    asyncio.run(_run())


def test_preopen_clear_dynamic_zone(tmp_path, monkeypatch):
    import asyncio
    import logging
    from backend.app.repositories import db as repo_db
    from backend.app.services.watchlist_service import watchlist_service

    db_path = tmp_path / "dyn_clear.db"
    monkeypatch.setattr(settings, "DB_PATH", db_path)

    async def _run():
        await repo_db.init_db()
        dyn = await repo_db.create_group("動態區")
        other = await repo_db.create_group("核心持股")
        await repo_db.add_item_to_group(dyn.id, "2330", "台積電", "TSE", "STOCK")
        await repo_db.add_item_to_group(other.id, "2330", "台積電", "TSE", "STOCK")

        cleared = await watchlist_service.clear_dynamic_zone_if_exists()
        assert cleared == 1
        groups = await repo_db.get_all_groups()
        dyn_after = next(g for g in groups if g.id == dyn.id)
        other_after = next(g for g in groups if g.id == other.id)
        assert len(dyn_after.items) == 0
        assert len(other_after.items) == 1  # Other groups untouched

    asyncio.run(_run())

    # Also verify kd60_monitor.clear_dynamic_zone
    saved_states = []
    calls = []
    monkeypatch.setattr(kd60_monitor, "save_dynamic_state", lambda s: saved_states.append(s))
    monkeypatch.setattr(kd60_monitor, "request_json", lambda url, method="GET", body=None, timeout=10: calls.append((method, url)) or {})

    kd60_monitor.clear_dynamic_zone(
        "http://127.0.0.1:8000",
        {"groups": [{"id": "g-dyn", "name": "動態區", "items": [{"code": "2330"}, {"code": "/ASIC"}]}]},
        "2026-12-04",
        logging.getLogger("test"),
    )
    assert len(calls) == 2 and all(m == "DELETE" for m, _ in calls)
    assert saved_states == [{"_cleared_date": "2026-12-04"}]


def test_kd60_oversold_golden_priority_and_dynamic_zone_dividers(monkeypatch):
    import logging

    # 1. Threshold classification
    assert kd60_monitor.classify_60m_oversold_golden(18.0, 19.5, 22.0, 20.5) == "oversold"
    assert kd60_monitor.classify_60m_oversold_golden(21.0, 23.0, 26.0, 24.5) == "near_oversold"
    assert kd60_monitor.classify_60m_oversold_golden(26.0, 28.0, 31.0, 29.0) is None
    assert kd60_monitor.classify_60m_oversold_golden(None, 18.0, 22.0, 19.0) is None

    # 2. High-priority Discord embed ordering & tags
    embeds = kd60_monitor.build_discord_embed_dicts(
        golden=[{"code": "2330", "name": "台積電", "bar_date": "12/17 10:00", "close": 1050, "prev_k": 40.0, "prev_d": 42.0, "curr_k": 45.0, "curr_d": 43.0}],
        death=[],
        total_scanned=50,
        scanned_at="2026-12-17 10:05:00",
        interval="60m",
        oversold_golden=[
            {"code": "2454", "name": "聯發科", "bar_date": "12/17 10:00", "close": 1300, "prev_k": 17.5, "prev_d": 19.0, "curr_k": 21.0, "curr_d": 19.8, "oversold_tier": "oversold"},
            {"code": "2317", "name": "鴻海", "bar_date": "12/17 10:00", "close": 210, "prev_k": 22.0, "prev_d": 24.0, "curr_k": 26.0, "curr_d": 24.8, "oversold_tier": "near_oversold"},
        ],
    )
    assert len(embeds) == 2
    assert "高優先" in embeds[0]["title"]
    assert "🔥[超賣]" in embeds[0]["description"]
    assert "⚡[近超賣]" in embeds[0]["description"]
    assert "黃金交叉" in embeds[1]["title"]

    # 3. Dynamic zone: oversold bypasses DMI filter & eviction, placed under /超賣+黃叉 above /黃叉
    state_box: dict[str, dict] = {
        "KEEP_OS": {"intervals": ["60m"], "last_ts": 100.0, "oversold": True},
    }
    monkeypatch.setattr(kd60_monitor, "load_dynamic_state", lambda: dict(state_box))

    def fake_save(s):
        state_box.clear()
        state_box.update(s)

    monkeypatch.setattr(kd60_monitor, "save_dynamic_state", fake_save)

    calls: list[tuple[str, str, dict | None]] = []

    def fake_request(url, method="GET", body=None, timeout=10):
        calls.append((method, url, body))
        return {}

    monkeypatch.setattr(kd60_monitor, "request_json", fake_request)

    bootstrap = {
        "groups": [{"id": "g1", "name": "動態區", "items": [{"code": "KEEP_OS"}]}],
        "pausedCodes": [],
    }
    golden_by_interval = {
        "60m": [
            {"code": "NEW_OS", "is_oversold_golden": True, "oversold_tier": "oversold"},
            {"code": "NORM_OK", "is_oversold_golden": False, "oversold_tier": None},
            {"code": "NORM_DMI_BAD", "is_oversold_golden": False, "oversold_tier": None},
        ],
        "1d": [],
    }
    status_60m = {
        # KEEP_OS & NEW_OS have bearish DMI (-DI > +DI) but must NOT be evicted/blocked
        "KEEP_OS": {"kd_bearish": False, "dmi_ok": False, "dmi_bearish": True},
        "NEW_OS": {"kd_bearish": False, "dmi_ok": False, "dmi_bearish": True},
        "NORM_OK": {"kd_bearish": False, "dmi_ok": True, "dmi_bearish": False},
        "NORM_DMI_BAD": {"kd_bearish": False, "dmi_ok": False, "dmi_bearish": True},
    }

    kd60_monitor.sync_dynamic_zone(
        "http://127.0.0.1:8000",
        bootstrap,
        golden_by_interval,
        death_codes=set(),
        logger=logging.getLogger("test"),
        status_60m_by_code=status_60m,
    )

    posted_codes = [b.get("code") for m, _, b in calls if m == "POST" and isinstance(b, dict)]
    patched_orders = [b.get("codes") for m, _, b in calls if m == "PATCH" and isinstance(b, dict)]
    assert "NEW_OS" in posted_codes
    assert "NORM_OK" in posted_codes
    assert "NORM_DMI_BAD" not in posted_codes
    assert kd60_monitor.DIVIDER_OVERSOLD_GOLDEN in posted_codes
    assert kd60_monitor.DIVIDER_GOLDEN in posted_codes
    assert patched_orders[-1] == [
        kd60_monitor.DIVIDER_OVERSOLD_GOLDEN,
        "NEW_OS",
        "KEEP_OS",
        kd60_monitor.DIVIDER_GOLDEN,
        "NORM_OK",
    ]

    # 4. Evict all oversold stocks on death cross -> /超賣+黃叉 divider must be removed
    calls.clear()
    bootstrap_after = {
        "groups": [
            {
                "id": "g1",
                "name": "動態區",
                "items": [
                    {"code": kd60_monitor.DIVIDER_OVERSOLD_GOLDEN, "securityType": "DIVIDER"},
                    {"code": "NEW_OS"},
                    {"code": "KEEP_OS"},
                    {"code": kd60_monitor.DIVIDER_GOLDEN, "securityType": "DIVIDER"},
                    {"code": "NORM_OK"},
                ],
            }
        ],
        "pausedCodes": [],
    }
    kd60_monitor.sync_dynamic_zone(
        "http://127.0.0.1:8000",
        bootstrap_after,
        {"60m": [], "1d": []},
        death_codes={"NEW_OS", "KEEP_OS"},
        logger=logging.getLogger("test"),
        status_60m_by_code={"NORM_OK": {"kd_bearish": False, "dmi_ok": True, "dmi_bearish": False}},
    )
    deleted_urls = [u for m, u, _ in calls if m == "DELETE"]
    assert any("NEW_OS" in u for u in deleted_urls)
    assert any("KEEP_OS" in u for u in deleted_urls)
    assert any("/items/divider?code=" in u for u in deleted_urls)
    assert not any("NORM_OK" in u for u in deleted_urls)


def test_kd60_monitor_bugfixes_sent_keys_1d_death_and_persistence(tmp_path, monkeypatch):
    import logging

    # 1. sent_keys persistence & cross-day auto-clear
    sk_path = tmp_path / "kd60_sent_keys.json"
    monkeypatch.setattr(kd60_monitor, "_sent_keys_path", lambda: sk_path)
    k1 = ("60m", "2330", "12/17 10:00", "oversold_golden")
    kd60_monitor.save_sent_keys("2026-12-17", {k1})
    assert kd60_monitor.load_sent_keys("2026-12-17") == {k1}
    assert kd60_monitor.load_sent_keys("2026-12-18") == set()

    # 2. scan_once:
    #    - DMI-blocked golden cross does NOT poison sent_keys; when DMI flips bullish next scan, it alerts!
    #    - 1d death cross does NOT pass into sync_dynamic_zone's death_codes (60m-only eviction)
    #    - Failed Discord send does NOT mark sent_keys
    monkeypatch.setattr(kd60_monitor, "load_dynamic_state", lambda: {"_cleared_date": datetime.now(TZ_TW).strftime("%Y-%m-%d")})
    monkeypatch.setattr(kd60_monitor, "save_dynamic_state", lambda s: None)
    monkeypatch.setattr(
        kd60_monitor,
        "fetch_json",
        lambda url, timeout=15: {
            "marketCalendar": {"tw": {"isTradingDay": True, "badgeType": "open"}},
            "groups": [{"id": "g1", "name": "動態區", "items": []}],
            "pausedCodes": [],
        },
    )

    sync_captured: list[set[str]] = []
    monkeypatch.setattr(
        kd60_monitor,
        "sync_dynamic_zone",
        lambda api_base, bootstrap, golden_by_interval, death_codes, logger, status_60m_by_code=None: sync_captured.append(set(death_codes)),
    )

    sent_batches: list[list[dict]] = []
    send_should_succeed = {"ok": True}

    def fake_send(embeds, logger=None):
        sent_batches.append(embeds)
        return send_should_succeed["ok"]

    monkeypatch.setattr(kd60_monitor, "send_discord_embeds", fake_send)

    dmi_state = {"ok": False}

    def fake_scan(api_base, bootstrap, logger, interval, today_prefix, require_today_prefixes=None):
        if interval == "60m":
            return {
                "total_scanned": 2,
                "golden": [
                    {
                        "code": "2330",
                        "name": "台積電",
                        "signal": "golden",
                        "bar_date": "12/17 10:00",
                        "close": 1000,
                        "prev_k": 40.0,
                        "prev_d": 42.0,
                        "curr_k": 45.0,
                        "curr_d": 43.0,
                        "oversold_tier": None,
                        "is_oversold_golden": False,
                    }
                ],
                "death": [],
                "status_by_code": {
                    "2330": {"kd_bearish": False, "dmi_ok": dmi_state["ok"], "dmi_bearish": not dmi_state["ok"]},
                },
                "scanned_at": "2026-12-17 10:05:00",
                "interval": "60m",
            }
        # 1d has death cross on 2330 — must NOT be passed to sync_dynamic_zone's death_codes
        return {
            "total_scanned": 2,
            "golden": [],
            "death": [
                {
                    "code": "2330",
                    "name": "台積電",
                    "signal": "death",
                    "bar_date": "2026-12-17",
                    "close": 1000,
                    "prev_k": 55.0,
                    "prev_d": 54.0,
                    "curr_k": 50.0,
                    "curr_d": 53.0,
                }
            ],
            "status_by_code": {},
            "scanned_at": "2026-12-17 10:05:00",
            "interval": "1d",
        }

    monkeypatch.setattr(kd60_monitor, "scan_kd_crosses", fake_scan)
    sent_keys: set[tuple[str, str, str, str]] = set()
    logger = logging.getLogger("test_bugfix")

    # Round 1: 60m DMI not bullish yet -> 60m golden skipped, NOT added to sent_keys; 1d death sent but NOT passed to sync_dynamic_zone
    kd60_monitor.scan_once("http://127.0.0.1:8000", logger, sent_keys, force=True)
    assert sync_captured[-1] == set()  # 1d death cross excluded from dynamic zone eviction!
    assert ("60m", "2330", "12/17 10:00", "golden") not in sent_keys

    # Round 2: 60m DMI flips bullish, but Discord send fails -> still NOT added to sent_keys
    dmi_state["ok"] = True
    send_should_succeed["ok"] = False
    sent_batches.clear()
    kd60_monitor.scan_once("http://127.0.0.1:8000", logger, sent_keys, force=True)
    assert len(sent_batches) == 1
    assert ("60m", "2330", "12/17 10:00", "golden") not in sent_keys

    # Round 3: Discord send succeeds -> retried and now recorded in sent_keys
    send_should_succeed["ok"] = True
    sent_batches.clear()
    kd60_monitor.scan_once("http://127.0.0.1:8000", logger, sent_keys, force=True)
    assert len(sent_batches) == 1
    assert ("60m", "2330", "12/17 10:00", "golden") in sent_keys


def test_kd60_monitor_edge_cases_stale_bar_kd_bearish_and_sent_keys_sync(tmp_path, monkeypatch):
    # 1. Stale yesterday 13:00 bar must NOT trigger when require_today_prefixes is set for today
    monkeypatch.setattr(
        kd60_monitor,
        "fetch_json",
        lambda url, timeout=30: {
            "name": "台積電",
            "kline": [
                {"date": "12/16 12:00", "close": 1000, "k": 18.0, "d": 19.0, "dmi_pdi": 22.0, "dmi_ndi": 18.0},
                {"date": "12/16 13:00", "close": 1010, "k": 21.0, "d": 19.5, "dmi_pdi": 23.0, "dmi_ndi": 17.0},
            ],
        },
    )
    res_stale, _ = kd60_monitor._analyze_stock_kd_and_state(
        "http://127.0.0.1:8000",
        "2330",
        "台積電",
        interval="60m",
        today_prefix=None,
        require_today_prefixes=("2026-12-17", "12/17"),
    )
    assert res_stale is None

    # Same bar allowed if it matches today
    res_today, _ = kd60_monitor._analyze_stock_kd_and_state(
        "http://127.0.0.1:8000",
        "2330",
        "台積電",
        interval="60m",
        today_prefix=None,
        require_today_prefixes=("2026-12-16", "12/16"),
    )
    assert res_today is not None and res_today["is_oversold_golden"] is True

    # 2. sync_sent_keys_for_today preserves same-day keys, clears on new day
    sk_path = tmp_path / "kd60_sent_keys.json"
    monkeypatch.setattr(kd60_monitor, "_sent_keys_path", lambda: sk_path)
    k_today = ("60m", "2330", "12/17 10:00", "oversold_golden")
    kd60_monitor.save_sent_keys("2026-12-17", {k_today})
    mem_keys = {k_today}
    kd60_monitor.sync_sent_keys_for_today("2026-12-17", mem_keys)
    assert mem_keys == {k_today}  # Same day: NOT wiped
    kd60_monitor.sync_sent_keys_for_today("2026-12-18", mem_keys)
    assert mem_keys == set()  # New day: cleared
