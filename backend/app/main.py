import asyncio
import logging
import resource
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse
from backend.app.settings import settings
from backend.app.repositories.db import init_db
from backend.app.repositories.kline_db import init_kline_db, kline_db_writer
from backend.app.services.shioaji_adapter import shioaji_adapter
from backend.app.services.us_quote_adapter import us_quote_adapter
from backend.app.services.publisher import publisher
from backend.app.services.watchlist_service import watchlist_service
from backend.app.services.announcement_service import announcement_service
from backend.app.services.calendar_service import calendar_service
from backend.app.services.yahoo_market_service import yahoo_market_service
from backend.app.services.smart_order_service import smart_order_service
from backend.app.services.kline_backfill import kline_backfill
from backend.app.services.tsmc_spread_service import tsmc_spread_service
from backend.app.services.tse_est_volume_service import tse_est_volume_service
from backend.app.api.rest import router as rest_router
from backend.app.api.ws import router as ws_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("main")


def _raise_nofile_limit(target: int = 8192) -> None:
    """Raise soft RLIMIT_NOFILE above macOS launchd's default 256 to prevent SQLite/socket EMFILE."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft >= target:
            return
        max_allowed = hard if hard != resource.RLIM_INFINITY else target
        desired = min(target, max_allowed)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
        except (ValueError, OSError):
            # macOS sometimes rejects RLIM_INFINITY as hard limit; retry with finite hard cap
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, max(desired, 10240)))
        new_soft, new_hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        logger.info(f"Raised RLIMIT_NOFILE soft limit: {soft} -> {new_soft} (hard={new_hard})")
    except Exception as e:
        logger.warning(f"Could not raise RLIMIT_NOFILE: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _raise_nofile_limit(8192)
    logger.info("Starting StockBrowser application...")
    # 1. 初始化資料庫與 schema
    await init_db()
    init_kline_db()
    
    # 2. 啟動 Shioaji Adapter（台股）與 USQuoteAdapter（美股 16 小時日盤）
    loop = asyncio.get_running_loop()
    shioaji_adapter.start(loop)
    us_quote_adapter.start()
    
    # 3. 同步永豐持股至「財神簿」固定分頁
    await watchlist_service.sync_wealth_book()

    # 4. 同步資料庫內所有群組股票至 Shioaji 訂閱聯集
    await watchlist_service.sync_subscriptions()
    
    # 5. 啟動個股公告服務 (盤前 08:30 自動定時抓取與啟動預載)
    await announcement_service.start()

    # 5b. 啟動投資行事曆服務 (每週日 22:00 自動線上比對校正)
    await calendar_service.start()

    # 6. 啟動 1Hz 批次廣播
    await publisher.start()

    # 7. 啟動 Yahoo 大盤分時走勢同步服務
    await yahoo_market_service.start()

    # 8. 啟動智慧預約單即時盯盤引擎
    await smart_order_service.start()

    # 8b. 啟動 K 線背景補洞、整點校對與收盤歸檔排程
    await kline_backfill.start()

    # 8c. 啟動台積電期現價差監控服務 (日盤 08:45~13:35 自動訂閱 CDFR1，盤後自動退訂)
    await tsmc_spread_service.start()

    # 8d. 啟動大盤預估成交量服務 (背景維護 IX0001 近 20 日 5 分鐘量能佔比曲線)
    await tse_est_volume_service.start()

    # 9. 背景預熱所有自選股均線快取，加速首次 /api/v1/bootstrap 載入
    async def _prewarm_ma_cache():
        try:
            from backend.app.repositories import db as repo_db
            from backend.app.services.stock_chart_service import get_multiple_stocks_ma_summary
            groups = await repo_db.get_all_groups()
            all_codes = list({
                it.code for g in groups for it in g.items
                if it.securityType != "DIVIDER" and not it.code.startswith("/")
            })
            if all_codes:
                await asyncio.to_thread(get_multiple_stocks_ma_summary, all_codes)
                logger.info(f"Pre-warmed MA summary cache for {len(all_codes)} stocks.")
        except Exception as e:
            logger.warning(f"Failed to pre-warm MA summary cache: {e}")

    asyncio.create_task(_prewarm_ma_cache())
    
    logger.info("StockBrowser backend initialized and running.")
    yield
    
    logger.info("Shutting down StockBrowser application...")
    await tse_est_volume_service.stop()
    await tsmc_spread_service.stop()
    await kline_backfill.stop()
    await smart_order_service.stop()
    await yahoo_market_service.stop()
    await publisher.stop()
    await calendar_service.stop()
    await announcement_service.stop()
    await us_quote_adapter.stop()
    shioaji_adapter.stop()
    kline_db_writer.stop()
    logger.info("StockBrowser shutdown complete.")

app = FastAPI(title="StockBrowser", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(rest_router)
app.include_router(ws_router)

# 前端靜態資源掛載 (如果已編譯)
FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        file_path = FRONTEND_DIST / full_path
        if file_path.exists() and file_path.is_file():
            return FileResponse(file_path)
        response = FileResponse(FRONTEND_DIST / "index.html")
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host=settings.HOST, port=settings.PORT, reload=False)
