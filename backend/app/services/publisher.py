import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional
from fastapi import WebSocket
from backend.app.services.quote_store import quote_store, now_iso
from backend.app.services.shioaji_adapter import shioaji_adapter, is_taiwan_market_open
from backend.app.services.market_calendar_service import is_chart_live_window
from backend.app.services.tsmc_spread_service import tsmc_spread_service
from backend.app.services.tse_est_volume_service import tse_est_volume_service

logger = logging.getLogger("publisher")

class BatchPublisher:
    def __init__(self):
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._running = False

    async def register(self, ws: WebSocket):
        async with self._lock:
            self._clients.add(ws)
            logger.info(f"WebSocket client connected. Total clients: {len(self._clients)}")

    async def unregister(self, ws: WebSocket):
        async with self._lock:
            self._clients.discard(ws)
            logger.info(f"WebSocket client disconnected. Total clients: {len(self._clients)}")

    async def broadcast(self, message: dict):
        async with self._lock:
            clients_snapshot = list(self._clients)
        if not clients_snapshot:
            return
        payload = json.dumps(message)

        async def send_to_client(ws: WebSocket):
            try:
                await asyncio.wait_for(ws.send_text(payload), timeout=2.0)
                return None
            except Exception as e:
                logger.debug(f"Failed to send to client: {e}")
                return ws

        dead_results = await asyncio.gather(*(send_to_client(ws) for ws in clients_snapshot))
        dead_clients = {ws for ws in dead_results if ws is not None}
        if dead_clients:
            async with self._lock:
                for dead in dead_clients:
                    self._clients.discard(dead)

    async def broadcast_watchlist_changed(self):
        version = quote_store.get_server_version()
        await self.broadcast({
            "type": "watchlist_changed",
            "serverVersion": version,
            "generatedAt": now_iso()
        })

    async def broadcast_order_deal(self, deal_data: dict):
        """廣播委託成交事件給所有 WebSocket 連線之客戶端（含 Tailscale 遠端電腦）"""
        version = quote_store.get_server_version()
        await self.broadcast({
            "type": "order_deal",
            "serverVersion": version,
            "generatedAt": now_iso(),
            "data": deal_data
        })

    async def broadcast_smart_order_triggered(self, alert_data: dict):
        """廣播智慧預約單達標警報給所有 WebSocket 連線之客戶端"""
        version = quote_store.get_server_version()
        await self.broadcast({
            "type": "smart_order_triggered",
            "serverVersion": version,
            "generatedAt": now_iso(),
            "data": alert_data
        })

    async def broadcast_kline_backfilled(self, code: str, intervals: Optional[list[str]] = None):
        """廣播 K 線背景補洞完成事件，通知前端自動刷新圖表與指標"""
        await self.broadcast({
            "type": "kline_backfilled",
            "code": code,
            "intervals": intervals or ["1d", "60m"],
            "generatedAt": now_iso(),
        })

    async def broadcast_fib_levels_updated(self, levels: list[dict]):
        """廣播費波納契點位更新事件給所有 WebSocket 連線之客戶端（跨裝置即時同步）"""
        await self.broadcast({
            "type": "fib_levels_updated",
            "levels": levels,
            "generatedAt": now_iso(),
        })

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self):
        logger.info("BatchPublisher 1Hz loop started.")
        while self._running:
            try:
                await asyncio.sleep(1.0)
                # 只有當有 WebSocket 客戶端連線時才取出並清空 dirty 報價，避免客戶端重連前遺失增量
                if not self._clients:
                    continue

                server_ver, dirty_quotes = quote_store.get_dirty_quotes()
                has_dirty_quotes = bool(dirty_quotes)
                has_dirty_indices = getattr(shioaji_adapter, "indices_dirty", False)
                has_dirty_tsmc = getattr(tsmc_spread_service, "dirty", False)
                self._heartbeat_counter = getattr(self, "_heartbeat_counter", 0) + 1
                should_send_heartbeat = (self._heartbeat_counter % 5 == 0)

                if has_dirty_quotes or has_dirty_indices or has_dirty_tsmc or should_send_heartbeat:
                    shioaji_adapter.indices_dirty = False
                    tsmc_spread_service.dirty = False
                    delta_msg = {
                        "type": "quote_delta",
                        "serverVersion": server_ver,
                        "generatedAt": now_iso(),
                        "quotes": [q.model_dump() for q in dirty_quotes] if dirty_quotes else [],
                        "marketIndices": tse_est_volume_service.enrich_market_indices(
                            shioaji_adapter.market_indices
                        ),
                        "tsmcSpread": tsmc_spread_service.get_state(),
                        "wealthSummary": shioaji_adapter.get_live_wealth_summary(),
                        "upstream": {
                            "connected": shioaji_adapter.is_connected,
                            "loggedIn": shioaji_adapter.is_logged_in,
                            "lastQuoteTime": shioaji_adapter.last_quote_time,
                            "subscribedCount": len(shioaji_adapter.subscribed_codes),
                            "maxAllowed": 96,
                            "isMarketOpen": is_taiwan_market_open(),
                            "isChartLiveWindow": is_chart_live_window(),
                        },
                    }
                    await self.broadcast(delta_msg)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in publisher loop: {e}", exc_info=True)

publisher = BatchPublisher()
