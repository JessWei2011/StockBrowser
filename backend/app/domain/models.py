from typing import Optional, Literal
from pydantic import BaseModel, Field

DataStatus = Literal['live', 'stale', 'initializing', 'closed', 'error']

class QuoteState(BaseModel):
    code: str
    name: str = ""
    exchange: str = "TSE"
    securityType: str = "STOCK"
    last: Optional[float] = None
    oddLotLast: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    totalVolume: Optional[int] = None
    previousClose: Optional[float] = None
    change: Optional[float] = None
    changePercent: Optional[float] = None
    limitUp: Optional[float] = None
    limitDown: Optional[float] = None
    sourceTs: Optional[str] = None
    oddLotSourceTs: Optional[str] = None
    receivedAt: str = ""
    dataStatus: DataStatus = "initializing"
    revision: int = 0
    isSimulated: bool = False
    isAttention: bool = False
    dispositionLevel: int = 0
    dispositionPeriod: Optional[str] = None
    marketSession: Optional[str] = None

class MarketIndexQuote(BaseModel):
    code: str
    name: str
    price: Optional[float] = None
    change: Optional[float] = None
    changePercent: Optional[float] = None
    reference: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    volumeText: Optional[str] = None
    volumeAmount: Optional[float] = None
    estimatedVolumeAmount: Optional[float] = None
    estimatedVolumeText: Optional[str] = None
    estimatedVolumeTooltip: Optional[str] = None

class StockPositionItem(BaseModel):
    code: str
    name: str = ""
    exchange: str = "TSE"
    quantity: float = 0.0
    costPrice: float = 0.0
    initialLast: Optional[float] = None
    initialPnl: Optional[float] = None

class WatchlistItem(BaseModel):
    id: str
    groupId: str
    code: str
    name: str
    exchange: str
    securityType: str
    position: int

class WatchlistGroup(BaseModel):
    id: str
    name: str
    position: int
    createdAt: str
    updatedAt: str
    isSystemGroup: bool = False
    items: list[WatchlistItem] = []

class CreateGroupRequest(BaseModel):
    name: str

class UpdateGroupRequest(BaseModel):
    name: Optional[str] = None
    position: Optional[int] = None

class AddItemRequest(BaseModel):
    code: str

class ReorderItemsRequest(BaseModel):
    codes: list[str]

class ReorderGroupsRequest(BaseModel):
    group_ids: list[str]

class InstrumentSearchResult(BaseModel):
    code: str
    name: str
    exchange: str
    securityType: str
    reference: Optional[float] = None
    isAttention: bool = False
    dispositionLevel: int = 0
    dispositionPeriod: Optional[str] = None

class StockAnnouncementItem(BaseModel):
    id: str
    code: str
    tag: str
    title: str
    date: Optional[str] = None
    detail: Optional[str] = None
    category: str
    updatedAt: Optional[str] = None

class CalendarEventItem(BaseModel):
    id: str
    date: str  # YYYY-MM-DD
    time: Optional[str] = None  # e.g. "20:30", "14:00", "02:00"
    type: str  # 'futures' | 'macro' | 'exhibition' | 'stock'
    category: str  # 'tx_settlement' | 'sgx_settlement' | 'quad_witching' | 'fomc' | 'cpi' | 'ppi' | 'nfp' | 'jackson_hole' | 'exhibition' | 'earnings' | 'revenue' | 'exdividend' | 'briefing' | 'macro_other'
    title: str
    tag: str
    code: Optional[str] = None
    name: Optional[str] = None
    detail: Optional[str] = None
    forecast: Optional[str] = None
    previous: Optional[str] = None
    impact: Optional[str] = None  # 'High' | 'Medium' | 'Low'

class CalendarMonthResponse(BaseModel):
    year: int
    month: int
    events: list[CalendarEventItem]
    updatedAt: str

class PlaceOrderRequest(BaseModel):
    code: str
    action: str = "sell"
    quantity: int = 1
    unit: str = "lot"
    price_type: str = "limit"
    price: float = 0.0
    order_lot: Optional[str] = None  # Common, IntradayOdd, Fixing, Odd

class OrderItem(BaseModel):
    id: str
    ordno: str = ""
    code: str
    name: str = ""
    action: str
    price: float
    originalPrice: float
    modifiedPrice: float = 0.0
    priceType: str = "LMT"
    qty: int
    originalQty: int
    dealQty: int = 0
    cancelQty: int = 0
    orderLot: str = "Common"
    status: str
    statusCode: str = ""
    msg: str = ""
    time: str = ""
    canCancel: bool = False
    canUpdatePrice: bool = False
    canUpdateQty: bool = False

class UpdateOrderRequest(BaseModel):
    newPrice: Optional[float] = None
    newQty: Optional[int] = None

