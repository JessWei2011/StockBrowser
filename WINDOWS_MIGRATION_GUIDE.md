# StockBrowser Windows 11 移植與運行指南（給 AI Agent 執行用）

本文件說明如何將原本在 macOS (Apple Silicon) 上開發與運行的 **StockBrowser** 完整移植到 **Windows 11** 環境運行。
請 Windows 上的 AI Agent（Gemini）依照以下步驟檢查環境、修改跨平台不相容之處、建立 Windows 啟動腳本並完成啟動驗證。

---

## 1. 系統架構與外部依賴說明

- **主系統 (`backend/` + `frontend/`)**：FastAPI 後端 + React/Vite 前端（已編譯於 `frontend/dist/`），預設運行於 Port `8000`。
- **損益分析系統 (`pnl_tracker/`)**：獨立 FastAPI 服務，預設運行於 Port `8050`（選用）。
- **與其他專案的關係**：
  - `StockNotify` / `NotifyRobot`：**完全無關，不需要**。
  - `StockCenter`：**非啟動必須**（沒有它仍可正常看即時報價、自選股、下單、智慧單與損益分析），但以下功能會連動它：
    1. 個股 K 線技術分析報告（`backend/app/services/stock_chart_service.py`）會讀取 `StockCenter/reports` 並透過 `subprocess` 呼叫 `stock_report_generator.py`。
    2. 融資歷史成本基期快取（`backend/app/services/margin_service.py`）會優先讀取 `StockCenter/cache/{code}.json`。
    3. `GEMINI_API_KEY` 備援讀取（`backend/app/settings.py`）會在主 `.env` 缺少金鑰時嘗試讀取 `../StockCenter/.env`。

---

## 2. Windows 11 基礎環境準備

### 2.1 Python 環境與套件安裝
1. 確認已安裝 **Python 3.11+**（建議使用專案內獨立虛擬環境 `.venv`）：
   ```powershell
   python --version
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
2. 專案根目錄目前沒有 `requirements.txt`，請直接安裝以下實際用到的套件：
   ```powershell
   pip install shioaji fastapi uvicorn websockets aiosqlite pydantic python-dotenv requests beautifulsoup4 yfinance
   ```
   > 若需要執行自動化測試，額外安裝：`pip install pytest pytest-asyncio`
   > 建議在確認運行正常後，順便產生一份 `pip freeze > requirements.txt` 方便日後管理。

### 2.2 Node.js（選配）
- 如果複製過來的專案已經包含編譯好的 `frontend/dist/`，**不需要安裝 Node.js**，FastAPI 會直接託管靜態網頁。
- 只有當需要修改前端程式碼並重新編譯時，才需安裝 Node.js 並在 `frontend/` 執行 `npm install && npm run build`。

### 2.3 Windows UTF-8 編碼設定（重要）
繁體中文版 Windows 預設字碼頁為 `cp950`（Big5），Python 開檔或 `subprocess` 若未指定 UTF-8 容易發生 `UnicodeDecodeError` / `UnicodeEncodeError`。
- 建議在啟動程式前設定環境變數：
  ```powershell
  $env:PYTHONUTF8 = "1"
  $env:PYTHONIOENCODING = "utf-8"
  ```

---

## 3. 程式碼與設定檔跨平台修改清單

請 AI Agent 逐一檢查並修改以下硬編碼的 macOS 路徑與平台差異：

### 3.1 環境變數 `.env` 與永豐憑證 `Sinopac.pfx`
1. 確認專案根目錄存在 `.env` 與 `Sinopac.pfx`。
2. 修改 `.env` 中的 `SJ_CA_PATH`（原本是 macOS 路徑 `/Users/jess/Desktop/Python/StockBrowser/Sinopac.pfx`）：
   - 改為 Windows 實際路徑（建議使用正斜線 `/` 或雙反斜線 `\\` 避免跳脫字元問題），例如：
     ```env
     SJ_CA_PATH=C:/StockBrowser/Sinopac.pfx
     ```
3. 如需使用「個股 AI 產業筆記」功能，請確認 `.env` 中有設定 `GEMINI_API_KEY=...`（避免依賴 `StockCenter/.env`）。

### 3.2 移除寫死的 macOS 路徑
請檢查並調整以下檔案：

1. **`backend/app/services/stock_chart_service.py`（約第 14 行）**
   - 現況：`STOCK_CENTER_DIR = "/Users/jess/Desktop/Python/StockCenter"`
   - 修改建議：改為優先讀取環境變數，或指向相鄰目錄（並使用 `Path` 跨平台處理）：
     ```python
     STOCK_CENTER_DIR = os.getenv(
         "STOCK_CENTER_DIR",
         os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "StockCenter"))
     )
     ```
   - 另外，同檔案約第 119 行的 `subprocess.run(...)` 建議加上 `encoding="utf-8", errors="replace"`，避免在 Windows 擷取子行程中文輸出時報錯。

2. **`backend/app/services/margin_service.py`（約第 15 行）**
   - 現況：`STOCK_CENTER_DIR = "/Users/jess/Desktop/Python/StockCenter"`
   - 修改建議：比照上面改為讀取環境變數 `STOCK_CENTER_DIR` 或使用相對路徑。

3. **`backend/app/services/shioaji_adapter.py`（約第 580–587 行）**
   - 現況：`_activate_ca_if_needed` 的 `candidates` 包含 macOS 路徑 `Path("/Users/jess/Desktop/Python/永豐下單/Sinopac.pfx")`。
   - 確認：第一個候選路徑 `Path(__file__).resolve().parent.parent.parent.parent / "Sinopac.pfx"` 在 Windows 上可正常運作；第二個 macOS 路徑在 Windows 上只是不存在（不會報錯），可視需要清理或保留專案根目錄搜尋邏輯。

---

## 4. 建立 Windows 啟動與停止腳本

原有的 `start.sh`、`啟動StockBrowser.command`、`停止StockBrowser.command`、`啟動損益分析.command`、`停止損益分析.command` 與 `deploy/` 皆為 macOS/Linux (`zsh`/`bash`/`launchd`) 專用，無法在 Windows 直接執行。

請在專案根目錄建立以下 Windows 批次檔（`.bat`）或 PowerShell 腳本（`.ps1`）：

### 4.1 `start_stockbrowser.bat`（主程式，Port `8000`）
```bat
@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

