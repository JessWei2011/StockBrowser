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
