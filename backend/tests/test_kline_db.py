import concurrent.futures
from pathlib import Path

from backend.app.repositories.kline_db import (
    KlineDbWriteQueue,
    canonicalize_kline_code,
    get_60m_bars,
    get_daily_bars,
    get_kline_db_connection,
    get_last_archived_date,
    get_sync_meta,
    init_kline_db,
    upsert_60m_bars,
    upsert_archive_meta,
    upsert_daily_bars,
    upsert_sync_meta,
)
from backend.app.settings import settings


def test_canonicalize_kline_code():
    assert canonicalize_kline_code("MKT01") == "IX0001"
    assert canonicalize_kline_code("tse") == "IX0001"
    assert canonicalize_kline_code("^TWII") == "IX0001"
    assert canonicalize_kline_code("IX0001") == "IX0001"
    assert canonicalize_kline_code("MKT02") == "IX0043"
    assert canonicalize_kline_code("OTC") == "IX0043"
    assert canonicalize_kline_code("^TWOII") == "IX0043"
    assert canonicalize_kline_code(" 2330 ") == "2330"


def test_source_rank_precedence_and_yahoo_filter(tmp_path, monkeypatch):
    db_path = tmp_path / "kline_test.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_path)
    init_kline_db()

    # 1. Yahoo raw (rank=1) skips volume<=0 holiday bar, inserts valid bar
    written = upsert_daily_bars(
        "2330",
        [
            {"bar_date": "2025-12-31", "open": 1000, "high": 1010, "low": 995, "close": 1005, "volume": 12345},
            {"bar_date": "2026-01-01", "open": 1005, "high": 1005, "low": 1005, "close": 1005, "volume": 0},
        ],
        source="yahoo_raw",
    )
    assert written == 1

    # 2. shioaji_kbars (rank=4) overwrites yahoo_raw (rank=1)
    upsert_daily_bars(
        "2330",
        [{"bar_date": "2025-12-31", "open": 1001, "high": 1012, "low": 996, "close": 1008, "volume": 12400}],
        source="shioaji_kbars",
    )
    bars = get_daily_bars("2330")
    assert len(bars) == 1
    assert bars[0]["close"] == 1008.0
    assert bars[0]["source"] == "shioaji_kbars"

    # 3. 13:45 archive shioaji_live (rank=3) must NOT overwrite 13:38 shioaji_kbars (rank=4)
    upsert_daily_bars(
        "2330",
        [{"bar_date": "2025-12-31", "open": 999, "high": 999, "low": 999, "close": 999, "volume": 1}],
        source="shioaji_live",
    )
    bars_after = get_daily_bars("2330")
    assert bars_after[0]["close"] == 1008.0
    assert bars_after[0]["source"] == "shioaji_kbars"


