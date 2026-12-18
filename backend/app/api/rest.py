import asyncio
import json
import logging
import os
import re
from typing import Optional
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Query
from backend.app.services.watchlist_service import watchlist_service
from backend.app.services.shioaji_adapter import shioaji_adapter
from backend.app.services.quote_store import quote_store
from backend.app.settings import settings
from backend.app.domain.models import (
    CreateGroupRequest,
    UpdateGroupRequest,
    AddItemRequest,
    ReorderItemsRequest,
    ReorderGroupsRequest,
    InstrumentSearchResult,
    PlaceOrderRequest,
    OrderItem,
    UpdateOrderRequest,
    AccountBalanceState,
    UpdateCapitalRequest,
    AdjustCapitalRequest,
    PocketLedgerEntry,
    PendingBuyOrderDetail,
    SettlementItem,
    SettlementTradeDetail,
    CalendarMonthResponse,
    SmartOrderCondition,
    CreateSmartOrderRequest,
)
import datetime
import uuid
from backend.app.repositories.db import (
    get_setting,
    set_setting,
    set_pocket_initial_capital,
    adjust_pocket_capital,
    sync_and_rollover_pocket_settlements,
    get_recorded_deals_by_date,
    now_iso,
    get_smart_orders,
    create_smart_order,
    cancel_smart_order,
    resume_smart_order,
    delete_smart_order,
)

logger = logging.getLogger("rest")
router = APIRouter(prefix="/api/v1")

@router.get("/health")
async def health_check():
    from backend.app.services.kline_backfill import kline_backfill
    server_ver = quote_store.get_server_version()
    metrics = await asyncio.to_thread(kline_backfill.get_health_metrics)
    return {
        "status": "ok",
        "serverVersion": server_ver,
        "shioaji": {
            "connected": shioaji_adapter.is_connected,
            "loggedIn": shioaji_adapter.is_logged_in,
            "lastQuoteTime": shioaji_adapter.last_quote_time,
            "subscribedCount": len(shioaji_adapter.subscribed_codes),
        },
        **metrics,
    }

@router.get("/bootstrap")
async def get_bootstrap():
    return await watchlist_service.get_bootstrap_data()

@router.get("/global-indices")
async def get_global_indices():
    """取得美股與亞股（日韓）國際指數行情與走勢數據"""
    from backend.app.services.yahoo_market_service import yahoo_market_service
    data = yahoo_market_service.get_global_indices()
    # 若快取尚無資料，即時抓取一次
    if not data.get("us") and not data.get("asia"):
        await yahoo_market_service.update_indices_once()
        data = yahoo_market_service.get_global_indices()
    return data

@router.get("/forex/usdtwd")
async def get_forex_usdtwd(force: bool = False):
    """取得美元對台幣 (USD/TWD) 即時匯率與當日分時走勢（鉅亨網 cnyes + Yahoo 雙重備援）"""
    from backend.app.services.forex_service import forex_service
    return await forex_service.get_usd_twd(force_refresh=force)

@router.post("/groups")
async def create_group(body: CreateGroupRequest):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Group name cannot be empty")
    group = await watchlist_service.create_group(body.name.strip())
    return group

@router.patch("/groups/order")
async def reorder_groups(body: ReorderGroupsRequest):
    await watchlist_service.reorder_groups(body.group_ids)
    return {"status": "ok"}

@router.patch("/groups/{group_id}")
async def update_group(group_id: str, body: UpdateGroupRequest):
    if group_id in ("g-vault", "g-wealth", "g-candidate"):
        raise HTTPException(status_code=400, detail="『財神金庫』、『財神簿』與『選手區』為系統固定分頁，無法更名或移動位置")
    await watchlist_service.update_group(group_id, body.name, body.position)
    return {"status": "ok"}

@router.delete("/groups/{group_id}")
async def delete_group(group_id: str):
    if group_id in ("g-vault", "g-wealth", "g-candidate"):
        raise HTTPException(status_code=400, detail="『財神金庫』、『財神簿』與『選手區』為系統固定分頁，無法刪除")
    await watchlist_service.delete_group(group_id)
    return {"status": "ok"}

@router.post("/active-group/{group_id}")
async def set_active_group(group_id: str):
    await watchlist_service.set_active_group(group_id)
    return {"status": "ok", "groupId": group_id}

@router.post("/active-order-stock/{code}")
async def set_active_order_stock(code: str):
    await shioaji_adapter.async_set_active_order_code(code)
    return {"status": "ok", "code": code.strip().upper()}

