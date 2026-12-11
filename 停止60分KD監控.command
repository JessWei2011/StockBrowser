#!/bin/zsh -l
# StockBrowser 60分KD 盤中監控外掛一鍵停止
cd "$(dirname "$0")" || exit 1

PIDS=$(pgrep -f "scripts/kd60_monitor\.py" || true)
if [ -z "$PIDS" ]; then
  echo "ℹ️ 60分KD 監控外掛目前未運行。"
  osascript -e 'display notification "60分KD 監控外掛目前未運行" with title "StockBrowser"' 2>/dev/null || true
  sleep 1
  osascript -e 'tell application "System Events" to set visible of process "Terminal" to false' 2>/dev/null || true
  exit 0
fi

echo "正在停止 60分KD 監控外掛 (PID: $PIDS)..."
echo "$PIDS" | xargs kill 2>/dev/null || true

for _ in {1..10}; do
  REMAIN=$(pgrep -f "scripts/kd60_monitor\.py" || true)
  [ -z "$REMAIN" ] && break
  sleep 0.5
done

REMAIN=$(pgrep -f "scripts/kd60_monitor\.py" || true)
if [ -n "$REMAIN" ]; then
  echo "程序未回應，強制終止 (PID: $REMAIN)..."
  echo "$REMAIN" | xargs kill -9 2>/dev/null || true
  sleep 0.5
fi

STILL=$(pgrep -f "scripts/kd60_monitor\.py" || true)
if [ -n "$STILL" ]; then
  echo "❌ 停止失敗，仍有程序運行中 (PID: $STILL)"
  osascript -e 'display notification "60分KD 監控停止失敗！" with title "StockBrowser"' 2>/dev/null || true
  read "?按 Enter 鍵關閉視窗..."
  exit 1
fi

echo "✔ 已停止 60分KD 監控外掛 (PID: $PIDS)"
osascript -e "display notification \"已停止 60分KD 監控外掛\" with title \"60分KD 監控已停止\"" 2>/dev/null || true
sleep 1
osascript -e 'tell application "System Events" to set visible of process "Terminal" to false' 2>/dev/null || true
exit 0
