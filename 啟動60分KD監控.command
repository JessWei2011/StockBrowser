#!/bin/zsh -l
# StockBrowser 60分KD 盤中監控外掛一鍵啟動
cd "$(dirname "$0")" || exit 1

PID=$(pgrep -f "scripts/kd60_monitor.py" || true)
if [ -n "$PID" ]; then
  echo "✔ 60分KD 監控外掛已在運行中 (PID: $PID)"
  osascript -e 'display notification "60分KD 監控外掛已在背景運行中！" with title "StockBrowser"' 2>/dev/null || true
  sleep 1
  exit 0
fi

mkdir -p data
nohup /Users/jess/.local/bin/python3 scripts/kd60_monitor.py > /dev/null 2>&1 &
NEW_PID=$!
echo "✔ 已於背景啟動 60分KD 監控外掛 (PID: $NEW_PID)"
echo "日誌路徑: $(pwd)/data/kd60_monitor.log"
osascript -e 'display notification "每 5 分鐘自動掃描追蹤清單 (排除 ETF)" with title "60分KD 監控已啟動"' 2>/dev/null || true
sleep 1
