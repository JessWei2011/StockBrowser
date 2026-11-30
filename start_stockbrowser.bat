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

powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $inUse = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if (-not $inUse) { Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', '\"%PY_EXE%\" -m backend.app.main >nul 2>&1' -WorkingDirectory '%~dp0' -WindowStyle Hidden }"