@router.post("/groups/{group_id}/items")
async def add_item(group_id: str, body: AddItemRequest):
    if group_id in ("g-vault", "g-wealth"):
        raise HTTPException(status_code=400, detail="『財神金庫』與『財神簿』由永豐 API 持股自動同步，無需手動新增")
    code = body.code.strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Stock code cannot be empty")
    try:
        item = await watchlist_service.add_item(group_id, code)

        if not code.strip().startswith("/"):
            from backend.app.services.us_quote_adapter import is_us_stock_code
            if not is_us_stock_code(code):
                # 立即在背景非同步預生成該個股的 StockCenter 技術分析報告，確保點擊 K 線時無需等待
                async def _bg_prefetch(c: str):
                    try:
                        from backend.app.services.stock_chart_service import find_stock_report_path, is_report_stale, generate_stock_report_via_stockcenter, is_etf_or_bond
                        if is_etf_or_bond(c):
                            return
                        p = await asyncio.to_thread(find_stock_report_path, c)
                        if not p or not os.path.exists(p) or is_report_stale(p):
                            logger.info(f"Background pre-fetching StockCenter report for newly added stock {c}...")
                            await asyncio.to_thread(generate_stock_report_via_stockcenter, c)
                    except Exception as ex:
                        logger.warning(f"Background prefetch failed for {c}: {ex}")

                asyncio.create_task(_bg_prefetch(code))

                # 立即在背景非同步預生成該個股的 AI 筆記（業務/客戶/AI交會點）
                from backend.app.services.ai_note_service import ai_note_service
                stock_name = item.name if item else ""
                asyncio.create_task(ai_note_service.ensure_note(code, stock_name))

        return item
    except KeyError as e:
        raise HTTPException(status_code=404, detail="自選群組不存在")
    except ValueError as e:
        detail_msg = str(e)
        if "已存在於此群組" in detail_msg or "already exists" in detail_msg:
            raise HTTPException(status_code=409, detail="該股票已存在於此群組中，無需重複新增")
        raise HTTPException(status_code=400, detail=detail_msg)
    except Exception as e:
        if "UNIQUE constraint failed" in str(e):
            raise HTTPException(status_code=409, detail="該股票已存在於此群組中，無需重複新增")
        if "FOREIGN KEY constraint failed" in str(e):
            raise HTTPException(status_code=404, detail="自選群組不存在")
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/groups/{group_id}/items/{code:path}")
async def remove_item(group_id: str, code: str, code_q: Optional[str] = Query(None, alias="code")):
    if group_id in ("g-vault", "g-wealth"):
        raise HTTPException(status_code=400, detail="『財神金庫』與『財神簿』由永豐 API 持股自動同步，無法手動刪除")
    target_code = code_q if code_q is not None else code
    await watchlist_service.remove_item(group_id, target_code)
    return {"status": "ok"}

@router.patch("/groups/{group_id}/items/order")
async def reorder_items(group_id: str, body: ReorderItemsRequest):
    await watchlist_service.reorder_items(group_id, body.codes)
    return {"status": "ok"}

@router.post("/subscriptions/{code}/toggle-pause")
async def toggle_pause_subscription(code: str):
    if not code.strip():
        raise HTTPException(status_code=400, detail="Stock code cannot be empty")
    return await watchlist_service.toggle_pause_subscription(code)

@router.get("/instruments/search", response_model=list[InstrumentSearchResult])
async def search_instruments(q: str = Query("", min_length=1)):
    tw_results = list(shioaji_adapter.search_contracts(q))
    # 若使用者輸入含英文字母（如 NVDA、AAPL、APP、Apple），一併補充 Yahoo 美股搜尋結果
    q_stripped = q.strip()
    if any(ch.isascii() and ch.isalpha() for ch in q_stripped):
        from backend.app.services.us_quote_adapter import us_quote_adapter
        us_results = await asyncio.to_thread(us_quote_adapter.search_instruments, q_stripped, 8)
        existing_codes = {r.code if hasattr(r, "code") else r["code"] for r in tw_results}
        for item in us_results:
            if item["code"] not in existing_codes:
                tw_results.append(InstrumentSearchResult(**item))
                existing_codes.add(item["code"])
    return tw_results

@router.get("/announcements")
async def get_announcements():
    from backend.app.services.announcement_service import announcement_service
    res = announcement_service.get_all_announcements()
    if not res:
        await announcement_service.load_from_db()
        res = announcement_service.get_all_announcements()
    return res

@router.post("/announcements/refresh")
async def refresh_announcements():
    from backend.app.services.announcement_service import announcement_service
    res = await announcement_service.refresh_all_announcements(reason="manual_api")
    return {"status": "ok", "totalStocks": len(res)}

@router.get("/calendar", response_model=CalendarMonthResponse)
async def get_calendar_events(
    year: Optional[int] = Query(None),
    month: Optional[int] = Query(None)
):
    from backend.app.services.calendar_service import calendar_service
    now = datetime.datetime.now()
    y = year or now.year
    m = month or now.month
    return await calendar_service.get_month_calendar(y, m)


@router.post("/calendar/calibrate")
async def calibrate_calendar_events(months_ahead: int = Query(3, ge=1, le=6)):
    """手動觸發透過 Gemini + Google Search Grounding 線上搜尋比對並校正未來數月行事曆"""
    from backend.app.services.calendar_service import calendar_service
    return await calendar_service.calibrate_upcoming_events(months_ahead=months_ahead, reason="manual_api")

