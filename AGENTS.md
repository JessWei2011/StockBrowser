---
description: StockBrowser 專案後端重啟與部署操作規範
---

# StockBrowser 專案規則

## 後端服務重啟規範
- 只要修改 `backend/` 下的任何程式碼，驗證完成後**必須主動自動重啟後端服務**，不需要等使用者手動重啟。
- 本機 `StockBrowser` 後端由 macOS `launchd` 服務 `com.stockbrowser.server` 常駐託管，重啟時**必須**使用以下指令：
  ```bash
  launchctl kickstart -k gui/$(id -u)/com.stockbrowser.server
  ```
- **嚴禁**使用 `kill` 搭配 `nohup python3 -m backend.app.main &` 手動拉起後端，否則會與 `launchd` 的自動保活重啟衝突，導致多進程爭搶 port 8000 及 CPU 空轉。
- 重啟後可透過 `lsof -iTCP:8000 -sTCP:LISTEN` 或 `curl http://127.0.0.1:8000/api/v1/health` 確認唯一進程正常就緒。
