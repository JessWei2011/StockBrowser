"""US stock quote adapter (16h US day session: pre 04:00 -> regular 09:30 -> post 20:00 ET).

Completely decoupled from ShioajiAdapter (does not consume Shioaji's 96-symbol quota).
Uses Yahoo Finance REST (v8 chart / v1 search) for symbol validation & snapshots, and
yfinance.AsyncWebSocket for real-time streaming during US active hours (04:00-20:00 ET).
Outside 04:00-20:00 ET (Taiwan daytime / weekends), holds the latest post-market snapshot
with dataStatus="closed" without spinning WebSocket connections.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import requests

from backend.app.services.quote_store import quote_store

logger = logging.getLogger("us_quote_adapter")

ET_TZ = ZoneInfo("America/New_York")

# US equity/ETF ticker pattern: 1-5 uppercase letters, optional class suffix like BRK-B or BRK.B
_US_TICKER_RE = re.compile(r"^[A-Z]{1,5}([.-][A-Z]{1,2})?$")
# Exclude known TW futures/index prefixes that could accidentally match letters-only patterns
_NON_US_CODES = frozenset({"TSE", "OTC", "TXF", "MXF", "TMF", "NULL", "NONE", "NAN"})
_YAHOO_US_EXCHANGES = frozenset({
    "NMS", "NGM", "NCM", "NAS", "NASDAQ",
    "NYQ", "NYS", "NYSE",
    "PCX", "ASE", "AMEX", "BTS", "BATS", "ARCX", "CBOE", "OQX", "PNK",
})

# Keep User-Agent minimal: Yahoo edge WAF returns 429 when requests spoofs Chrome UA with non-Chrome TLS
_YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
}


def is_us_stock_code(code: str) -> bool:
    """Return True if code looks like a US stock/ETF ticker (and not TW numeric/divider/index)."""
    if not code:
        return False
    c = code.strip().upper()
    if not c or c.startswith("/") or c.startswith("^"):
        return False
    if c in _NON_US_CODES:
        return False
    # TW index codes (IX0001) or stock codes (2330, 0050, 00631L) start with digits or IX/MKT+digits
    if c[0].isdigit():
        return False
    return bool(_US_TICKER_RE.match(c))


def to_yahoo_us_symbol(code: str) -> str:
    """Convert display US ticker (e.g. BRK.B) to Yahoo Finance symbol format (BRK-B)."""
    return code.strip().upper().replace(".", "-")


def evaluate_us_day_session(now_dt: Optional[datetime] = None) -> tuple[str, str, bool]:
    """Evaluate 16h US day session (04:00-20:00 ET, Mon-Fri).

    Returns:
        (session_code, session_label, is_ws_active)
        session_code: "pre" | "regular" | "post" | "closed"
    """
    now_utc = now_dt.astimezone(timezone.utc) if now_dt else datetime.now(timezone.utc)
    dt_et = now_utc.astimezone(ET_TZ)
    wd = dt_et.weekday()  # 0=Mon .. 6=Sun
    if wd >= 5:
        return "closed", "休市", False

    mins = dt_et.hour * 60 + dt_et.minute
    if 4 * 60 <= mins < 9 * 60 + 30:
        return "pre", "盤前", True
    if 9 * 60 + 30 <= mins < 16 * 60:
        return "regular", "盤中", True
    if 16 * 60 <= mins < 20 * 60:
        return "post", "盤後", True
    return "closed", "休市", False


def _safe_pos_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if f != f or f <= 0:  # NaN or <= 0
            return None
        return round(f, 4)
    except Exception:
        return None


def _safe_float_allow_zero(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if f != f:
            return None
        return f
    except Exception:
        return None


def _safe_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    try:
        iv = int(float(val))
        return iv if iv >= 0 else None
    except Exception:
        return None


class USQuoteAdapter:
    """Manages US stock validation, search, snapshots, and 16h WebSocket streaming."""

    def __init__(self) -> None:
        self._subscribed_codes: set[str] = set()
        self._yahoo_to_code: dict[str, str] = {}
        self._names_cache: dict[str, str] = {}
        self._sec_type_cache: dict[str, str] = {}
        self._search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._lookup_cache: dict[str, tuple[float, Optional[dict[str, Any]]]] = {}
        self._snapshot_fetched_at: dict[str, float] = {}

        self._running: bool = False
        self._connected: bool = False
        self._last_quote_time: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._wakeup_event: Optional[asyncio.Event] = None
        self._ws_client: Any = None
        self._ws_subscribed_syms: set[str] = set()
        self._last_session_code: Optional[str] = None

    @property
    def subscribed_codes(self) -> set[str]:
        return set(self._subscribed_codes)

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def last_quote_time(self) -> Optional[str]:
        return self._last_quote_time

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._wakeup_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="us_quote_adapter_loop")
        logger.info("USQuoteAdapter started (16h US day session mode).")

    async def stop(self) -> None:
        self._running = False
        if self._wakeup_event:
            self._wakeup_event.set()
        if self._ws_client is not None:
            try:
                await self._ws_client.close()
            except Exception:
                pass
            self._ws_client = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._connected = False
        logger.info("USQuoteAdapter stopped.")

    def _signal_wakeup(self) -> None:
        if self._wakeup_event is not None:
            self._wakeup_event.set()

    # ------------------------------------------------------------------
    # Search & Validation (synchronous helpers called via asyncio.to_thread)
    # ------------------------------------------------------------------

    def search_instruments(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Search US stocks & ETFs via Yahoo Finance search API with 60s cache."""
        q = (query or "").strip()
        if not q or len(q) < 1:
            return []
        cache_key = q.upper()
        now_ts = time.time()
        cached = self._search_cache.get(cache_key)
        if cached and (now_ts - cached[0] < 60.0):
            return cached[1][:limit]

        results: list[dict[str, Any]] = []
        http_ok = False
        try:
            resp = requests.get(
                "https://query1.finance.yahoo.com/v1/finance/search",
                params={"q": q, "quotesCount": max(limit * 2, 12), "newsCount": 0},
                headers=_YAHOO_HEADERS,
                timeout=4.0,
            )
            if resp.status_code == 200:
                http_ok = True
                quotes = resp.json().get("quotes") or []
                seen: set[str] = set()
                for item in quotes:
                    sym = str(item.get("symbol") or "").strip().upper()
                    qtype = str(item.get("quoteType") or "").upper()
                    exch = str(item.get("exchange") or "").upper()
                    if qtype not in ("EQUITY", "ETF"):
                        continue
                    if not is_us_stock_code(sym):
                        continue
                    if exch and exch not in _YAHOO_US_EXCHANGES:
                        continue
                    if sym in seen:
                        continue
                    seen.add(sym)
                    name = str(item.get("shortname") or item.get("longname") or sym).strip()
                    sec_type = "ETF" if qtype == "ETF" else "STOCK"
                    results.append({
                        "code": sym,
                        "name": name,
                        "exchange": "US",
                        "securityType": sec_type,
                        "reference": None,
                    })
                    if len(results) >= limit:
                        break
            else:
                logger.warning(f"Yahoo US search returned HTTP {resp.status_code} for '{q}'")
        except Exception as e:
            logger.debug(f"Yahoo US search failed for '{q}': {e}")

        # Fallback: if query itself is a valid US ticker and not in search results, verify directly via v8 chart meta
        upper_q = q.upper()
        if is_us_stock_code(upper_q) and not any(r["code"] == upper_q for r in results):
            direct = self.lookup_instrument(upper_q)
            if direct:
                results.insert(0, {
                    "code": direct["code"],
                    "name": direct["name"],
                    "exchange": "US",
                    "securityType": direct["securityType"],
                    "reference": None,
                })
                http_ok = True

        # Only cache successful responses (never poison cache on transient 429/network error)
        if http_ok or results:
            self._search_cache[cache_key] = (now_ts, results)
        return results[:limit]

    def lookup_instrument(self, code: str) -> Optional[dict[str, Any]]:
        """Validate a US stock/ETF ticker via Yahoo v8 chart meta and return metadata + snapshot."""
        norm = code.strip().upper()
        if not is_us_stock_code(norm):
            return None

        now_ts = time.time()
        cached = self._lookup_cache.get(norm)
        if cached and (now_ts - cached[0] < 300.0):
            return cached[1]

        sym = to_yahoo_us_symbol(norm)
        info = self._fetch_chart_meta(sym)
        if not info:
            self._lookup_cache[norm] = (now_ts, None)
            return None

        inst_type = str(info.get("instrumentType") or "").upper()
        if inst_type not in ("EQUITY", "ETF", ""):
            self._lookup_cache[norm] = (now_ts, None)
            return None

        name = str(info.get("shortName") or info.get("longName") or norm).strip()
        sec_type = "ETF" if inst_type == "ETF" else "STOCK"
        result = {
            "code": norm,
            "name": name,
            "exchange": "US",
            "securityType": sec_type,
            "meta": info,
        }
        self._names_cache[norm] = name
        self._sec_type_cache[norm] = sec_type
        self._lookup_cache[norm] = (now_ts, result)
        return result

    def _fetch_chart_meta(self, yahoo_sym: str) -> Optional[dict[str, Any]]:
        """Fetch Yahoo v8 chart meta (fast, <1s, includes fulldayPrice & regularMarketPrice)."""
        try:
            resp = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}",
                params={"range": "1d", "interval": "5m", "includePrePost": "true"},
                headers=_YAHOO_HEADERS,
                timeout=5.0,
            )
            if resp.status_code != 200:
                return None
            chart = resp.json().get("chart") or {}
            res_list = chart.get("result") or []
            if not res_list:
                return None
            meta = res_list[0].get("meta") or {}
            reg_price = _safe_pos_float(meta.get("regularMarketPrice"))
            full_price = _safe_pos_float(meta.get("fulldayPrice"))
            if reg_price is None and full_price is None:
                return None
            return meta
        except Exception as e:
            logger.debug(f"Yahoo v8 chart meta fetch failed for {yahoo_sym}: {e}")
            return None

    # ------------------------------------------------------------------
    # Subscription management
    # ------------------------------------------------------------------

    async def async_subscribe_codes(
        self,
        codes: set[str],
        meta_map: Optional[dict[str, dict[str, str]]] = None,
    ) -> None:
        normalized = {c.strip().upper() for c in codes if is_us_stock_code(c)}
        new_codes = normalized - self._subscribed_codes
        if not new_codes:
            return

        session_code, _, _ = evaluate_us_day_session()
        for c in sorted(new_codes):
            self._subscribed_codes.add(c)
            ysym = to_yahoo_us_symbol(c)
            self._yahoo_to_code[ysym] = c
            if meta_map and c in meta_map:
                if meta_map[c].get("name"):
                    self._names_cache[c] = meta_map[c]["name"]
                if meta_map[c].get("securityType"):
                    self._sec_type_cache[c] = meta_map[c]["securityType"]

            quote_store.init_or_get_quote(
                code=c,
                name=self._names_cache.get(c, c),
                exchange="US",
                security_type=self._sec_type_cache.get(c, "STOCK"),
            )

        logger.info(f"USQuoteAdapter subscribed {len(new_codes)} codes: {sorted(new_codes)} (session={session_code})")

        # Fetch initial snapshots asynchronously without blocking caller
        asyncio.create_task(self._refresh_snapshots_batch(sorted(new_codes)))
        await self._sync_live_ws_subscriptions()
        self._signal_wakeup()

    async def async_unsubscribe_codes(self, codes: set[str]) -> None:
        normalized = {c.strip().upper() for c in codes}
        to_remove = normalized & self._subscribed_codes
        if not to_remove:
            return

        for c in to_remove:
            self._subscribed_codes.discard(c)
            ysym = to_yahoo_us_symbol(c)
            self._yahoo_to_code.pop(ysym, None)
            self._snapshot_fetched_at.pop(c, None)
            quote_store.remove_quote(c)

        logger.info(f"USQuoteAdapter unsubscribed {len(to_remove)} codes: {sorted(to_remove)}")
        await self._sync_live_ws_subscriptions()
        self._signal_wakeup()

    async def refresh_all_snapshots(self) -> None:
        if not self._subscribed_codes:
            return
        await self._refresh_snapshots_batch(sorted(self._subscribed_codes))

    async def _refresh_snapshots_batch(self, codes: list[str]) -> None:
        if not codes:
            return
        sem = asyncio.Semaphore(6)

        async def _one(c: str) -> None:
            async with sem:
                sym = to_yahoo_us_symbol(c)
                meta = await asyncio.to_thread(self._fetch_chart_meta, sym)
                if meta:
                    self._apply_snapshot_meta(c, meta)
                    self._snapshot_fetched_at[c] = time.time()

        await asyncio.gather(*(_one(c) for c in codes), return_exceptions=True)

    def _apply_snapshot_meta(self, code: str, meta: dict[str, Any]) -> None:
        session_code, _, is_active = evaluate_us_day_session()
        name = str(meta.get("shortName") or meta.get("longName") or self._names_cache.get(code) or code).strip()
        inst_type = str(meta.get("instrumentType") or "").upper()
        sec_type = "ETF" if inst_type == "ETF" else self._sec_type_cache.get(code, "STOCK")
        self._names_cache[code] = name
        self._sec_type_cache[code] = sec_type

        reg_price = _safe_pos_float(meta.get("regularMarketPrice"))
        full_price = _safe_pos_float(meta.get("fulldayPrice"))
        prev_close_raw = _safe_pos_float(meta.get("chartPreviousClose")) or _safe_pos_float(meta.get("previousClose"))
        open_p = _safe_pos_float(meta.get("regularMarketOpen"))
        high_p = _safe_pos_float(meta.get("regularMarketDayHigh"))
        low_p = _safe_pos_float(meta.get("regularMarketDayLow"))
        vol = _safe_int(meta.get("regularMarketVolume"))

        # Align reference close & last price for 16h day session:
        # - During regular session (09:30-16:00 ET): baseline is previous trading day's regular close
        # - During pre/post/closed: baseline is the most recent regular session close (regularMarketPrice)
        if session_code == "regular":
            last_p = reg_price or full_price
            ref_close = prev_close_raw
            explicit_change = None
            explicit_pct = None
        else:
            if full_price is not None and reg_price is not None:
                last_p = full_price
                ref_close = reg_price
                explicit_change = _safe_float_allow_zero(meta.get("fulldayChange"))
                explicit_pct = _safe_float_allow_zero(meta.get("fulldayChangePercent"))
            else:
                last_p = reg_price or full_price
                ref_close = prev_close_raw
                explicit_change = None
                explicit_pct = None

        data_status = "live" if is_active else "closed"
        quote_store.update_quote(
            code=code,
            name=name,
            exchange="US",
            security_type=sec_type,
            last=round(last_p, 2) if last_p is not None else None,
            open_price=round(open_p, 2) if open_p is not None else None,
            high=round(high_p, 2) if high_p is not None else None,
            low=round(low_p, 2) if low_p is not None else None,
            total_volume=vol,
            previous_close=round(ref_close, 2) if ref_close is not None else None,
            change=round(explicit_change, 2) if explicit_change is not None else None,
            change_percent=round(explicit_pct, 2) if explicit_pct is not None else None,
            data_status=data_status,
            market_session=session_code,
        )

    # ------------------------------------------------------------------
    # 16h WebSocket loop
    # ------------------------------------------------------------------

    async def _sync_live_ws_subscriptions(self) -> None:
        ws = self._ws_client
        if ws is None:
            return
        wanted_syms = {to_yahoo_us_symbol(c) for c in self._subscribed_codes}
        to_add = wanted_syms - self._ws_subscribed_syms
        to_rem = self._ws_subscribed_syms - wanted_syms
        try:
            if to_add:
                await ws.subscribe(sorted(to_add))
                self._ws_subscribed_syms.update(to_add)
            if to_rem:
                await ws.unsubscribe(sorted(to_rem))
                self._ws_subscribed_syms.difference_update(to_rem)
        except Exception as e:
            logger.debug(f"Dynamic US WS subscription sync failed: {e}")

    def _handle_ws_message(self, msg: dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        ysym = str(msg.get("id") or "").strip().upper()
        code = self._yahoo_to_code.get(ysym)
        if not code or code not in self._subscribed_codes:
            return

        price = _safe_pos_float(msg.get("price"))
        if price is None:
            return

        session_code, _, _ = evaluate_us_day_session()
        # Yahoo protobuf market_hours: 0=PRE (often omitted), 1=REGULAR, 2=POST, 3=EXTENDED
        mh = msg.get("market_hours")
        if mh == 1:
            session_code = "regular"
        elif mh == 2:
            session_code = "post"
        elif mh == 0 and session_code != "regular":
            session_code = "pre"

        chg = _safe_float_allow_zero(msg.get("change"))
        pct = _safe_float_allow_zero(msg.get("change_percent"))
        ref_close: Optional[float] = None
        if chg is not None and (price - chg) > 0:
            ref_close = round(price - chg, 2)

        vol = _safe_int(msg.get("day_volume"))
        high_p = _safe_pos_float(msg.get("day_high"))
        low_p = _safe_pos_float(msg.get("day_low"))
        open_p = _safe_pos_float(msg.get("open_price"))

        ts_ms = msg.get("time")
        source_ts: Optional[str] = None
        if ts_ms is not None:
            try:
                source_ts = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc).isoformat()
            except Exception:
                source_ts = None

        self._last_quote_time = source_ts or datetime.now(timezone.utc).isoformat()

        quote_store.update_quote(
            code=code,
            exchange="US",
            last=round(price, 2),
            open_price=round(open_p, 2) if open_p is not None else None,
            high=round(high_p, 2) if high_p is not None else None,
            low=round(low_p, 2) if low_p is not None else None,
            total_volume=vol,
            previous_close=ref_close,
            change=round(chg, 2) if chg is not None else None,
            change_percent=round(pct, 2) if pct is not None else None,
            source_ts=source_ts,
            data_status="live",
            market_session=session_code,
        )

    def _mark_all_closed(self) -> None:
        for c in list(self._subscribed_codes):
            quote_store.update_quote(
                code=c,
                exchange="US",
                data_status="closed",
                market_session="closed",
            )

    async def _listen_ws(self, ws: Any) -> None:
        """Safely iterate incoming frames on a single WebSocket connection.

        Avoids yfinance.AsyncWebSocket.listen()'s `while True: async for msg in self._ws:`
        bug where a clean close (ConnectionClosedOK) causes websockets.__aiter__ to exit
        synchronously without yielding, spinning the event loop at 100% CPU forever.
        """
        raw_ws = getattr(ws, "_ws", None)
        if raw_ws is None:
            return
        async for raw_msg in raw_ws:
            if not self._running:
                break
            try:
                payload = json.loads(raw_msg)
                encoded = payload.get("message", "")
                if not encoded:
                    continue
                decoded = ws._decode_message(encoded)
                if isinstance(decoded, dict):
                    self._handle_ws_message(decoded)
            except Exception as e:
                logger.debug(f"US WS message decode/handle error: {e}")

    async def _run_loop(self) -> None:
        import yfinance as yf

        backoff = 2.0
        while self._running:
            try:
                session_code, _, is_active = evaluate_us_day_session()

                # Detect session boundary transitions (e.g. closed->pre, pre->regular, regular->post)
                if self._last_session_code != session_code:
                    prev_s = self._last_session_code
                    self._last_session_code = session_code
                    if self._subscribed_codes and prev_s is not None:
                        logger.info(f"US session transition {prev_s} -> {session_code}; refreshing snapshots.")
                        await self._refresh_snapshots_batch(sorted(self._subscribed_codes))

                # Idle when no US symbols or outside 16h day session (20:00-04:00 ET / weekend)
                if not self._subscribed_codes or not is_active:
                    self._connected = False
                    if self._subscribed_codes and not is_active:
                        self._mark_all_closed()
                    if self._wakeup_event:
                        self._wakeup_event.clear()
                        try:
                            await asyncio.wait_for(self._wakeup_event.wait(), timeout=30.0)
                        except asyncio.TimeoutError:
                            pass
                    else:
                        await asyncio.sleep(30.0)
                    continue

                # Active 16h US day session with >= 1 subscribed symbol -> open WebSocket
                wanted_syms = sorted(to_yahoo_us_symbol(c) for c in self._subscribed_codes)
                logger.info(f"Connecting yfinance AsyncWebSocket for {len(wanted_syms)} US symbols (session={session_code})...")

                async with yf.AsyncWebSocket(verbose=False) as ws:
                    self._ws_client = ws
                    self._ws_subscribed_syms = set(wanted_syms)
                    self._connected = True
                    backoff = 2.0
                    await ws.subscribe(wanted_syms)

                    # Run listen concurrently with a periodic session-guard task
                    listen_task = asyncio.create_task(self._listen_ws(ws))
                    guard_task = asyncio.create_task(self._session_guard_loop(listen_task))
                    try:
                        await listen_task
                    except asyncio.CancelledError:
                        # Only exit _run_loop if adapter itself is stopping;
                        # guard_task cancelling listen_task should return to outer loop cleanly.
                        if not self._running:
                            raise
                    finally:
                        guard_task.cancel()
                        try:
                            await guard_task
                        except asyncio.CancelledError:
                            pass
                        if not listen_task.done():
                            listen_task.cancel()
                            try:
                                await listen_task
                            except asyncio.CancelledError:
                                pass
                        self._ws_client = None
                        self._ws_subscribed_syms.clear()
                        self._connected = False

                # If still active after a clean remote close, pause briefly before reconnecting
                _, _, still_active = evaluate_us_day_session()
                if self._running and still_active and self._subscribed_codes:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._connected = False
                self._ws_client = None
                self._ws_subscribed_syms.clear()
                logger.warning(f"USQuoteAdapter WS error: {e}; retrying in {backoff:.0f}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def _session_guard_loop(self, listen_task: asyncio.Task) -> None:
        """Periodically checks if session ended, symbols emptied, or session transitioned."""
        while self._running and not listen_task.done():
            await asyncio.sleep(15.0)
            session_code, _, is_active = evaluate_us_day_session()
            if not self._subscribed_codes or not is_active:
                logger.info(f"US WS stopping (active={is_active}, count={len(self._subscribed_codes)}).")
                listen_task.cancel()
                if self._ws_client is not None:
                    try:
                        await self._ws_client.close()
                    except Exception:
                        pass
                return
            if self._last_session_code != session_code:
                prev_s = self._last_session_code
                self._last_session_code = session_code
                logger.info(f"US session transitioned {prev_s} -> {session_code} during WS; refreshing snapshots.")
                asyncio.create_task(self._refresh_snapshots_batch(sorted(self._subscribed_codes)))


us_quote_adapter = USQuoteAdapter()
