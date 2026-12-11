@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$procs = Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%%'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'kd60_monitor\.py' }; if (-not $procs) { Write-Host '60分KD 監控外掛目前未在執行。'; Start-Sleep -Seconds 1; exit 0 }; $pids = $procs | Select-Object -ExpandProperty ProcessId -Unique; Write-Host ('正在停止 60分KD 監控外掛 (PID: ' + ($pids -join ', ') + ')...'); foreach ($p in $pids) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue; cmd /c \"taskkill /F /T /PID $p >nul 2>&1\" }; $stopped = $false; for ($i = 0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 500; $still = $pids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }; if (-not $still) { $stopped = $true; break }; foreach ($p in $still) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue } }; if ($stopped) { Write-Host '60分KD 監控外掛已確認完全停止。'; Start-Sleep -Seconds 1; exit 0 } else { Write-Host '[錯誤] 無法停止 60分KD 監控外掛，請手動檢查工作管理員。' -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
