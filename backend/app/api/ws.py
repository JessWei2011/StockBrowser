import json
import logging
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from backend.app.services.publisher import publisher
from backend.app.services.quote_store import quote_store, now_iso

from backend.app.services.shioaji_adapter import shioaji_adapter, is_taiwan_market_open
from backend.app.services.market_calendar_service import is_chart_live_window
from backend.app.services.tsmc_spread_service import tsmc_spread_service
from backend.app.services.tse_est_volume_service import tse_est_volume_service

logger = logging.getLogger("ws")
router = APIRouter()

@router.websocket("/ws/quotes")
async def quotes_websocket(websocket: WebSocket):
    await websocket.accept()
    await publisher.register(websocket)
    
    # 建立連線後立即發送完整 snapshot
    server_ver, all_quotes = quote_store.get_all_quotes()
    snapshot_msg = {
        "type": "snapshot",
        "serverVersion": server_ver,
        "generatedAt": now_iso(),
        "quotes": [q.model_dump() for q in all_quotes.values()],
        "positions": shioaji_adapter.get_positions_detail(),
        "wealthSummary": shioaji_adapter.get_live_wealth_summary(),
        "marketIndices": tse_est_volume_service.enrich_market_indices(
            shioaji_adapter.market_indices
        ),
        "tsmcSpread": tsmc_spread_service.get_state(),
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
    await websocket.send_text(json.dumps(snapshot_msg))

    try:
        while True:
            # 等待客戶端心跳或訊息
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                if msg.get("type") == "ping":
                    await websocket.send_text(json.dumps({"type": "pong", "ts": now_iso()}))
            except Exception:
                pass
    except WebSocketDisconnect:
        logger.info("Client disconnected normally.")
    except Exception as e:
        logger.warning(f"WebSocket client error: {e}")
    finally:
        await publisher.unregister(websocket)
