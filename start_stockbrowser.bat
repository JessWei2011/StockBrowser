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

powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'; $inUse = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if (-not $inUse) { $root = '%~dp0'; $distHtml = Join-Path $root 'frontend\dist\index.html'; $srcDir = Join-Path $root 'frontend\src'; $pkgJson = Join-Path $root 'frontend\package.json'; $needBuild = -not (Test-Path $distHtml); if (-not $needBuild) { $distTime = (Get-Item $distHtml).LastWriteTime; $latestSrc = Get-ChildItem $srcDir -Recurse -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if ($latestSrc -and $latestSrc.LastWriteTime -gt $distTime) { $needBuild = $true }; if ((Test-Path $pkgJson) -and ((Get-Item $pkgJson).LastWriteTime -gt $distTime)) { $needBuild = $true } }; if ($needBuild) { $feDir = Join-Path $root 'frontend'; if (-not (Test-Path (Join-Path $feDir 'node_modules\.bin\tsc.cmd'))) { Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'npm install' -WorkingDirectory $feDir -WindowStyle Hidden -Wait }; Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'npm run build' -WorkingDirectory $feDir -WindowStyle Hidden -Wait }; Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', '\"%PY_EXE%\" -m backend.app.main >nul 2>&1' -WorkingDirectory $root -WindowStyle Hidden }"