@router.get("/news")
async def get_financial_news(date: Optional[str] = Query(None)):
    """取得台股與重要財經新聞（支援滾動保留最新 5 個交易日，降冪排列）"""
    from backend.app.services.news_service import news_service
    return await news_service.get_news(target_date=date)

@router.post("/news/refresh")
async def refresh_financial_news():
    """手動重新整理新聞 RSS 來源"""
    from backend.app.services.news_service import news_service
    await news_service.refresh_news()
    return await news_service.get_news()

@router.post("/system/refresh")
async def refresh_system_quotes(force_reconnect: bool = False):
    """手動重新校正合約快取、持股庫存與今日快照，若 force_reconnect=True 則強制重設 Shioaji 連線與重新登入"""
    if force_reconnect:
        await shioaji_adapter.reconnect()
    await shioaji_adapter.run_in_broker_executor(shioaji_adapter.refresh_contracts_and_snapshots)
    await watchlist_service.sync_wealth_book(force=True)
    from backend.app.services.publisher import publisher
    await publisher.broadcast_watchlist_changed()
    return {"status": "ok", "message": "Contracts, snapshots, indices, and positions refreshed", "reconnected": force_reconnect}

@router.get("/charts/{code}")
async def get_stock_chart(
    code: str,
    interval: str = Query("1d"),
    lite: bool = Query(False),
):
    from backend.app.services.stock_chart_service import parse_stock_report, get_60m_chart_data, INDEX_CODE_MAP
    # 嘗試從即時記憶體快取或指數行情中獲取當日即時報價
    live_quote = None
    try:
        if code in INDEX_CODE_MAP:
            from backend.app.services.yahoo_market_service import yahoo_market_service
            from backend.app.services.shioaji_adapter import shioaji_adapter
            global_data = yahoo_market_service.get_global_indices()

            def _get_tw_index_vol(info: Optional[dict]) -> float:
                if not info:
                    return 0.0
                vol_amt = info.get("volumeAmount")
                if vol_amt is not None and vol_amt > 0:
                    return float(vol_amt)
                t_m = info.get("turnoverM")
                if t_m is not None:
                    try:
                        return round(float(t_m) / 100.0, 2)
                    except Exception:
                        pass
                v_txt = info.get("volumeText")
                if v_txt:
                    try:
                        cleaned = re.sub(r"[^\d.]", "", str(v_txt))
                        if cleaned:
                            return float(cleaned)
                    except Exception:
                        pass
                return 0.0

            if code in ("IX0001", "TSE", "^TWII", "MKT01"):
                tw_info = shioaji_adapter.market_indices.get("TSE") or global_data.get("tw", {}).get("TSE")
                if tw_info and tw_info.get("price"):
                    live_quote = {
                        "open": tw_info.get("open"),
                        "high": tw_info.get("high"),
                        "low": tw_info.get("low"),
                        "last": tw_info.get("price"),
                        "totalVolume": _get_tw_index_vol(tw_info),
                    }
            elif code in ("IX0043", "OTC", "^TWOII", "MKT02"):
                tw_info = shioaji_adapter.market_indices.get("OTC") or global_data.get("tw", {}).get("OTC")
                if tw_info and tw_info.get("price"):
                    live_quote = {
                        "open": tw_info.get("open"),
                        "high": tw_info.get("high"),
                        "low": tw_info.get("low"),
                        "last": tw_info.get("price"),
                        "totalVolume": _get_tw_index_vol(tw_info),
                    }
            else:
                for item in global_data.get("us", []):
                    if item.get("symbol") == code:
                        live_quote = {
                            "open": item.get("open"),
                            "high": item.get("high"),
                            "low": item.get("low"),
                            "last": item.get("price"),
                            "totalVolume": 0,
                        }
                        break
        else:
            from backend.app.services.quote_store import quote_store
            with quote_store._lock:
                quote_obj = quote_store._quotes.get(code)
                if quote_obj:
                    live_quote = {
                        "open": quote_obj.open,
                        "high": quote_obj.high,
                        "low": quote_obj.low,
                        "last": quote_obj.last,
                        "totalVolume": quote_obj.totalVolume,
                        "marketSession": quote_obj.marketSession,
                    }
    except Exception as e:
        logger.warning(f"Failed to fetch live quote for chart {code}: {e}")

    if interval == "60m":
        chart_data = await asyncio.to_thread(get_60m_chart_data, code, live_quote, lite)
        if not chart_data:
            raise HTTPException(status_code=404, detail=f"60m chart data not found for {code}")
        return chart_data

    chart_data = await asyncio.to_thread(parse_stock_report, code, live_quote, True, True, lite)
    if not chart_data:
        raise HTTPException(status_code=404, detail=f"Stock {code} report not found in StockCenter")
    return chart_data

@router.get("/stocks/intraday-sparklines")
async def get_stocks_intraday_sparklines(codes: str = Query("")):
    """批次獲取多檔個股當日真實分時走勢縮圖點位 (5分鐘級，與點開後走勢圖趨勢一致)"""
    from backend.app.services.stock_chart_service import get_batch_intraday_sparklines
    code_list = [c.strip() for c in codes.split(",") if c.strip() and not c.strip().startswith("/")]
    if not code_list:
        return {"date": "", "sparklines": {}}
    return await asyncio.to_thread(get_batch_intraday_sparklines, code_list)


