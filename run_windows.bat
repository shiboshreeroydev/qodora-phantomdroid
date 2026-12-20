@echo off
setlocal
title Qodora PhantomDroid v1.0.3
cd /d "%~dp0"

rem --- Find Python (py launcher first, then python) ---
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [X] Python not found.
  echo     Install Python 3.10+ from https://www.python.org/downloads/
  echo     IMPORTANT: tick "Add python.exe to PATH" during install.
  pause
  exit /b 1
)

rem --- QR code package (only dependency; tool still runs without it) ---
%PY% -c "import qrcode" >nul 2>nul
if errorlevel 1 (
  echo [i] Installing QR code package ^(one time^)...
  %PY% -m pip install --user -r requirements.txt
  if errorlevel 1 echo [!] QR package install failed - tool will show URL instead of QR image.
)

echo [i] Checking ADB ^(auto-installs official platform-tools if missing^)...
%PY% phantomdroid.py --setup-adb
if errorlevel 1 (
  echo [!] ADB setup failed - check internet/firewall/antivirus, then run again.
  pause
  exit /b 1
)
%PY% phantomdroid.py --check
echo.
echo [i] First time? Connect phone by USB, turn ON USB debugging,
echo     unlock phone and tap Allow.
echo.
%PY% phantomdroid.py
pause
