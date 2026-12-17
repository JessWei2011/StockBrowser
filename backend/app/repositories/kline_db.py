"""SQLite WAL cold-storage repository for K-line (1D & 60m) history."""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from backend.app.settings import settings

logger = logging.getLogger(__name__)

SOURCE_RANK_MAP: dict[str, int] = {
    "shioaji_kbars": 4,
    "shioaji_live": 3,
    "twse_tpex": 2,
    "yahoo_raw": 1,
}

VALID_60M_HOURS: frozenset[str] = frozenset({"09:00", "10:00", "11:00", "12:00", "13:00"})

DAILY_RETENTION_LIMIT = 500
M60_RETENTION_LIMIT = 450

_TSE_ALIASES: frozenset[str] = frozenset({"IX0001", "TSE", "^TWII", "MKT01"})
_OTC_ALIASES: frozenset[str] = frozenset({"IX0043", "OTC", "^TWOII", "MKT02"})


def canonicalize_kline_code(code: str) -> str:
    """Normalize index aliases to canonical kline_db keys (IX0001 / IX0043)."""
    cleaned = (code or "").strip().upper()
    if cleaned in _TSE_ALIASES:
        return "IX0001"
    if cleaned in _OTC_ALIASES:
        return "IX0043"
    return cleaned


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_kline_db_connection(db_path: Optional[Path] = None):
    """Open a SQLite connection to KLINE_DB_PATH with per-connection PRAGMAs.

    Never uses `?mode=ro` URI to avoid readonly-db errors when `-shm` is absent.
    """
    target_path = Path(db_path) if db_path is not None else Path(settings.KLINE_DB_PATH)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target_path), timeout=10.0, check_same_thread=False)
    try:
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        conn.close()