@router.get("/stocks/{code}/intraday")
async def get_stock_intraday(code: str):
    """獲取個股當日即時 1 分鐘級分時走勢數據 (09:00 ~ 13:30)"""
    from backend.app.services.stock_chart_service import get_stock_intraday_trend
    return await asyncio.to_thread(get_stock_intraday_trend, code)


@router.get("/indicators")
async def get_stock_indicators(codes: str = Query("")):
    import asyncio
    from backend.app.services.stock_chart_service import get_multiple_stocks_ma_summary
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        from backend.app.repositories.db import get_all_groups
        groups = await get_all_groups()
        code_list = list({
            it.code for g in groups for it in g.items
            if it.securityType != "DIVIDER" and not it.code.startswith("/")
        })
    return await asyncio.to_thread(get_multiple_stocks_ma_summary, code_list)

@router.post("/orders/place")
async def place_order(body: PlaceOrderRequest):
    try:
        res = await shioaji_adapter.run_in_broker_executor(
            shioaji_adapter.place_order,
            code=body.code,
            action=body.action,
            quantity=body.quantity,
            unit=body.unit,
            price_type=body.price_type,
            price=body.price,
            order_lot=body.order_lot,
        )
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/orders", response_model=list[OrderItem])
async def get_orders():
    """查詢今日所有證券委託單與成交狀態"""
    return await shioaji_adapter.run_in_broker_executor(shioaji_adapter.fetch_orders)

@router.post("/orders/clear")
async def clear_orders():
    """手動清空已取消之委託單紀錄（保留當日成交單與進行中掛單）"""
    try:
        return await shioaji_adapter.run_in_broker_executor(shioaji_adapter.clear_orders)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/orders/test-deal")
async def test_order_deal(body: Optional[dict] = None):
    """測試發送成交 Toast 廣播（供驗證 WebSocket 推播管道）"""
    import time as _t
    from datetime import datetime as _dt
    payload = body if (body and isinstance(body, dict)) else {
        "code": "3661",
        "name": "世芯-KY",
        "action": "Buy",
        "price": 3590.0,
        "quantity": 5,
        "orderLot": "IntradayOdd",
        "unit": "股",
        "time": _dt.now().strftime("%H:%M:%S"),
        "ordno": "TEST01",
        "tradeId": f"test_{int(_t.time())}"
    }
    from backend.app.services.publisher import publisher
    await publisher.broadcast_order_deal(payload)
    return {"status": "ok", "broadcasted": payload}

