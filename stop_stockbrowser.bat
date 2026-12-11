@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$conns = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if (-not $conns) { Write-Host 'StockBrowser 目前未在執行。'; Start-Sleep -Seconds 1; exit 0 }; $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique; Write-Host ('正在停止 StockBrowser (PID: ' + ($pids -join ', ') + ')...'); foreach ($p in $pids) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue; cmd /c \"taskkill /F /T /PID $p >nul 2>&1\" }; $stopped = $false; for ($i = 0; $i -lt 30; $i++) { Start-Sleep -Milliseconds 500; $stillListen = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; $stillProc = $pids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }; if (-not $stillListen -and -not $stillProc) { $stopped = $true; break }; foreach ($p in $stillProc) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue } }; if ($stopped) { Write-Host 'StockBrowser 已確認完全停止。'; Start-Sleep -Seconds 1; exit 0 } else { Write-Host '[錯誤] 無法停止 StockBrowser，Port 8000 仍被佔用（可能需要系統管理員權限）。' -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