class SmartOrderCondition(BaseModel):
    id: str
    code: str
    name: str = ""
    quantity: int = 100  # 預填委託數量 (張或股，1~999)
    unit: str = "share"  # 'lot' (整股/張) | 'share' (零股/股)
    
    # 選項 1: 現價高於 N% 或 M 元
    opt1_enabled: bool = False
    opt1_pct: Optional[float] = None
    opt1_price: Optional[float] = None
    
    # 選項 2: 現價低於 N% 或 M 元
    opt2_enabled: bool = False
    opt2_pct: Optional[float] = None
    opt2_price: Optional[float] = None
    
    # 選項 3: 現價高於 N% 或 M 元，啟動高點獲利條件判斷，衝高回落 X% 發出通知
    opt3_enabled: bool = False
    opt3_pct: Optional[float] = None
    opt3_price: Optional[float] = None
    opt3_trailing_pct: Optional[float] = None
    
    # 選項 4: 現價跌破均線（5MA、10MA、20MA）發出通知
    opt4_enabled: bool = False
    opt4_ma_type: Optional[str] = "5MA"  # '5MA' | '10MA' | '20MA'
    
    status: str = "PENDING"  # PENDING (盯盤中) | TRIGGERED (已發送警報) | CANCELLED (已暫停)
    created_at: str
    updated_at: str
    triggered_at: Optional[str] = None
    trigger_reason: Optional[str] = None
    peak_price: Optional[float] = None  # 選項 3 啟動後記錄到的盤中最高價

class CreateSmartOrderRequest(BaseModel):
    code: str
    quantity: Optional[int] = 100
    unit: str = "share"  # 'lot' | 'share'
    
    opt1_enabled: bool = False
    opt1_pct: Optional[float] = None
    opt1_price: Optional[float] = None
    
    opt2_enabled: bool = False
    opt2_pct: Optional[float] = None
    opt2_price: Optional[float] = None
    
    opt3_enabled: bool = False
    opt3_pct: Optional[float] = None
    opt3_price: Optional[float] = None
    opt3_trailing_pct: Optional[float] = None
    
    opt4_enabled: bool = False
    opt4_ma_type: Optional[str] = "5MA"

class SettlementTradeDetail(BaseModel):
    code: str
    name: str = ""
    action: str  # 'Buy' | 'Sell'
    qty: int
    price: float
    totalPrice: float  # 成交總金額 (股數 * 單價)
    fee: int  # 手續費
    tax: int  # 證交稅
    netAmount: float  # 該筆淨交割款 (賣出: + net, 買入: - net)
    netAmountWan: float  # 該筆淨交割款 (萬)

class SettlementItem(BaseModel):
    t: int  # 0, 1, 2
    date: str
    amount: float  # 金額 (元, 負數為扣款，正數為入帳)
    amountWan: float  # 金額 (萬)
    stockSummary: str = ""  # 標的摘要，例如 "凱基台灣TOP50 (009816)"
    details: list[SettlementTradeDetail] = []  # 該日買賣明細

class PocketLedgerEntry(BaseModel):
    id: int
    eventType: str  # 'INIT' | 'DEPOSIT' | 'WITHDRAW' | 'SETTLEMENT'
    amountTwd: float
    amountWan: float
    balanceAfterWan: float
    settlementDate: Optional[str] = None
    note: str = ""
    details: list[SettlementTradeDetail] = []
    createdAt: str = ""


class PendingBuyOrderDetail(BaseModel):
    code: str
    name: str = ""
    qty: int
    price: float
    estimatedCostTwd: float
    estimatedCostWan: float


class AccountBalanceState(BaseModel):
    hasConfigured: bool = False  # 使用者是否已手動設定過本金
    baseCapitalWan: Optional[float] = None  # 口袋已交割現金餘額 (萬)
    capitalMode: str = "after_t0"  # 'before_t0' (T+0扣款前) 或 'after_t0' (T+0扣款後)
    todaySettled: bool = True  # 今日 T+0 是否已計入本金 (若 True 則格子1不再重複扣)
    configuredAt: str = ""  # 上次手動設定/校正本金的時間
    t0Date: str = ""
    t0Amount: float = 0.0  # 今日 T+0 交割金額 (元)
    t0RemainingWan: Optional[float] = None  # 格子 1: T+0 餘額 (萬)
    t0Formula: str = ""
    t0Details: list[SettlementTradeDetail] = []
    t1Date: str = ""
    t1Amount: float = 0.0  # 次日 T+1 交割金額 (元)
    t1RemainingWan: Optional[float] = None  # 格子 2: T+1 餘額 (萬)
    t1Formula: str = ""
    t1Details: list[SettlementTradeDetail] = []
    t2Date: str = ""
    t2Amount: float = 0.0  # 後天 T+2 交割金額 (元)
    t2RemainingWan: Optional[float] = None  # 格子 3: T+2 已成交可用本金 (萬)
    t2Formula: str = ""  # 算式表示法，例如: "+10.83萬(富喬) +1.01萬(今國光) -5.45萬(大毅)"
    t2Details: list[SettlementTradeDetail] = []  # 當日買賣成交明細
    pendingBuyAmountTwd: float = 0.0  # 委託中尚未成交買單預估凍結金額 (元)
    pendingBuyAmountWan: float = 0.0  # 委託中尚未成交買單預估凍結金額 (萬)
    t2WithPendingRemainingWan: Optional[float] = None  # 含委託中買單後預估可用餘額 (萬)
    pendingBuyDetails: list[PendingBuyOrderDetail] = []
    settlements: list[SettlementItem] = []
    ledger: list[PocketLedgerEntry] = []
    updatedAt: str = ""

class UpdateCapitalRequest(BaseModel):
    capitalWan: float
    capitalMode: Optional[str] = "after_t0"


class AdjustCapitalRequest(BaseModel):
    deltaWan: float
    note: Optional[str] = ""