@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str):
    """取消特定委託單"""
    try:
        return await shioaji_adapter.run_in_broker_executor(shioaji_adapter.cancel_order, order_id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/orders/{order_id}/update")
async def update_order(order_id: str, body: UpdateOrderRequest):
    """修改委託價格或委託數量(減量)"""
    try:
        return await shioaji_adapter.run_in_broker_executor(
            shioaji_adapter.update_order,
            order_id=order_id,
            new_price=body.newPrice,
            new_qty=body.newQty,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/account/balance", response_model=AccountBalanceState)
async def get_account_balance():
    """取得帳戶本金設定、帳本自動結轉與 T+0 / T+1 / T+2 交割試算餘額"""
    try:
        settlements_raw = await shioaji_adapter.run_in_broker_executor(shioaji_adapter.fetch_settlements)
        pending_buy_raw = await shioaji_adapter.run_in_broker_executor(shioaji_adapter.fetch_pending_buy_orders)
        recorded_deals_by_date = await get_recorded_deals_by_date()

        today_date = datetime.date.today().isoformat()
        for s in settlements_raw:
            if s.get("t") == 0 and s.get("date"):
                today_date = str(s.get("date")).strip()
                break

        # 優先以盤中真實成交紀錄 (pocket_daily_deals) 覆蓋對應交割日明細，避免整張/零股換算失真
        for s in settlements_raw:
            d_str = str(s.get("date", "")).strip()
            if not d_str:
                continue
            try:
                s_dt = datetime.date.fromisoformat(d_str[:10])
                target_dt = s_dt
                steps_back = 2
                while steps_back > 0:
                    target_dt -= datetime.timedelta(days=1)
                    if target_dt.weekday() < 5:
                        steps_back -= 1
                trade_dt_str = target_dt.isoformat()
                if trade_dt_str in recorded_deals_by_date:
                    rec_list = recorded_deals_by_date[trade_dt_str]
                    s["details"] = rec_list
                    if s.get("t") == 2 and float(s.get("amount", 0.0) or 0.0) == 0.0:
                        s["amount"] = round(sum(float(x.get("netAmount", 0.0)) for x in rec_list), 2)
                        s["amountWan"] = round(s["amount"] / 10000.0, 4)
            except Exception:
                pass

        sync_res = await sync_and_rollover_pocket_settlements(today_date, settlements_raw)
        settled_cash_twd = sync_res["settledCashTwd"]
        has_configured = settled_cash_twd is not None
        base_cap = round(settled_cash_twd / 10000.0, 4) if settled_cash_twd is not None else None
        capital_mode = sync_res["capitalMode"] if sync_res["capitalMode"] in ("before_t0", "after_t0") else "after_t0"
        today_settled = bool(sync_res["todaySettled"])
        configured_at = sync_res["configuredAt"] or ""
        local_details_map = sync_res["localDetailsMap"]

        t0_amt = 0.0
        t0_date = ""
        t0_details: list[SettlementTradeDetail] = []
        t0_formula_str = ""

        t1_amt = 0.0
        t1_date = ""
        t1_details: list[SettlementTradeDetail] = []
        t1_formula_str = ""

        t2_amt = 0.0
        t2_date = ""
        t2_details: list[SettlementTradeDetail] = []
        t2_formula_str = ""

        items: list[SettlementItem] = []
        for s in settlements_raw:
            t = s.get("t", 0)
            d = str(s.get("date", "")).strip()
            amt = float(s.get("amount", 0.0))
            amt_wan = round(amt / 10000.0, 4)
            raw_dtls = s.get("details", [])
            stock_summary = s.get("stockSummary", "")

            # 若券商回傳缺乏 T+0/T+1 明細，從本地 pocket_settlements 歷史紀錄補齊
            if not raw_dtls and d in local_details_map and local_details_map[d].get("details"):
                raw_dtls = local_details_map[d]["details"]
                if not stock_summary:
                    stock_summary = local_details_map[d].get("stockSummary", "")

            dtl_objs = [SettlementTradeDetail(**x) for x in raw_dtls]

            formula_parts = []
            for item_d in dtl_objs:
                sign = "+" if item_d.netAmount >= 0 else "-"
                amt_abs_wan = abs(item_d.netAmountWan)
                stock_label = f"{item_d.name or item_d.code}"
                formula_parts.append(f"{sign}{amt_abs_wan:.2f}萬({stock_label})")
            cur_formula = " ".join(formula_parts)

            items.append(SettlementItem(
                t=t,
                date=d,
                amount=amt,
                amountWan=amt_wan,
                stockSummary=stock_summary,
                details=dtl_objs
            ))

            if t == 0:
                t0_amt = amt
                t0_date = d
                t0_details = dtl_objs
                t0_formula_str = cur_formula
            elif t == 1:
                t1_amt = amt
                t1_date = d
                t1_details = dtl_objs
                t1_formula_str = cur_formula
            elif t == 2:
                t2_amt = amt
                t2_date = d
                t2_details = dtl_objs
                t2_formula_str = cur_formula

        pending_buy_twd = float(pending_buy_raw.get("totalAmountTwd", 0.0) or 0.0)
        pending_buy_wan = float(pending_buy_raw.get("totalAmountWan", 0.0) or 0.0)
        pending_buy_details = [
            PendingBuyOrderDetail(**x) for x in (pending_buy_raw.get("details") or [])
        ]

        t0_remaining = None
        t1_remaining = None
        t2_remaining = None
        t2_with_pending_remaining = None

        if has_configured and base_cap is not None:
            # 若 today_settled 為 True (今日手動選 T+0 扣款後)，格子 1 直接等於已交割現金；
            # 否則 (今日手動選 T+0 扣款前，或跨日自動結轉過來的)，格子 1 需扣減今日 T+0 交割款
            if today_settled:
                t0_remaining = round(base_cap, 4)
            else:
                t0_remaining = round(base_cap + (t0_amt / 10000.0), 4)

            t1_remaining = round(t0_remaining + (t1_amt / 10000.0), 4)
            t2_remaining = round(t1_remaining + (t2_amt / 10000.0), 4)
            t2_with_pending_remaining = round(t2_remaining - pending_buy_wan, 4)

        ledger_entries = [
            PocketLedgerEntry(
                id=row["id"],
                eventType=row["event_type"],
                amountTwd=float(row["amount_twd"]),
                amountWan=round(float(row["amount_twd"]) / 10000.0, 4),
                balanceAfterWan=round(float(row["balance_after_twd"]) / 10000.0, 4),
                settlementDate=row.get("settlement_date"),
                note=row.get("note", ""),
                details=[SettlementTradeDetail(**d) for d in (row.get("details") or [])],
                createdAt=row.get("created_at", ""),
            )
            for row in (sync_res.get("ledger") or [])
        ]

        return AccountBalanceState(
            hasConfigured=has_configured,
            baseCapitalWan=base_cap,
            capitalMode=capital_mode,
            todaySettled=today_settled,
            configuredAt=configured_at,
            t0Date=t0_date,
            t0Amount=t0_amt,
            t0RemainingWan=t0_remaining,
            t0Formula=t0_formula_str,
            t0Details=t0_details,
            t1Date=t1_date,
            t1Amount=t1_amt,
            t1RemainingWan=t1_remaining,
            t1Formula=t1_formula_str,
            t1Details=t1_details,
            t2Date=t2_date,
            t2Amount=t2_amt,
            t2RemainingWan=t2_remaining,
            t2Formula=t2_formula_str,
            t2Details=t2_details,
            pendingBuyAmountTwd=pending_buy_twd,
            pendingBuyAmountWan=pending_buy_wan,
            t2WithPendingRemainingWan=t2_with_pending_remaining,
            pendingBuyDetails=pending_buy_details,
            settlements=items,
            ledger=ledger_entries,
            updatedAt=now_iso()
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/account/capital")
async def update_account_capital(body: UpdateCapitalRequest):
    """手動設定/校正帳戶投資本金與扣款模式 (單位: 萬)"""
    try:
        today_str = datetime.date.today().isoformat()
        mode = body.capitalMode if body.capitalMode in ("before_t0", "after_t0") else "after_t0"
        res = await set_pocket_initial_capital(body.capitalWan, mode, today_str)
        return {"status": "ok", **res}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/account/capital/adjust")
async def adjust_account_capital_endpoint(body: AdjustCapitalRequest):
    """業外存提快捷記帳 (寫入口袋流水帳)"""
    try:
        res = await adjust_pocket_capital(body.deltaWan, body.note or "")
        return {"status": "ok", **res}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/smart-orders", response_model=list[SmartOrderCondition])
async def list_smart_orders(status: Optional[str] = None):
    """取得所有智慧條件單 (可篩選狀態: PENDING / TRIGGERED / COMPLETED / CANCELLED)"""
    return await get_smart_orders(status)

@router.post("/smart-orders", response_model=SmartOrderCondition)
async def create_new_smart_order(body: CreateSmartOrderRequest):
    """建立新的出場警報設定 (4大獨立開關，含防呆防重覆機制)"""
    code = body.code.strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="商品代碼不得為空")
    
    unit = (body.unit or "share").strip().lower()
    if unit not in ("lot", "share"):
        raise HTTPException(status_code=400, detail="委託單位必須為 lot (張) 或 share (股)")

    qty = body.quantity if body.quantity is not None else (1 if unit == "lot" else 100)
    if qty <= 0 or qty > 999:
        unit_label = "整股委託張數" if unit == "lot" else "盤中零股委託股數"
        unit_name = "張" if unit == "lot" else "股"
        raise HTTPException(status_code=400, detail=f"{unit_label}必須介於 1 至 999 {unit_name}")

    # 至少要致能 1 個選項
    if not (body.opt1_enabled or body.opt2_enabled or body.opt3_enabled or body.opt4_enabled):
        raise HTTPException(status_code=400, detail="請至少開啟 1 個出場警報通知選項！")

    # 精確選項級防呆：同一檔個股中，某個選項若已在「盯盤中 (PENDING)」，則不可重複建立該選項
    existing = await get_smart_orders(status="PENDING")
    stock_active_orders = [o for o in existing if o["code"] == code]
    for o in stock_active_orders:
        if body.opt1_enabled and o.get("opt1_enabled"):
            raise HTTPException(
                status_code=409,
                detail=f"【{code}】目前已開啟過「選項 1（現價高於）」盯盤中！同選項不可重複設定。"
            )
        if body.opt2_enabled and o.get("opt2_enabled"):
            raise HTTPException(
                status_code=409,
                detail=f"【{code}】目前已開啟過「選項 2（現價低於）」盯盤中！同選項不可重複設定。"
            )
        if body.opt3_enabled and o.get("opt3_enabled"):
            raise HTTPException(
                status_code=409,
                detail=f"【{code}】目前已開啟過「選項 3（衝高回落）」盯盤中！同選項不可重複設定。"
            )
        if body.opt4_enabled and o.get("opt4_enabled"):
            raise HTTPException(
                status_code=409,
                detail=f"【{code}】目前已開啟過「選項 4（跌破均線）」盯盤中！同選項不可重複設定。"
            )

    # 取得商品名稱
    contract = shioaji_adapter.contracts_cache.get(code)
    stock_name = contract["name"] if contract else code

    ts = now_iso()
    order_id = f"so-{uuid.uuid4().hex[:10]}"
    order_data = {
        "id": order_id,
        "code": code,
        "name": stock_name,
        "quantity": qty,
        "unit": unit,
        "opt1_enabled": body.opt1_enabled,
        "opt1_pct": body.opt1_pct,
        "opt1_price": body.opt1_price,
        "opt2_enabled": body.opt2_enabled,
        "opt2_pct": body.opt2_pct,
        "opt2_price": body.opt2_price,
        "opt3_enabled": body.opt3_enabled,
        "opt3_pct": body.opt3_pct,
        "opt3_price": body.opt3_price,
        "opt3_trailing_pct": body.opt3_trailing_pct,
        "opt4_enabled": body.opt4_enabled,
        "opt4_ma_type": body.opt4_ma_type or "5MA",
        "status": "PENDING",
        "created_at": ts,
        "updated_at": ts,
        "triggered_at": None,
        "trigger_reason": None,
        "peak_price": None,
    }
    await create_smart_order(order_data)
    return order_data

@router.delete("/smart-orders/{order_id}")
async def remove_smart_order(order_id: str):
    """刪除或取消智慧條件單"""
    ok = await delete_smart_order(order_id)
    if not ok:
        raise HTTPException(status_code=404, detail="找不到指定的智慧條件單")
    return {"status": "ok", "message": f"已刪除條件單 {order_id}"}

@router.post("/smart-orders/{order_id}/cancel")
async def cancel_pending_smart_order(order_id: str):
    """將監控中的條件單標記為暫停/取消"""
    ok = await cancel_smart_order(order_id)
    if not ok:
        raise HTTPException(status_code=400, detail="無法暫停 (可能非 PENDING 狀態或單號不存在)")
    return {"status": "ok", "message": f"已暫停條件單 {order_id}"}

@router.post("/smart-orders/{order_id}/resume")
async def resume_pending_smart_order(order_id: str):
    """恢復暫停中的條件單，重新啟動盯盤"""
    ok = await resume_smart_order(order_id)
    if not ok:
        raise HTTPException(status_code=400, detail="無法恢復 (單號不存在或狀態不符)")
    return {"status": "ok", "message": f"已重新啟動盯盤 {order_id}"}

@router.post("/smart-orders/simulate")
async def simulate_smart_order_trigger(body: Optional[dict] = None):
    """
    模擬智慧預約單觸發條件並發送 WebSocket Toast 通知 (供測試與驗收使用)。
    - 若傳入 order_id 與 price：直接以該價格透過 SmartOrderService 評估真實條件單（會更新資料庫狀態與推播 Toast）。
    - 若傳入 code 與 price（未指定 order_id）：針對該股所有 PENDING 條件單以該價格評估；若無 PENDING 條件單則直接廣播測試警報 Toast。
    """
    from backend.app.services.smart_order_service import smart_order_service
    from backend.app.services.stock_chart_service import get_stock_ma_summary
    from backend.app.services.publisher import publisher

    body = body or {}
    order_id = body.get("order_id")
    code = (body.get("code") or "").strip().upper()
    sim_price = body.get("price")

    if order_id:
        orders = await get_smart_orders()
        target = next((o for o in orders if o["id"] == order_id), None)
        if not target:
            raise HTTPException(status_code=404, detail=f"找不到條件單 {order_id}")
        if target["status"] != "PENDING":
            raise HTTPException(status_code=400, detail=f"條件單 {order_id} 目前狀態為 {target['status']}，非 PENDING")
        q = quote_store.get_quote(target["code"])
        test_price = float(sim_price) if sim_price is not None else float((q.last if q and q.last else None) or target.get("opt1_price") or target.get("opt2_price") or target.get("opt3_price") or 100.0)
        ma_summary = await asyncio.to_thread(get_stock_ma_summary, target["code"]) if target.get("opt4_enabled") else None
        res = await smart_order_service.process_order_tick(
            order=target,
            current_price=test_price,
            prev_close=float(q.previousClose) if (q and q.previousClose) else None,
            stock_name=(q.name if q else None) or target.get("name"),
            ma_summary=ma_summary,
        )
        return {"status": "ok", "mode": "evaluated_order", **res}

    if code and sim_price is not None:
        pending = [o for o in await get_smart_orders(status="PENDING") if o["code"] == code]
        if pending:
            q = quote_store.get_quote(code)
            ma_summary = await asyncio.to_thread(get_stock_ma_summary, code) if any(o.get("opt4_enabled") for o in pending) else None
            results = []
            for o in pending:
                r = await smart_order_service.process_order_tick(
                    order=o,
                    current_price=float(sim_price),
                    prev_close=float(q.previousClose) if (q and q.previousClose) else None,
                    stock_name=(q.name if q else None) or o.get("name"),
                    ma_summary=ma_summary,
                )
                results.append({"orderId": o["id"], **r})
            return {"status": "ok", "mode": "evaluated_code", "results": results}

    # 單純測試 Toast 外觀與點擊下單流程
    test_code = code or "2330"
    q = quote_store.get_quote(test_code)
    test_name = (q.name if q else None) or body.get("name") or "台積電"
    test_price = float(sim_price) if sim_price is not None else float((q.last if q and q.last else None) or 1050.0)
    payload = {
        "orderId": f"sim-{uuid.uuid4().hex[:8]}",
        "code": test_code,
        "name": test_name,
        "quantity": int(body.get("quantity") or 100),
        "price": round(test_price, 2),
        "triggerReason": body.get("triggerReason") or f"現價 ${test_price:.2f} 突破高價門檻 (模擬測試)",
        "optType": body.get("optType") or "opt1",
        "time": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M:%S"),
    }
    await publisher.broadcast_smart_order_triggered(payload)
    return {"status": "ok", "mode": "direct_toast", "alert": payload}


# =========================================================================
# 個股 AI 產業筆記 (業務/客戶/AI交會點 - 100字內)
# =========================================================================

class StockAiNoteResponse(BaseModel):
    code: str
    name: str = ""
    business: str = ""
    customers: str = ""
    ai_relation: str = ""
    raw_text: str = ""
    updated_at: str = ""
    error: Optional[str] = None

class UpdateStockAiNoteRequest(BaseModel):
    business: str
    customers: str
    ai_relation: str
    name: Optional[str] = ""

@router.get("/stocks/ai-notes")
async def get_all_ai_notes():
    """取得所有已快取之個股 AI 筆記字典"""
    from backend.app.services.ai_note_service import ai_note_service
    return await ai_note_service.get_all_notes()

@router.get("/stocks/{code}/ai-note", response_model=StockAiNoteResponse)
async def get_or_generate_stock_ai_note(code: str, name: Optional[str] = None):
    """取得指定個股之 AI 筆記，若無快取則即時自動生成"""
    code = code.strip().upper()
    from backend.app.services.ai_note_service import ai_note_service
    stock_name = name or ""
    if not stock_name:
        contract = shioaji_adapter.contracts_cache.get(code)
        if contract:
            stock_name = contract.get("name", "")
    note = await ai_note_service.generate_note(code, stock_name, force=False)
    return note

@router.post("/stocks/{code}/ai-note/generate", response_model=StockAiNoteResponse)
async def regenerate_stock_ai_note(code: str, name: Optional[str] = None):
    """強制重新使用 Gemini API 生成指定個股之 AI 筆記"""
    code = code.strip().upper()
    from backend.app.services.ai_note_service import ai_note_service
    stock_name = name or ""
    if not stock_name:
        contract = shioaji_adapter.contracts_cache.get(code)
        if contract:
            stock_name = contract.get("name", "")
    note = await ai_note_service.generate_note(code, stock_name, force=True)
    return note

@router.put("/stocks/{code}/ai-note", response_model=StockAiNoteResponse)
async def update_stock_ai_note(code: str, body: UpdateStockAiNoteRequest):
    """手動修改與儲存個股 AI 筆記"""
    code = code.strip().upper()
    from backend.app.services.ai_note_service import ai_note_service
    note = await ai_note_service.update_note(
        code=code,
        business=body.business,
        customers=body.customers,
        ai_relation=body.ai_relation,
        name=body.name or ""
    )
    return note

@router.get("/tsmc-spread")
async def get_tsmc_spread(refresh: bool = False):
    """取得台積電現貨 (2330) vs 台積電期貨 (CDFR1) 價差分析與走勢"""
    from backend.app.services.tsmc_spread_service import tsmc_spread_service
    if refresh:
        return await tsmc_spread_service.refresh_from_broker()
    return tsmc_spread_service.get_state()

@router.post("/tsmc-spread/refresh")
async def refresh_tsmc_spread():
    """手動刷新台積電現貨與期貨最新快照"""
    from backend.app.services.tsmc_spread_service import tsmc_spread_service
    return await tsmc_spread_service.refresh_from_broker()


_FIB_LEVELS_SETTING_KEY = "fib_levels_v2"
_DEFAULT_FIB_LEVELS = [
    {"ratio": "-0.191", "value": 40086},
    {"ratio": "-0.382", "value": 39631},
    {"ratio": "-0.500", "value": 39350},
    {"ratio": "-0.618", "value": 39069},
    {"ratio": "-0.809", "value": 38614},
]


class FibLevelPayload(BaseModel):
    ratio: str
    value: float


class UpdateFibLevelsRequest(BaseModel):
    levels: list[FibLevelPayload]


@router.get("/fib-levels")
async def get_fib_levels():
    """取得跨裝置同步之費波納契 5 個點位設定"""
    raw = await get_setting(_FIB_LEVELS_SETTING_KEY)
    if raw:
        try:
            parsed = json.loads(raw)
            if (
                isinstance(parsed, list)
                and len(parsed) == 5
                and all(
                    isinstance(item, dict)
                    and isinstance(item.get("ratio"), str)
                    and isinstance(item.get("value"), (int, float))
                    and float(item["value"]) > 0
                    for item in parsed
                )
            ):
                return {"levels": [{"ratio": str(it["ratio"]), "value": float(it["value"])} for it in parsed]}
        except Exception:
            pass
    return {"levels": _DEFAULT_FIB_LEVELS}


@router.put("/fib-levels")
async def update_fib_levels(body: UpdateFibLevelsRequest):
    """更新費波納契 5 個點位設定並透過 WebSocket 同步至所有已連線裝置"""
    if len(body.levels) != 5:
        raise HTTPException(status_code=400, detail="必須提供 5 組費波納契點位")
    cleaned = []
    for item in body.levels:
        if item.value <= 0:
            raise HTTPException(status_code=400, detail="點位必須大於 0")
        val = int(item.value) if float(item.value).is_integer() else round(float(item.value), 2)
        cleaned.append({"ratio": item.ratio.strip() or "-", "value": val})
    await set_setting(_FIB_LEVELS_SETTING_KEY, json.dumps(cleaned, ensure_ascii=False))
    from backend.app.services.publisher import publisher
    await publisher.broadcast_fib_levels_updated(cleaned)
    return {"levels": cleaned}