def init_kline_db(db_path: Optional[Path] = None) -> None:
    """Initialize WAL mode and create K-line tables & indexes if missing."""
    with get_kline_db_connection(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS hist_daily (
                code TEXT NOT NULL,
                bar_date TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                source TEXT NOT NULL,
                source_rank INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (code, bar_date)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_daily_code_date
                ON hist_daily(code, bar_date DESC);

            CREATE TABLE IF NOT EXISTS hist_60m (
                code TEXT NOT NULL,
                bar_ts TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                source TEXT NOT NULL,
                source_rank INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (code, bar_ts)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_60m_code_ts
                ON hist_60m(code, bar_ts DESC);

            CREATE TABLE IF NOT EXISTS kline_sync_meta (
                code TEXT PRIMARY KEY,
                daily_min_date TEXT,
                daily_max_date TEXT,
                m60_max_ts TEXT,
                status TEXT NOT NULL,
                negative_cache_until TEXT,
                last_error TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS kline_archive_meta (
                trade_date TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                symbol_count INTEGER NOT NULL,
                archived_at TEXT NOT NULL
            );
            """
        )
        conn.commit()


def _resolve_source_rank(source: str) -> int:
    if source not in SOURCE_RANK_MAP:
        raise ValueError(f"Unknown kline source: {source!r}")
    return SOURCE_RANK_MAP[source]


def upsert_daily_bars(
    code: str,
    bars: Iterable[dict[str, Any]],
    source: str,
    *,
    retention_limit: int = DAILY_RETENTION_LIMIT,
    db_path: Optional[Path] = None,
) -> int:
    """Upsert 1D bars with source_rank precedence and trim to latest retention_limit rows."""
    canon_code = canonicalize_kline_code(code)
    rank = _resolve_source_rank(source)
    now = _now_iso()

    rows: list[tuple[Any, ...]] = []
    for bar in bars:
        bar_date = str(bar.get("bar_date") or bar.get("date") or "").strip()
        if len(bar_date) != 10 or bar_date[4] != "-" or bar_date[7] != "-":
            continue
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        v = float(bar.get("volume", 0.0))
        if c <= 0 or (source == "yahoo_raw" and v <= 0):
            continue
        rows.append((canon_code, bar_date, o, h, l, c, max(0.0, v), source, rank, now))

    if not rows:
        return 0

    with get_kline_db_connection(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO hist_daily (
                code, bar_date, open, high, low, close, volume, source, source_rank, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code, bar_date) DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low = excluded.low,
                close = excluded.close,
                volume = excluded.volume,
                source = excluded.source,
                source_rank = excluded.source_rank,
                updated_at = excluded.updated_at
            WHERE excluded.source_rank >= hist_daily.source_rank;
            """,
            rows,
        )
        if retention_limit > 0:
            conn.execute(
                """
                DELETE FROM hist_daily
                WHERE code = ?
                  AND bar_date NOT IN (
                      SELECT bar_date FROM hist_daily
                      WHERE code = ?
                      ORDER BY bar_date DESC
                      LIMIT ?
                  );
                """,
                (canon_code, canon_code, retention_limit),
            )
        conn.commit()
    return len(rows)


def upsert_60m_bars(
    code: str,
    bars: Iterable[dict[str, Any]],
    source: str,
    *,
    retention_limit: int = M60_RETENTION_LIMIT,
    db_path: Optional[Path] = None,
) -> int:
    """Upsert 60m bars with source_rank precedence and trim to latest retention_limit rows."""
    canon_code = canonicalize_kline_code(code)
    rank = _resolve_source_rank(source)
    now = _now_iso()

    rows: list[tuple[Any, ...]] = []
    for bar in bars:
        bar_ts = str(bar.get("bar_ts") or bar.get("date") or "").strip()
        if len(bar_ts) != 16 or bar_ts[10] != " ":
            continue
        if bar_ts[11:16] not in VALID_60M_HOURS:
            continue
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        v = float(bar.get("volume", 0.0))
        if c <= 0 or (source == "yahoo_raw" and v <= 0):
            continue
        rows.append((canon_code, bar_ts, o, h, l, c, max(0.0, v), source, rank, now))

    if not rows:
        return 0

    with get_kline_db_connection(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO hist_60m (
                code, bar_ts, open, high, low, close, volume, source, source_rank, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code, bar_ts) DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low = excluded.low,
                close = excluded.close,
                volume = excluded.volume,
                source = excluded.source,
                source_rank = excluded.source_rank,
                updated_at = excluded.updated_at
            WHERE excluded.source_rank >= hist_60m.source_rank;
            """,
            rows,
        )
        if retention_limit > 0:
            conn.execute(
                """
                DELETE FROM hist_60m
                WHERE code = ?
                  AND bar_ts NOT IN (
                      SELECT bar_ts FROM hist_60m
                      WHERE code = ?
                      ORDER BY bar_ts DESC
                      LIMIT ?
                  );
                """,
                (canon_code, canon_code, retention_limit),
            )
        conn.commit()
    return len(rows)


def get_daily_bars(
    code: str,
    limit: int = DAILY_RETENTION_LIMIT,
    db_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Return 1D bars sorted ascending by bar_date."""
    canon_code = canonicalize_kline_code(code)
    with get_kline_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT bar_date, open, high, low, close, volume, source, source_rank, updated_at
            FROM (
                SELECT bar_date, open, high, low, close, volume, source, source_rank, updated_at
                FROM hist_daily
                WHERE code = ?
                ORDER BY bar_date DESC
                LIMIT ?
            )
            ORDER BY bar_date ASC;
            """,
            (canon_code, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def get_daily_bars_batch(
    codes: Iterable[str],
    limit_per_code: int = 70,
    db_path: Optional[Path] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Batch-fetch latest 1D bars for multiple symbols using a single SQLite connection."""
    canon_codes = list(dict.fromkeys(canonicalize_kline_code(c) for c in codes if c))
    if not canon_codes:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    with get_kline_db_connection(db_path) as conn:
        sql = """
            SELECT bar_date, close
            FROM hist_daily
            WHERE code = ?
            ORDER BY bar_date DESC
            LIMIT ?;
        """
        for canon in canon_codes:
            rows = conn.execute(sql, (canon, limit_per_code)).fetchall()
            if rows:
                # Reverse to ascending by bar_date
                result[canon] = [{"bar_date": r["bar_date"], "close": float(r["close"])} for r in reversed(rows)]
    return result


def get_60m_bars(
    code: str,
    limit: int = M60_RETENTION_LIMIT,
    db_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Return 60m bars sorted ascending by bar_ts."""
    canon_code = canonicalize_kline_code(code)
    with get_kline_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT bar_ts, open, high, low, close, volume, source, source_rank, updated_at
            FROM (
                SELECT bar_ts, open, high, low, close, volume, source, source_rank, updated_at
                FROM hist_60m
                WHERE code = ?
                ORDER BY bar_ts DESC
                LIMIT ?
            )
            ORDER BY bar_ts ASC;
            """,
            (canon_code, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_sync_meta(
    code: str,
    status: str,
    *,
    daily_min_date: Optional[str] = None,
    daily_max_date: Optional[str] = None,
    m60_max_ts: Optional[str] = None,
    negative_cache_until: Optional[str] = None,
    last_error: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> None:
    canon_code = canonicalize_kline_code(code)
    now = _now_iso()
    with get_kline_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO kline_sync_meta (
                code, daily_min_date, daily_max_date, m60_max_ts,
                status, negative_cache_until, last_error, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                daily_min_date = CASE
                    WHEN excluded.daily_min_date IS NULL THEN kline_sync_meta.daily_min_date
                    WHEN kline_sync_meta.daily_min_date IS NULL THEN excluded.daily_min_date
                    WHEN excluded.daily_min_date < kline_sync_meta.daily_min_date THEN excluded.daily_min_date
                    ELSE kline_sync_meta.daily_min_date
                END,
                daily_max_date = CASE
                    WHEN excluded.daily_max_date IS NULL THEN kline_sync_meta.daily_max_date
                    WHEN kline_sync_meta.daily_max_date IS NULL THEN excluded.daily_max_date
                    WHEN excluded.daily_max_date > kline_sync_meta.daily_max_date THEN excluded.daily_max_date
                    ELSE kline_sync_meta.daily_max_date
                END,
                m60_max_ts = CASE
                    WHEN excluded.m60_max_ts IS NULL THEN kline_sync_meta.m60_max_ts
                    WHEN kline_sync_meta.m60_max_ts IS NULL THEN excluded.m60_max_ts
                    WHEN excluded.m60_max_ts > kline_sync_meta.m60_max_ts THEN excluded.m60_max_ts
                    ELSE kline_sync_meta.m60_max_ts
                END,
                status = excluded.status,
                negative_cache_until = excluded.negative_cache_until,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at;
            """,
            (canon_code, daily_min_date, daily_max_date, m60_max_ts, status, negative_cache_until, last_error, now),
        )
        conn.commit()


def get_sync_meta(code: str, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    canon_code = canonicalize_kline_code(code)
    with get_kline_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM kline_sync_meta WHERE code = ?;",
            (canon_code,),
        ).fetchone()
    return dict(row) if row else None


def upsert_archive_meta(
    trade_date: str,
    status: str,
    symbol_count: int,
    db_path: Optional[Path] = None,
) -> None:
    now = _now_iso()
    with get_kline_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO kline_archive_meta (trade_date, status, symbol_count, archived_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET
                status = excluded.status,
                symbol_count = excluded.symbol_count,
                archived_at = excluded.archived_at;
            """,
            (trade_date, status, symbol_count, now),
        )
        conn.commit()


def get_last_archived_date(db_path: Optional[Path] = None) -> Optional[str]:
    with get_kline_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT trade_date FROM kline_archive_meta ORDER BY trade_date DESC LIMIT 1;"
        ).fetchone()
    return str(row["trade_date"]) if row else None


class KlineDbWriteQueue:
    """Single serialized writer queue for all SQLite writes to kline_history.db."""

    def __init__(self) -> None:
        self._queue: queue.Queue[Optional[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any], Future[Any]]]] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._worker_loop,
                    name="kline-db-writer",
                    daemon=True,
                )
                self._thread.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            fn, args, kwargs, fut = item
            try:
                res = fn(*args, **kwargs)
                if not fut.done():
                    fut.set_result(res)
            except Exception as exc:
                logger.warning(f"KlineDbWriteQueue task error: {exc}", exc_info=True)
                if not fut.done():
                    fut.set_exception(exc)
            finally:
                self._queue.task_done()

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        self._ensure_started()
        fut: Future[Any] = Future()
        self._queue.put((fn, args, kwargs, fut))
        return fut

    def flush(self, timeout: float = 10.0) -> None:
        """Wait until all currently queued write tasks complete."""
        sentinel = self.submit(lambda: None)
        sentinel.result(timeout=timeout)

    def stop(self, timeout: float = 10.0) -> None:
        with self._lock:
            t = self._thread
        if t and t.is_alive():
            self._queue.put(None)
            t.join(timeout=timeout)


kline_db_writer = KlineDbWriteQueue()
