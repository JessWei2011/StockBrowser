# StockBrowser K 線資料架構重構規格書（RFC）

- **文件角色**：專案軟體經理（PM / Tech Lead）技術規格與審閱文件
- **目標讀者**：後端／系統架構 AI 工程師（Reviewers）
- **適用範圍**：`StockBrowser` 日 K（1D）與 60 分 K（60m）資料管線、即時報價聚合、歷史儲存與外掛監控掃描
- **相關現有模組**：
  - [shioaji_adapter.py](file:///Users/jess/Desktop/Python/StockBrowser/backend/app/services/shioaji_adapter.py)
  - [quote_store.py](file:///Users/jess/Desktop/Python/StockBrowser/backend/app/services/quote_store.py)
  - [stock_chart_service.py](file:///Users/jess/Desktop/Python/StockBrowser/backend/app/services/stock_chart_service.py)
  - [watchlist_service.py](file:///Users/jess/Desktop/Python/StockBrowser/backend/app/services/watchlist_service.py)
  - [rest.py](file:///Users/jess/Desktop/Python/StockBrowser/backend/app/api/rest.py)
  - [kd60_monitor.py](file:///Users/jess/Desktop/Python/StockBrowser/scripts/kd60_monitor.py)

---

## 1. 專案目標（Objectives）

將 `StockBrowser` 的 K 線資料來源由「部分依賴 Yahoo Finance (`yfinance`) 拉取盤中／歷史資料」重構為 **「永豐 Shioaji 為主、Yahoo Finance 僅作最後備援」** 之高即時性、高可靠性雙層架構：

1. **極致即時性（Zero-Latency Intraday）**：已訂閱個股與台股指數（加權 `MKT01` / 櫃買 `MKT02`）之盤中日 K 與 60 分 K，直接由永豐每秒流入的即時報價合成，消除 Yahoo 1～5 分鐘延遲與跨整點延遲開棒問題。
2. **資料零誤差（High Reliability）**：透過「即時報價流 ＋ 整點／重連 `api.kbars` 校對」雙軌機制，確保開高低收與成交量與券商官方完全一致，避免封包遺漏或試撮資料污染。
3. **極速讀取（Fast Read Path）**：將已收盤歷史資料與盤中熱資料分離，讓前端圖表查詢與外掛 5 分鐘掃描（~85 檔）於毫秒級從記憶體／唯讀快取完成，避免 SQLite 寫入鎖死（`database is locked`）與外部 API 限流。
4. **非阻塞背景補洞（Non-blocking Backfill）**：新增自選股或缺失歷史資料時，透過低優先權背景佇列補齊，不阻塞盤中報價、下單與前端操作。
5. **範圍收斂**：本階段僅處理 **日 K（1D）** 與 **60 分 K（60m）**，不建置逐筆 Tick 資料庫或 1 分 K 歷史表，降低系統複雜度與儲存成本。

---

## 2. 系統架構設計（Architecture）

### 2.1 分層資料架構

```
┌────────────────────────────────────────────────────────────────────────┐
│                          資料來源優先序（Priority）                      │
│  1. 永豐 Shioaji 即時報價流 (quote_store / market_indices) → 當下熱棒   │
│  2. 永豐 Shioaji api.kbars()                              → 校對與補洞 │
│  3. StockCenter 本地報告                                  → 日 K 基底  │
│  4. Yahoo Finance (yfinance, auto_adjust=False)           → 最後備援   │
└────────────────────────────────────────────────────────────────────────┘
                                    │
         ┌──────────────────────────┴──────────────────────────┐
         ▼                                                     ▼
┌──────────────────────────────┐                  ┌──────────────────────────────┐
│   盤中熱層（In-Memory Hot）   │                  │   歷史冷層（SQLite WAL）      │
│   kline_live_cache           │                  │   data/kline_history.db      │
│                              │                  │                              │
│ • 每檔僅維護：                │   13:40 收盤歸檔  │ • hist_daily（近 2 年，~500筆）│
│   - 今日 1 根日 K             │ ───────────────► │ • hist_60m  （近 90 天，~450筆）│
│   - 今日最多 5 根 60 分 K     │   （確認寫入後   │                              │
│   (09:00, 10:00, 11:00,      │    才清理熱層）   │ • 盤中幾乎唯讀（僅背景補洞寫）│
│    12:00, 13:00)             │                  │                              │
└──────────────────────────────┘                  └──────────────────────────────┘
         │                                                     │
         └──────────────────────────┬──────────────────────────┘
                                    ▼
                 ┌─────────────────────────────────────┐
                 │  查詢與指標計算層 (Python)           │
                 │  歷史基底 + 今日熱棒 → 計算 MA / BOLL │
                 │  / KD / RSI / DMI → 回傳前端與掃描器  │
                 └─────────────────────────────────────┘
```

### 2.2 雙軌校對機制（盤中即時流 ＋ 整點 `kbars` 校正）
- **Fast Path（當下這根進行中）**：`shioaji_adapter` 收到有效成交回呼時，即時更新記憶體中的 `今日日 K` 與 `當前整點 60 分 K`。
- **Accuracy Path（已收盤整點校對）**：每逢整點過後（`10:01`、`11:01`、`12:01`、`13:01`）及收盤後（`13:36`），背景排程器呼叫 `api.kbars(start=today, end=today)` 對已結束的小時棒進行覆寫校對，消除網路閃斷造成的開高低收或量能誤差。
- **盤中重啟恢復**：伺服器於盤中啟動時，先從 `kline_history.db` 秒載歷史基底，並由背景 Worker 向永豐 `api.kbars(start=today, end=today)` 補齊開盤至啟動當下的今日小時棒。

### 2.3 未訂閱／暫停訂閱與美股指數處理
- **未訂閱／冷門股**：無即時報價流，查詢時走「`kline_history.db` + 永豐 `api.kbars` 單次補抓（附 60 秒短快取）」，永豐無資料才退回 Yahoo。
- **暫停訂閱（`pausedCodes`）**：監控腳本（`kd60_monitor.py`）與即時聚合器均跳過 `pausedCodes`，不佔用永豐訂閱與計算資源。
- **美股指數（`^DJI`、`^IXIC`、`^SOX`）**：永豐無對應報價，維持走 Yahoo Finance。

---

## 3. 關鍵工程注意事項與風險控管（Precautions & Risks）

1. **試撮資料過濾（`simtrade`）**
   - 永豐盤前（`08:30～08:59`）與尾盤集合競價試撮（`13:25～13:30`）會送出 `simtrade=True` 之模擬行情。
   - **規範**：盤中熱棒聚合器必須嚴格忽略 `simtrade == True` 之訊息，且僅接納台灣時間 `09:00:00 ～ 13:30:00` 之有效成交（收盤 `13:30:00` 最後一盤歸入 `13:00` 這根 60 分 K）。
2. **跨小時成交量計算口徑**
   - 單純累加單筆 Tick `volume` 易因封包遺失產生誤差。
   - **規範**：今日總量以快照 `totalVolume` 為基準，透過紀錄「上一小時結束時之累計量（`prev_hour_cum_vol`）」相減取得當前小時成交量（`max(0, totalVolume - prev_hour_cum_vol)`），並於整點透過 `api.kbars` 校對覆寫。
3. **除權息價格口徑一致性（`auto_adjust=False`）**
   - 永豐 `kbars`、永豐即時報價與 `StockCenter` 皆為**未還原原始價**；而 `yfinance.Ticker.history()` 預設 `auto_adjust=True`（會還原歷史股價）。
   - **規範**：所有退回使用 Yahoo Finance 補洞之呼叫，必須強制設定 `auto_adjust=False`，避免除權息前後出現假性跳空與指標失真。
4. **Shioaji Broker Executor 併發與流控**
   - `api.kbars()` 必須透過 `shioaji_adapter` 的單一執行緒／Broker Executor 排隊執行，不可在非同步事件迴圈（FastAPI Event Loop）直接阻塞呼叫。
   - 背景補洞佇列須設併發上限（例如 `1～2` workers）與節流延遲，避開 `09:00～09:05` 開盤爆量尖峰。
5. **SQLite 寫入鎖死防範**
   - 歷史庫獨立建檔（`data/kline_history.db`）並啟用 `PRAGMA journal_mode=WAL;`，禁止將每秒跳動的盤中價格寫入 SQLite。
6. **提早關機與漏歸檔防呆**
   - 若使用者於 `13:40` 歸檔排程前關機，隔天啟動時必須檢查「前一個交易日是否已完成歸檔」，若未歸檔則自動透過永豐 `api.kbars` 補抓並寫入 `kline_history.db`。

---

## 4. 開發功能清單（Development Feature List）

| 編號 | 模組／檔案 | 功能項目 | 優先級 | 說明 |
| :--- | :--- | :--- | :---: | :--- |
| **F1** | `backend/app/repositories/kline_db.py` (新增) | 歷史 K 線資料庫（SQLite WAL） | P0 | 建立 `hist_daily` 與 `hist_60m` 兩張表及查詢／批次寫入／視窗裁切（日K 500 筆、60分K 450 筆）方法。 |
| **F2** | `backend/app/services/kline_aggregator.py` (新增) | 盤中熱棒即時聚合器 | P0 | 維護記憶體內「今日日 K」與「今日 5 根 60 分 K」；提供 `on_quote_tick()` 即時更新與防試撮／時間邊界過濾。 |
| **F3** | `backend/app/services/shioaji_adapter.py` | 擴充通用 `get_kbars()` 介面 | P0 | 將現有僅支援指數的 `get_index_60m_kbars` 擴充為支援個股（`Stocks`）、ETF 與指數（`Indexs`）之 1D / 60m `kbars` 抓取。 |
| **F4** | `backend/app/services/shioaji_adapter.py` | 掛載即時回呼至聚合器 | P0 | 於個股與指數即時報價回呼中呼叫 `kline_aggregator.on_quote_tick()`（確保不阻塞 callback 執行緒）。 |
| **F5** | `backend/app/services/kline_backfill.py` (新增) | 背景補洞與收盤歸檔排程 | P0 | (1) 新股／缺漏低優先權背景補洞佇列（永豐優先 → StockCenter → Yahoo `auto_adjust=False`）；<br>(2) 整點 `kbars` 輕量校對；<br>(3) `13:40` 收盤歸檔＋開機補歸檔檢查。 |
| **F6** | `backend/app/services/stock_chart_service.py` | 統一讀寫路徑重構 | P1 | 重構 `parse_stock_report`、`get_etf_daily_chart_data`、`get_60m_chart_data`，優先讀取「歷史庫＋記憶體熱棒」並重算指標（MA/BOLL/KD/RSI/DMI）。 |
| **F7** | `backend/app/services/watchlist_service.py` | 新增個股觸發背景補洞 | P1 | 使用者透過 `add_item` 新增個股時，立即觸發 `kline_backfill.enqueue(code)`（跳過 `pausedCodes`）。 |

---

## 5. 開發功能檢查清單（Development Verification Checklist）

### 5.1 資料正確性與口徑檢查
- [ ] **試撮過濾**：`08:30～08:59` 試撮期間不得產生 `09:00` 盤中 K 棒或污染開盤價／成交量。
- [ ] **整點切分**：`09:00:00～09:59:59` 歸入 `09:00` 棒，依此類推；`13:30:00` 收盤最後一盤正確歸入 `13:00` 棒。
- [ ] **除權息一致性**：Yahoo 備援補洞是否確實加上 `auto_adjust=False`，且未與還原股價混用。
- [ ] **ETF 與指數支援**：`0050` 等 ETF 與 `IX0001`（加權）、`IX0043`（櫃買）皆優先走永豐 `kbars` + 即時流；美股指數（`^DJI`、`^IXIC`、`^SOX`）正常走 Yahoo。

### 5.2 即時性與校對檢查
- [ ] **盤中即時跳動**：開啟圖表切至 `60分K` 與 `日K` 時，當前這根 K 棒價量隨永豐報價即時變動（無 60 秒快取遮蔽）。
- [ ] **跨整點準時開棒**：時間跨越 `10:00:00` 並出現成交後，立即產出 `10:00` 新 K 棒，不依賴 Yahoo 更新。
- [ ] **整點校對覆寫**：`10:01` 校對後，剛收盤的 `09:00` 棒開高低收與成交量與永豐 `api.kbars` 完全吻合。

### 5.3 效能與併發穩定性檢查
- [ ] **掃描耗時**：`kd60_monitor.py` 掃描 ~85 檔追蹤清單之 `60分KD` + `日KD`，總耗時顯著下降（目標 `< 2 秒`）且無外部 Yahoo 請求。
- [ ] **SQLite 無鎖死**：盤中高頻報價期間，執行自選股增刪、圖表查詢與背景補洞均無 `database is locked` 錯誤。
- [ ] **新增個股非阻塞**：新增冷門股進入自選清單時，UI 與 API 立即回應，歷史資料於背景佇列補齊後自動就緒。

### 5.4 故障恢復與邊界檢查
- [ ] **盤中重啟恢復**：於盤中（如 `10:30`）重啟後端，系統能自動載入歷史庫並以永豐 `kbars` 補齊 `09:00～10:30` 缺口。
- [ ] **提早關機補歸檔**：模擬前一日 `13:20` 提前關閉伺服器後於隔日重啟，開機檢查能偵測前日未歸檔並自動補寫入 `kline_history.db`。
- [ ] **永豐斷線／未登入降級**：當永豐未登入或 `kbars` 失敗時，系統能無縫降級退回 StockCenter / Yahoo 備援，不回傳 500 錯誤。
- [ ] **暫停訂閱過濾**：`pausedCodes` 內個股不參與盤中聚合、不執行背景補洞，也不被 `kd60_monitor.py` 掃描。