def test_retention_trimming_daily_500_and_60m_450(tmp_path, monkeypatch):
    db_path = tmp_path / "kline_trim.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_path)
    init_kline_db()

    # Insert 520 daily bars across 2 years
    daily_bars = []
    for idx in range(520):
        year = 2025 + (idx // 360)
        day_of_year = (idx % 360)
        month = (day_of_year // 30) + 1
        day = (day_of_year % 28) + 1
        daily_bars.append(
            {
                "bar_date": f"{year:04d}-{month:02d}-{day:02d}",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 100.0,
            }
        )
    # Deduplicate dates to ensure >500 unique dates
    unique_daily = []
    seen_d = set()
    from datetime import date, timedelta
    base_d = date(2024, 1, 1)
    for i in range(520):
        d_str = (base_d + timedelta(days=i)).strftime("%Y-%m-%d")
        seen_d.add(d_str)
        unique_daily.append(
            {"bar_date": d_str, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 100.0}
        )

    upsert_daily_bars("0050", unique_daily, source="shioaji_kbars")
    got_daily = get_daily_bars("0050", limit=600)
    assert len(got_daily) == 500
    assert got_daily[0]["bar_date"] == unique_daily[20]["bar_date"]
    assert got_daily[-1]["bar_date"] == unique_daily[-1]["bar_date"]

    # Insert 470 60m bars; ensure invalid 14:00 bar is rejected and trimmed to 450
    m60_bars = []
    for i in range(100):
        d_str = (base_d + timedelta(days=i)).strftime("%Y-%m-%d")
        for h in ("09:00", "10:00", "11:00", "12:00", "13:00"):
            m60_bars.append({"bar_ts": f"{d_str} {h}", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 50})
    m60_bars.append({"bar_ts": "2026-01-05 14:00", "open": 10, "high": 10, "low": 10, "close": 10, "volume": 5})

    upsert_60m_bars("MKT01", m60_bars, source="shioaji_kbars")
    got_60m = get_60m_bars("IX0001", limit=600)
    assert len(got_60m) == 450
    assert all(not b["bar_ts"].endswith("14:00") for b in got_60m)


def test_per_connection_pragmas_and_serialized_write_queue(tmp_path, monkeypatch):
    db_path = tmp_path / "kline_wal.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_path)
    init_kline_db()

    with get_kline_db_connection() as conn:
        busy = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        sync_mode = conn.execute("PRAGMA synchronous;").fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert busy == 5000
        assert sync_mode == 1  # NORMAL == 1
        assert str(journal).lower() == "wal"

    writer = KlineDbWriteQueue()
    try:
        futs = []
        for i in range(20):
            futs.append(
                writer.submit(
                    upsert_daily_bars,
                    "2330",
                    [{"bar_date": f"2026-02-{(i % 28) + 1:02d}", "open": 10, "high": 11, "low": 9, "close": 10 + i, "volume": 100}],
                    "shioaji_kbars",
                )
            )
        # Concurrent readers while writer is active
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            read_futs = [pool.submit(get_daily_bars, "2330") for _ in range(10)]
            for rf in read_futs:
                assert isinstance(rf.result(timeout=5.0), list)
        for wf in futs:
            assert wf.result(timeout=5.0) == 1
    finally:
        writer.stop()

    upsert_sync_meta("TSE", "ready", daily_max_date="2026-02-20")
    meta = get_sync_meta("IX0001")
    assert meta is not None and meta["status"] == "ready"

    upsert_archive_meta("2026-02-20", "completed", 85)
    assert get_last_archived_date() == "2026-02-20"


def test_upsert_sync_meta_preserves_min_and_max_dates(tmp_path, monkeypatch):
    db_file = tmp_path / "kline_meta.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_file)
    init_kline_db()

    upsert_sync_meta(
        "2330",
        "ready",
        daily_min_date="2024-12-17",
        daily_max_date="2026-12-11",
        m60_max_ts="2026-12-11 13:00",
    )
    # 增量寫入僅含今日單日時，不可將 daily_min_date 覆寫成較晚的今日日期
    upsert_sync_meta(
        "2330",
        "ready",
        daily_min_date="2026-12-17",
        daily_max_date="2026-12-17",
        m60_max_ts="2026-12-17 13:00",
    )
    meta = get_sync_meta("2330")
    assert meta is not None
    assert meta["daily_min_date"] == "2024-12-17"
    assert meta["daily_max_date"] == "2026-12-17"
    assert meta["m60_max_ts"] == "2026-12-17 13:00"


def test_p3_incremental_backfill_days(tmp_path, monkeypatch):
    from datetime import date, datetime, timedelta, timezone
    from backend.app.services.kline_backfill import KlineBackfillService
    from backend.app.services import kline_backfill as kb_mod

    db_file = tmp_path / "kline_inc.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_file)
    monkeypatch.setattr(kb_mod, "is_tw_trading_day", lambda d: True)
    init_kline_db()

    svc = KlineBackfillService()
    tw_tz = timezone(timedelta(hours=8))
    now_tw = datetime(2026, 12, 17, 15, 30, tzinfo=tw_tz)

    # 1. 冷啟動無資料 -> 完整回補 730 天
    assert svc._compute_p3_backfill_days("2330", now_tw) == 730

    # 2. 已有 210 根日 K 與 70 根 60m K，最新日期停在 2026-12-11 -> 僅補缺口 6 + 1 = 7 天
    base_d = date(2026, 12, 11)
    daily_bars = [
        {
            "bar_date": (base_d - timedelta(days=i)).isoformat(),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
            "volume": 1000.0,
        }
        for i in range(210)
    ]
    m60_bars = [
        {
            "bar_ts": f"{(base_d - timedelta(days=i // 5)).isoformat()} {['09:00', '10:00', '11:00', '12:00', '13:00'][i % 5]}",
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
            "volume": 200.0,
        }
        for i in range(70)
    ]
    upsert_daily_bars("2330", daily_bars, "shioaji_kbars")
    upsert_60m_bars("2330", m60_bars, "shioaji_kbars")
    assert svc._compute_p3_backfill_days("2330", now_tw) == 7

    # 3. 補齊到 2026-12-17 13:00 後 -> 盤後應回傳 0（完全跳過、0 流量）
    upsert_daily_bars(
        "2330",
        [{"bar_date": "2026-12-17", "open": 100.0, "high": 102.0, "low": 100.0, "close": 101.5, "volume": 1200.0}],
        "shioaji_kbars",
    )
    upsert_60m_bars(
        "2330",
        [{"bar_ts": "2026-12-17 13:00", "open": 101.0, "high": 102.0, "low": 101.0, "close": 101.5, "volume": 300.0}],
        "shioaji_kbars",
    )
    assert svc._compute_p3_backfill_days("2330", now_tw) == 0

    # 4. 週末與盤前 (< 09:00) 若已有前一交易日資料，必須回傳 0（不誤判為缺資料）
    monkeypatch.setattr(kb_mod, "is_tw_trading_day", lambda d: d.weekday() < 5)
    sat_tw = datetime(2026, 12, 19, 10, 0, tzinfo=tw_tz)  # Saturday (last trading day: Fri 12/18)
    upsert_daily_bars(
        "2330",
        [{"bar_date": "2026-12-18", "open": 101.0, "high": 103.0, "low": 101.0, "close": 102.5, "volume": 1300.0}],
        "shioaji_kbars",
    )
    upsert_60m_bars(
        "2330",
        [{"bar_ts": "2026-12-18 13:00", "open": 102.0, "high": 103.0, "low": 102.0, "close": 102.5, "volume": 250.0}],
        "shioaji_kbars",
    )
    assert svc._compute_p3_backfill_days("2330", sat_tw) == 0
    mon_preopen = datetime(2026, 12, 21, 8, 30, tzinfo=tw_tz)  # Monday 08:30 before open
    assert svc._compute_p3_backfill_days("2330", mon_preopen) == 0

    # 5. 上市未滿 200 日的新股/新 ETF（已有 ready meta）：不可每次重啟都重抓 730 天
    upsert_daily_bars(
        "009816",
        [{"bar_date": "2026-12-18", "open": 15.0, "high": 15.2, "low": 14.9, "close": 15.1, "volume": 500.0}],
        "shioaji_kbars",
    )
    upsert_60m_bars(
        "009816",
        [{"bar_ts": "2026-12-18 13:00", "open": 15.0, "high": 15.2, "low": 15.0, "close": 15.1, "volume": 100.0}],
        "shioaji_kbars",
    )
    upsert_sync_meta("009816", "ready", daily_min_date="2026-11-01", daily_max_date="2026-12-18", m60_max_ts="2026-12-18 13:00")
    assert svc._compute_p3_backfill_days("009816", sat_tw) == 0


def test_health_metrics_prefers_real_shioaji_usage_and_resets_midnight(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from backend.app.services.kline_backfill import KlineBackfillService
    from backend.app.services import kline_backfill as kb_mod

    db_file = tmp_path / "kline_health.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_file)
    init_kline_db()

    svc = KlineBackfillService()
    tw_tz = timezone(timedelta(hours=8))

    # 模擬前一日已滿，隔日未呼叫 kbars 直接讀 get_health_metrics 應自動重置
    monkeypatch.setattr(kb_mod, "_now_tw", lambda: datetime(2026, 12, 17, 15, 0, tzinfo=tw_tz))
    monkeypatch.setattr(kb_mod.shioaji_adapter, "get_usage_status", lambda force=False: None)
    svc._mark_quota_exhausted()
    assert svc.get_health_metrics()["kbarsQuotaExhausted"] is True

    monkeypatch.setattr(kb_mod, "_now_tw", lambda: datetime(2026, 12, 18, 8, 45, tzinfo=tw_tz))
    m_next = svc.get_health_metrics()
    assert m_next["kbarsQuotaExhausted"] is False
    assert m_next["kbarsUsageSource"] == "local_estimate"

    # 若永豐 api.usage() 可用，應直接以永豐真實流量與 remaining_bytes 判定
    monkeypatch.setattr(
        kb_mod.shioaji_adapter,
        "get_usage_status",
        lambda force=False: {
            "bytes": 524288000,
            "limit_bytes": 524288000,
            "remaining_bytes": 0,
            "connections": 1,
            "source": "shioaji_api",
        },
    )
    m_real = svc.get_health_metrics()
    assert m_real["kbarsQuotaExhausted"] is True
    assert m_real["kbarsDailyBytes"] == 524288000
    assert m_real["kbarsUsageSource"] == "shioaji_api"


def test_p1_p2_persist_does_not_prematurely_mark_cold_symbol_ready(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from backend.app.services.kline_backfill import KlineBackfillService, _persist_bars_sync
    from backend.app.services import kline_backfill as kb_mod

    db_file = tmp_path / "kline_partial.db"
    monkeypatch.setattr(settings, "KLINE_DB_PATH", db_file)
    monkeypatch.setattr(kb_mod, "is_tw_trading_day", lambda d: True)
    init_kline_db()

    # 新冷股先被 P2 寫入今日單日資料 (preserve_non_ready=True) -> 應標記 partial 而非 ready
    _persist_bars_sync(
        "9999",
        [{"bar_date": "2026-12-17", "open": 50.0, "high": 51.0, "low": 49.5, "close": 50.5, "volume": 100.0}],
        [{"bar_ts": "2026-12-17 13:00", "open": 50.0, "high": 51.0, "low": 50.0, "close": 50.5, "volume": 20.0}],
        "shioaji_kbars",
        "partial",
        preserve_non_ready=True,
    )
    meta = get_sync_meta("9999")
    assert meta is not None and meta["status"] == "partial"

    # P3 計算時仍必須判定為需要完整 730 天回補
    svc = KlineBackfillService()
    now_tw = datetime(2026, 12, 17, 15, 30, tzinfo=timezone(timedelta(hours=8)))
    assert svc._compute_p3_backfill_days("9999", now_tw) == 730

    # 一旦 P3 完整標記 ready 後，後續 P2 寫入仍應維持 ready
    upsert_sync_meta("9999", "ready")
    _persist_bars_sync(
        "9999",
        [{"bar_date": "2026-12-17", "open": 50.0, "high": 51.0, "low": 49.5, "close": 50.8, "volume": 120.0}],
        [],
        "shioaji_kbars",
        "partial",
        preserve_non_ready=True,
    )
    meta2 = get_sync_meta("9999")
    assert meta2 is not None and meta2["status"] == "ready"