echo Starting StockBrowser on http://localhost:8000 ...
python -m backend.app.main
pause
```

### 4.2 `start_pnl_tracker.bat`（損益分析，Port `8050`，選用）
```bat
@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

echo Starting PnL Tracker on http://localhost:8050 ...
python -m uvicorn pnl_tracker.app:app --host 0.0.0.0 --port 8050
pause
```

---

## 5. 資料庫與帳號注意事項

1. **保留既有資料**：若需延續原本的自選股群組、智慧單、AI 筆記與損益紀錄，請確認已一併複製：
   - `data/stock_browser.db`
   - `pnl_tracker/data/`（若有使用損益分析）
2. **Shioaji 帳號登入衝突**：同一組永豐金 API Key / 帳號**不可同時在 macOS 與 Windows 兩台電腦上線**，否則會互相踢除連線或觸發連線限制。在 Windows 測試啟動前，請先關閉原本 Mac 上的 StockBrowser。
3. **Windows 防火牆**：若僅在本機使用，瀏覽器開啟 `http://localhost:8000` 即可；若需從區網其他裝置連線，需在 Windows Defender 防火牆允許 Python 通過 TCP Port `8000`（與 `8050`）。

---

## 6. 移植後驗證清單（AI Agent 完成後請逐項確認）

1. [ ] 虛擬環境與所有 Python 套件安裝完成，無 `ModuleNotFoundError`。
2. [ ] `.env` 內的 `SJ_CA_PATH` 已改為有效的 Windows 路徑，且 `Sinopac.pfx` 存在。
3. [ ] `stock_chart_service.py` 與 `margin_service.py` 已移除 macOS 絕對路徑，並加上 UTF-8 子行程編碼防護。
4. [ ] 執行 `python -m backend.app.main` 成功啟動，終端機日誌顯示 Shioaji 登入成功與 CA 憑證啟用成功（無中文亂碼或路徑錯誤）。
5. [ ] 瀏覽器開啟 `http://localhost:8000` 可正常顯示頁面，且 `GET /api/v1/health` 回傳正常、WebSocket 即時連線燈號正常運作。
6. [ ] （若需測試）執行 `pytest backend/tests/` 確認核心測試通過。
