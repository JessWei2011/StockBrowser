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
