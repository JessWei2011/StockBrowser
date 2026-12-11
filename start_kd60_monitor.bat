@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if exist ".venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $existing = Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%%'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'kd60_monitor\.py' }; if ($existing) { $pids = ($existing | Select-Object -ExpandProperty ProcessId) -join ', '; Write-Host ('60分KD 監控外掛已在運行中 (PID: ' + $pids + ')。'); Start-Sleep -Seconds 2; exit 0 }; if (-not (Test-Path 'data')) { New-Item -ItemType Directory -Path 'data' | Out-Null }; $proc = Start-Process -FilePath '%PY_EXE%' -ArgumentList 'scripts/kd60_monitor.py' -WorkingDirectory '%~dp0' -WindowStyle Hidden -PassThru; Start-Sleep -Seconds 1; if (Get-Process -Id $proc.Id -ErrorAction SilentlyContinue) { Write-Host ('已於背景啟動 60分KD 監控外掛 (PID: ' + $proc.Id + ')。'); Write-Host '日誌路徑: %~dp0data\kd60_monitor.log'; Start-Sleep -Seconds 2 } else { Write-Host '[錯誤] 60分KD 監控外掛啟動失敗，請檢查 Python 環境或 data\kd60_monitor.log。' -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
